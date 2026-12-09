"""Replay a logged run's replies through today's prompt builder (offline; the model is not called).
  python3 tests/replay.py RUN.jsonl FOLDER [--brief F ...] [--write] [--multi]
Prints per turn: prompt chars, what each read added to WORKSPACE, and words that should never appear.
The replies are the old ones, so this shows what the new builder would have shown for the same actions."""
import argparse, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fuv_gemini as fg

ap = argparse.ArgumentParser()
ap.add_argument("log"); ap.add_argument("folder")
ap.add_argument("--brief", nargs="*", default=[]); ap.add_argument("--must", nargs="*", default=[])
ap.add_argument("--write", action="store_true"); ap.add_argument("--multi", action="store_true")
ap.add_argument("--task", default="replay"); ap.add_argument("--json")
ap.add_argument("--no-spin", action="store_true")
a = ap.parse_args()
if a.no_spin: fg.loop.STALL_STOP = 999
rows = [json.loads(l) for l in open(a.log)]
replies = [r["reply"] for r in rows if "turn" in r]
logged = [r["prompt"] for r in rows if "turn" in r]
prompts = []
def fake(q, model, cut=False):
    prompts.append(q)
    return (replies.pop(0) if replies else '{"final": "end of log"}'), "SUCCEEDED", False
fg.transport._assist_raw = fake
reads = []
_orig = fg.loop._to_ws
def spy(ws, tools, name, args, o, turn):
    r = _orig(ws, tools, name, args, o, turn)
    if name == "read_file" and isinstance(r, dict) and "error" not in r:
        reads.append((turn, r["path"], r["start"], r["end"], r["new_lines"]))
    return r
fg.loop._to_ws = spy
res = fg.agent(a.task, a.folder, write=a.write, multi=a.multi, brief=a.brief, max_turns=len(logged),
               spec={"goal": "replay", "done_when": "replay"} if a.write else None)
steps = [json.loads(l) for l in open(res["log"]) if '"turn"' in l[:10]]
print("result:", res["result"], res["answer"][:100], "turns", res["turns"])
out = []
for i, q in enumerate(prompts):
    miss = [m for m in a.must if m not in q]
    bad = [w for w in ("[dropped to keep", "read again if you need") if w in q]
    print("t%-2d new %6d  logged %6s  %s%s" % (i + 1, len(q), logged[i] if i < len(logged) else "-",
          ("MISSING " + ",".join(miss) + " ") if miss else "", ("HAS " + ",".join(bad)) if bad else ""))
    out.append({"turn": i + 1, "new": len(q), "logged": logged[i] if i < len(logged) else None, "missing": miss, "bad": bad})
z = [r for r in reads if r[4] == 0]
print("reads %d, of them already fully open (added nothing) %d, chars sent new %d vs logged %d" % (
    len(reads), len(z), sum(map(len, prompts)), sum(logged[:len(prompts)])))
for r in z: print("   t%d %s %d-%d already open" % r[:4])
if a.json:
    json.dump({"turns": out, "result": res["result"], "prompts": prompts}, open(a.json, "w"))
