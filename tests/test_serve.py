"""fuv-gemini serve, offline: Gemini is faked; requests go over real local HTTP."""
import contextlib, http.client, io, json, os, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import config as _cfg, serve as S
import atexit, shutil as _shutil, tempfile as _tempfile
_TEST_LOG_DIR = _tempfile.mkdtemp(prefix="fuv-serve-test-")
atexit.register(_shutil.rmtree, _TEST_LOG_DIR, True)
_cfg.REQUESTS_LOG = os.path.join(_TEST_LOG_DIR, "requests.jsonl")
fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg); c or fails.append(msg)

asked, replies = [], []
def fake(q, model, web=False, cut=False):
    asked.append((q, model, cut))
    r = replies.pop(0)
    if isinstance(r, Exception):
        raise r
    if callable(r):
        r = r()
    return r, "SUCCEEDED", False
os.environ["FUV_GEMINI_LOOK"] = "0"
S.transport._assist_raw = fake
srv = S.Server(("127.0.0.1", 0), S.Handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

def tool(name, *req):
    return {"type": "function", "function": {"name": name, "description": "does " + name,
            "parameters": {"type": "object", "properties": {k: {"type": "string"} for k in req}, "required": list(req)}}}
TOOLS = [tool("write", "filePath", "content"), tool("read", "filePath"), tool("skill", "name")]
USER = [{"role": "system", "content": "be brief <available_skills>SECRET LIST</available_skills>"}, {"role": "user", "content": "make a.txt"}]

def call(body, path="/v1/chat/completions", method="POST", **headers):
    h = {"Content-Type": "application/json"}; h.update({k.replace("_", "-"): v for k, v in headers.items()})
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    with contextlib.redirect_stdout(io.StringIO()):
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse(); raw = r.read().decode()
    return r.status, raw
def ask(*rs, messages=USER, tools=TOOLS, **kw):
    asked.clear(); replies[:] = rs
    st, raw = call(dict({"model": "neon", "messages": messages, "tools": tools}, **kw))
    return st, json.loads(raw)

N = S.CARBON_NOTE
text = lambda r: r["choices"][0]["message"]["content"] or ""
first = text(ask("done", model="carbon")[1])
ok(N in first and first.endswith("done"), "carbon: the first answer says it is not for daily use")
again = USER + [{"role": "assistant", "content": first}, {"role": "user", "content": "more"}]
ok(text(ask("done", model="carbon", messages=again)[1]) == "done", "carbon: said once per chat")
ok(text(ask("done")[1]) == "done", "carbon note: not on neon")
r = ask(json.dumps({"tools": [{"tool": "read", "args": {"filePath": "a"}}]}), model="carbon")[1]
ok(N not in text(r) and r["choices"][0]["finish_reason"] == "tool_calls", "carbon note: not on tool steps")
from fuv_gemini.config import carbon_note
ok(carbon_note("gemini-4-carbon", "x") and carbon_note(None, "gemini-4-carbon") and not carbon_note("neon", "gemini-4-carbon"),
   "carbon note: by alias, full id and default, not for neon")

W = {"tool": "write", "args": {"filePath": "a.txt", "content": 'say "hi"\n'}}
st, r = ask(json.dumps({"tools": [W]}))
m = r["choices"][0]
ok(st == 200 and m["finish_reason"] == "tool_calls" and json.loads(m["message"]["tool_calls"][0]["function"]["arguments"]) == W["args"], "tool call: name and args come through exactly")
q = asked[0][0]
ok("SECRET LIST" not in q and "does skill" not in q and "does write" in q and "make a.txt" in q, "prompt has the tools and chat, not the skills list")
ok(r["usage"]["prompt_tokens"] > 50, "usage is estimated, so OpenCode can tell when a chat gets long")
st, r = ask(json.dumps(W)); ok(r["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "write", "a single tool without the list works")
st, r = ask(json.dumps({"tools": [W, {"tool": "read", "args": {"filePath": "b"}}]}))
c = r["choices"][0]["message"]["tool_calls"]; ok([x["index"] for x in c] == [0, 1] and c[0]["id"] != c[1]["id"], "two tools in one reply")
st, r = ask('{"final": "done"}'); ok(r["choices"][0]["message"]["content"] == "done" and r["choices"][0]["finish_reason"] == "stop", "final text")
st, r = ask("Just words."); ok(r["choices"][0]["message"]["content"] == "Just words.", "plain words are shown as they are")

for bad, why in [('{"tools": [{"tool": "write", "args": {"content": "x" y"}}]}', "valid JSON"), ('{"tools": [{"tool": "Delete", "args": {}}]}', "no tool 'Delete'"),
                 ('{"tools": [{"tool": "write", "args": {"content": "x"}}]}', "needs: filePath"), ("", "empty"), ('{"tools": []}', "no \"final\"")]:
    st, r = ask(bad, '{"final": "ok"}')
    ok(st == 200 and len(asked) == 2 and why in asked[1][0], "bad reply is asked again, saying why: " + why)
st, r = ask("", "", ""); ok(st == 200 and r["choices"][0]["finish_reason"] == "stop" and "3 tries" in r["choices"][0]["message"]["content"] and "fuv-gemini doctor" in r["choices"][0]["message"]["content"], "gives up after 3 tries with a friendly message")
st, r = ask(RuntimeError("HTTP 429: slow down")); ok(st == 200 and r["choices"][0]["finish_reason"] == "stop" and "429" in r["choices"][0]["message"]["content"] and "fuv-gemini doctor" in r["choices"][0]["message"]["content"], "Gemini's error becomes a friendly reply")

for err, expect, label in [
    (RuntimeError("network error after 3 tries: down"), "can't reach Google", "network error"),
    (RuntimeError("network error after 3 tries: timed out"), "took too long", "network timeout"),
    (RuntimeError(_cfg.NO_SETTINGS), "\u26a0 " + _cfg.NO_SETTINGS, "no settings"),
    (RuntimeError("Not signed in. Run: fuv-gemini login"), "fuv-gemini login", "not signed in"),
    (RuntimeError("HTTP 401: expired"), "fuv-gemini login", "HTTP 401"),
    (RuntimeError("HTTP 403: PERMISSION_DENIED"), "doesn't have access", "HTTP 403"),
    (RuntimeError("HTTP 429: slow down"), "rate-limited", "HTTP 429"),
    (RuntimeError("HTTP 503: unavailable"), "temporary server error (HTTP 503)", "HTTP 503"),
    (RuntimeError("Gemini used saved memory in its answer. Turn off 'Reference saved memories' in Gemini Enterprise settings"), "\u26a0 Gemini used saved memory", "saved memories"),
    (RuntimeError("boom"), "fuv-gemini hit a problem: boom", "other error"),
]:
    st, r = ask(err)
    m = r["choices"][0]
    matched = (m["message"]["content"] == expect) if label == "no settings" else (expect in m["message"]["content"])
    ok(st == 200 and m["finish_reason"] == "stop" and "tool_calls" not in m["message"] and m["message"]["content"].startswith("\u26a0") and matched, "friendly non-stream: " + label)
    asked.clear(); replies[:] = [err]
    st, raw = call({"model": "neon", "messages": USER, "tools": TOOLS, "stream": True})
    ev = [json.loads(l[6:]) for l in raw.split("\n") if l.startswith("data: {")]
    text = "".join((e.get("choices") or [{}])[0].get("delta", {}).get("content", "") for e in ev)
    fin = [e["choices"][0]["finish_reason"] for e in ev if e.get("choices") and e["choices"][0]["finish_reason"]]
    smatched = (text == expect) if label == "no settings" else (expect in text)
    ok(st == 200 and not any("error" in e for e in ev) and text.startswith("\u26a0") and smatched and fin == ["stop"] and raw.rstrip().endswith("data: [DONE]"), "friendly stream: " + label)

_keep_text = S.transport.NO_SETTINGS
for name in ("NO_ADDRESS", "NO_PROJECT", "NO_ENGINE"):
    S.transport.NO_SETTINGS = getattr(_cfg, name)
    st, r = ask(RuntimeError(S.transport.NO_SETTINGS))
    ok(st == 200 and r["choices"][0]["message"]["content"] == "\u26a0 " + getattr(_cfg, name), "missing settings reach the chat unchanged: " + name)
S.transport.NO_SETTINGS = _keep_text

big = RuntimeError('HTTP 400: "reason": "PROMPT_TOO_LARGE", "domain": "d')
st, r = ask(big); ok(st == 400 and r["error"]["code"] == "context_length_exceeded" and "prompt is too long" in r["error"]["message"], "too-long chat: the words OpenCode knows")
asked.clear(); replies[:] = [big]; raw = call({"model": "neon", "messages": USER, "stream": True})[1]
ok("prompt is too long" in raw and "context_length_exceeded" in raw, "too-long chat: same while streaming")

hist = USER + [{"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"filePath": "a"}'}}]},
               {"role": "tool", "tool_call_id": "c1", "content": "file text"}, {"role": "user", "content": [{"type": "text", "text": "part"}, {"type": "image_url"}]}]
ask('{"final": "x"}', messages=hist); q = asked[0][0]
ok('<TOOL_RESULT tool="read">\nfile text' in q and '{"tool": "read", "args": {"filePath": "a"}}' in q and "part\n[An attachment that can't be passed on" in q, "history: call, result and parts")
T = [{"role": "system", "content": "t"}, {"role": "user", "content": "Generate a title for this conversation:\n"}, {"role": "user", "content": '"fix  my bug"'}]
st, r = ask(messages=T, tools=None); ok(r["choices"][0]["message"]["content"] == "fix my bug" and not asked, "title is made here, without Gemini")
T = [{"role": "system", "content": "You name conversations so the user"}, {"role": "user", "content": "Here is the first message of the conversation:\n\n<message>\nfix my bug\n</message>\n\nReply with only the title."}]
st, r = ask(messages=T, tools=None); ok(r["choices"][0]["message"]["content"] == "fix my bug" and not asked, "title for OpenCode 2 too")
st, r = ask("A summary.", messages=USER, tools=None); ok(r["choices"][0]["message"]["content"] == "A summary." and asked[0][2] is False and "JSON" not in asked[0][0], "no tools (a summary): plain text question")
for name in S.MODELS:
    ask('{"final": "x"}', model=name); ok(asked[0][1] == name, "model " + name)

S.KEEPALIVE = 0.1
asked.clear(); replies[:] = [lambda: time.sleep(0.5) or json.dumps({"tools": [W]})]
st, raw = call({"model": "neon", "messages": USER, "tools": TOOLS, "stream": True, "stream_options": {"include_usage": True}})
ev = [json.loads(l[6:]) for l in raw.split("\n") if l.startswith("data: {")]
ok(raw.count(": waiting") >= 2 and raw.rstrip().endswith("data: [DONE]"), "stream: stays alive while waiting, ends properly")
ok(ev[1]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "write" and ev[2]["choices"][0]["finish_reason"] == "tool_calls" and ev[3]["usage"], "stream: tool call, finish, usage")
replies[:] = [RuntimeError("boom")]
st, raw = call({"model": "neon", "messages": USER, "tools": TOOLS, "stream": True}); ok("fuv-gemini hit a problem: boom" in raw and '"finish_reason": "stop"' in raw, "stream: friendly error reply")

import base64, shutil, struct, tempfile, zlib
from fuv_gemini import pictures as P
real_dir, tmp, reads = P._dir, tempfile.mkdtemp(), []
P._dir = lambda: tmp
real_ocr = P._ocr
P._ocr = lambda path: reads.append(path) or "ERROR 42"
png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 3, 2) + b"\x08\x02\0\0\0"
url = "data:image/png;base64," + base64.b64encode(png).decode()
PIC = [{"role": "user", "content": [{"type": "text", "text": "why?"}, {"type": "image_url", "image_url": {"url": url}}]}]
ask('{"final": "x"}', messages=PIC); ask('{"final": "x"}', messages=PIC); q = asked[0][0]
saved = os.listdir(tmp)
ok("3x2 picture" in q and "ERROR 42" in q and "cannot see it" in q and "base64" not in q, "picture: the model gets its text and path, and is told it can't see it")
ok(len(saved) == 1 and len(reads) == 1 and open(os.path.join(tmp, saved[0]), "rb").read() == png, "picture: saved once, read once, same bytes")
P._OCR.clear(); P._ocr = lambda path: None
ok("PICTURE_TEXT" not in P.describe(url) and "cannot see it" in P.describe(url), "picture: still works when no text reader is there")
ask('{"final": "x"}', messages=[{"role": "user", "content": [{"type": "file", "file": {"filename": "r.pdf", "file_data": "data:application/pdf;base64,JVBERg=="}}]}])
ok('"r.pdf"' in asked[0][0] and ".pdf" in asked[0][0], "attached PDF is saved with its name")
ok("can't be passed on" in P.describe("https://x/y.png"), "a web link to a picture is not fetched")
real_platform, real_run, real_which = P.sys.platform, P.subprocess.run, P.shutil.which
ran = []
def fake_run(cmd, **kw):
    ran.append(cmd[0])
    class R: returncode, stdout = (1, b"") if cmd[0] == "osascript" else (0, "chữ\n".encode())
    return R
try:
    P.subprocess.run = fake_run
    P.sys.platform, P.shutil.which = "linux", lambda n: "/usr/bin/" + n
    ok(real_ocr("a.png") == "chữ" and ran == ["tesseract"], "Linux: tesseract reads the text")
    ran.clear(); P.sys.platform = "darwin"
    ok(real_ocr("a.png") == "chữ" and ran == ["osascript", "tesseract"], "Mac: its own reader first, tesseract if that fails")
    ran.clear(); P.shutil.which = lambda n: None; P.sys.platform = "linux"
    ok(real_ocr("a.png") is None and not ran, "Linux without tesseract: no reader, no crash")
finally:
    P.sys.platform, P.subprocess.run, P.shutil.which = real_platform, real_run, real_which
os.utime(os.path.join(tmp, saved[0]), (1, 1)); P.clean(); ok(saved[0] not in os.listdir(tmp), "old attachments are deleted")
shutil.rmtree(tmp); P._dir = real_dir

# --- OpenCode shortened the chat right after a final answer and sent its automatic "Continue"
CONT = "Continue if you have next steps, or stop and ask for clarification if you are unsure how to proceed."
after = USER + [{"role": "assistant", "content": "Done: a.txt is made."}, {"role": "user", "content": CONT}]
st, j = ask(messages=after)
ok(st == 200 and j["choices"][0]["message"]["content"] == S.ALREADY_DONE and j["choices"][0]["finish_reason"] == "stop" and not asked,
   "auto Continue after a final answer: answered at once, no Gemini call")
ok(j["usage"]["total_tokens"] == 0, "  ...and reports 0 tokens, so OpenCode doesn't shorten again")
mid = USER + [{"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{\"filePath\": \"a\"}"}}]},
              {"role": "tool", "tool_call_id": "c1", "content": "hello"}, {"role": "user", "content": CONT}]
