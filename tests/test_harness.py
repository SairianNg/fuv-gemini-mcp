import atexit, importlib.machinery, importlib.util, json, os, shutil, subprocess, sys, tempfile, urllib.error
sys.path.insert(0, os.path.expanduser(os.environ.get("FG_LIB") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))
import fuv_gemini as fg
fg.config.CHECK_PAGE = os.environ.get("FG_CHECK_PAGE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "check-page.js")

_REAL_RUNS = fg.config.RUNS
_REAL_RUNS_SUMMARY = fg.config.RUNS_SUMMARY
_REAL_SNAPS = fg.config.SNAPS
def _real_fakes():   # counts only this suite's own lines: a real job may finish while the tests run
    try:
        with open(_REAL_RUNS_SUMMARY, encoding="utf-8") as f:
            return sum('"task": "test task"' in x for x in f)
    except OSError:
        return 0
_REAL_FAKES_BEFORE = _real_fakes()
_TEST_CACHE = tempfile.mkdtemp(prefix="fuv-gemini-test-")
def _rm_test_cache():
    def _onerr(fn, p, _exc):
        try:
            os.chmod(p, 0o700); fn(p)
        except OSError:
            pass
    shutil.rmtree(_TEST_CACHE, onerror=_onerr)
atexit.register(_rm_test_cache)
_TEST_RUNS = os.path.join(_TEST_CACHE, "runs")
_TEST_RUNS_SUMMARY = os.path.join(_TEST_CACHE, "runs.jsonl")
_TEST_REQUESTS_LOG = os.path.join(_TEST_CACHE, "requests.jsonl")
_TEST_SNAPS = os.path.join(_TEST_CACHE, "snap")
# via sys.modules: fg.snapshot, fg.batch and fg.mcp are functions that hide the modules of the same name
for _n, _m in list(sys.modules.items()):
    if _n == "fuv_gemini" or _n.startswith("fuv_gemini."):
        for _k, _v in (("RUNS", _TEST_RUNS), ("RUNS_SUMMARY", _TEST_RUNS_SUMMARY), ("REQUESTS_LOG", _TEST_REQUESTS_LOG), ("SNAPS", _TEST_SNAPS)):
            if hasattr(_m, _k):
                setattr(_m, _k, _v)
fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg); c or fails.append(msg)

# 1. JSON end / CUT logic
s = '{"final": "I saw <ERROR> and <YOU> and <TOOL_RESULT in the code"}'
ok(fg._first_json_end(s) == len(s), "prose with markers is not cut")
ok(fg._first_json_end('{"tool":"x","args":{"a":"}"}}\n<TOOL_RESULT>{...') == len('{"tool":"x","args":{"a":"}"}}'), "cut after first complete object")
ok(fg._first_json_end('{"tool":"x", "args": {') == -1, "incomplete object -> -1")
for _j in ('{"final": "a\nb"}', r'{"final": "/\d+\.\w/"}', r'{"final": "a \\"}'):   # raw newline, regex escapes, a real backslash
    ok(fg._first_json_end(_j + "\n<TOOL_RESULT>{}") == len(_j), "cut right after %r" % _j)
    ok(fg._first_json_end(_j[:-1]) == -1, "not cut while unfinished %r" % _j[:-1])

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

# 2b. edits then final straight away: final runs the checks itself, so no separate check step is needed
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
              {"tool": "edit_file", "args": {"path": "site/public/x/s.css", "old": "width:200px", "new": "width:180px"}},
              {"final": "done"}], checks=CH)
ok(res["result"] == "final" and res["turns"] == 3 and (res.get("checks") or {}).get("ok") and res["stats"]["checks"] == 1,
   "edit then final: checks run at final and pass, no check step (%s)" % res.get("checks"))
ok("give final straight away" in P[0], "rules say final runs the checks")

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
_has_symlink = False
try:
    os.symlink("/etc/hostname", R + "/site/public/x/leak.txt")
    _has_symlink = True
