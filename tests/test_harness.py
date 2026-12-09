import importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.expanduser(os.environ.get("FG_LIB") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))
import fuv_gemini as fg
fg.config.CHECK_PAGE = os.environ.get("FG_CHECK_PAGE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "check-page.js")
fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg); c or fails.append(msg)

# 1. JSON end / CUT logic
s = '{"final": "I saw <ERROR> and <YOU> and <TOOL_RESULT in the code"}'
ok(fg._first_json_end(s) == len(s), "prose with markers is not cut")
ok(fg._first_json_end('{"tool":"x","args":{"a":"}"}}\n<TOOL_RESULT>{...') == len('{"tool":"x","args":{"a":"}"}}'), "cut after first complete object")
ok(fg._first_json_end('{"tool":"x", "args": {') == -1, "incomplete object -> -1")

# test repo
R = tempfile.mkdtemp(dir=os.environ.get("S") or None); os.makedirs(R + "/site/public/x")
open(R + "/site/public/x/index.html", "w").write('<!doctype html><html><head><link rel="stylesheet" href="s.css"></head><body style="background:#111;color:#eee"><button class="go">Go</button><p class="t">Hello there</p></body></html>')
open(R + "/site/public/x/s.css", "w").write("button{width:200px}")
subprocess.run("git init -q && git add -A && git -c user.name=t -c user.email=t@t commit -qm init", shell=True, cwd=R, check=True)

def run(replies, **kw):
    prompts = []
    def fake(q, model, cut=False):
        prompts.append(q)
        r = replies.pop(0) if replies else '{"final": "out of script"}'
        return (r if isinstance(r, str) else json.dumps(r)), "SUCCEEDED", False
    fg.transport._assist_raw = fake
    w = kw.pop("write", True)
    if w and "spec" not in kw:
        kw["spec"] = {"goal": "test goal", "done_when": "the page check passes"}
    res = fg.agent(kw.pop("task", "test task"), R, write=w, multi=kw.pop("multi", True), **kw)
    return res, prompts

CH = [{"name": "page", "page": "/x/", "widths": [390]}]
# 2. clean edit: check passes, final accepted
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
              {"tool": "edit_file", "args": {"path": "site/public/x/s.css", "old": "width:200px", "new": "width:180px"}},
              {"tool": "check", "args": {}},
              {"final": "done"}], checks=CH)
ok(res["result"] == "final" and res["checks"]["ok"], "clean change: checks ok, final accepted (%s)" % res.get("checks"))
ok("CHECKS:" in P[0] and "- page: opens /x/" in P[0], "check rules in prompt")
ok('"ok": true' in P[3] and "no new problems" in P[3], "check result shown to model")

# 3. breaking change: final pushed back once with the problem, second final accepted with checks failing
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
              {"tool": "edit_file", "args": {"path": "site/public/x/s.css", "old": "width:200px", "new": "width:900px}p{color:#222"}},
              {"final": "done"}, {"final": "done anyway"}], checks=CH)
ok(res["result"] == "final" and res["turns"] == 4 and not res["checks"]["ok"], "broken change pushed back once then final")
ok("Not done yet" in P[3] and "sideways" in P[3], "pushback names sideways scroll")
print("   report:", res["checks"]["report"][:400].replace("\n", " | "))
ok("hard to read" in res["checks"]["report"] and "Hello there" in res["checks"]["report"], "low contrast button reported")

# 4. loop: the same read again and again -> stuck by the progress stop (section 16); the result says why
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/s.css"}}] * 8)
ok(res["result"] == "stuck" and res["turns"] == 1 + fg.config.STALL_STOP, "same read over and over -> stuck (%s)" % res["turns"])
ok("already open in WORKSPACE" in P[2] and "Do something different" not in "".join(P), "repeat read answered with where it is, no order")