st, j = ask('{"final": "carried on"}', messages=mid)
ok(st == 200 and j["choices"][0]["message"]["content"] == "carried on" and len(asked) == 1, "auto Continue in the middle of work: Gemini carries on")
media = USER + [{"role": "assistant", "content": "Done."}, {"role": "user", "content": [{"type": "text", "text": "The previous request exceeded the provider's size limit...\n\n" + CONT}]}]
st, j = ask(messages=media)
ok(j["choices"][0]["message"]["content"] == S.ALREADY_DONE and not asked, "auto Continue as text parts, with OpenCode's longer media note: still recognised")
own = USER + [{"role": "assistant", "content": "Done."}, {"role": "user", "content": "Continue please, also add b.txt"}]
st, j = ask('{"final": "added b"}', messages=own)
ok(j["choices"][0]["message"]["content"] == "added b" and len(asked) == 1, "the user's own 'continue' message still goes to Gemini")
st, j = ask("plain", messages=after, tools=[])
ok(len(asked) == 1, "a request without tools is never short-cut")

# --- many calls in one reply are passed on whole. (19 Dec: pushing harder for grouping in the rules, or capping
# it at 8 reads, made OpenCode jobs on 26 files no better or up to 75% more requests: Neon groups on its own.)
eight = json.dumps({"tools": [{"tool": "read", "args": {"filePath": "f%d.py" % i}} for i in range(8)]})
st, j = ask(eight)
ok("Put several tools in one reply only if none needs another's result" in asked[0][0], "rules allow several tools per reply, without a cap")
calls = j["choices"][0]["message"].get("tool_calls") or []
ok(st == 200 and [json.loads(c["function"]["arguments"])["filePath"] for c in calls] == ["f%d.py" % i for i in range(8)] and len({c["id"] for c in calls}) == 8,
   "8 reads in one reply reach OpenCode as 8 calls, in order, each with its own id")