except OSError:
    print("SKIP symlink case (no symlink rights)")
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
if _has_symlink:
    open(R + "/site/public/x/sym.html", "w").write('<!doctype html><body><p id=o>wait</p><script>fetch("/x/leak.txt").then(r=>{document.getElementById("o").textContent="status "+r.status})</script></body>')
    f2 = fg._page_facts(R, [{"name": "s", "page": "/x/sym.html", "root": "site/public", "widths": [390]}])[0]
    ok(any("403" in e for e in f2["errors"]), "symlink to a file outside root is refused (%s)" % f2["errors"])
# re-reading a file whose view was closed is not "stuck"
_wb = fg.config.WORKSPACE_BUDGET
fg.config.WORKSPACE_BUDGET = 10
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/index.html"}},
              {"tool": "list_dir", "args": {"path": "."}}, {"tool": "list_dir", "args": {"path": "site"}},
              {"tool": "list_dir", "args": {"path": "site/public"}}, {"tool": "list_dir", "args": {"path": "site/public/x"}},
              {"tool": "read_file", "args": {"path": "site/public/x/index.html"}},
              {"tool": "list_dir", "args": {"path": "site/public/x/.."}},
              {"tool": "read_file", "args": {"path": "site/public/x/index.html"}}, {"final": "f"}], write=False)
ok(res["result"] == "final", "re-read after its view was closed is not stuck (%s)" % res["result"])
ok("closed at turn" in P[-1] and "dropped to keep" not in P[-1], "closed view leaves a ledger line, never 'read again if you need it'")
fg.config.WORKSPACE_BUDGET = _wb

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

# 10b. picture measurements: blur and empty space show up as numbers, and never fail a check
def _canvas(draw):
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><title>t</title><style>body{margin:0}canvas{display:block}</style>"
                "<canvas width=390 height=800></canvas><script>const x=document.querySelector('canvas').getContext('2d');"
                "x.fillStyle='#000';x.fillRect(0,0,390,800);x.fillStyle='#fff';" + draw + "</script>")
    return d
def _look(draw, **kw):
    return fg.checks._page_facts(_canvas(draw), [dict({"name": "p", "page": "/index.html", "root": ".", "widths": [390]}, **kw)])[0]
bars = "for(let i=0;i<390;i+=60)x.fillRect(i,0,30,800);"
sharp, soft = _look(bars)["look"], _look("x.filter='blur(8px)';" + bars)["look"]
ok(sharp["edge_px"] <= 2 and soft["edge_px"] >= 10, "blur is measured (%s vs %s px)" % (sharp["edge_px"], soft["edge_px"]))
corner = _look("x.fillRect(100,100,60,60);")["look"]
ok(corner["empty"] > 80 and sharp["empty"] < 10, "empty space is measured (%s%% vs %s%%)" % (corner["empty"], sharp["empty"]))
moving = _look("let n=0;(function f(){n+=3;x.fillStyle='hsl('+n+',90%,50%)';x.fillRect(0,0,390,400);requestAnimationFrame(f)})();")["look"]
ok(sharp["moved"] == 0 and moving["moved"] > 30, "movement is measured (%s%% vs %s%%)" % (sharp["moved"], moving["moved"]))
ok("look" not in _look(bars, look=False), "look: false turns it off")
p_, i_ = fg.checks._page_diff([], [_look("x.filter='blur(8px)';" + bars)])
ok(not p_ and "edges typically" in i_[0], "measurements are information, not a failure")
try:
    fg.check_specs([{"page": "/x/", "look": "yes"}]); ok(False, "bad look refused")
except ValueError:
    ok(True, "bad look refused")
res, P = run(touch + [{"tool": "check", "args": {}}, {"final": "done"}],
             checks=[{"name": "p", "page": "/x/", "widths": [390], "look": True}])
ok("picture of the window" in res["checks"]["report"] and any("picture of the window" in q for q in P), "the model is shown the picture line")