# 5. errors in a row -> stuck at 4, warning from 2
res, P = run(["not json", {"tool": "read_file", "args": {"path": "nope1"}}, "blah", {"tool": "nope"}])
ok(res["result"] == "stuck" and res["turns"] == 4, "4 failed steps -> stuck (%s %s)" % (res["result"], res["turns"]))
ok("failed steps in a row" in P[2], "warning on 2nd failure")
# error streak resets after a success
res, P = run(["x", "y", {"tool": "list_dir", "args": {"path": "."}}, "z", "w", {"final": "f"}])
ok(res["result"] == "final", "streak resets after success")

# 6. compaction: old write content shrinks, read of changed file marked stale
big = "\n".join("a%d{color:red}" % i for i in range(60))
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
              {"tool": "write_file", "args": {"path": "site/public/x/s.css", "content": big}},
              {"tool": "list_dir", "args": {"path": "."}},
              {"tool": "list_dir", "args": {"path": "site"}},
              {"tool": "list_dir", "args": {"path": "site/public"}},
              {"final": "f"}])
ws_of = lambda q: q.split("<WORKSPACE")[1].split("</WORKSPACE>")[0]
ok("60*|a59{color:red}" in ws_of(P[2]) and "button{width:200px}" not in P[2], "after a write, WORKSPACE shows the file as it is now (no stale read)")
ok("[60 lines, already applied]" in P[5] or "a59{color:red}" not in P[5].split("</WORKSPACE>")[1], "old write payload not resent")
ok(P[5].count("60|a59{color:red}") == 1, "file text appears once, in WORKSPACE")

# 7. preload + notes
open(os.path.join(fg.NOTES_DIR if hasattr(fg, "NOTES_DIR") else "", "zz-test.md"), "w").write("- fact one\n")
res, P = run([{"final": "f"}], write=False, preload=["site/public/x/index.html:1-1"], notes="zz-test")
ok('<VIEW path="site/public/x/index.html" lines="1-1"' in P[0] and "Hello there" in P[0], "preload opens a view before turn 1")
ok('<NOTES name="zz-test">' in P[0] and "fact one" in P[0], "notes block")
os.remove(os.path.join(fg.NOTES_DIR, "zz-test.md"))

# 8. validation
for bad, why in [([{"cmd": ["npm", "test"]}], "cmd check refused without sandbox"),
                 ([{"page": "x"}], "page must start with /"), ([{"foo": 1}], "needs page or cmd")]:
    try: fg.check_specs(bad); ok(False, why)
    except ValueError as e: ok(True, why + ": " + str(e)[:70])
try: run([], write=False, checks=CH); ok(False, "checks need write")
except ValueError: ok(True, "checks need write")
try: fg._inside(R, "../etc"); ok(False, "outside path")
except ValueError: ok(True, "upload path outside repo refused")

# 9. review fixes
import io
class FakeR:
    def __init__(self, parts): self.parts = parts
    def read1(self, n): return self.parts.pop(0) if self.parts else b""
body = json.dumps([{"answer": {"replies": [{"groundedContent": {"content": {"text": '{"final": "café ✓"}'}}}]}}]).encode()
raw = body.replace(b"\\u00e9", "é".encode()) if False else json.dumps([{"x": "café ✓"}], ensure_ascii=False).encode()
cut = raw.index("✓".encode()) + 1
ch = fg._read_stream(FakeR([raw[:cut], raw[cut:]]))
ok(ch and ch[0].get("x") == "café ✓", "UTF-8 char split across reads survives")
try: fg.check_specs([{"page": "/x/", "cmd": ["true"]}]); ok(False, "page+cmd")
except ValueError: ok(True, "page+cmd in one check refused")
sp = fg.check_specs([{"page": "/x/", "root": "/site/public/", "actions": [{"upload": ["#f", "/a/b.dxf"]}]}])
ok(sp[0]["root"] == "site/public" and sp[0]["actions"][0]["upload"][1] == "a/b.dxf", "root/upload paths normalised")
try: fg.check_specs([{"page": "/x/", "actions": [{"eval": "x"}]}]); ok(False, "bad action")
except ValueError: ok(True, "unknown page action refused")
ok(fg._shrink_act({"tool": "write_file", "args": "x"}) == {"tool": "write_file", "args": "x"}, "non-dict args don't crash shrinking")
# two checks on the same page, different widths/actions, each matched to its own baseline
os.symlink("/etc/hostname", R + "/site/public/x/leak.txt")
open(R + "/site/public/x/ws.html", "w").write('<!doctype html><body style="background:#fff;color:#fefefe"><p>faint</p><script>try{new WebSocket("ws://example.com/");}catch(e){}fetch("http://example.com/").catch(()=>{});</script></body>')
subprocess.run("git add -A && git -c user.name=t -c user.email=t@t commit -qm more", shell=True, cwd=R, check=True)
CH2 = [{"name": "a", "page": "/x/", "widths": [390]}, {"name": "b", "page": "/x/", "widths": [1280], "actions": [{"wait": 100}]}]
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
              {"tool": "edit_file", "args": {"path": "site/public/x/s.css", "old": "width:200px", "new": "width:201px"}},
              {"final": "ok"}], checks=CH2)
