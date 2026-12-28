"""Offline tests for request logging, serve-step logging, privacy, and `fuv-gemini stats` (issue #18)."""
import contextlib, http.client, io, json, os, shutil, socket, sys, tempfile, threading, time, urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import auth, cli, config, serve as S, stats, transport

fails = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def _reply_chunk(text, state="SUCCEEDED"):
    return [{"answer": {"state": state, "replies": [{"groundedContent": {"content": {"text": text}}}]}}]


tmp = tempfile.mkdtemp(prefix="fuv-stats-test-")
log_path = os.path.join(tmp, "requests.jsonl")
orig_log = config.REQUESTS_LOG
orig_max_bytes = config.REQUESTS_LOG_MAX_BYTES
orig_url = transport.URL
orig_urlopen = transport._urlopen_auth
orig_open = transport._open
orig_sleep = transport._time.sleep
orig_token = auth.token
orig_clear = auth.clear_token
orig_keepalive = S.KEEPALIVE
orig_look_env = os.environ.get("FUV_GEMINI_LOOK")

srv = None
try:
    config.REQUESTS_LOG = log_path
    transport.URL = "https://example.invalid/v1/assistants/default:streamAssist"
    transport._time.sleep = lambda _s: None
    os.environ["FUV_GEMINI_LOOK"] = "0"
    S.KEEPALIVE = 0.05

    queue = []

    def fake_urlopen(url, timeout, read, data=None, method=None, headers=None):
        item = queue.pop(0)
        if callable(item):
            item = item()
        if isinstance(item, Exception):
            raise item
        return item

    transport._urlopen_auth = fake_urlopen

    srv = S.Server(("127.0.0.1", 0), S.Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def tool(name, *req):
        return {"type": "function", "function": {"name": name, "description": "does " + name,
                "parameters": {"type": "object", "properties": {k: {"type": "string"} for k in req}, "required": list(req)}}}

    TOOLS = [tool("shell", "command"), tool("read", "filePath")]
    USER = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "SECRET_PROMPT_ALPHA"}]

    def _step_count():
        return sum(1 for e in stats.read_entries(log_path) if e.get("kind") == "step")

    def post(body):
        before = _step_count()
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        with contextlib.redirect_stdout(io.StringIO()):
            c.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
            r = c.getresponse()
            raw = r.read().decode()
        c.close()
        deadline = time.time() + 3.0
        while time.time() < deadline and _step_count() <= before:
            time.sleep(0.01)
        return r.status, json.loads(raw)

    all_raw_logs = []

    def reset_log():
        with stats._LOCK:
            if os.path.exists(log_path):
                all_raw_logs.append(open(log_path, encoding="utf-8").read())
                os.remove(log_path)

    # 1. Clean serve step: 1 request, 1 step, 1 user message, 0 retries
    reset_log()
    queue[:] = [_reply_chunk('{"final": "SECRET_REPLY_BETA"}')]
    st, _ = post({"model": "neon", "messages": USER, "tools": TOOLS})
    s = stats.summarize(stats.read_entries(log_path))
    ok(st == 200 and s["requests"] == 1 and s["user_messages"] == 1 and s["retries_total"] == 0 and s["requests_per_user_message"] == 1.0,
       "clean step: 1 request, 1 user message, 0 retries")

    # 1b. Clean serve step with tools disabled still counts genuine user message
    reset_log()
    queue[:] = [_reply_chunk("plain answer")]
    st, _ = post({"model": "neon", "messages": USER})
    s = stats.summarize(stats.read_entries(log_path))
    ok(st == 200 and s["requests"] == 1 and s["user_messages"] == 1,
       "no-tools step: counts genuine user message")

    # 2. Unusable reply in serve: 2 requests, 1 retry (bad_json)
    reset_log()
    queue[:] = [_reply_chunk('{"tools": [{"tool": "read", "args": {"filePath": "a" bad}}]}'),
                _reply_chunk('{"final": "ok"}')]
    st, _ = post({"model": "neon", "messages": USER, "tools": TOOLS})
    s = stats.summarize(stats.read_entries(log_path))
    ok(st == 200 and s["requests"] == 2 and s["retries_total"] == 1 and s["retries"].get("bad_json") == 1,
       "unusable reply: 2 requests, 1 bad_json retry")
    ok(S._retry_reason("there is no tool 'empty_cache'; the tools are: read") == "unknown_tool",
       "_retry_reason: tool name containing 'empty' classifies as unknown_tool")

    # 3. HTTP 429 in transport._assist_chunks: 2 requests, 1 retry (429)
    reset_log()
    err429 = urllib.error.HTTPError("https://example", 429, "Too Many Requests", {}, io.BytesIO(b"SECRET_429_BODY"))
    queue[:] = [err429, _reply_chunk('{"final": "ok"}')]
    st, _ = post({"model": "neon", "messages": USER, "tools": TOOLS})
    s = stats.summarize(stats.read_entries(log_path))
    ok(st == 200 and s["requests"] == 2 and s["retries_total"] == 1 and s["retries"].get("429") == 1 and s["results"].get("429") == 1,
       "429 retry: 2 requests, 1 429 retry")

    # 4. Cancelled step (client disconnects mid-stream): in-flight request still counts + cancelled step logged
    reset_log()
    started = threading.Event()
    release = threading.Event()

    def slow_reply():
        started.set()
        release.wait(5)
        return _reply_chunk('{"final": "late"}')

    queue[:] = [slow_reply]
    raw_sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    payload = json.dumps({"model": "neon", "messages": USER, "tools": TOOLS, "stream": True}).encode()
    req = ("POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
           "Content-Length: %d\r\n\r\n" % len(payload)).encode() + payload
    with contextlib.redirect_stdout(io.StringIO()):
        raw_sock.sendall(req)
        ok(started.wait(3), "cancelled step: worker started Gemini request")
        raw_sock.close()
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if stats.summarize(stats.read_entries(log_path))["cancelled_steps"] >= 1:
                break
            time.sleep(0.05)
        release.set()
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if stats.summarize(stats.read_entries(log_path))["requests"] >= 1:
                break
            time.sleep(0.05)
    s = stats.summarize(stats.read_entries(log_path))
    ok(s["requests"] == 1 and s["cancelled_steps"] == 1,
       "cancelled step: in-flight request still counted and step marked cancelled")

    # 4b. Client leaves while the map is still being built: nothing goes to Gemini, even before the next keepalive
    for streaming in (True, False):
        reset_log()
        started, release, real_map, keep = threading.Event(), threading.Event(), S._repo_map_for, S.KEEPALIVE
        S._repo_map_for = lambda *a, **k: started.set() or release.wait(5) and "<REPO_MAP>private code</REPO_MAP>"
        S.KEEPALIVE = 30
        queue[:] = [_reply_chunk('{"final": "late"}')]
        payload = json.dumps({"model": "neon", "messages": USER, "tools": TOOLS, "stream": streaming}).encode()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                raw_sock = socket.create_connection(("127.0.0.1", port), timeout=5)
                raw_sock.sendall(("POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                                  "Content-Length: %d\r\n\r\n" % len(payload)).encode() + payload)
                got = started.wait(3)
                raw_sock.close()
                time.sleep(0.1)
                release.set()
                deadline = time.time() + 3.0
                while time.time() < deadline and not stats.summarize(stats.read_entries(log_path))["cancelled_steps"]:
                    time.sleep(0.05)
        finally:
            S._repo_map_for, S.KEEPALIVE = real_map, keep
        s = stats.summarize(stats.read_entries(log_path))
        ok(got and s["requests"] == 0 and len(queue) == 1 and s["cancelled_steps"] == 1,
           "left while the map was built (%s): no Gemini request, step marked cancelled" % ("stream" if streaming else "whole"))
    queue[:] = []
    asked, real_build = [], S.build_prompt
    S.build_prompt = lambda *a, **k: asked.append(1) or real_build(*a, **k)
    try:
        S.answer({"model": "neon", "messages": USER, "tools": TOOLS}, gone=lambda: True)
    except S.HungUp:
        asked.append("hung up")
    finally:
        S.build_prompt = real_build
    ok(asked == ["hung up"], "already gone: the prompt isn't built, so no picture is looked at either")

    # 4c. A client that stops sending but still reads gets its answer (shutdown(SHUT_WR))
    for streaming in (True, False):
        reset_log()
        queue[:] = [_reply_chunk('{"final": "still here"}')]
        payload = json.dumps({"model": "neon", "messages": USER, "tools": TOOLS, "stream": streaming}).encode()
        with contextlib.redirect_stdout(io.StringIO()):
            raw_sock = socket.create_connection(("127.0.0.1", port), timeout=5)
            raw_sock.sendall(("POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                              "Content-Length: %d\r\n\r\n" % len(payload)).encode() + payload)
            raw_sock.shutdown(socket.SHUT_WR)
            got = b""
            while True:
                part = raw_sock.recv(4096)
                if not part:
                    break
                got += part
            raw_sock.close()
        ok(b"still here" in got and b"HTTP/1.1 200" in got, "a client that only stopped sending gets its answer (%s)" % ("stream" if streaming else "whole"))
    queue[:] = []

    # 4d. Gone during a retry: no second request
    for code in (503, 401):
        reset_log()
        calls = []
        def failing(req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError("https://example", code, "no", {}, io.BytesIO(b""))
        real_open, keep_token, keep_clear = transport._open, auth.token, auth.clear_token
        transport._open, transport._urlopen_auth = failing, orig_urlopen
        auth.token, auth.clear_token = lambda *a, **k: "t", lambda *a, **k: None
        try:
            S.answer({"model": "neon", "messages": USER, "tools": TOOLS}, gone=lambda: bool(calls))
            how = "answered"
        except S.HungUp:
            how = "hung up"
        except Exception as e:
            how = repr(e)
        finally:
            transport._open, transport._urlopen_auth = real_open, fake_urlopen
            auth.token, auth.clear_token = keep_token, keep_clear
        ok(how == "hung up" and len(calls) == 1, "gone after a %d: no retry is sent (%s, %d)" % (code, how, len(calls)))

    # 5. Locally answered title and auto-Continue: 0 Gemini requests
    reset_log()
    title_msgs = [{"role": "system", "content": "You name conversations"},
                  {"role": "user", "content": "Here is the first message of the conversation:\n<message>fix bug</message>"}]
    st1, _ = post({"model": "neon", "messages": title_msgs})
    cont_msgs = USER + [{"role": "assistant", "content": "Done."}, {"role": "user", "content": S.AUTO_CONTINUE}]
    st2, _ = post({"model": "neon", "messages": cont_msgs, "tools": TOOLS})
    s = stats.summarize(stats.read_entries(log_path))
    ok(st1 == 200 and st2 == 200 and s["requests"] == 0 and s["user_messages"] == 0
       and s["local_steps"].get("local_title") == 1 and s["local_steps"].get("local_continue") == 1
       and s["starts"] == {"title": 1, "continue": 1},
       "local title and auto-continue: 0 Gemini requests, 0 user messages, both in what started steps")

    # 6. Single-shell streak & repeated shell command (likely polling)
    reset_log()
    sh1 = json.dumps({"tools": [{"tool": "shell", "args": {"command": "SECRET_CMD_POLL status"}}]})
    sh2 = json.dumps({"tools": [{"tool": "shell", "args": {"command": "SECRET_CMD_POLL status"}}]})
    queue[:] = [_reply_chunk(sh1), _reply_chunk(sh2), _reply_chunk('{"final": "done"}')]
    st1, _ = post({"model": "neon", "messages": USER, "tools": TOOLS})
    hist2 = USER + [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "shell", "arguments": '{"command": "SECRET_CMD_POLL status"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "running"},
    ]
    st2, _ = post({"model": "neon", "messages": hist2, "tools": TOOLS})
    hist3 = hist2 + [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "shell", "arguments": '{"command": "SECRET_CMD_POLL status"}'}}]},
        {"role": "tool", "tool_call_id": "c2", "content": "done"},
    ]
    st3, _ = post({"model": "neon", "messages": hist3, "tools": TOOLS})
    s = stats.summarize(stats.read_entries(log_path))
    ok(st1 == 200 and st2 == 200 and st3 == 200 and s["user_messages"] == 1 and s["requests"] == 3
       and s["single_shell_steps"] == 2 and s["max_shell_streak"] == 2 and s["repeated_shell_steps"] == 1,
       "shell tracking: 2 single-shell steps in a row, 1 repeated shell command")

    # 7. Privacy: prompt text, replies, tool arguments, paths, raw error text, emails, FUV ids, unknown model/tool never reach log
    reset_log()
    secret_user = [{"role": "user", "content": "email alice@fulbright.edu.vn path /home/secret/file.py id proj-999"}]
    err_secret = urllib.error.HTTPError("https://example", 500, "Err", {}, io.BytesIO(b"RAW_ERR_LEAK_XYZ"))
    custom_tools = TOOLS + [tool("bob@secret.example", "x")]
    queue[:] = [err_secret, _reply_chunk(json.dumps({"tools": [{"tool": "bob@secret.example", "args": {"x": "/secret/path/token.txt"}}]}))]
    post({"model": "neon", "messages": secret_user, "tools": custom_tools})
    stats.log_request("ask", "carol@secret.example", "ok", 0.1)
    raw_log = "".join(all_raw_logs) + open(log_path, encoding="utf-8").read()
    for forbidden in ("SECRET_PROMPT_ALPHA", "SECRET_REPLY_BETA", "SECRET_CMD_POLL", "SECRET_429_BODY",
                      "alice@fulbright.edu.vn", "bob@secret.example", "carol@secret.example",
                      "/home/secret/file.py", "proj-999", "RAW_ERR_LEAK_XYZ", "/secret/path/token.txt"):
        ok(forbidden not in raw_log, "privacy: %r never reaches requests.jsonl" % forbidden)

    # 8. ask() logging + 401 refresh retry logging via real _urlopen_auth
    reset_log()
    transport._urlopen_auth = orig_urlopen
    auth.token = lambda: "tok-1"
    auth.clear_token = lambda _t: None
    calls_401 = [0]

    class _FakeResp:
        def __init__(self, obj):
            self._b = json.dumps(obj).encode()
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            b, self._b = self._b, b""
            return b

    def open_401_then_ok(req, timeout=0):
        calls_401[0] += 1
        if calls_401[0] == 1:
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"expired"))
        return _FakeResp(_reply_chunk("hello"))

    transport._open = open_401_then_ok
    out, _ = transport.ask("SECRET_ASK_PROMPT", model="neon")
    s = stats.summarize(stats.read_entries(log_path))
    raw_ask_log = open(log_path, encoding="utf-8").read()
    ok(out == "hello" and s["requests"] == 2 and s["by_caller"].get("ask") == 2
       and s["results"].get("401") == 1 and s["retries"].get("401") == 1 and "SECRET_ASK_PROMPT" not in raw_ask_log,
       "ask() + 401 retry: both requests logged under caller=ask with no prompt text")

    # 8b. Token acquisition failure does not log an HTTP request; parse failure does
    reset_log()
    def fail_token():
        raise RuntimeError("Not signed in")
    auth.token = fail_token
    try:
        transport.ask("hi", model="neon")
    except RuntimeError:
        pass
    ok(stats.summarize(stats.read_entries(log_path))["requests"] == 0,
       "token acquisition failure does not log an HTTP request")

    auth.token = lambda: "tok-1"
    class _BadJsonResp(_FakeResp):
        def __init__(self):
            self._b = b"not json"
    transport._open = lambda req, timeout=0: _BadJsonResp()
    try:
        transport.ask("hi", model="neon")
    except ValueError:
        pass
    s = stats.summarize(stats.read_entries(log_path))
    ok(s["requests"] == 1 and s["results"].get("error") == 1,
       "reply parse failure still logs the completed HTTP attempt")
    transport._open = open_401_then_ok

    # 9. Failed log write never breaks a request
    bad_dir = os.path.join(tmp, "not_a_file")
    os.makedirs(bad_dir, exist_ok=True)
    config.REQUESTS_LOG = bad_dir  # opening a directory for append raises IsADirectoryError/PermissionError
    calls_401[0] = 1
    out2, _ = transport.ask("hi", model="neon")
    ok(out2 == "hello", "failed log write is ignored and never breaks a request")

    # 10. Size trimming, 30-day age expiry, and malformed timestamp tolerance
    config.REQUESTS_LOG = log_path
    reset_log()
    config.REQUESTS_LOG_MAX_BYTES = 500
    for i in range(25):
        stats.log_request("serve", "neon", "ok", 0.5, step="s%d" % i)
    ok(os.path.getsize(log_path) <= 500, "log trims itself to REQUESTS_LOG_MAX_BYTES")

    config.REQUESTS_LOG_MAX_BYTES = orig_max_bytes
    reset_log()
    old_ts = round(time.time() - (config.REQUESTS_LOG_MAX_DAYS + 2) * 86400, 2)
    with open(log_path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "request", "ts": old_ts, "caller": "ask", "model": "neon", "result": "ok", "seconds": 0.1}) + "\n")
        f.write(json.dumps({"kind": "request", "ts": None, "caller": "ask", "model": "neon", "result": "ok", "seconds": 0.1}) + "\n")
        f.write(json.dumps({"kind": "request", "ts": "bad", "caller": "ask", "model": "neon", "result": "ok", "seconds": 0.1}) + "\n")
        f.write(json.dumps({"kind": "request", "ts": 1e20, "caller": "ask", "model": "neon", "result": "ok", "seconds": 0.1}) + "\n")
    stats.log_request("ask", "neon", "ok", 0.2)
    kept_entries = stats.read_entries(log_path)
    ok(len(kept_entries) == 1 and kept_entries[0]["seconds"] == 0.2,
       "30-day expiry and bad-timestamp cleanup run even below size limit")

    # 10b. A full log is trimmed to below its cap, so the next requests only append
    config.REQUESTS_LOG_MAX_BYTES, writes = 5000, []
    real_replace = os.replace
    os.replace = lambda a, b: (writes.append(b), real_replace(a, b))
    try:
        open(log_path, "w").close()
        for _ in range(200):
            stats.log_request("ask", "neon", "ok", 0.2)
    finally:
        os.replace = real_replace
    ok(os.path.getsize(log_path) <= 5000 and 0 < len(writes) < 40, "full log: under the cap, rewritten now and then (%d of 200)" % len(writes))
    ok(b"\r" not in open(log_path, "rb").read(), "log lines end in \\n on every system")
    config.REQUESTS_LOG_MAX_BYTES = orig_max_bytes

    # 10c. Another process holding the lock can't stall a request, and four writers lose nothing
    import subprocess
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    head = "import sys, time; sys.path.insert(0, sys.argv[1]); from fuv_gemini import config, stats; config.REQUESTS_LOG = sys.argv[2]; "
    holder = subprocess.Popen([sys.executable, "-c", head + "c = stats._file_lock(sys.argv[2]); c.__enter__(); print('held', flush=True); sys.stdin.read()",
                               root, log_path], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    holder.stdout.readline()
    t0 = time.monotonic()
    stats.log_request("ask", "neon", "ok", 0.2)
    waited = time.monotonic() - t0
    holder.communicate()
    ok(waited < config.REQUESTS_LOG_LOCK_WAIT + 1, "held lock: gives up after about %.0f s (%.1f s)" % (config.REQUESTS_LOG_LOCK_WAIT, waited))
    open(log_path, "w").close()
    many = [subprocess.Popen([sys.executable, "-c", head + "config.REQUESTS_LOG_LOCK_WAIT = 20; [stats.log_request('ask', 'neon', 'ok', 0.1) for _ in range(50)]",
                              root, log_path]) for _ in range(4)]
    for m in many:
        m.wait()
    ok(len(stats.read_entries(log_path)) == 200, "four processes writing at once: all 200 entries kept")

    # 10d. Odd input: bad numbers and a damaged line are survived
    open(log_path, "wb").write(b"\xff\xfe broken\n")
    stats.log_request("ask", "neon", "ok", None, attempt="x")
    ok(len(stats.read_entries(log_path)) == 1, "bad numbers and undecodable bytes don't raise")

    # 10e. Attempt numbers keep rising through 401, 429 and an unusable reply; a refused request's time isn't counted twice
    open(log_path, "w").close()
    transport._urlopen_auth = orig_urlopen
    auth.token, auth.clear_token = lambda: "tok", lambda _t=None: None
    good = json.dumps(_reply_chunk('{"message": "hi"}')).encode()
    codes = [401, 429, "bad", "good"]

    def flaky_open(req, timeout=None):
        c = codes.pop(0)
        if isinstance(c, int):
            raise urllib.error.HTTPError(req.full_url, c, "x", {}, io.BytesIO(b"{}"))
        return io.BytesIO(good if c == "good" else json.dumps(_reply_chunk('{"tool": ')).encode())
    transport._open = flaky_open
    st, _ = post({"model": "neon", "messages": USER, "tools": TOOLS})
    reqs = [e for e in stats.read_entries(log_path) if e["kind"] == "request"]
    ok(st == 200 and [e["attempt"] for e in reqs] == [1, 2, 3, 4] and [e["result"] for e in reqs] == ["401", "429", "ok", "ok"],
       "attempts run 1-4 (%s)" % [(e["attempt"], e["result"], e["retry_reason"]) for e in reqs])
    clock = [0.0]
    real_mono = transport._time.monotonic
    codes = [401, "good"]
    transport._open = lambda req, timeout=None: (clock.__setitem__(0, clock[0] + 5), flaky_open(req))[1]
    transport._time.monotonic = lambda: clock[0]
    try:
        with transport.request_context(caller="agent"):
            transport._assist_chunks("q", "neon")
    finally:
        transport._time.monotonic = real_mono
    ok([e["seconds"] for e in stats.read_entries(log_path)[-2:]] == [5.0, 5.0], "after a 401, the second request is timed on its own")
    transport._open, auth.token, auth.clear_token = orig_open, orig_token, orig_clear
    transport._urlopen_auth = fake_urlopen

    # 10f. What counts as a user message
    say = lambda *texts, **kw: dict({"messages": [{"role": "system", "content": "s"}] + [
        t if isinstance(t, dict) else {"role": "user", "content": t} for t in texts]}, **kw)
    summary = "Here is the conversation so far:\n\n<conversation>\n..."
    bg = '<background-result kind="shell" id="sh_1" state="completed" command="make">\nok\n</background-result>'
    ask = "You MUST summarize the conversation above into a structured summary that will be given to another agent."
    update = "<system-update>\nToday's date is now: Thu Dec 24 2026\n</system-update>"
    reply = {"role": "assistant", "content": "Done."}
    result = {"role": "tool", "tool_call_id": "c1", "content": "Image read successfully: plot.png [image/png]"}
    pic = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
    with_pic = lambda *texts: {"role": "user", "content": [{"type": "text", "text": t} for t in texts] + [pic]}
    for want, name, body in [
            ("typed", "a typed message", say("fix it", tools=TOOLS)),
            ("typed", "a typed message with no tools", say([{"type": "text", "text": "hello"}])),
            ("typed", "a typed message with a picture", say(reply, with_pic("what is this?"), tools=TOOLS)),
            ("typed", "a message typed while the agent works", say(reply, result, "stop", tools=TOOLS)),
            ("typed", "  ...with a picture", say(reply, result, with_pic("use this one"), tools=TOOLS)),
            ("typed", "  ...whose words the tool's result has too", say(reply, dict(result, content="use this one: plot.png"), with_pic("use this one"), tools=TOOLS)),
            ("typed", "  ...just after a tool's picture", say(reply, result, with_pic("plot.png"), "stop", tools=TOOLS)),
            ("typed", "a typed message with a notice joined to it", say("fix it\n" + update, tools=TOOLS)),
            ("typed", "a typed message about instructions", say("Instructions from: my teacher", tools=TOOLS)),
            ("typed", "a typed question about a restart", say(reply, "The server restarted while you were working. Why did the migration fail?", tools=TOOLS)),
            ("typed", "a typed question about the folder", say(reply, "The working directory has been changed to X. Why?", tools=TOOLS)),
            ("typed", "a background result, then a typed message", say(reply, bg, "and now?", tools=TOOLS)),
            ("typed", "a typed message, then a background result", say(reply, "and now?", bg, tools=TOOLS)),
            ("typed", "1.18's summary words typed in a chat with tools", say(summary, tools=TOOLS)),
            ("background", "a typed message already answered, then a background result", say("fix it", reply, bg, tools=TOOLS)),
            ("background", "a finished subagent", say(reply, bg.replace("shell", "subagent"), tools=TOOLS)),
            ("background", "a background result with a notice", say(reply, bg, update, tools=TOOLS)),
            ("summary", "1.18's summary request", say(summary)),
            ("summary", "2.6's summary request", say(reply, result, ask, tools=TOOLS)),
            ("summary", "  ...with no tools", say(ask)),
            ("summary", "  ...right after a typed message", say(reply, "fix it", ask, tools=TOOLS)),
            ("summary", "a later summary request", say(reply, "Update the existing checkpoint in the conversation above into one.", tools=TOOLS)),
            ("summary", "a second try at a summary", say(ask, "The previous response did not fill in the required summary template. Do", tools=TOOLS)),
            ("after_summary", "the first step after a summary", say("<conversation-checkpoint>\nThe following is", tools=TOOLS)),
            ("typed", "  ...that also answers a typed message", say("<conversation-checkpoint>\nThe following is", "fix it", tools=TOOLS)),
            ("continue", "1.18's automatic Continue", say(reply, S.AUTO_CONTINUE + " if you are unsure.", tools=TOOLS)),
            ("tool", "a tool's result", say(reply, result, tools=TOOLS)),
            ("tool", "a picture from a tool", say(reply, result, with_pic("plot.png"), tools=TOOLS)),
            ("tool", "  ...with spaces in its name", say(reply, dict(result, content="Image read successfully: my plots/a b.png [image/png]"), with_pic("my plots/a b.png"), tools=TOOLS)),
            ("tool", "two pictures from tools", say(reply, result, dict(result, content="Image read successfully: b.png [image/png]"),
                                                    {"role": "user", "content": with_pic("plot.png")["content"] + with_pic("b.png")["content"]}, tools=TOOLS)),
            ("tool", "a browser screenshot, named only next to the picture", say(reply, dict(result, content="Browser output"), with_pic("screenshot.png"), tools=TOOLS)),
            ("tool", "  ...with no name, and a notice", say(reply, result, {"role": "user", "content": [pic, {"type": "text", "text": update}]}, tools=TOOLS)),
            ("tool", "a result with a notice", say(reply, result, "Instructions from: C:\\p\\AGENTS.md\nBe brief", tools=TOOLS)),
            ("tool", "work moved to the background", say(reply, result, "User requested that active blocking work be moved to the background.\n\nBackgrounded work:\n- shell: make", tools=TOOLS)),
            ("notice", "a restart", say(reply, "The server restarted while you were working. Continue from where you left off without repeating completed work.", tools=TOOLS)),
            ("notice", "a new working folder", say(reply, "The working directory has been changed to C:\\my.project.\n" + update, tools=TOOLS)),
            ("notice", "a command the person ran", say(reply, "The following shell command was executed by the user:\n\nCommand:\nls", tools=TOOLS)),
            ("unknown", "a malformed message", {"messages": ["x"]})]:
        got = S._started_by(body)
        ok(got == want and got in stats.STEP_STARTS, "%s: %s%s" % (name, want, "" if got == want else ", got " + got))
    ok(S._started_by(say("do this part", tools=TOOLS), subagent=True) == "subagent", "a subagent's task: subagent")

    # 10f2. The same over HTTP: the log says what started each step and nothing of what was in it
    open(log_path, "w").close()
    for texts in (["PRIVATE-1"], [reply, result], [reply, bg.replace("make", "PRIVATE-2")], [ask], ["<conversation-checkpoint>\nPRIVATE-3"]):
        queue[:] = [_reply_chunk('{"message": "ok"}')]
        post(dict(say(*texts, tools=TOOLS), model="neon"))
    raw = open(log_path, encoding="utf-8").read()
    s = stats.summarize(stats.read_entries(log_path))
    ok(s["user_messages"] == 1 and s["requests"] == 5 and s["requests_per_user_message"] == 5.0
       and s["starts"] == {"typed": 1, "tool": 1, "background": 1, "summary": 1, "after_summary": 1},
       "five steps, one typed message: 5.00 requests/message (%s)" % s["starts"])
    ok("PRIVATE" not in raw and "background-result" not in raw, "no message text in the log")
    stats.log_step("neon", [], step="s", start="PRIVATE-4", log_path=log_path)
    ok(stats.read_entries(log_path)[-1]["start"] == "unknown", "a start that isn't on the list is logged as unknown")

    ok(stats.summarize([{"kind": "step", "ts": 1.0, "new_user": True}])["user_messages"] == 1, "older log entries still count")
    stats.log_request("web_search", "neon", "ok", 0.2)
    ok("Requests: 6 (5 from OpenCode)  |  User messages: 1  |  Requests/message: 5.00" in stats.format_stats(log_path=log_path),
       "the report shows the requests its ratio uses")

    # 10f3. repo_map boolean is logged and summarized for A/B comparison
    open(log_path, "w").close()
    stats.log_step("neon", ["read"], step="m1", start="typed", repo_map=True, log_path=log_path)
    stats.log_step("neon", [], step="m2", start="tool", repo_map=True, log_path=log_path)
    stats.log_step("neon", [], step="c1", start="typed", outcome="cancelled", repo_map=None, log_path=log_path)
    stats.log_step("neon", [], step="sum1", start="summary", repo_map=False, log_path=log_path)
    stats.log_step("neon", ["glob"], step="u1", start="typed", repo_map=False, log_path=log_path)
    stats.log_step("neon", ["grep"], step="u2", start="tool", repo_map=False, log_path=log_path)
    stats.log_step("neon", [], step="u3", start="tool", repo_map=False, log_path=log_path)
    sm = stats.summarize(stats.read_entries(log_path))
    fmt = stats.format_stats(log_path=log_path, days=7)
    ok(sm["mapped_steps"] == 2 and sm["mapped_user_messages"] == 1 and sm["unmapped_steps"] == 3 and sm["unmapped_user_messages"] == 1
       and "Repo map: on=2 steps (2.00/msg)  |  off=3 steps (3.00/msg)" in fmt,
       "repo_map flag is summarized and formatted for A/B comparison")

    # 10g. Malformed messages still get an answer over HTTP
    for bad in (["x"], [None], [{"role": "user", "content": 5}]):
        queue[:] = [_reply_chunk("ok")]
        try:
            st, _ = post({"model": "neon", "messages": bad})
        except (http.client.HTTPException, OSError) as e:
            st = type(e).__name__
        ok(st == 200, "malformed messages %s get a reply (%s)" % (bad, st))
    queue[:] = []
    open(log_path, "w").close()
    stats.log_request("ask", "neon", "ok", 0.2)

    # 11. `fuv-gemini stats` CLI prints daily and weekly summary
    config.REQUESTS_LOG_MAX_BYTES = orig_max_bytes
    report = stats.format_stats(log_path=log_path, days=7)
    ok("By day:" in report and "By week:" in report and "Requests/message:" in report,
       "format_stats includes overall, daily, and weekly sections")
    out_buf = io.StringIO()
    old_argv = sys.argv
    try:
        sys.argv = ["fuv-gemini", "stats", "--days", "7"]
        with contextlib.redirect_stdout(out_buf):
            cli.main()
    finally:
        sys.argv = old_argv
    ok("fuv-gemini stats (last 7 days)" in out_buf.getvalue(), "CLI `fuv-gemini stats --days 7` prints report")
finally:
    if srv is not None:
        srv.shutdown()
    config.REQUESTS_LOG = orig_log
    config.REQUESTS_LOG_MAX_BYTES = orig_max_bytes
    transport.URL = orig_url
    transport._urlopen_auth = orig_urlopen
    transport._open = orig_open
    transport._time.sleep = orig_sleep
    auth.token = orig_token
    auth.clear_token = orig_clear
    S.KEEPALIVE = orig_keepalive
    if orig_look_env is None:
        os.environ.pop("FUV_GEMINI_LOOK", None)
    else:
        os.environ["FUV_GEMINI_LOOK"] = orig_look_env
    shutil.rmtree(tmp, ignore_errors=True)

print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
sys.exit(bool(fails))