# 10c. the stop rule tells different page problems apart, and looks past a passing page check
from fuv_gemini.loop import _err_sig
ok(_err_sig("page checks: 1 NEW problem(s):\n- /x/ @390px: js: a") != _err_sig("page checks: 1 NEW problem(s):\n- /x/ @390px: js: b"),
   "different page problems are different errors")
ok("TypeError" in _err_sig("page checks: OK, no new problems\nt: FAIL\nTypeError: no"), "command error is seen past a passing page check")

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
_wb = fg.config.WORKSPACE_BUDGET
fg.config.WORKSPACE_BUDGET = 400
res, P = run([{"tool": "read_file", "args": {"path": "site/public/x/index.html"}},
              {"tool": "read_file", "args": {"path": "site/public/x/s.css"}},
              {"tool": "list_dir", "args": {"path": "."}}, {"final": "f"}], write=False, brief=["BRIEF.md"])
ok(all("the brief: make it 180px" in q for q in P), "brief file pinned in every prompt, even over budget")
ok("index.html 1-1: closed at turn" in P[-1], "least recently used view closes first, with a ledger line (%s)" % P[-1][-300:].replace("\n", " | "))
fg.config.WORKSPACE_BUDGET = _wb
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
ok("*|" in ws_of(P[3]), "marks stay visible one step later")
ok("ONE" in res.get("diff", "") and "FIVE" in res.get("diff", ""), "both good edits are in the diff")
res, P = run([{"tools": [{"tool": "list_dir", "args": {"path": "."}}]}, {"final": "f"}], write=False, multi=False)
ok("is not enabled in this job" in P[1], "read-only job without multi: lists still refused")
res, P = run([{"tools": [E("one", "1")]}, {"final": "f"}], write=False, multi=True)
ok("1-4 read-only calls" in P[1], "read-only job: edits in a list refused")

# 21. sandbox bypass refused, _err_sig skips headers
try:
    fg.check_specs([{"cmd": ["echo", "hi"], "sandbox": False}])
    ok(False, "sandbox key in check_specs refused")
except ValueError as e:
    ok("sandbox" in str(e), "sandbox key in check_specs refused: " + str(e)[:70])
try:
    run([], write=False, run_cmd="echo hi")
    ok(False, "run_cmd needs write")
except ValueError:
    ok(True, "run_cmd needs write")
s1 = fg.loop._err_sig("run: FAIL\nexit 1\nTraceback...\nNameError: x")
s2 = fg.loop._err_sig("run: FAIL\nexit 1\nTraceback...\nValueError: y")
ok(s1 != s2 and "NameError" in s1 and "ValueError" in s2, "_err_sig skips header lines (%r vs %r)" % (s1, s2))

# 22. the agent command: a plain sentence is enough for a write job, and mistakes get one clear line
import io, contextlib
from fuv_gemini import cli as _cli
_old = (_cli.agent, _cli.renew_if_old, sys.argv, sys.stdin)
got = {}
def _fake(task, folder, *a, **kw):
    got.clear(); got.update(kw, task=task)
    fg.jobspec.job_spec(kw.get("spec"), task, kw.get("write"))
    return {"result": "final", "model": "m", "turns": 1, "seconds": 1, "answer": "a", "files_read": [], "log": "-", "snapshot": "s", "diffstat": ""}
def _cmd(*argv):
    sys.argv = ["fuv-gemini", "agent"] + list(argv); sys.stdin = io.StringIO("")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            _cli.main()
        return ""
    except SystemExit as e:
        return str(e.code)
