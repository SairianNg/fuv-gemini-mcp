"""The agent loop: one Gemini query per step, guards (stuck, spinning, checks), final answer."""
import functools, json, os, sys
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import DEFAULT_TURNS, RUNS_SUMMARY, SECONDS_PER_TURN, MAX_WRITE_LINES, AGENT_MODEL, ALIASES, GROUPABLE, MAX_CHECKS, MAX_FIX_TRIES, MAX_LINES, MAX_REPLY, MAX_WRITE_REPLY, NOTE_MAX, RUNS, STALL_STOP, STUCK_ERRORS, WRITE_TOOLS
from .rules import OPENINGS, AGENT_RULES, CHECK_RULES, MULTI_RULES, NOTES_RULES, WEB_RULES, WRITE_RULES
from .notes import notes_block, notes_names
from .tools import _Tools
from .snapshot import _git, repo_root, snap_diff, snapshot
from .parse import _parse, _red
from .checks import _Checker, check_specs, run_check
from .context import Workspace, build
from .jobspec import job_spec, touch_refused
from . import transport


def _preload_args(spec):
    """"path" or "path:START-END" -> read_file args."""
    m = _re.fullmatch(r"(.+?):(\d+)-(\d+)", str(spec))
    if m:
        a, b = int(m.group(2)), int(m.group(3))
        return {"path": m.group(1), "start": a, "lines": max(1, b - a + 1)}
    return {"path": str(spec), "start": 1, "lines": MAX_LINES}


_SKIP_DIRS = ("node_modules", "__pycache__")


def _view_chars(rel, text, n_lines):
    header = len('<VIEW path="%s" lines="1-%d" of="%d">\n\n</VIEW>' % (rel, n_lines, n_lines))
    prefixes = sum(len(str(i)) + 1 for i in range(1, n_lines + 1))
    return len(text) + prefixes + header


def _ws_open_chars(ws):
    total = 0
    for path, ranges in ws.views.items():
        lines = ws._lines(path) or []
        for s, e, _ in ranges:
            if s <= len(lines):
                total += len(ws._view(path, s, e, lines))
    return total


