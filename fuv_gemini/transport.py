"""Talking to Gemini Enterprise: streamAssist requests, stream parsing, redaction, ask()."""
from contextvars import ContextVar
import threading
import http.client, json, os, socket, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import ALIASES, CONNECT_TIMEOUT, DEFAULT_MODEL, EMAIL, NO_SETTINGS, PROJECT, URL
from . import auth as _auth
from .parse import _DEC


class NeonDeadline(TimeoutError):
    """The OpenCode latency budget expired, rather than an HTTP or authentication error."""


_active_budget = ContextVar("fuv_neon_budget", default=None)


_neon_slots = threading.BoundedSemaphore(2)


def timed_neon(call, seconds):
    """Only the caller may publish an answer. A late worker can never run tools or save state."""
    if not _neon_slots.acquire(blocking=False):
        raise NeonDeadline("Neon attempts still draining")
    sockets = []
    expired, done = threading.Event(), threading.Event()
    box = {}
    deadline = _time.monotonic() + seconds

    def run():
        token = _active_budget.set((sockets, expired, deadline))
        try:
            box["value"] = call()
        except BaseException as error:
            box["error"] = error
        finally:
            _active_budget.reset(token)
            for sock in sockets:
                sock.close()
            _neon_slots.release()
            done.set()

    threading.Thread(target=run, daemon=True).start()
    if not done.wait(max(0, deadline - _time.monotonic())):
        expired.set()
        for sock in list(sockets):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        raise NeonDeadline("Neon response deadline exceeded")
    if "error" in box:
        raise box["error"]
    return box["value"]


class _ConnectFirst:
    """Reach the server within CONNECT_TIMEOUT, then wait up to the request's own timeout for the reply:
    a dead network fails in seconds, while Gemini still gets minutes to think before its first word."""
    def connect(self):
        wait, self.timeout = self.timeout, CONNECT_TIMEOUT
        try:
            super().connect()
        finally:
            self.timeout = wait
        budget = _active_budget.get()
        if budget is not None:
            sockets, expired, deadline = budget
            # urllib closes its socket wrapper after headers; keep an independent raw
            # handle so shutdown also interrupts response.read() after that point.
            sockets.append(socket.socket(self.sock.family, self.sock.type, self.sock.proto,
                                         fileno=socket.dup(self.sock.fileno())))
            if expired.is_set() or _time.monotonic() >= deadline:
                self.close()
                raise NeonDeadline("Neon response deadline exceeded")
            wait = max(0.01, deadline - _time.monotonic())
        if isinstance(wait, (int, float)):
            self.sock.settimeout(wait)


class _HTTPConn(_ConnectFirst, http.client.HTTPConnection):
    pass


class _HTTPSConn(_ConnectFirst, http.client.HTTPSConnection):
    pass


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTPConn, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPSConn, req, context=self._context)


_open = urllib.request.build_opener(_HTTPHandler, _HTTPSHandler).open


def _urlopen_auth(url, timeout, read, data=None, method=None, headers=None):
    """Open an authenticated Google request; on 401, forget the token, fetch a fresh one, and retry once."""
    for retried in (False, True):
        tok = _auth.token()
        hdrs = dict(headers or {})
        hdrs["Authorization"] = "Bearer " + tok
        hdrs["x-goog-user-project"] = PROJECT
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with _open(req, timeout=timeout) as r:
                return read(r)
        except urllib.error.HTTPError as e:
            if e.code == 401 and not retried:
                _auth.clear_token(tok)
                continue
            raise