_cli.agent, _cli.renew_if_old = _fake, lambda: None
try:
    ok(_cmd("--write", "make the title blue") == "" and got["spec"]["goal"] == "make the title blue" and got["spec"]["done_when"], "plain sentence works for a write job")
    ok(_cmd("--write", "long " * 100) == "" and len(got["spec"]["goal"]) <= 300 and len(got["task"]) > 400, "a long request keeps its full text")
    ok(_cmd("--write", "--goal", "G", "--done-when", "D", "why") == "" and got["spec"] == {"goal": "G", "done_when": "D"} and got["task"] == "why", "given fields win")
    ok(_cmd("what is this?") == "" and got["spec"] is None and got["task"] == "what is this?", "read-only question unchanged")
    ok(_cmd("q") == "" and got["pack"] == "auto" and got["multi"] is True, "agent: folder up front when it fits and grouped reads by default")
    ok(_cmd("--no-pack", "q") == "" and got["pack"] is None, "--no-pack turns the up-front folder off")
    ok(_cmd("--pack", "a", "--pack", "b", "q") == "" and got["pack"] == ["a", "b"], "--pack PATH picks what goes up front")
    ok(_cmd("--one-read", "q") == "" and got["multi"] is False, "--one-read: one tool per reply")
    for argv, want in ((["--write"], "say what to do"), (["--wriet", "x"], "unknown option --wriet"), (["--dir"], "needs a value"),
                       (["--dir", "no/such", "x"], "no such folder")):
        m = _cmd(*argv)
        ok(want in m and "\n" not in m and "Traceback" not in m, "clear message: " + m[:90])
finally:
    _cli.agent, _cli.renew_if_old, sys.argv, sys.stdin = _old

# 23. snapshots: a folder without git gets a clear message, a fresh `git init` is enough, and clean works
_d = tempfile.mkdtemp()
with open(os.path.join(_d, "a.txt"), "w") as f:
    f.write("hi")
try:
    fg.loop.agent(None, _d, write=True, spec={"goal": "g", "done_when": "d"}); ok(False, "folder without git refused")
except ValueError as e:
    ok("git init" in str(e), "folder without git: clear message")
subprocess.run(["git", "init", "-q", _d], check=True)
_s = fg.snapshot(_d, "test-fresh")
ok((_s / "a.txt").read_text() == "hi", "a fresh git folder without commits works")
with contextlib.redirect_stdout(io.StringIO()):
    fg.snap_clean("test-fresh")
ok(not _s.exists(), "clean removes a snapshot")

# 24. --models error handling: 403 gets a plain one-line message, other HTTP errors show code, FUV_DEBUG=1 raises
_old_models = (_cli.list_models, sys.argv, os.environ.get("FUV_DEBUG"))
def _run_models(err, debug=None):
    def _boom():
        raise err
    _cli.list_models = _boom
    sys.argv = ["fuv-gemini", "--models"]
    if debug is None:
        os.environ.pop("FUV_DEBUG", None)
    else:
        os.environ["FUV_DEBUG"] = debug
    try:
        _cli.main()
        return ("ok", "")
    except SystemExit as e:
        return ("exit", str(e.code))
    except Exception as e:
        return ("raise", type(e).__name__)
try:
    k403, m403 = _run_models(urllib.error.HTTPError("https://example/m", 403, "Forbidden", {}, None))
    ok(k403 == "exit" and "\n" not in m403 and "Traceback" not in m403 and "not allowed to list models" in m403 and "questions and chat still work" in m403,
       "--models 403 -> one plain line, exit 1: " + m403)
    k500, m500 = _run_models(urllib.error.HTTPError("https://example/m", 500, "Server Error", {}, None))
    ok(k500 == "exit" and "\n" not in m500 and "Traceback" not in m500 and "500" in m500,
       "--models 500 -> one line with code, exit 1: " + m500)
    kdbg, mdbg = _run_models(urllib.error.HTTPError("https://example/m", 403, "Forbidden", {}, None), debug="1")
    ok(kdbg == "raise" and mdbg == "HTTPError", "--models FUV_DEBUG=1 re-raises HTTPError")
finally:
    _cli.list_models, sys.argv = _old_models[0], _old_models[1]
    if _old_models[2] is None:
        os.environ.pop("FUV_DEBUG", None)
    else:
        os.environ["FUV_DEBUG"] = _old_models[2]