ok(res["checks"]["ok"], "two checks on one page each compare with their own baseline (%s)" % res["checks"]["report"][:120])
facts = fg._page_facts(R, [{"name": "w", "page": "/x/ws.html", "root": "site/public", "widths": [390]}])[0]
ok(any("faint" in x for x in facts["low"]), "transparent body: #fefefe on white flagged (%s)" % facts["low"])
import urllib.request
out = subprocess.run([fg.NODE, "-e", """
const http=require('http');const s=http.createServer((q,r)=>{r.end('x')});s.listen(0,'127.0.0.1',()=>{const port=s.address().port;
http.get('http://127.0.0.1:'+port+'/x/leak.txt',r=>console.log('n/a'));});setTimeout(()=>process.exit(0),300)"""], capture_output=True, text=True)
# real symlink test: run check-page on a page that fetches the symlink
open(R + "/site/public/x/sym.html", "w").write('<!doctype html><body><p id=o>wait</p><script>fetch("/x/leak.txt").then(r=>{document.getElementById("o").textContent="status "+r.status})</script></body>')
f2 = fg._page_facts(R, [{"name": "s", "page": "/x/sym.html", "root": "site/public", "widths": [390]}])[0]
ok(any("403" in e for e in f2["errors"]), "symlink to a file outside root is refused (%s)" % f2["errors"])
# re-reading a file whose view was closed is not "stuck"
fg.config.WORKSPACE_BUDGET = 10
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/index.html"}},
              {"tool": "list_dir", "args": {"path": "."}}, {"tool": "list_dir", "args": {"path": "site"}},
              {"tool": "list_dir", "args": {"path": "site/public"}}, {"tool": "list_dir", "args": {"path": "site/public/x"}},
              {"tool": "read_file", "args": {"path": "site/public/x/index.html"}},
              {"tool": "list_dir", "args": {"path": "site/public/x/.."}},
              {"tool": "read_file", "args": {"path": "site/public/x/index.html"}}, {"final": "f"}], write=False)
ok(res["result"] == "final", "re-read after its view was closed is not stuck (%s)" % res["result"])
ok("closed at turn" in P[-1] and "dropped to keep" not in P[-1], "closed view leaves a ledger line, never 'read again if you need it'")
fg.config.WORKSPACE_BUDGET = 70000

# 10. probe
for bad, why in [([{"cmd": ["true"], "probe": "return {ok: true};"}], "probe on cmd check refused"),
                 ([{"page": "/x/", "probe": 123}], "non-string probe refused"),
                 ([{"page": "/x/", "probe": "a" * 2001}], "2001-char probe refused")]:
    try: fg.check_specs(bad); ok(False, why)
    except ValueError as e: ok(True, why + ": " + str(e)[:70])
