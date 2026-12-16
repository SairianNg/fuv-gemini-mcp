"""fuv-gemini serve, offline: Gemini is faked; requests go over real local HTTP."""
import contextlib, http.client, io, json, os, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import serve as S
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
st, r = ask("", "", ""); ok(st == 502 and "3 tries" in r["error"]["message"], "gives up after 3 tries with a clear error")
st, r = ask(RuntimeError("HTTP 429: slow down")); ok(st == 502 and "429" in r["error"]["message"], "Gemini's error is passed on")

hist = USER + [{"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"filePath": "a"}'}}]},
               {"role": "tool", "tool_call_id": "c1", "content": "file text"}, {"role": "user", "content": [{"type": "text", "text": "part"}, {"type": "image_url"}]}]
ask('{"final": "x"}', messages=hist); q = asked[0][0]
ok('<TOOL_RESULT tool="read">\nfile text' in q and '{"tool": "read", "args": {"filePath": "a"}}' in q and "part\n[image_url left out" in q, "history: call, result and parts")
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
st, raw = call({"model": "neon", "messages": USER, "tools": TOOLS, "stream": True}); ok('"message": "boom"' in raw, "stream: error is passed on")

asked.clear()
B = {"model": "neon", "messages": USER}
ok(call(B, Origin="https://evil.example")[0] == 403 and call(B, Host="evil.example:%d" % PORT)[0] == 403, "web pages are refused")
ok(call(B, Content_Type="text/plain")[0] == 400, "only JSON requests")
ok(call(dict(B, model="gpt"))[0] == 400 and call({"model": "neon"})[0] == 400 and call(B, path="/x")[0] == 404, "bad model, body or address: clear error")
ok(not asked, "refused requests never reach Gemini")
ok([x["id"] for x in json.loads(call(None, "/v1/models", "GET")[1])["data"]] == list(S.MODELS), "model list")
ok(srv.server_address[0] == "127.0.0.1", "listens on this computer only")
srv.shutdown()
print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
sys.exit(bool(fails))