asked.clear()
B = {"model": "neon", "messages": USER}
ok(call(B, Origin="https://evil.example")[0] == 403 and call(B, Host="evil.example:%d" % PORT)[0] == 403, "web pages are refused")
ok(call(B, Content_Type="text/plain")[0] == 400, "only JSON requests")
ok(call(dict(B, model="gpt"))[0] == 400 and call({"model": "neon"})[0] == 400 and call(B, path="/x")[0] == 404, "bad model, body or address: clear error")
ok(not asked, "refused requests never reach Gemini")
ok([x["id"] for x in json.loads(call(None, "/v1/models", "GET")[1])["data"]] == list(S.MODELS), "model list")
ok(srv.server_address[0] == "127.0.0.1", "listens on this computer only")

# --- repo map (issue #37): off with --no-map or in folders nobody allowed, injected into <SYSTEM> when enabled
_map_repo = _tempfile.mkdtemp(prefix="fuv-serve-map-")
try:
    os.makedirs(os.path.join(_map_repo, ".git"))
    for _i in range(5):
        with open(os.path.join(_map_repo, "mod%d.py" % _i), "w", encoding="utf-8") as _f:
            _f.write("def fn_%d():\n    return %d\n" % (_i, _i))
    _env_msgs = [
        {"role": "system", "content": "<env>\n  Working directory: %s\n  Is directory a git repo: yes\n</env>" % _map_repo},
        {"role": "user", "content": "inspect mod0.py"},
    ]
    _old_map_env = os.environ.pop("FUV_GEMINI_MAP", None)
    _old_answer_for, _old_basis = S.mapaccess.answer_for, S.mapaccess.basis
    try:
        def _models_rmap_hdr():
            _c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
            _c.request("GET", "/v1/models")
            _r = _c.getresponse(); _r.read(); _c.close()
            return _r.getheader("X-Fuv-Repo-Map")
        srv.repo_map = False
        ok(_models_rmap_hdr() == "0", "GET /v1/models reports X-Fuv-Repo-Map: 0 when off")
        ask('{"final": "ok"}', messages=_env_msgs)
        ok('<REPO_MAP root="' not in asked[0][0], "repo map: off with --no-map")
        srv.repo_map = True
        ok(_models_rmap_hdr() == "1", "GET /v1/models reports X-Fuv-Repo-Map: 1 when on")
        S.mapaccess.answer_for = lambda root: None
        ask('{"final": "ok"}', messages=_env_msgs)
        ok('<REPO_MAP root="' not in asked[0][0], "repo map: not sent from a folder nobody allowed")
        S.mapaccess.answer_for = S.mapaccess.basis = lambda root: True
        ask('{"final": "ok"}', messages=_env_msgs)
        ok('<REPO_MAP root="' in asked[0][0] and "mod0.py" in asked[0][0], "repo map: injected into <SYSTEM> when enabled")
        _ext_path = os.path.join(os.path.dirname(_map_repo), "other_repo", "x.py")
        _ext_msgs = [
            {"role": "system", "content": "<env>\n  Working directory: %s\n  Is directory a git repo: yes\n</env>" % _map_repo},
            {"role": "user", "content": "edit %s" % _ext_path},
        ]
        ask('{"final": "ok"}', messages=_ext_msgs)
        ok('<REPO_MAP root="' not in asked[0][0], "repo map: skipped when prompt targets an external path")
        ask("plain", messages=_env_msgs, tools=[])
        ok('<REPO_MAP root="' not in asked[0][0], "repo map: skipped when no tools are offered")
    finally:
        S.mapaccess.answer_for, S.mapaccess.basis = _old_answer_for, _old_basis
        srv.repo_map = None
        if _old_map_env is not None:
            os.environ["FUV_GEMINI_MAP"] = _old_map_env
finally:
    _shutil.rmtree(_map_repo, ignore_errors=True)

srv.shutdown()
print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
sys.exit(bool(fails))