sp = fg.check_specs([{"page": "/x/", "probe": "return {ok: true, n: 1};"}])
ok(sp[0].get("probe") == "return {ok: true, n: 1};", "valid probe accepted")
touch = [{"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
         {"tool": "edit_file", "args": {"path": "site/public/x/s.css", "old": "width:200px", "new": "width:180px"}}]
res, P = run(touch + [{"final": "done"}, {"final": "done anyway"}],
             checks=[{"name": "p", "page": "/x/", "widths": [390], "probe": "return {ok: false, n: 7};"}])
ok(not res["checks"]["ok"] and "probe failed" in res["checks"]["report"] and "7" in res["checks"]["report"],
   "failing probe fails check and reports value (%s)" % res["checks"]["report"][:200])
res, P = run(touch + [{"final": "done"}],
             checks=[{"name": "p", "page": "/x/", "widths": [390], "probe": "return {ok: true, n: 3};"}])
ok(res["checks"]["ok"] and "probe ok" in res["checks"]["report"],
   "passing probe passes check and reports probe ok (%s)" % res["checks"]["report"][:200])
res, P = run(touch + [{"final": "done"}, {"final": "done anyway"}],
             checks=[{"name": "p", "page": "/x/", "widths": [390], "probe": "throw new Error('boom');"}])
ok(not res["checks"]["ok"] and "boom" in res["checks"]["report"],
   "throwing probe fails check with error (%s)" % res["checks"]["report"][:200])

# 11. waste fixes: pinned note, spinning stop
res, P = run([{"tool": "list_dir", "args": {"path": "."}, "note": "plan: change s.css width"},
              {"tool": "list_dir", "args": {"path": "site"}}, {"final": "f"}], write=False)
ok('"note"' in P[0], "note explained in the rules")
ok(all("<YOUR_NOTES>" in q and "plan: change s.css width" in q for q in P[1:]), "note pinned in every later prompt")
ok("<YOUR_NOTES>" in P[1] and P[1].index("<YOUR_NOTES>") < P[1].index("<YOU>"), "note shown before the recent steps")
res, P = run([{"tool": "list_dir", "args": {"path": "."}, "note": "old plan"},
              {"tool": "list_dir", "args": {"path": "site"}, "note": "new plan"}, {"final": "f"}], write=False)
nb = lambda q: q.split("<YOUR_NOTES>")[1].split("</YOUR_NOTES>")[0] if "</YOUR_NOTES>" in q else ""
ok("new plan" in nb(P[2]) and "old plan" not in nb(P[2]), "latest note replaces the old one")
res, P = run([{"note": "just thinking"}, {"final": "f"}], write=False)
ok(res["result"] == "final" and res["stats"]["bad_replies"] == 0 and "just thinking" in P[1], "note-only reply is a valid step")
res, P = run([{"tool": "list_dir", "args": {"path": "."}, "note": "y" * 2500}, {"final": "f"}], write=False)
ok("y" * 2000 in P[1] and "y" * 2001 not in P[1], "note capped at 2000 chars")
fg.config.RECENT_STEPS = 1
res, P = run([{"tool": "list_dir", "args": {"path": "."}, "note": "keep me"}] +
             [{"tool": "list_dir", "args": {"path": d}} for d in ("site", "site/public", "site/public/x", "site/public/x/..", "site/..")] +
             [{"final": "f"}], write=False)
ok("keep me" in nb(P[-1]), "note survives when its step is old")
fg.config.RECENT_STEPS = 3
# 16. progress-based stop (replaces "no edit" stop): steps that add nothing new
reads = [{"tool": "read_file", "args": {"path": "site/public/x/s.css", "start": 1, "lines": i}} for i in range(1, 12)]
res, P = run(list(reads) + [{"final": "f"}])
ok(res["result"] == "stuck" and res["turns"] == 1 + fg.config.STALL_STOP and "added nothing new" in res["answer"],
   "re-reading an open file %d times -> stuck (%s %s)" % (fg.config.STALL_STOP, res["result"], res["turns"]))
ok("added nothing new" in P[-1].split("<TASK>")[-1] and "added nothing new" not in P[-2].split("<TASK>")[-1], "one warning, the step before the stop")
res, P = run(list(reads[:3]) + [{"tool": "read_file", "args": {"path": "site/public/x/index.html"}}] + list(reads[3:6]) + [{"final": "f"}], write=False)
ok(res["result"] != "stuck", "a read that opens new lines resets the count (%s)" % res["result"])
for i in range(12):
    open(R + "/site/public/x/f%d.txt" % i, "w").write("file %d\n" % i)
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/f%d.txt" % i}} for i in range(12)] + [{"final": "f"}])
ok(res["result"] != "stuck", "12 reads of new files in a write job are not stopped (old rule stopped at 10) (%s)" % res["result"])
res, P = run([{"tool": "grep", "args": {"pattern": "Go", "path": "."}}] * 3 + [{"note": {"facts": ["index.html:1 button.go"]}}]
             + [{"tool": "grep", "args": {"pattern": "Go", "path": "."}}] * 2 + [{"final": "f"}], write=False)
ok(res["result"] != "stuck", "a new fact in the scratchpad counts as progress (%s)" % res["result"])
res, P = run([{"tool": "grep", "args": {"pattern": "Go", "path": "."}}] * 6 + [{"final": "f"}], write=False)
ok(res["result"] == "stuck", "the same grep result again and again -> stuck (%s)" % res["result"])

# 17. scratchpad sections
res, P = run([{"tool": "list_dir", "args": {"path": "."}, "note": {"plan": "p1", "facts": ["a.css:3 width"], "questions": ["q1"]}},
              {"tool": "list_dir", "args": {"path": "site"}, "note": {"plan": "p2", "facts": ["b.js:9 init"], "done": [1, 9]}},
              {"tool": "list_dir", "args": {"path": "site/public"}, "note": "plain plan"},
              {"final": "f"}], write=False, spec={"goal": "g", "items": ["one", "two"]}, task=None)
nb3 = P[3].split("<YOUR_NOTES>")[1].split("</YOUR_NOTES>")[0]
ok("PLAN: plain plan" in nb3 and "a.css:3 width" in nb3 and "b.js:9 init" in nb3, "facts add up, plan replaces")
ok("ITEMS DONE: 1 of 2" in nb3 and "q1" in nb3, "done ticks only real items; questions stay until replaced")
ok(P[3].index("<YOUR_NOTES>") < P[3].index("<TASK>"), "notes sit before TASK")

# 18. job spec
def refused(**k):
    try:
        fg.job_spec(k.pop("spec", None), k.pop("task", None), k.pop("write", False)); return ""
    except ValueError as e:
        return str(e)
ok("goal" in refused(task="fix it", write=True) and "done_when" in refused(task="fix it", write=True), "write job from prose alone -> refused, naming goal and done_when")
ok(refused(task="what does x do?") == "", "a read-only question can still be one free-text task")
ok("max 5" in refused(spec={"goal": "g", "items": list("abcdef")}), "more than 5 items refused")
ok("one line" in refused(spec={"goal": "a\nb"}), "multi-line goal refused")
ok("unknown" in refused(spec={"goal": "g", "gaol": 1}), "unknown field named")
ok("write jobs" in refused(spec={"goal": "g", "dont_touch": ["x"]}), "dont_touch in a read job refused")
js = fg.job_spec({"goal": "G1", "items": ["I1", "I2"], "done_when": "D1", "dont_touch": ["site/public/x/s.css"]}, "why: C1", True)
ok(all(js["text"].index(a) < js["text"].index(b) for a, b in [("GOAL: G1", "1. I1"), ("2. I2", "DONE WHEN: D1"), ("DON'T TOUCH", "CONTEXT:\nwhy: C1")]), "TASK reads goal, items, done-when, don't-touch, context")
res, P = run([{"tool": "edit_file", "args": {"path": "site/public/x/s.css", "old": "width:200px", "new": "width:1px"}}, {"final": "f"}],
             spec={"goal": "G", "done_when": "D", "dont_touch": ["site/public/x/*.css"], "brief_files": ["site/public/x/index.html"]})
ok("don't-touch" in P[1] and "width:200px" in open(res.get("snapshot", R) + "/site/public/x/s.css").read(), "edit in dont_touch refused, file unchanged")
ok(all('path="site/public/x/index.html"' in q and "pinned" in q for q in P), "brief_files from the spec are pinned")
ok("GOAL: G" in P[0] and "test task" in P[0].split("CONTEXT:")[1], "free task text becomes CONTEXT")
# 15. WORKSPACE (8 Dec rebuild step 1): the prompt is the job's state, not a chat log trimmed by age
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/index.html"}},
              {"tool": "read_file", "args": {"path": "site/public/x/index.html"}}, {"final": "f"}], write=False)
