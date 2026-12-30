"""Talking to Gemini Enterprise: streamAssist requests, stream parsing, ask()."""
import contextlib, http.client, json, os, socket, subprocess, sys, threading, urllib.error, urllib.parse, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import ALIASES, CONNECT_TIMEOUT, DEFAULT_MODEL, NO_SETTINGS, PROJECT, URL
from . import auth as _auth, stats as _stats
from .parse import _DEC

_CTX = threading.local()
GREETING = "Gemini skipped this because it looked like a greeting, not a question. Try asking a question."


class NotSent(Exception):
    """Raised by a `gone` check: this request must not go to Gemini."""


class HungUp(NotSent):
    """The program that asked has closed its connection, so nothing more is sent to Gemini for it."""


@contextlib.contextmanager
def request_context(caller=None, step=None, attempt=1, retry_reason=None, gone=None):
    """Attach caller/step/retry metadata for the Gemini request(s) made inside this block. `attempt` in the
    yielded dict moves on with every request _assist_chunks() sends: it is the next one's number.
    `gone`: asked before every request, retries included; once it says true, HungUp is raised and nothing more is sent.
    The caller can set `tries` in the yielded dict; `next_reason` there says why the next request would be a retry."""
    prev = getattr(_CTX, "meta", None)
    _CTX.meta = {"caller": caller, "step": step, "attempt": attempt, "retry_reason": retry_reason,
                 "retried_401": False, "auth_phase": False, "gone": gone}
    try:
        yield _CTX.meta
    finally:
        _CTX.meta = prev


def _http_code_key(code):
    s = str(code)
    return s if s in _stats.RESULTS else "http_error"


def _log_attempt(caller, model, result, t0, step, attempt, reason, retried_401):
    t0 = _CTX.meta.get("sent", t0)     # after a 401: time the second request only, not the refused one and sign-in
    _stats.log_request(caller, model, result, _time.monotonic() - t0, step=step,
                       attempt=attempt + (1 if retried_401 else 0),
                       retry_reason="401" if retried_401 else reason)


class _ConnectFirst:
    """Reach the server within CONNECT_TIMEOUT, then wait up to the request's own timeout for the reply:
    a dead network fails in seconds, while Gemini still gets minutes to think before its first word."""
    def connect(self):
        wait, self.timeout = self.timeout, CONNECT_TIMEOUT
        try:
            super().connect()
        finally:
            self.timeout = wait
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


def _check_gone(meta):
    if meta and meta.get("gone") and meta["gone"]():
        raise HungUp()


def _pause(seconds, gone):
    """Wait before a retry, but stop as soon as nobody waits for the answer."""
    if not gone:
        return _time.sleep(seconds)
    for _ in range(seconds):
        _check_gone({"gone": gone})
        _time.sleep(1)


def list_projects(tok):
    """Ids of the active Google projects this account can see (an FUV student sees one). For setup: PROJECT is not known yet."""
    found, page = [], ""
    while True:
        req = urllib.request.Request("https://cloudresourcemanager.googleapis.com/v1/projects"
                                     + ("?" + urllib.parse.urlencode({"pageToken": page}) if page else ""),
                                     headers={"Authorization": "Bearer " + tok})
        with _open(req, timeout=CONNECT_TIMEOUT) as r:
            d = json.loads(r.read())
        found += d.get("projects") or []
        last, page = page, d.get("nextPageToken") or ""
        if not page or page == last:
            break
    return [p["projectId"] for p in found if p.get("lifecycleState") == "ACTIVE" and p.get("projectId")]


