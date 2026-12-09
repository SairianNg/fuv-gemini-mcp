"""The terminal command fuv-gemini."""
import json, os, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import STATE
from .transport import ask, list_models
from .snapshot import snap_clean
from .loop import agent
from .auth import renew_if_old
from .batch import batch
from .mcp import mcp, notes_call


def setup(path):
    """Save FUV's ids and sign-in settings from the privately shared fuv-settings.json."""
    from .config import SETTINGS, LOGIN_CONFIG
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        login = d["login_config"]
        if not (isinstance(login, dict) and login.get("audience") and d["project"] and d["engine"]):
            raise ValueError("incomplete")
    except (OSError, ValueError, KeyError, TypeError):
        print("fuv-gemini setup: %s is missing or not a valid fuv-settings.json" % path, file=sys.stderr)
        return 1
    try:   # keep your own keys (e.g. "browser") when settings are updated
        with open(SETTINGS, encoding="utf-8") as f:
            mine = {k: v for k, v in json.load(f).items() if k not in ("project", "engine")}
    except (OSError, ValueError, AttributeError):
        mine = {}
    for dest, data in ((SETTINGS, dict(mine, project=d["project"], engine=d["engine"])), (LOGIN_CONFIG, login)):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
    print('FUV settings saved. Next, sign in: gcloud auth login --login-config="%s"' % LOGIN_CONFIG)
    return 0


def main():
    args = sys.argv[1:]
    if args[:1] == ["--mcp"]:
        return mcp()
    if args[:1] == ["setup"]:
        sys.exit(setup(args[1] if len(args) > 1 else "fuv-settings.json"))
    if args[:1] == ["clean"]:
        return snap_clean(args[1] if len(args) > 1 else "--all")
    if args[:1] == ["notes"]:
        # fuv-gemini notes | notes NAME | notes NAME add "fact" | notes NAME rm N
        a = {"action": "list"} if len(args) == 1 else {"action": "read", "name": args[1]}
        if len(args) > 2:
            a.update(action={"add": "add", "rm": "remove"}.get(args[2], args[2]))
            a.update(text=" ".join(args[3:])) if a["action"] == "add" else a.update(number=int(args[3]))
        print(notes_call(a))
        return
    if args[:1] == ["batch"]:
        args.pop(0)
        par, out = 2, None
        while args and args[0].startswith("-"):
            f = args.pop(0)
            if f == "--parallel":
                par = int(args.pop(0))
            elif f == "--out":
                out = args.pop(0)
        d, summary = batch(args[0], par, out)
        for s in summary:
            print("%-12s %-9s %3s turns %4ss" % (s["id"], s["result"], s["turns"], s["seconds"]))
        print("results: " + d)
        return
    if args[:1] == ["agent"]:
        renew_if_old()   # long jobs: sign in again before, not mid-job
        args.pop(0)
        folder, model, turns, write, web, multi, notes, checks, preload = ".", None, 25, False, False, False, None, None, []
        pack = []
        spec = {}
        while args and args[0].startswith("-"):
            f = args.pop(0)
            if f == "--dir":
                folder = args.pop(0)
            elif f in ("-m", "--model"):
                model = args.pop(0)
            elif f == "--max-turns":
                turns = int(args.pop(0))
            elif f == "--write":
                write = True
            elif f == "--web":
                web = True
            elif f == "--multi":
                multi = True
            elif f == "--notes":
                notes = args.pop(0)
            elif f == "--checks":   # a JSON file holding a list of checks
                checks = json.load(open(args.pop(0)))
            elif f == "--pack":     # repeatable: a file or folder, opened whole before turn 1
                pack.append(args.pop(0))
            elif f == "--preload":  # repeatable: path or path:START-END
                preload.append(args.pop(0))
            elif f == "--spec":     # a JSON file: goal, items, done_when, brief_files, start_files, dont_touch, context
                spec.update(json.load(open(args.pop(0))))
            elif f in ("--goal", "--done-when"):
                spec[f[2:].replace("-", "_")] = args.pop(0)
            elif f in ("--item", "--brief", "--start", "--dont-touch"):   # repeatable
                k = {"--item": "items", "--brief": "brief_files", "--start": "start_files", "--dont-touch": "dont_touch"}[f]
                spec.setdefault(k, []).append(args.pop(0))
        task = " ".join(args) or (None if spec.get("goal") else sys.stdin.read())
        r = agent(task, folder, model, turns, progress=lambda s: print("  " + s, file=sys.stderr, flush=True),
                  write=write, web=web, multi=multi, notes=notes,
                  checks=checks, preload=preload, spec=spec or None, pack=pack or None)
        if r.get("suggested_notes"):
            print("suggested notes (check before: fuv-gemini notes %s add ...):\n  - %s" % (
                notes, "\n  - ".join(r["suggested_notes"])), file=sys.stderr)
        if write:
            print("snapshot: %s\n%s" % (r["snapshot"], r["diffstat"] or "(no changes)"))
        print("[%s] %s, %d turns, %ds\n\n%s\n\nread: %s\nlog: %s" % (
            r["result"], r["model"], r["turns"], r["seconds"], r["answer"], ", ".join(r["files_read"]) or "-", r["log"]))
        return
    web = cont = False
    model = None
    while args and args[0].startswith("-"):
        f = args.pop(0)
        if f == "--web":
            web = True
        elif f in ("-c", "--continue"):
            cont = True
        elif f in ("-m", "--model"):
            model = args.pop(0)
        elif f == "--models":
            return list_models()
        else:
            print(sys.modules[__package__].__doc__)
            return
    q = " ".join(args) if args else sys.stdin.read()
    if not q.strip():
        print(sys.modules[__package__].__doc__)
        return
    session = open(STATE).read().strip() if cont and os.path.exists(STATE) else None
    try:
        out, sess = ask(q, session, web, model)
    except Exception as e:
        sys.exit("fuv-gemini: %s" % e)
    if sess:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        open(STATE, "w").write(sess)
    print(out)