def _pack_files(tools, specs, limit=None):
    """The text files --pack would open: [(rel, chars, lines)], total. Folders skip dot-dirs, node_modules,
    __pycache__, off-limits paths and files over PACK_FILE_MAX. With `limit`, stops early and returns
    (None, total) once the total passes it, or (None, None) once PACK_SCAN_MAX files were looked at."""
    from .config import PACK_EXT, PACK_FILE_MAX, PACK_SCAN_MAX
    out, total, scanned = [], 0, 0
    for spec in specs:
        p, r = tools._path(spec)
        if p.is_file():
            cands, folder = [p], False
        elif p.is_dir():
            cands, folder = [], True
            for d, dirs, files in os.walk(p):
                dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in _SKIP_DIRS)
                cands += [_Path(d) / f for f in sorted(files) if os.path.splitext(f)[1] in PACK_EXT]
                scanned += len(files)
                if limit is not None and scanned > PACK_SCAN_MAX:
                    return None, None
        else:
            raise ValueError("pack %s: not found" % spec)
        for f in cands:
            try:
                rel = tools._path(f.relative_to(tools.root).as_posix())[1]
                if folder and f.stat().st_size > PACK_FILE_MAX * 4:
                    continue        # far too big however it decodes: don't read it at all
                text = f.read_text(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                continue            # off-limits (secrets/data) or unreadable: never packed
            if folder and len(text) > PACK_FILE_MAX:
                continue
            n_lines = max(1, len(text.splitlines()))
            out.append((rel, len(text), n_lines))
            total += _view_chars(rel, text, n_lines)
            if limit is not None and total > limit:
                return None, total
    return out, total


def _open_packed(tools, ws, files):
    for rel, _n, lines in files:
        ws.open(rel, 1, lines, 0)
        tools.seen.add(rel)
    return [(rel, n) for rel, n, _ in files]


def _pack(tools, ws, specs):
    """--pack PATH (file or folder, repeatable): open each text file whole in WORKSPACE before turn 1."""
    from .config import WORKSPACE_BUDGET
    files, total = _pack_files(tools, specs)
    limit = max(0, int(WORKSPACE_BUDGET * 0.9) - _ws_open_chars(ws))
    if total > limit:   # too big to send whole: read as needed instead of failing the job
        return None, "not packed: %dK chars is over 90%% of the %dK workspace; reading as needed" % (
            total // 1000, WORKSPACE_BUDGET // 1000)
    packed = _open_packed(tools, ws, files)
    return packed, "packed %d files, %dK chars" % (len(packed), total // 1000)


def _auto_pack(tools, ws, write):
    """pack="auto": the whole folder up front if it fits under AUTO_PACK_WRITE (write jobs) or AUTO_PACK_READ
    of the workspace; otherwise nothing, and the job reads as it goes. -> (packed list or None, progress line)."""
    from .config import AUTO_PACK_READ, AUTO_PACK_WRITE, WORKSPACE_BUDGET
    share = AUTO_PACK_WRITE if write else AUTO_PACK_READ
    limit = max(0, int(WORKSPACE_BUDGET * share) - _ws_open_chars(ws))
    files, total = _pack_files(tools, ["."], limit=limit)
    if files is None:
        if total is None:
            return None, "not packed: too many files; reading as needed"
        return None, "not packed: folder is over %dK chars (%d%% of the workspace for %s jobs); reading as needed" % (
            limit // 1000, share * 100, "write" if write else "read")
    if not files:
        return None, None
    packed = _open_packed(tools, ws, files)
    return packed, "packed %d files, %dK chars (auto)" % (len(packed), total // 1000)


def _pad_update(pad, v, n_items):
    """The note is Neon's scratchpad. A string = the plan. A dict: plan/questions replace, facts and done add up.
    Returns how many new facts or ticked items it added (that counts as progress)."""
    if isinstance(v, str):
        pad["plan"] = v[:NOTE_MAX]
        return 0
    if not isinstance(v, dict):
        return 0
    added = 0
    if isinstance(v.get("plan"), str):
        pad["plan"] = v["plan"][:1000]
    if isinstance(v.get("questions"), list):
        pad["questions"] = [str(q)[:200] for q in v["questions"][:5]]
    for f in v.get("facts") or []:
        f = " ".join(str(f).split())[:200]
        if f and f not in pad["facts"] and len(pad["facts"]) < 40:
            pad["facts"].append(f)
            added += 1
    for d in v.get("done") or []:
        if isinstance(d, int) and 1 <= d <= max(n_items, 1) and d not in pad["done"]:
            pad["done"].append(d)
            added += 1
    return added


def _err_sig(text):
    """First non-empty line of a check report mentioning Error/FAIL/problem (else first non-empty line)."""
    lines = [" ".join(l.split()) for l in str(text or "").splitlines() if l.strip()]
    lines = [l for l in lines if not _re.fullmatch(r"\S+: (PASS|FAIL)|exit -?\d+", l)]
    # page problems are the "- " lines under the headline; the headline itself ("1 NEW problem(s)") says
    # nothing about which problem, so two different ones would look like the same error
    if any(_re.match(r"page checks: \d+ NEW", l) for l in lines):
        new = [l for l in lines if l.startswith("- ")]
        if new:
            return new[0][2:162]
    lines = [l for l in lines if not l.startswith("page checks: OK")] or lines
    for l in lines:
        if any(k in l for k in ("Error", "FAIL", "problem")):
            return l[:160]
    return lines[0][:160] if lines else ""


def _record_try(pad, n, turn, changed, report):
    sig = _err_sig(report)
    who = ", ".join(changed[:3]) or "none"
    line = ("try %d (turn %d): changed %s -> %s" % (n, turn, who, sig))[:220]
    pad["tries"] = (pad["tries"] + [line])[-8:]
    return sig


def _open_refs(ws, tools, report, turn):
    """Open up to 3 project file/line references mentioned in a failed check report in WORKSPACE."""
    try:
        text = str(report or "")
        hits = []
        for pat in (r'File "([^"]+)", line (\d+)', r'([\w./\\-]+\.(?:py|js|ts|mjs)):(\d+)'):
            for m in _re.finditer(pat, text):
                hits.append((m.start(), m.group(1), int(m.group(2))))
        hits.sort(key=lambda x: x[0])
        opened, seen = 0, set()
        for _pos, raw, n in hits:
            if opened >= 3:
                break
            parts = _re.split(r'[\\/]+', raw)
            rel_raw = None
            for i, part in enumerate(parts):
                if part.startswith("fuv-check-") and i + 1 < len(parts) and parts[i + 1] == "w":
                    rel_raw = "/".join(parts[i + 2:])
                    break
            if rel_raw is None:
                rel_raw = raw.replace("\\", "/")
            if not rel_raw:
                continue
            try:
                p, rel = tools._path(rel_raw)
            except Exception:
                continue
            if not p.is_file() or (rel, n) in seen:
                continue
            seen.add((rel, n))
            ws.open(rel, max(1, n - 12), n + 12, turn)
            opened += 1
    except Exception:
        pass


def _pad_text(pad, n_items):
    t = []
    if pad["plan"]:
        t.append("PLAN: " + pad["plan"])
    if pad["facts"]:
        t.append("FACTS:\n" + "\n".join("  - " + f for f in pad["facts"]) + ("  (full: 40 facts)" if len(pad["facts"]) >= 40 else ""))
    if pad["done"]:
        t.append("ITEMS DONE: %s of %d" % (", ".join(map(str, sorted(pad["done"]))), n_items))
    if pad["questions"]:
        t.append("OPEN QUESTIONS:\n" + "\n".join("  - " + q for q in pad["questions"]))
    if pad.get("tries"):
        t.append("TRIES (failed checks so far, oldest first):\n" + "\n".join("  - " + x for x in pad["tries"]))
    return "<YOUR_NOTES>\n%s\n</YOUR_NOTES>" % "\n".join(t)


def _to_ws(ws, tools, name, a, out, turn):
    """Results that hold file text go into WORKSPACE; the result itself just says where."""
    if not isinstance(out, dict) or "error" in out:
        return out
    if name == "read_file":
        new = ws.open(out["path"], out["start"], out["end"], turn)
        o = {k: v for k, v in out.items() if k != "text"}
        o["new_lines"] = new
        o["ws"] = ("lines %d-%d open in WORKSPACE" % (out["start"], out["end"]) if new else
                   "already open in WORKSPACE (nothing new); look there")
        return o
    if name in ("write_file", "append_file", "edit_file") and out.get("ok"):
        path, n = out["path"], out.get("lines_now", 0)
        if name == "write_file":
            ws.open(path, 1, max(1, n), turn)
        elif name == "append_file":
            k = str(a.get("content", "")).count("\n") + 1
            ws.open(path, max(1, n - k + 1), max(1, n), turn)
        else:
            text = open(tools._path(path)[0], encoding="utf-8", errors="replace").read()
            i = text.find(str(a.get("new", "")))
            if i >= 0:
                ln = text[:i].count("\n") + 1
                ws.open(path, max(1, ln - 5), min(n, ln + str(a.get("new", "")).count("\n") + 5), turn)
        out = dict(out, ws="the file as it is now is open in WORKSPACE")
    return out


def _mark_changes(ws, tools, calls, outs, turn):
    """After all of a step's writes: mark the lines they changed (N*| in WORKSPACE) so the next turn checks them.
    Edit results also say which lines changed, or that an edit removed lines."""
    ws.marked, ws.marked_turn = {}, turn
    for (n, a), o in zip(calls, outs):
        if n not in WRITE_TOOLS or not isinstance(o, dict) or not o.get("ok"):
            continue
        path, total = o["path"], o.get("lines_now", 0)
        if n == "write_file":
            s, e = 1, max(1, total)
        elif n == "append_file":
            s, e = max(1, total - str(a.get("content", "")).count("\n")), max(1, total)
        else:
            new = str(a.get("new", ""))
            text = open(tools._path(path)[0], encoding="utf-8", errors="replace").read()
            i = text.find(new) if new else -1
            if i < 0:
                o["changed"] = "lines removed" if not new else "changed by a later edit in this step"
                continue
            s = text[:i].count("\n") + 1
            e = s + max(0, new.rstrip("\n").count("\n"))
        ws.open(path, max(1, s - 3), min(max(1, total), e + 3), turn)
        ws.mark(path, s, e)
        o["changed"] = "lines %d-%d (marked N*| in WORKSPACE)" % (s, e)


def _tidy(job):
    """Close the log and delete the checks' spare copy however the job ends: an answer, an error or Ctrl+C."""
    @functools.wraps(job)
    def run(*a, **k):
        left = []
        try:
            return job(*a, _left=left, **k)
        finally:
            for close in left:
                close()
    return run


@_tidy
def agent(task, folder, model=None, max_turns=DEFAULT_TURNS, max_seconds=None, progress=None, write=False, web=False,
          multi=False, notes=None, checks=None, preload=None, brief=None, spec=None, pack=None, run_cmd=None, _left=None):
    model = ALIASES.get(model, model) if model else AGENT_MODEL
    if web and write:
        raise ValueError("web and write can't be in one job (web text could steer edits, and web citations "
                         "make the server delete [n] text). Research first, then a separate write job.")
    specs = check_specs(checks)
    if run_cmd is not None:
        if not write:
            raise ValueError("run_cmd needs write=true (they run on the job's throwaway copy)")
        rc = run_check(run_cmd)
        if not rc["cmd"]:
            raise ValueError("run_cmd is empty")
        specs.append(rc)
    if specs and not write:
        raise ValueError("checks need write=true (they run on the job's throwaway copy)")
    js = job_spec(spec, task, write)
    preload = list(preload or []) + js["start_files"]
    brief = list(brief or []) + js["brief_files"]
    if len(preload) > 4:
        raise ValueError("preload/start_files: at most 4 files")
    names = notes_names(notes)
    os.makedirs(RUNS, exist_ok=True)
    rid = _time.strftime("%Y%m%d-%H%M%S-") + _uuid.uuid4().hex[:6]
    snap = None
    if write:
        sub = _Path(folder).resolve()
        top = repo_root(sub)
        snap = snapshot(top, rid)
        folder = snap / sub.relative_to(top)
    if not max_seconds:
        max_seconds = max_turns * SECONDS_PER_TURN * (2 if write else 1)
    tools, hist = _Tools(folder, write=write, web=web, model=model), []
    ws = Workspace(tools)
    tools.dont_touch = js["dont_touch"]
    if specs:
        tools.checker = _Checker(specs, snap, top)
        _left.append(tools.checker.cleanup)
    mode = "write" if write else "web" if web else "read"
    rules = AGENT_RULES.replace("{opening}", OPENINGS[mode]) + (WEB_RULES if web else "") + (WRITE_RULES if write else "") + (MULTI_RULES if multi else "")
    if specs:
        def _desc(c):
            if "page" not in c:
                return "runs: " + " ".join(c["cmd"])
            s = "opens %s in a browser at %s px wide" % (c["page"], "/".join(map(str, c.get("widths", [390, 1280]))))
            if "probe" in c:
                s += " then runs this behaviour test (you cannot change it):\n    " + c["probe"].replace("\n", "\n    ")
            return s
        rules += CHECK_RULES % ("\n".join("  - %s: %s" % (c["name"], _desc(c)) for c in specs), MAX_CHECKS, MAX_FIX_TRIES)
    task_block = "<TASK>\n%s\n</TASK>" % js["text"]
    if names:
        rules += NOTES_RULES
        task_block = notes_block(names) + "\n\n" + task_block
    for b in brief or []:   # brief files: pinned in WORKSPACE, never closed
        ws.pin(tools._path(b)[1])
        tools.seen.add(tools._path(b)[1])
    for p in preload:       # start files: opened before turn 1, close like any other view
        out = tools.run("read_file", _preload_args(p))
        if "error" in out:
            raise ValueError("preload %s: %s" % (p, out["error"]))
        ws.open(out["path"], out["start"], out["end"], 0)
    packed = None
    if pack == "auto":  # whole folder up front when it fits (see AUTO_PACK_* in config.py), else read as needed
        packed, say_pack = _auto_pack(tools, ws, write)
    elif pack:          # packed files/folders: opened whole before turn 1, so it never spends turns reading them
        packed, say_pack = _pack(tools, ws, pack)
    else:
        say_pack = None
    logp = os.path.join(RUNS, rid + ".jsonl")
    log = open(logp, "w", encoding="utf-8")
    _left.append(log.close)
    say = progress or (lambda s: None)
    if say_pack:
        say(say_pack)
    t0 = _time.time()
    stats = {"cut": 0, "bad_replies": 0, "tool_errors": 0, "checks": 0, "prompt_chars": []}

    def done(kind, text, turn, remember=None):
        res = {"result": kind, "answer": text, "model": model, "turns": turn,
               "seconds": round(_time.time() - t0), "files_read": tools.read, "log": logp,
               "stats": dict(stats, prompt_chars_max=max(stats["prompt_chars"] or [0]),
                             prompt_chars=None)}
        res["stats"].pop("prompt_chars")
        res["stats"]["packed_chars"] = sum(n for _, n in packed or [])
        if say_pack:
            res["pack"] = say_pack
        if names:
            res["notes"] = ",".join(names)
            res["suggested_notes"] = [" ".join(str(r).split())[:200] for r in (remember or [])
                                      if str(r).strip()][:3] if isinstance(remember, list) else []
        if web:
            res["web_sources"] = tools.sources
            cited = set(_re.findall(r"https?://[^\s)\]>,;\"']+", text or ""))
            # urls in the answer that no search matched to any claim: invented, or recalled from training
            res["urls_not_from_search"] = sorted(u.rstrip(".") for u in cited
                                                 if u.rstrip(".") not in tools.claim_urls and u not in tools.claim_urls)
        if snap:
            if tools.checker and tools.changed:
                last = tools.checker.last
                if not last or last[0] != tools.changes:
                    r = tools.checker.run(None, tools.changes)
                    last = tools.checker.last
                    if not last or last[0] != tools.changes:   # the run crashed: don't show an older result
                        last = (tools.changes, False, r.get("error", "check could not run"))
                res["checks"] = {"ok": last[1], "report": last[2]}
            if tools.checker:
                tools.checker.cleanup()
            stat, diff = snap_diff(snap)
            res.update(snapshot=str(snap), files_changed=tools.changed, diffstat=stat, diff=diff,
                       incomplete=kind != "final")
            open(os.path.join(RUNS, rid + ".diff"), "w", encoding="utf-8").write(diff)
        log.write(json.dumps({"end": res}) + "\n")
        log.close()
        try:    # one summary line per job; never let logging break a job
            m = _re.search(r"(\d+) insertion", res.get("diffstat") or ""), _re.search(r"(\d+) deletion", res.get("diffstat") or "")
            lines = sum(int(x.group(1)) for x in m if x)
            with open(RUNS_SUMMARY, "a", encoding="utf-8") as f:
                f.write(json.dumps({"id": rid, "date": _time.strftime("%Y-%m-%d %H:%M"), "task": " ".join((str(task or "").strip() or js["goal"] or "").split())[:120],
                                    "mode": mode, "model": model, "max_turns": max_turns, "turns_used": turn,
                                    "result": kind, "checks_run": stats["checks"], "bad_replies": stats["bad_replies"],
                                    "tool_errors": stats["tool_errors"], "files_changed": len(tools.changed or []),
                                    "lines_changed": lines, "seconds": res["seconds"]}) + "\n")
        except Exception:
            pass
        return res

    errors_in_row, fix_tries, last_sig, failed_checks = 0, 0, None, 0
    pad, stall, seen_results = {"plan": "", "facts": [], "done": [], "questions": [], "tries": []}, 0, set()
    stall_msg = "\n<NOTE>%d steps in a row added nothing new; the job stops at %d.</NOTE>" % (STALL_STOP - 1, STALL_STOP)

    def stalled(progress):
        """-> (stop_text or None, note). Progress = new lines open, a new result, an edit, a check, a new fact."""
        nonlocal stall
        stall = 0 if progress else stall + 1
        if stall >= STALL_STOP:
            return ("stopped: %d steps in a row added nothing new (no new lines, results, edits, checks or "
                    "facts)" % STALL_STOP), ""
        return None, stall_msg if stall == STALL_STOP - 1 else ""
    for turn in range(1, max_turns + 1):
        if _time.time() - t0 > max_seconds:
            return done("timeout", "stopped after %ds" % max_seconds, turn - 1)
        tools.turn = turn
        left = max_turns - turn
        wsb, led, recent = build(ws, hist, turn)
        head = [rules, wsb] + ([led] if led else []) + ([_pad_text(pad, len(js["items"]))] if any(pad.values()) else []) + [task_block]
        q = "\n\n".join(head + recent +
                        ["Turn %d of %d.%s Reply with ONE JSON object now, then stop: never write tool results or the next turn yourself." % (
                            turn, max_turns, " Last turn: give final or blocked." if left == 0 else "")])
        stats["prompt_chars"].append(len(q))
        t1 = _time.time()
        with transport.request_context(caller="agent", step="%s:%d" % (rid, turn)):
            text, state, memory = transport._assist_raw(q, model, cut=True)
        stats["cut"] += state == "CUT"
        log.write(json.dumps({"turn": turn, "s": round(_time.time() - t1, 1), "state": state, "prompt": len(q),
                              "reply": _red(text)}) + "\n")
        if memory:
            return done("error", "Gemini attached a grounding source (saved memory or other) to an answer; the server "
                        "then deletes [1]-style text from answers, so this reply can't be trusted. Check that "
                        "'Reference saved memories' is off in Gemini Enterprise settings and retry.", turn)
        act = _parse(text)
        _ts = (act or {}).get("tools")
        writes_in = (act or {}).get("tool") in WRITE_TOOLS or (isinstance(_ts, list) and any(
            isinstance(c, dict) and c.get("tool") in WRITE_TOOLS for c in _ts))
        limit = MAX_WRITE_REPLY if writes_in else MAX_REPLY
        limit = limit or len(text)
        if act is not None and len(text) > limit:
            act = None

        def failed(raw, why):
            nonlocal errors_in_row
            errors_in_row += 1
            if errors_in_row >= STUCK_ERRORS:
                return "stopped: %d failed steps in a row (last: %s)" % (STUCK_ERRORS, why)
            stop, spin_note = stalled(False)
            if stop:
                return stop
            extra = (" That is %d failed steps in a row: change your approach." % errors_in_row) if errors_in_row >= 2 else ""
            hist.append({"turn": turn, "act": None, "calls": [], "raw": raw,
                         "err": "%s.%s Reply with ONE short JSON object." % (why, extra), "note": spin_note})
            return None

        if act is None:
            stats["bad_replies"] += 1
            writing = _re.search(r'"(write_file|append_file|edit_file)"', text[:400]) is not None
            if len(text) > limit and not writing:
                why = ("reply too long (%d chars; max %d for reads and final). Ask for fewer things, keep "
                       "the final short" % (len(text), limit))
            elif writing:
                why = ('your %s reply (%d chars) was not one JSON object. Usually a double quote inside '
                       'content was not escaped, or the reply was cut. Write at most %d lines per call '
                       '(write_file, then append_file), and write every " in content as \\"' % (
                           _re.search(r'"(write_file|append_file|edit_file)"', text[:400]).group(1), len(text), MAX_WRITE_LINES))
            else:
                why = "not one JSON object (state %s)" % state
            say("turn %d: %s (%.0fs)" % (turn, why, _time.time() - t1))
            stop = failed(text, why)
            if stop:
                return done("stuck", stop, turn)
            continue
        if "final" in act or "blocked" in act:
            kind = "final" if "final" in act else "blocked"
            if (kind == "final" and tools.checker and tools.changed and fix_tries < MAX_FIX_TRIES and left > 0
                    and not (tools.checker.last and tools.checker.last[0] == tools.changes and tools.checker.last[1])):
                r = tools.checker.run(None, tools.changes)
                stats["checks"] += 1
                if not r.get("ok"):
                    report = r.get("report", r.get("error", ""))
                    sig = _err_sig(report)
                    if fix_tries + 1 < MAX_FIX_TRIES and sig != last_sig:
                        fix_tries += 1
                        last_sig = sig
                        failed_checks += 1
                        _record_try(pad, failed_checks, turn, tools.changed, report)
                        _open_refs(ws, tools, report, turn)
                        say("turn %d: final, but checks found problems: try %d of %d (%.0fs)" % (
                            turn, fix_tries, MAX_FIX_TRIES, _time.time() - t1))
                        hist.append({"turn": turn, "act": None, "calls": [], "raw": text[:300],
                                     "err": "Not done yet: the checks found NEW problems after your changes. Fix them, "
                                            "or give final again and say why each one is fine. Try %d of %d.\n%s" % (
                                                fix_tries, MAX_FIX_TRIES, report)})
                        continue
            say("turn %d: %s (%.0fs)" % (turn, kind, _time.time() - t1))
            return done(kind, str(act.get(kind)), turn, act.get("remember"))
        noted = 0
        if "note" in act:
            noted = _pad_update(pad, act["note"], len(js["items"]))
        if "note" in act and "tool" not in act and "tools" not in act:
            errors_in_row = 0
            say("turn %d: note (%.0fs)" % (turn, _time.time() - t1))
            stop, spin_note = stalled(noted > 0)
            if stop:
                return done("stuck", stop, turn)
            hist.append({"turn": turn, "act": {"note": "[saved in YOUR_NOTES]"}, "calls": [], "err": None, "note": spin_note})
            continue
        if "note" in act:
            act = {k: v for k, v in act.items() if k != "note"}
        if "tools" in act and "tool" not in act:
            calls = act["tools"] if isinstance(act["tools"], list) else []
            allowed = GROUPABLE | (WRITE_TOOLS if write else set())
            n_reads = sum(1 for c in calls if isinstance(c, dict) and c.get("tool") in GROUPABLE)
            bad = (not calls or n_reads > 4 or (not multi and not write) or
                   any(not isinstance(c, dict) or c.get("tool") not in allowed for c in calls))
            if bad:
                stats["bad_replies"] += 1
                say("turn %d: bad tools list (%.0fs)" % (turn, _time.time() - t1))
                stop = failed(json.dumps(act), 'a "tools" list must hold %s%s' % (
                        "edits/writes plus at most 4 reads; check goes alone" if write else "1-4 read-only calls",
                        "" if (multi or write) else " and is not enabled in this job; use one tool per reply"))
                if stop:
                    return done("stuck", stop, turn)
                continue
            calls = [(c["tool"], c.get("args") if isinstance(c.get("args"), dict) else {}) for c in calls]
            say("turn %d: %d calls: %s (%.0fs)" % (turn, len(calls), ", ".join(
                n + ":" + str(a.get("path", a.get("query", "")))[:40] for n, a in calls), _time.time() - t1))
        else:
            calls = [(str(act.get("tool")), act.get("args") if isinstance(act.get("args"), dict) else {})]
        outs = [_to_ws(ws, tools, n, a, tools.run(n, a), turn) for n, a in calls]
        if any(n in WRITE_TOOLS for n, _a in calls):
            _mark_changes(ws, tools, calls, outs, turn)
        elif ws.marked and turn - ws.marked_turn >= 3:   # marks stay for up to 3 steps after the edit
            ws.marked = {}
        for (n, _a), o in zip(calls, outs):
            if n == "check" and isinstance(o, dict) and o.get("ok") is False:
                failed_checks += 1
                _record_try(pad, failed_checks, turn, tools.changed, o.get("report", ""))
                _open_refs(ws, tools, o.get("report", ""), turn)
        stats["checks"] += sum(1 for n, _a in calls if n == "check")
        if len(calls) == 1:
            n, a = calls[0]
            say("turn %d: %s %s%s (%.0fs)" % (turn, n, json.dumps({k: v for k, v in a.items() if k not in ("content", "old", "new")})[:80],
                                           " ERR " + outs[0]["error"][:60] if "error" in outs[0] else
                                           (" ok=%s" % outs[0].get("ok") if n == "check" else ""), _time.time() - t1))
        all_err = all(isinstance(o, dict) and "error" in o for o in outs)
        note = ""
        if all_err:
            stats["tool_errors"] += 1
            errors_in_row += 1
            if errors_in_row >= STUCK_ERRORS:
                return done("stuck", "stopped: %d failed steps in a row (last: %s)" % (
                    STUCK_ERRORS, outs[0].get("error", "")[:200]), turn)
            if errors_in_row >= 2:
                note += "\n<NOTE>%d failed steps in a row: change your approach.</NOTE>" % errors_in_row
        else:
            errors_in_row = 0
        progress = noted > 0
        for (n, a_), o in zip(calls, outs):
            if not isinstance(o, dict) or "error" in o:
                continue
            if n == "read_file":
                progress |= o.get("new_lines", 0) > 0
            elif n in WRITE_TOOLS or n == "check":
                progress = True
            else:   # grep, list_dir, query_html, web_search: a result not seen before
                key = json.dumps([n, o], sort_keys=True, default=str)
                progress |= key not in seen_results
                seen_results.add(key)
        stop, sn = stalled(progress)
        if stop:
            say("turn %d: %s" % (turn, stop))
            return done("stuck", stop, turn)
        note += sn
        hist.append({"turn": turn, "act": act, "calls": list(zip([n for n, _ in calls], [a for _, a in calls], outs)),
                     "err": None, "note": note})
    return done("max_turns", "no answer within %d turns" % max_turns, max_turns)