ok(P[1].count("Hello there") == 1, "a read's text is in WORKSPACE only, not repeated in the step result")
ok("already open in WORKSPACE" in P[2] and P[2].count("Hello there") == 1, "re-reading an open range adds nothing")
open(R + "/BRIEF.md", "w").write("the brief: make it 180px\n")
fg.config.WORKSPACE_BUDGET = 400
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/index.html"}},
              {"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
              {"tool": "list_dir", "args": {"path": "."}}, {"final": "f"}], write=False, brief=["BRIEF.md"])
ok(all("the brief: make it 180px" in q for q in P), "brief file pinned in every prompt, even over budget")
ok("index.html 1-1: closed at turn" in P[-1], "least recently used view closes first, with a ledger line (%s)" % P[-1][-300:].replace("\n", " | "))
fg.config.WORKSPACE_BUDGET = 70000
os.remove(R + "/BRIEF.md")
q = P[-1]
ok(q.index("<WORKSPACE") < q.index("<TASK>") < q.index("<YOU>"), "order: rules, WORKSPACE, ledger, notes, TASK, recent steps")
res, P = run([{"tool": "list_dir", "args": {"path": "."}}] * 1 + [{"tool": "list_dir", "args": {"path": d}} for d in ("site", "site/public", "site/public/x")]
             + [{"final": "f"}], write=False)
