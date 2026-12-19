"""Run many jobs from a JSONL file."""
import json, os, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import RUNS, DEFAULT_TURNS
from .auth import login_warning, renew_if_old, token
from .jobspec import FIELDS
from .loop import agent


def batch(jobs_file, parallel=2, out=None):
    """Run many agent jobs from a JSONL file ({"id","task","dir","model"?,"max_turns"?} per line),
    `parallel` at a time. Each result goes to OUT/<id>.json; a summary to OUT/summary.json."""
    from concurrent.futures import ThreadPoolExecutor
    jobs = [json.loads(l) for l in open(jobs_file, encoding="utf-8") if l.strip()]
    for i, j in enumerate(jobs):
        j.setdefault("id", "job%d" % (i + 1))
    out = out or os.path.join(RUNS, "batch-" + _time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    say = lambda s: print(s, file=sys.stderr, flush=True)
    parallel = max(1, min(int(parallel), 2))   # cap: 2 at a time on the FUV seat
    renew_if_old()
    token()  # fail now, not after the first job, when not signed in
    if login_warning():
        say("WARNING: " + login_warning())
    say("batch: %d jobs, %d at a time -> %s" % (len(jobs), parallel, out))

    def run(j):
        try:
            r = agent(j.get("task"), j["dir"], j.get("model"), int(j.get("max_turns", DEFAULT_TURNS)),
                      progress=lambda s: say("  [%s] %s" % (j["id"], s)), write=bool(j.get("write")),
                      web=bool(j.get("web")), multi=bool(j.get("multi", True)),
                      max_seconds=int(j.get("max_seconds") or 0) or None, notes=j.get("notes"),
                      checks=j.get("checks"), preload=j.get("preload"), pack=(j["pack"] or None) if "pack" in j else "auto",
                      spec={k: j[k] for k in FIELDS if k in j} or None)
        except Exception as e:
            r = {"result": "error", "answer": "%s: %s" % (type(e).__name__, e), "turns": 0, "seconds": 0}
        r["id"], r["task"] = j["id"], j.get("task")
        with open(os.path.join(out, j["id"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1)
        say("done [%s] %s, %s turns, %ss" % (j["id"], r["result"], r["turns"], r["seconds"]))
        return {k: r.get(k) for k in ("id", "result", "turns", "seconds", "model", "snapshot", "files_changed")}

    with ThreadPoolExecutor(parallel) as ex:
        summary = list(ex.map(run, jobs))
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1)
    return out, summary