def _urlopen_auth(url, timeout, read, data=None, method=None, headers=None):
    """Open an authenticated Google request; on 401, forget the token, fetch a fresh one, and retry once."""
    meta = getattr(_CTX, "meta", None)
    for retried in (False, True):
        _check_gone(meta)       # before the sign-in, which can open a browser
        if meta is not None:
            meta["auth_phase"] = True
        tok = _auth.token()
        if meta is not None:
            meta["auth_phase"] = False
        hdrs = dict(headers or {})
        hdrs["Authorization"] = "Bearer " + tok
        hdrs["x-goog-user-project"] = PROJECT
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        _check_gone(meta)
        t0 = _time.monotonic()
        if meta is not None:
            meta["sent"] = t0
        try:
            with _open(req, timeout=timeout) as r:
                return read(r)
        except urllib.error.HTTPError as e:
            if e.code == 401 and not retried:
                _auth.clear_token(tok)
                if meta and meta.get("log_401"):
                    _stats.log_request(meta["caller"], meta.get("model"), "401", _time.monotonic() - t0,
                                       step=meta.get("step"), attempt=meta.get("attempt", 1),
                                       retry_reason=meta.get("retry_reason"))
                    meta["retried_401"] = True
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
    meta = getattr(_CTX, "meta", None) or {}
    caller = meta.get("caller") or "ask"
    step = meta.get("step")
    t0 = _time.monotonic()
    with request_context(caller=caller, step=step, attempt=1, retry_reason=None):
        _CTX.meta["model"] = model
        _CTX.meta["log_401"] = True
        try:
            chunks = _urlopen_auth(URL, 300, json.load, data=json.dumps(body).encode(), method="POST",
                                   headers={"Content-Type": "application/json"})
            if isinstance(chunks, dict):
                chunks = [chunks]
            r = _read_reply(chunks)
        except urllib.error.HTTPError as e:
            _log_attempt(caller, model, _http_code_key(e.code), t0, step, 1, None, _CTX.meta["retried_401"])
            msg = e.read().decode(errors="replace")
            try:
                j = json.loads(msg)
                msg = (j[0] if isinstance(j, list) else j)["error"]["message"]
            except Exception:
                pass
            raise RuntimeError("HTTP %s: %s" % (e.code, msg[:500]))
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, http.client.IncompleteRead):
            if not _CTX.meta["auth_phase"]:
                _log_attempt(caller, model, "network", t0, step, 1, None, _CTX.meta["retried_401"])
            raise
        except Exception:
            if not _CTX.meta["auth_phase"]:
                _log_attempt(caller, model, "error", t0, step, 1, None, _CTX.meta["retried_401"])
            raise
        res_code = "skipped" if (not r.text.strip() and r.skipped) else ("empty" if not r.text.strip() else "ok")
        _log_attempt(caller, model, res_code, t0, step, 1, None, _CTX.meta["retried_401"])
    sources, state, skipped = [], r.state, r.skipped
    for refs, _segments in r.grounding:
        for d in refs:
            if d.get("title") or d.get("uri"):
                s = "%s %s" % (d.get("title", ""), d.get("uri", ""))
                if s.strip() not in sources:
                    sources.append(s.strip())
    out = r.text.strip()
    if not out and "NON_ASSIST_SEEKING_QUERY_IGNORED" in skipped:   # e.g. a bare "say hello"
        out = GREETING
    elif not out:
        out = "(no answer, state %s%s)" % (state, ": " + ", ".join(skipped) if skipped else "")
    if sources:
        out += "\n\nSources:\n" + "\n".join("- " + s for s in sources[:10])
    return out, r.session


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


class _Reply:
    """What Gemini's reply holds, before each caller picks what it needs."""
    __slots__ = ("text", "state", "session", "skipped", "painted", "grounding", "unsure")


def _read_reply(chunks):
    """The only place that knows the shape of Gemini's reply: chunks in, one _Reply out."""
    r = _Reply()
    r.state, r.session, r.skipped, r.painted = None, None, [], False
    r.unsure = False    # a source was used, but Gemini sent null instead of what it is
    r.grounding = []    # per reply part: ([document metadata, ...], [segment, ...]); a segment points into its own list
    text = []           # thoughts are left out
    for ch in chunks:
        if ch.get("_cut"):
            r.state = "CUT"  # we hung up once it started inventing the next turn; the action before is whole
            continue
        a = ch.get("answer", {})
        r.state = a.get("state", r.state)
        if a.get("assistSkippedReasons"):
            r.skipped += a["assistSkippedReasons"]
        if ch.get("sessionInfo"):
            r.session = ch["sessionInfo"].get("session", r.session)
        for rep in a.get("replies", []):
            g = rep.get("groundedContent", {})
            c = g.get("content", {})
            if c.get("file"):
                r.painted = True
            if c.get("text") and not c.get("thought"):
                text.append(c["text"])
            meta = g.get("textGroundingMetadata")
            if meta:
                refs, segments = meta.get("references", []), meta.get("segments") or []
                if (None in refs) if refs is not None else any((sg or {}).get("referenceIndices") for sg in segments):
                    r.unsure = True
                # an empty source keeps its place: segments point at sources by number
                r.grounding.append(([(ref or {}).get("documentMetadata") or {} for ref in refs or []], segments))
    r.text = text[0] if len(text) == 1 else "".join(text)   # one piece: the usual case while streaming
    return r


def _chunk_text(ch):
    return _read_reply((ch,)).text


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