def ask(question, session=None, web=False, model=None):
    if not URL:
        raise RuntimeError(NO_SETTINGS)
    body = {"query": {"text": question}}
    if session:
        body["session"] = session
    tools = {}
    if web:
        tools["webGroundingSpec"] = {}
    if tools:
        body["toolsSpec"] = tools
    model = ALIASES.get(model, model) if model is not None else DEFAULT_MODEL
    if model:
        body["generationSpec"] = {"modelId": model}
    try:
        chunks = _urlopen_auth(URL, 300, json.load, data=json.dumps(body).encode(), method="POST",
                               headers={"Content-Type": "application/json"})
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")
        try:
            j = json.loads(msg)
            msg = (j[0] if isinstance(j, list) else j)["error"]["message"]
        except Exception:
            pass
        raise RuntimeError("HTTP %s: %s" % (e.code, msg[:500]))
    if isinstance(chunks, dict):
        chunks = [chunks]
    text, sources, sess, state, skipped = [], [], None, None, []
    for ch in chunks:
        a = ch.get("answer", {})
        state = a.get("state", state)
        skipped += a.get("assistSkippedReasons", [])
        for rep in a.get("replies", []):
            g = rep.get("groundedContent", {})
            c = g.get("content", {})
            if c.get("text") and not c.get("thought"):
                text.append(c["text"])
            for ref in g.get("textGroundingMetadata", {}).get("references", []):
                d = ref.get("documentMetadata", {})
                if d.get("title") or d.get("uri"):
                    s = "%s %s" % (d.get("title", ""), d.get("uri", ""))
                    if s.strip() not in sources:
                        sources.append(s.strip())
        sess = (ch.get("sessionInfo") or {}).get("session", sess)
    out = "".join(text).strip()
    if not out and "NON_ASSIST_SEEKING_QUERY_IGNORED" in skipped:   # e.g. a bare "say hello"
        out = "Gemini skipped this because it looked like a greeting, not a question. Try asking a question."
    elif not out:
        out = "(no answer, state %s%s)" % (state, ": " + ", ".join(skipped) if skipped else "")
    if sources:
        out += "\n\nSources:\n" + "\n".join("- " + s for s in sources[:10])
    return out, sess


def list_models():
    if not URL:
        raise RuntimeError(NO_SETTINGS)
    base = URL.split("/assistants/")[0]
    cfg = _urlopen_auth(base, 60, json.load).get("modelConfigs", {})
    for m, s in sorted(cfg.items()):
        print(("on   " if s == "MODEL_ENABLED" else "off  ") + m + ("   <- default" if m == DEFAULT_MODEL else ""))
_RESOLVED = {}


def _resolve(u):
    """Turn a grounding-api-redirect link into the real page url (they expire); other urls pass through."""
    if "grounding-api-redirect" not in u:
        return u
    if u not in _RESOLVED:
        class _NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        try:
            urllib.request.build_opener(_NoRedir).open(urllib.request.Request(u, method="HEAD"), timeout=15)
            _RESOLVED[u] = u
        except urllib.error.HTTPError as e:
            _RESOLVED[u] = e.headers.get("Location") or u
        except Exception:
            _RESOLVED[u] = u
    return _RESOLVED[u]


def _red(s):
    return EMAIL.sub("[email]", s)


# Agent turns: the model often keeps going after its one action, inventing <TOOL_RESULTS> and further
# turns (one PAGE job spent ~4 min per turn writing 50k+ chars of fake transcript). Read the stream as it
# arrives and hang up once ONE WHOLE JSON object is complete and more text follows it.
# (The first version hung up on marker words like "<ERROR>" anywhere, which cut answers that merely
# mentioned them inside a JSON string: 3 wasted turns in the planning job of 7 Dec.)
def _first_json_end(s):
    """Index just past the first complete JSON object in s, or -1 if none is complete yet. It accepts the same
    slips as _parse: raw newlines, and a backslash JSON doesn't know (blanked out here, so the index stays right)."""
    i = s.find("{")
    if i < 0:
        return -1
    blanked = _re.sub(r"\\(.)", lambda m: m.group(0) if m.group(1) in '"\\/bfnrtu' else "  ", s[i:], flags=_re.S)
    try:
        return i + _DEC.raw_decode(blanked)[1]
    except ValueError:
        return -1


def _chunk_text(ch):
    out = []
    for rep in ch.get("answer", {}).get("replies", []):
        c = rep.get("groundedContent", {}).get("content", {})
        if c.get("text") and not c.get("thought"):
            out.append(c["text"])
    return "".join(out)


def _read_stream(r):
    """Parse the streamed JSON array object by object; stop once the answer holds one whole JSON
    object followed by more text (the model inventing the next turn)."""
    import codecs
    dec, buf, chunks, seen = json.JSONDecoder(), "", [], ""
    utf8 = codecs.getincrementaldecoder("utf-8")("replace")   # a character can be split across two reads
    while True:
        data = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
        if not data:
            break
        buf += utf8.decode(data)
        while True:
            b = buf.lstrip(" \r\n\t[,]")
            if not b:
                buf = ""
                break
            try:
                obj, end = dec.raw_decode(b)
            except ValueError:
                buf = b
                break
            buf = b[end:]
            chunks.append(obj)
            new = _chunk_text(obj)
            seen += new
            if "}" in seen and seen.lstrip()[:1] in ("{", "`"):
                end = _first_json_end(seen)
                if end > 0 and seen[end:].strip(" \r\n\t`"):
                    chunks.append({"_cut": True})
                    return chunks
    return chunks