# 24b. a skipped question says why
_T = sys.modules["fuv_gemini.transport"]
_old_ask = (_T._urlopen_auth, _T.URL)
def _ask_with(answer):
    _T._urlopen_auth = lambda *a, **k: [{"answer": answer}]
    return _T.ask("say hello")[0]
try:
    _T.URL = "https://example/ask"
    _a = _ask_with({"state": "SKIPPED", "assistSkippedReasons": ["NON_ASSIST_SEEKING_QUERY_IGNORED"]})
    ok("looked like a greeting" in _a and "SKIPPED" not in _a, "skipped greeting -> plain message")
    _a = _ask_with({"state": "SKIPPED", "assistSkippedReasons": ["OTHER_REASON"]})
    ok(_a == "(no answer, state SKIPPED: OTHER_REASON)", "other skip reasons are named, not called a greeting")
    ok(_ask_with({"state": "FAILED"}) == "(no answer, state FAILED)", "no answer without a reason: message unchanged")
finally:
    _T._urlopen_auth, _T.URL = _old_ask

# 24c. Ctrl+C or an error in the middle of a job still closes the log and cleans up the checks
_L = sys.modules["fuv_gemini.loop"]
_old_left = (_L.transport._assist_raw, _L._Checker.cleanup)
_tidied, _logs = [], []
def _stop_with(e):
    def f(*a, **k):
        _f = sys._getframe(1)
        _logs.append(_f.f_locals["log"])
        raise e
    return f
try:
    _L._Checker.cleanup = lambda self: _tidied.append(self)
    for _e in (KeyboardInterrupt(), RuntimeError("no network")):
        _L.transport._assist_raw = _stop_with(_e)
        _got = None
        try:
            fg.agent("test task", R, write=True, checks=CH, spec={"goal": "test goal", "done_when": "the page check passes"})
        except BaseException as x:
            _got = x
        ok(_got is _e and _logs[-1].closed and len(_tidied) == len(_logs), "%s: passed on, log closed, checks cleaned" % type(_e).__name__)
finally:
    _L.transport._assist_raw, _L._Checker.cleanup = _old_left

# 24b. pack="auto": the whole folder up front when it fits, else read as needed (never an error)
_P = tempfile.mkdtemp(dir=os.environ.get("S") or None)
for _rel, _txt in (("a.py", "A_MARK = 1\n"), ("sub/b.md", "B_MARK\n"), ("node_modules/m.js", "M_MARK"),
                   (".hidden/h.py", "H_MARK"), ("data.bin", "X_MARK"),
                   ("big.txt", "Z" * (fg.config.PACK_FILE_MAX + 1))):
    os.makedirs(os.path.dirname(os.path.join(_P, _rel)) or _P, exist_ok=True)
    open(os.path.join(_P, _rel), "w").write(_txt)
_saved = {k: getattr(fg.config, k) for k in ("AUTO_PACK_READ", "AUTO_PACK_WRITE", "PACK_SCAN_MAX", "WORKSPACE_BUDGET")}
def _prun(replies, **kw):
    prompts = []
    def fake(q, model, cut=False):
        prompts.append(q)
        r = replies.pop(0) if replies else '{"final": "out of script"}'
        return (r if isinstance(r, str) else json.dumps(r)), "SUCCEEDED", False
    fg.transport._assist_raw = fake
    return fg.agent("test task", kw.pop("folder", _P), multi=True, **kw), prompts