def _assist_chunks(query, model, web=False, cut=False, timeout=300, tries=3):
    if not URL:
        raise RuntimeError(NO_SETTINGS)
    body = {"query": {"text": query}, "generationSpec": {"modelId": ALIASES.get(model, model)},
            "isSessionLess": True, "assistSkippingMode": "REQUEST_ASSIST",
            "actionSpec": {"actionDisabled": True},
            "toolsSpec": {"vertexAiSearchSpec": {"dataStoreSpecs": []}}}
    if web:
        body["toolsSpec"]["webGroundingSpec"] = {}
    payload = json.dumps(body).encode()
    reader = _read_stream if cut else json.load
    outer = getattr(_CTX, "meta", None) or {"attempt": 1}
    caller = outer.get("caller") or "unknown"
    step = outer.get("step")
    reason = outer.get("retry_reason")
    tries = min(tries, outer.get("tries") or tries)
    for attempt in range(tries):
        cur_attempt = outer["attempt"]
        t0 = _time.monotonic()
        with request_context(caller=caller, step=step, attempt=cur_attempt, retry_reason=reason, gone=outer.get("gone")):
            _CTX.meta["model"] = model
            _CTX.meta["log_401"] = True
            try:
                chunks = _urlopen_auth(URL, timeout, reader, data=payload, method="POST",
                                       headers={"Content-Type": "application/json"})
                out_chunks = [chunks] if isinstance(chunks, dict) else chunks
                r = _read_reply(out_chunks)
                res_code = "cut" if r.state == "CUT" else ("skipped" if (not r.text.strip() and r.skipped) else ("empty" if not r.text.strip() else "ok"))
                _log_attempt(caller, model, res_code, t0, step, cur_attempt, reason, _CTX.meta["retried_401"])
                outer["attempt"] = cur_attempt + 1 + _CTX.meta["retried_401"]
                return out_chunks
            except urllib.error.HTTPError as e:
                _log_attempt(caller, model, _http_code_key(e.code), t0, step, cur_attempt, reason, _CTX.meta["retried_401"])
                outer["attempt"] = cur_attempt + 1 + _CTX.meta["retried_401"]
                if e.code in (429, 500, 502, 503) and attempt < tries - 1:
                    outer["next_reason"] = reason = str(e.code)
                    _pause(10 * (attempt + 1), outer.get("gone"))
                    continue
                raise RuntimeError("HTTP %s: %s" % (e.code, e.read().decode(errors="replace")[:300]))
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, http.client.IncompleteRead) as e:
                if not _CTX.meta["auth_phase"]:
                    _log_attempt(caller, model, "network", t0, step, cur_attempt, reason, _CTX.meta["retried_401"])
                    outer["attempt"] = cur_attempt + 1 + _CTX.meta["retried_401"]
                if attempt < tries - 1:
                    outer["next_reason"] = reason = "network"
                    _pause(10 * (attempt + 1), outer.get("gone"))
                    continue
                raise RuntimeError("network error after %d tries: %s" % (tries, e))
            except NotSent:      # so not counted, unless a 401 came first
                if _CTX.meta["retried_401"]:
                    outer["attempt"], outer["next_reason"] = cur_attempt + 1, "401"
                raise
            except Exception:
                if not _CTX.meta["auth_phase"]:
                    _log_attempt(caller, model, "error", t0, step, cur_attempt, reason, _CTX.meta["retried_401"])
                raise
    return []


def look(prompt, timeout=150):
    """One sessionless neon request to paint and describe a shrunk picture; returns text or None."""
    outer = getattr(_CTX, "meta", None)
    if outer and outer.get("caller"):
        chunks = _assist_chunks(prompt, "neon", timeout=timeout, tries=1)
    else:
        with request_context(caller="picture_look"):
            chunks = _assist_chunks(prompt, "neon", timeout=timeout, tries=1)
    r = _read_reply(chunks)
    out = r.text.strip()
    if r.skipped or not r.painted or not out:
        return None
    return out


def _assist_raw(query, model, web=False, cut=False):
    chunks = _assist_chunks(query, model, web=web, cut=cut, timeout=300, tries=3)
    r = _read_reply(chunks)
    if r.unsure:   # it could be a saved memory, so nobody may act on this answer
        raise RuntimeError("Gemini's answer came with incomplete sources, so it wasn't used. Try again")
    out, state, memory, sources, segs = r.text.strip(), r.state, False, [], []
    for refs, segments in r.grounding:
        for d in refs:
            if d.get("uri", "").startswith("memory://"):
                memory = True
            elif (d.get("uri") or d.get("title")) and len(sources) < 12:
                s = {"title": d.get("title", ""), "url": d.get("uri", "")}
                if s not in sources:
                    sources.append(s)
        for sg in segments:
            urls = [refs[i].get("uri", "") for i in sg.get("referenceIndices", [])
                    if isinstance(i, int) and 0 <= i < len(refs)]
            urls = [u for u in urls if u and not u.startswith("memory://")]
            if sg.get("text"):
                segs.append({"text": sg["text"], "urls": urls})
    if web:
        return out, state, memory, sources, segs
    if state == "CUT":  # keep the first whole JSON object, drop the invented continuation
        end = _first_json_end(out)
        out = out[:end].strip() if end > 0 else out
    # no grounding was asked for: any attached reference means the server may have deleted "[n]" text
    return out, state, memory or bool(sources)