def _assist_chunks(query, model, web=False, cut=False, timeout=300, tries=3, session=None):
    if not URL:
        raise RuntimeError(NO_SETTINGS)
    body = {"query": {"text": query}, "generationSpec": {"modelId": ALIASES.get(model, model)},
            "isSessionLess": True, "assistSkippingMode": "REQUEST_ASSIST",
            "actionSpec": {"actionDisabled": True},
            "toolsSpec": {"vertexAiSearchSpec": {"dataStoreSpecs": []}}}
    if session is not None:
        del body["isSessionLess"]
        if session:
            body["session"] = session
    if web:
        body["toolsSpec"]["webGroundingSpec"] = {}
    payload = json.dumps(body).encode()
    if _active_budget.get() is not None:
        tries = 1  # Never replay an ambiguous POST during a timed model attempt.
    reader = _read_stream if cut else json.load
    for attempt in range(tries):
        try:
            chunks = _urlopen_auth(URL, timeout, reader, data=payload, method="POST",
                                   headers={"Content-Type": "application/json"})
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < tries - 1:
                _time.sleep(10 * (attempt + 1))
                continue
            raise RuntimeError("HTTP %s: %s" % (e.code, e.read().decode(errors="replace")[:300]))
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, http.client.IncompleteRead) as e:
            if attempt < tries - 1:
                _time.sleep(10 * (attempt + 1))
                continue
            budget = _active_budget.get()
            if budget and budget[0] and isinstance(getattr(e, "reason", e), TimeoutError):
                raise NeonDeadline("Neon response deadline exceeded") from e
            raise RuntimeError("network error after %d tries: %s" % (tries, e))
    return [chunks] if isinstance(chunks, dict) else chunks


def look(prompt, timeout=150):
    """One sessionless neon request to paint and describe a shrunk picture; returns text or None."""
    chunks = _assist_chunks(prompt, "neon", timeout=timeout, tries=1)
    text, painted, skipped = [], False, False
    for ch in chunks:
        a = ch.get("answer", {})
        if a.get("assistSkippedReasons"):
            skipped = True
        for rep in a.get("replies", []):
            c = rep.get("groundedContent", {}).get("content", {})
            if c.get("file"):
                painted = True
            if c.get("text") and not c.get("thought"):
                text.append(c["text"])
    out = "".join(text).strip()
    if skipped or not painted or not out:
        return None
    return out


def _assist_raw(query, model, web=False, cut=False):
    chunks = _assist_chunks(query, model, web=web, cut=cut, timeout=300, tries=3)
    return _parse_assist(chunks, web)


def assist_turn(query, model, session, project_sources=False):
    chunks = _assist_chunks(query, model, session=session, tries=1)
    handles = [(ch.get("sessionInfo") or {}).get("session") for ch in chunks]
    handle = next((s for s in reversed(handles) if s), session)
    if not handle:
        raise RuntimeError("Gemini did not return a conversation session")
    return (*_parse_assist(chunks, False, project_sources), handle)


def _parse_assist(chunks, web, project_sources=False):
    text, state, memory, sources, segs = [], None, False, [], []
    for ch in chunks:
        if ch.get("_cut"):
            state = "CUT"  # we hung up once it started inventing the next turn; the action before is whole
            continue
        a = ch.get("answer", {})
        state = a.get("state", state)
        for rep in a.get("replies", []):
            g = rep.get("groundedContent", {})
            c = g.get("content", {})
            if c.get("text") and not c.get("thought"):
                text.append(c["text"])
            tgm = g.get("textGroundingMetadata", {})
            refs = tgm.get("references", [])
            for ref in refs:
                d = ref.get("documentMetadata") or {}
                if d.get("uri", "").startswith("memory://"):
                    memory = True
                elif (d.get("uri") or d.get("title")) and len(sources) < 12:
                    s = {"title": d.get("title", ""), "url": d.get("uri", "")}
                    if s not in sources:
                        sources.append(s)
            for sg in tgm.get("segments", []):
                urls = [(refs[i].get("documentMetadata") or {}).get("uri", "") for i in sg.get("referenceIndices", [])
                        if isinstance(i, int) and 0 <= i < len(refs)]
                urls = [u for u in urls if u and not u.startswith("memory://")]
                if sg.get("text"):
                    segs.append({"text": sg["text"], "urls": urls})
    if web:
        return "".join(text).strip(), state, memory, sources, segs
    out = "".join(text).strip()
    if state == "CUT":  # keep the first whole JSON object, drop the invented continuation
        end = _first_json_end(out)
        out = out[:end].strip() if end > 0 else out
    # no grounding was asked for: any attached reference means the server may have deleted "[n]" text
    return out, state, memory or (bool(sources) and not project_sources)

