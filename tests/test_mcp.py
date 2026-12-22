"""The MCP server's side of the conversation, with a fake Gemini: python3 tests/test_mcp.py"""
import io, json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fuv_gemini  # noqa: F401  (fuv_gemini.mcp is a function that hides its module, so modules come from sys.modules)
M, T, J = (sys.modules["fuv_gemini." + n] for n in ("mcp", "mcp_tools", "jobs"))

fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg); c or fails.append(msg)


class _Out(io.StringIO):
    def __init__(self): super().__init__(); self.msgs = []
    def write(self, s):
        self.msgs += [json.loads(l) for l in s.splitlines() if l.strip()]
        return len(s)


def talk(*lines):
    """Send lines (dicts or raw text), close the input, return the replies in the order they came."""
    out, old = _Out(), (sys.stdin, sys.stdout)
    sys.stdin = io.StringIO("".join((l if isinstance(l, str) else json.dumps(l)) + "\n" for l in lines))
    sys.stdout = out
    try:
        M.mcp()
    finally:
        sys.stdin, sys.stdout = old
    return out.msgs


req = lambda i, method, **p: {"jsonrpc": "2.0", "id": i, "method": method, "params": p}
call = lambda i, tool, /, **a: req(i, "tools/call", name=tool, arguments=a)
code = lambda m: (m.get("error") or {}).get("code")
text = lambda m: m["result"]["content"][0]["text"]
asked, active, most = [], [0], [0]
def fake_ask(q, session=None, web=False, model=None):
    asked.append(q); active[0] += 1; most[0] = max(most[0], active[0])
    time.sleep(.3); active[0] -= 1
    if q == "boom": raise RuntimeError("HTTP 500: no")
    return "answer to " + q, "s1"
T.ask = fake_ask

r = talk(req(1, "initialize", protocolVersion="2025-06-18"), {"jsonrpc": "2.0", "method": "notifications/initialized"}, req(2, "tools/list"))
ok([m["id"] for m in r] == [1, 2] and r[0]["result"]["protocolVersion"] == "2025-06-18", "initialize answers, a notification does not")
ok([t["name"] for t in r[1]["result"]["tools"]] == ["ask_fuv_gemini", "gemini_agent", "gemini_agent_result", "gemini_notes"], "tools/list: the four tools, in order")

ok([code(m) for m in talk("[" * 200000, req(1, "ping"))] == [-32700, None], "thousands of nested brackets don't stop it either")
r = talk("{broken", "[1]", {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}, req(2, "nope"), {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": [1]}, req(4, "ping"))
ok([code(m) for m in r] == [-32700, -32600, -32602, -32601, -32602, None], "bad messages get an error and the server keeps going")

r = talk(call(1, "ask_gemini_typo", question="hi"), call(2, "ask_fuv_gemini"))
ok(code(r[0]) == -32602 and not asked, "an unknown tool never reaches Gemini")
ok(r[1]["result"]["isError"] and "question is required" in text(r[1]) and not asked, "a question is required")

r = talk(call(1, "ask_fuv_gemini", question="a"), call(2, "ask_fuv_gemini", question="b"), req(3, "ping"), call(4, "gemini_agent_result", job="zz"))
ok([m["id"] for m in r] == [3, 4, 1, 2], "ping and job status are answered while a question runs")
ok(most[0] == 1, "questions still run one at a time")
ok(text(r[2]) == "answer to a\n\n[session: s1]" and r[2]["result"]["isError"] is False, "closing the input still delivers the answers")
r = talk(call(1, "ask_fuv_gemini", question="boom"), call(2, "ask_fuv_gemini", question="c"))
ok(r[0]["result"]["isError"] and "HTTP 500" in text(r[0]) and "answer to c" in text(r[1]), "a failed question does not stop the next one")

class _Gone(_Out):
    def write(self, s): raise BrokenPipeError()
asked.clear(); old = sys.stdin, sys.stdout
sys.stdin, sys.stdout = io.StringIO("".join(json.dumps(call(i, "ask_fuv_gemini", question="q")) + "\n" for i in (1, 2, 3))), _Gone()
try:
    t = threading.Thread(target=M.mcp, daemon=True); t.start(); t.join(5)
finally:
    sys.stdin, sys.stdout = old
ok(not t.is_alive() and len(asked) == 1, "editor gone: the server stops and drops the questions still waiting")

# jobs: a fake agent, state files in a temp folder
tmp = tempfile.TemporaryDirectory()
gate, running, peak, lock = threading.Event(), [0], [0], threading.Lock()
def fake_agent(task, folder, *a, **k):
    with lock:
        running[0] += 1; peak[0] = max(peak[0], running[0])
    gate.wait(10)
    with lock: running[0] -= 1
    if task == "fail": raise RuntimeError("broke")
    return {"result": "final", "answer": "did " + task}
J.agent, J.RUNS, J.token, J.renew_if_old, J.login_warning = fake_agent, tmp.name, lambda: "tok", lambda: None, lambda: None
r = talk(*[call(i, "gemini_agent", task=t, dir=tmp.name) for i, t in enumerate(("one", "two", "fail"), 1)])
ids = [text(m).split()[2] for m in r]
time.sleep(.2)
ok(running[0] == 2 and J.job_status(ids[2])["status"] == "queued", "two jobs run, the third waits")
gate.set()
for _ in range(100):
    if all(J.job_status(i)["status"] == "done" for i in ids): break
    time.sleep(.05)
r = talk(*[call(i, "gemini_agent_result", job=j) for i, j in enumerate(ids, 1)])
ok([m["result"]["isError"] for m in r] == [False, False, True] and peak[0] == 2, "results: two fine, the failed one marked as an error, never more than two at once")
r = talk(call(1, "gemini_agent", task="x", dir=tmp.name, write=True, web=True), call(2, "gemini_agent", task="x"), call(3, "gemini_notes", action="fly", name="n"))
ok(all(m["result"]["isError"] for m in r), "write+web, a missing dir and a wrong notes action are refused")

time.sleep(.2); tmp.cleanup()
if fails:
    print("FAILED: %d" % len(fails)); sys.exit(1)
print("ALL PASS")