ok("t1: list_dir . →" in P[-1] and P[-1].count("<YOU>") == 3, "older steps become ledger lines, the last 3 stay whole")

# 19. one opening per mode (rebuild step 4)
res, Pw = run([{"final": "f"}])
res, Pr = run([{"final": "f"}], write=False)
op = lambda q: q.split("Work in SMALL steps")[0]
ok("read-only" not in op(Pw[0]) and "cannot edit" not in Pw[0].split("<WORKSPACE")[0] and "changes files" in op(Pw[0]), "write opening never says read-only / cannot edit")
ok("read-only" in op(Pr[0]) and "{opening}" not in Pr[0], "read job opening says read-only")

# 20. many edits in one reply; the next step sees the changed lines marked N*|
F = "site/public/x/a.txt"
E = lambda o, n: {"tool": "edit_file", "args": {"path": F, "old": o, "new": n}}
res, P = run([{"tool": "write_file", "args": {"path": F, "content": "one\ntwo\nthree\nfour\n"}},
              {"tools": [E("one", "ONE"), E("nope", "x"), E("four", "FOUR\nFIVE")]},
              {"tool": "list_dir", "args": {"path": "."}},
              {"final": "f"}], multi=False)
w2 = ws_of(P[2])
after = P[2].split("</WORKSPACE>")[-1]
ok(res["result"] == "final", "batched edits accepted in a write job without multi")
ok("1*|ONE" in w2 and "4*|FOUR" in w2 and "5*|FIVE" in w2 and "3|three" in w2 and "3*|" not in w2,
   "next step: changed lines marked N*|, untouched lines plain")
ok("check them first" in w2, "WORKSPACE says to check the marked lines")
ok(after.count('"ok": true') >= 2 and "found 0 times" in after and "lines 4-5" in after,
   "each edit has its own result; the failed one did not stop the others")
ok("*|" not in ws_of(P[3]), "marks show for one step only")
ok("ONE" in res.get("diff", "") and "FIVE" in res.get("diff", ""), "both good edits are in the diff")
res, P = run([{"tools": [{"tool": "list_dir", "args": {"path": "."}}]}, {"final": "f"}], write=False, multi=False)
ok("is not enabled in this job" in P[1], "read-only job without multi: lists still refused")
res, P = run([{"tools": [E("one", "1")]}, {"final": "f"}], write=False, multi=True)
ok("1-4 read-only calls" in P[1], "read-only job: edits in a list refused")

print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