try:
    res, P = _prun([{"final": "f"}], pack="auto")
    ok(res["result"] == "final" and res["turns"] == 1 and res.get("pack", "").startswith("packed 2 files"), "auto: small folder goes up front (%s)" % res.get("pack"))
    ok("A_MARK" in P[0] and "B_MARK" in P[0] and not any(m in P[0] for m in ("M_MARK", "H_MARK", "X_MARK", "ZZZZ")),
       "auto: skips node_modules, dot-folders, other file types and files over the size cap")
    ok(res["stats"]["packed_chars"] == len("A_MARK = 1\n") + len("B_MARK\n"), "auto: packed size is in the stats")
    fg.config.AUTO_PACK_READ = 5 / fg.config.WORKSPACE_BUDGET
    res, P = _prun([{"final": "f"}], pack="auto")
    ok(res["result"] == "final" and res["pack"].startswith("not packed") and "A_MARK" not in P[0], "auto: over the read limit -> read as needed")
    fg.config.AUTO_PACK_READ = _saved["AUTO_PACK_READ"]
    fg.config.PACK_SCAN_MAX = 2
    res, P = _prun([{"final": "f"}], pack="auto")
    ok(res["pack"].startswith("not packed") and "too many files" in res["pack"] and "over" not in res["pack"] and "A_MARK" not in P[0], "auto: gives up on a folder with too many files")
    fg.config.PACK_SCAN_MAX = _saved["PACK_SCAN_MAX"]
    fg.config.AUTO_PACK_WRITE = 5 / fg.config.WORKSPACE_BUDGET
    res, P = run([{"final": "f"}], pack="auto")
    ok(res["pack"].startswith("not packed") and "write jobs" in res["pack"], "auto: write jobs use the lower limit")
    fg.config.AUTO_PACK_WRITE = _saved["AUTO_PACK_WRITE"]
    res, P = run([{"final": "f"}], pack="auto")
    ok(res.get("pack", "").startswith("packed") and "button{width:200px}" in P[0], "auto: a small write job goes up front too")
    fg.config.WORKSPACE_BUDGET = 10
    res, P = _prun([{"final": "f"}], pack=["."])
    ok(res["result"] == "final" and res["pack"].startswith("not packed") and "over 90%" in res["pack"], "explicit pack over 90%: reads as needed instead of failing")
    fg.config.WORKSPACE_BUDGET = _saved["WORKSPACE_BUDGET"]
    res, P = _prun([{"final": "f"}])
    ok("pack" not in res and res["stats"]["packed_chars"] == 0 and "A_MARK" not in P[0], "no pack: nothing up front")
    _PV = tempfile.mkdtemp(dir=os.environ.get("S") or None)
    _many = "x\n" * 60
    open(os.path.join(_PV, "m.py"), "w").write(_many)
    fg.config.WORKSPACE_BUDGET = 200
    fg.config.AUTO_PACK_READ = 0.9
    res, P = _prun([{"final": "f"}], folder=_PV, pack="auto")
    ok(res["pack"].startswith("not packed") and "1|x" not in P[0], "auto: counts view prefixes and header against limit")
    res, P = _prun([{"final": "f"}], folder=_PV, pack=["."])
    ok(res["pack"].startswith("not packed") and "over 90%" in res["pack"] and "1|x" not in P[0], "explicit pack: counts view prefixes and header against 90% limit")
    _PB = tempfile.mkdtemp(dir=os.environ.get("S") or None)
    open(os.path.join(_PB, "brief.md"), "w").write("B" * 400 + "\n")
    open(os.path.join(_PB, "code.py"), "w").write("C_MARK = 1\n")
    fg.config.WORKSPACE_BUDGET = 600
    fg.config.AUTO_PACK_READ = 0.9
    res, P = _prun([{"final": "f"}], folder=_PB, pack="auto")
    ok(res.get("pack", "").startswith("packed") and "C_MARK" in P[0], "auto: fits when nothing is pre-opened")
    res, P = _prun([{"final": "f"}], folder=_PB, brief=["brief.md"], pack="auto")
    ok(res["pack"].startswith("not packed") and "C_MARK" not in P[0], "auto: subtracts brief/preload views already open in workspace")
finally:
    for _k, _v in _saved.items():
        setattr(fg.config, _k, _v)

# 24d. _assist_chunks retries transient network errors (URLError/TimeoutError/ConnectionResetError/IncompleteRead) but not non-retryable HTTP errors
import http.client as _hc
_old_net = (_T._urlopen_auth, _T._time.sleep, _T.URL)
_sleeps = []
try:
    _T.URL = "https://example/assist"
    _T._time.sleep = lambda s: _sleeps.append(s)
    _calls = [0]
    def _flaky(*a, **k):
        _calls[0] += 1
        if _calls[0] < 3:
            raise urllib.error.URLError("getaddrinfo failed")
        return [{"answer": {"state": "SUCCEEDED"}}]
    _T._urlopen_auth = _flaky
    _ch = _T._assist_chunks("hi", "neon", tries=3)
    ok(_calls[0] == 3 and _sleeps == [10, 20] and _ch[0]["answer"]["state"] == "SUCCEEDED", "_assist_chunks: retries URLError twice then succeeds")
    for _err in (urllib.error.URLError("dns"), TimeoutError("timed out"), ConnectionResetError("reset"), ConnectionAbortedError("aborted"), _hc.IncompleteRead(b"x")):
        _calls[0] = 0; _sleeps.clear()
        def _always(*a, _e=_err, **k):
            _calls[0] += 1
            raise _e
        _T._urlopen_auth = _always
        _msg = ""
        try:
            _T._assist_chunks("hi", "neon", tries=3)
        except RuntimeError as _re_err:
            _msg = str(_re_err)
        ok(_calls[0] == 3 and "network error after 3 tries:" in _msg, "_assist_chunks: %s fails with RuntimeError after 3 tries" % type(_err).__name__)
    _calls[0] = 0; _sleeps.clear()
    import io as _io
    def _http400(*a, **k):
        _calls[0] += 1
        raise urllib.error.HTTPError("https://example", 400, "Bad Request", {}, _io.BytesIO(b"bad"))
    _T._urlopen_auth = _http400
    _msg = ""
    try:
        _T._assist_chunks("hi", "neon", tries=3)
    except RuntimeError as _re_err:
        _msg = str(_re_err)
    ok(_calls[0] == 1 and not _sleeps and _msg.startswith("HTTP 400:"), "_assist_chunks: non-retryable HTTPError is not retried")
finally:
    _T._urlopen_auth, _T._time.sleep, _T.URL = _old_net

# 24e. batch: write job with goal + done_when and no task key
_BM = sys.modules["fuv_gemini.batch"]
_old_batch = (_BM.renew_if_old, _BM.token, fg.transport._assist_raw)
try:
    _BM.renew_if_old = lambda: None
    _BM.token = lambda: "tok"
    fg.transport._assist_raw = lambda q, model, cut=False: ('{"final": "ok"}', "SUCCEEDED", False)
    _bd = tempfile.mkdtemp(dir=os.environ.get("S") or None)
    _jf = os.path.join(_bd, "jobs.jsonl")
    open(_jf, "w", encoding="utf-8").write(json.dumps({"id": "g1", "dir": R, "write": True, "goal": "fix button", "done_when": "looks right"}) + "\n")
    _bout, _bsum = _BM.batch(_jf, parallel=1, out=os.path.join(_bd, "out"))
    _bj = json.load(open(os.path.join(_bout, "g1.json"), encoding="utf-8"))
    ok(_bsum[0]["result"] == "final" and _bj["task"] is None, "batch: write job with goal/done_when and no task succeeds")
finally:
    _BM.renew_if_old, _BM.token, fg.transport._assist_raw = _old_batch

# 25. test suite writes logs and snapshots only to temp cache, never the real runs.jsonl
ok(_real_fakes() == _REAL_FAKES_BEFORE, "real runs.jsonl untouched by test suite")
ok(os.listdir(_TEST_SNAPS) and all(getattr(m, "SNAPS", None) != _REAL_SNAPS for n, m in list(sys.modules.items())
   if n.startswith("fuv_gemini")), "snapshots go to the temp cache, not the real one")
ok(os.path.isfile(_TEST_RUNS_SUMMARY) and os.path.getsize(_TEST_RUNS_SUMMARY) > 0, "test runs logged to temp runs.jsonl")
ok(os.path.abspath(res["log"]).startswith(os.path.abspath(_TEST_RUNS)), "job log written inside temp cache")

print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
if fails:
    sys.exit(1)
