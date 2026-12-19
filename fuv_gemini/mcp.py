"""The MCP server (stdio): tool schemas, background jobs, 2 job slots."""
import json, os, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import RUNS, DEFAULT_TURNS
from .auth import login_warning, renew_if_old, token
from .transport import ask
from .notes import notes_add, notes_lines, notes_list, notes_names, notes_remove
from .checks import check_specs
from .jobspec import FIELDS, job_spec
from .loop import agent


# ---------- MCP (stdio JSON-RPC) ----------
TOOL = {
    "name": "ask_fuv_gemini",
    "description": (
        "Ask FUV's Gemini Enterprise assistant (Gemini, on the user's Fulbright licence). "
        "It can ground on web search (web=true) and on FUV Outlook once the user has connected it. "
        "Use it to find FUV emails/info, or for a second opinion. Pass the returned session "
        "id to continue a conversation."),
    "inputSchema": {"type": "object", "properties": {
        "question": {"type": "string"},
        "session": {"type": "string", "description": "session id from an earlier answer, to continue"},
        "web": {"type": "boolean", "description": "also ground on web search"},
        "model": {"type": "string", "description": "optional: neon (default), hydrogen (fast), argon, flash, carbon (not meant for daily use: tell the user before picking it), or a full model id"},
    }, "required": ["question"]},
}
AGENT_TOOL = {
    "name": "gemini_agent",
    "description": (
        "START a job for Gemini 4 (user's FUV seat) and return a job id at once; get the outcome with "
        "gemini_agent_result. Jobs are slow (10-30 s per step, usually 3-15 min); at most 2 run at a time, "
        "more wait in a queue. Read-only by default (list_dir/read_file/grep; secrets/.git/db hidden). "
        "write=true: works in a throwaway git copy of the folder's repo (never the real files) and returns "
        "a diff; it cannot run code, so YOU must review the diff and run the tests in the copy before using it. "
        "web=true: adds web search for research; every claim comes with the urls Google matched to it, but "
        "check claims against the pages before relying on them (it mis-attributes). write and web can't be combined. "
        "Questions: a clear, self-contained task. Write jobs: a job spec instead of prose: goal (one line), "
        "done_when, and optionally items (1-5), brief_files (pinned every step), start_files, dont_touch; "
        "free text goes in task as context."),
    "inputSchema": {"type": "object", "properties": {
        "task": {"type": "string", "description": "a question, or for spec jobs free-text context (why, constraints, what was tried)"},
        "goal": {"type": "string", "description": FIELDS["goal"] + " (required for write)"},
        "items": {"type": "array", "items": {"type": "string"}, "description": FIELDS["items"]},
        "done_when": {"type": "string", "description": FIELDS["done_when"] + " (required for write)"},
        "brief_files": {"type": "array", "items": {"type": "string"}, "description": FIELDS["brief_files"]},
        "start_files": {"type": "array", "items": {"type": "string"}, "description": FIELDS["start_files"]},
        "dont_touch": {"type": "array", "items": {"type": "string"}, "description": FIELDS["dont_touch"]},
        "dir": {"type": "string", "description": "absolute path of the folder it works in (must be in a git repo for write)"},
        "write": {"type": "boolean", "description": "allow edits in a throwaway copy (default false)"},
        "web": {"type": "boolean", "description": "add web_search for research (default false)"},
        "model": {"type": "string", "description": "neon (default, careful), argon (faster), hydrogen, carbon (slow, not meant for daily use: tell the user before picking it)"},
        "max_turns": {"type": "integer", "description": "default 40"},
        "notes": {"type": "string", "description": "notes file name(s), comma-separated, max 3 (see gemini_notes), "
                  "shown to Gemini on every step; 'general' is always added if it exists. The result then has "
                  "suggested_notes; check them before adding."},
        "pack": {"type": "array", "items": {"type": "string"}, "description": "files or folders (inside dir) "
                 "opened WHOLE before turn 1, so Gemini never spends turns reading them. Leave it out and the whole "
                 "dir is opened when it fits (read jobs up to 900K chars, write jobs up to 750K), else Gemini reads "
                 "as it goes; [] turns that off. Over 900K it reads as it goes. A folder skips dot-dirs, "
                 "node_modules and files over 200K chars."},
        "preload": {"type": "array", "items": {"type": "string"}, "description": "up to 4 files Gemini will "
                    "certainly need, as 'path' or 'path:START-END' (relative to dir); given up front, saving read steps"},
        "checks": {"type": "array", "items": {"type": "object"}, "description": "write jobs only: fixed checks the "
                   "harness runs on the copy when Gemini asks and again at final (Gemini can't choose commands). "
                   "Page: {\"name\":\"page\",\"page\":\"/beta/x/\",\"root\":\"site/public\",\"widths\":[390,1280],"
                   "\"actions\":[{\"upload\":[\"#file\",\"repo/rel/file\"]},{\"click_center\":\"canvas\"},{\"click\":\"sel\"}]}: "
                   "browser on a local server of the copy only, network blocked; reports NEW errors, sideways scroll, "
                   "cut-off or newly wrapped text, low contrast and hidden controls vs before. "
                   "Optional \"probe\": JS async function body (<=2000 chars) returning {ok: bool, ...} to test page behaviour after actions. "
                   "Command: {\"name\":\"tests\",\"cmd\":[\"npm\",\"test\"],\"cwd\":\"cnc-cam\"}: needs the bubblewrap sandbox "
                   "(refused if it can't start)."},
    }, "required": ["dir"]},
}
NOTES_TOOL = {
    "name": "gemini_notes",
    "description": (
        "Memory between gemini_agent jobs. One short notes file per name (e.g. a project), shown to Gemini on "
        "every step of a job started with notes=<name>. Gemini only SUGGESTS notes (suggested_notes in a job "
        "result); add one here only after checking it is true, with file:line or url. Keep notes few and short "
        "(max 6000 chars per file): they are resent every step. Actions: list (all names), read (numbered), "
        "add (text), remove (number)."),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "read", "add", "remove"]},
        "name": {"type": "string", "description": "notes name: lowercase, digits, - or _"},
        "text": {"type": "string", "description": "for add: one checked fact"},
        "number": {"type": "integer", "description": "for remove: the note's number from read"},
    }, "required": ["action"]},
}


def notes_call(a):
    act, name = a.get("action"), a.get("name")
    if act == "list":
        ls = notes_list()
        return "\n".join("%s: %d notes" % x for x in ls) or "no notes yet"
    if not name:
        raise ValueError("name is required")
    if act == "add":
        notes_add(name, a.get("text", ""))
    elif act == "remove":
        notes_remove(name, a.get("number", 0))
    elif act != "read":
        raise ValueError("action must be list, read, add or remove")
    lines = notes_lines(name)
    return "\n".join("%d. %s" % (i, l) for i, l in enumerate(lines, 1)) or "notes '%s' is empty" % name
RESULT_TOOL = {
    "name": "gemini_agent_result",
    "description": ("Status or outcome of a gemini_agent job: queued / running (with the last step) / done "
                    "(answer, files read, and for write jobs the snapshot path and diff). Call it again later "
                    "while it is running; jobs take minutes."),
    "inputSchema": {"type": "object", "properties": {
        "job": {"type": "string", "description": "job id from gemini_agent"}}, "required": ["job"]},
}
_JOBS = {}
_SLOTS = None


def _job_file(jid):
    return os.path.join(RUNS, "job-%s.json" % jid)


def start_job(a):
    """Run an agent job in a background thread (max 2 at once); state goes to RUNS/job-<id>.json."""
    import threading
    global _SLOTS
    if _SLOTS is None:
        _SLOTS = threading.Semaphore(2)
    renew_if_old()   # near the ~12 h end: sign in again now, not mid-job
    token()  # fail now (after one automatic sign-in try), not mid-job, when not signed in
    check_specs(a.get("checks"))   # bad checks / no sandbox: fail now, not inside the job
    notes_names(a.get("notes"))
    spec = {k: a[k] for k in FIELDS if k != "context" and k in a} or None
    job_spec(spec, a.get("task"), bool(a.get("write")))   # missing goal/done_when: fail now with the fields to fill
    if len(a.get("preload") or []) + len((spec or {}).get("start_files") or []) > 4:
        raise ValueError("preload/start_files: at most 4 files")
    os.makedirs(RUNS, exist_ok=True)
    jid = _time.strftime("%H%M%S-") + _uuid.uuid4().hex[:4]
    st = {"job": jid, "status": "queued", "task": a.get("task") or a.get("goal"), "dir": a["dir"], "last_step": None,
          "login_warning": login_warning()}
    _JOBS[jid] = st
    json.dump(st, open(_job_file(jid), "w", encoding="utf-8"))

    def run():
        with _SLOTS:
            st["status"] = "running"
            try:
                r = agent(a.get("task"), a["dir"], a.get("model"), int(a.get("max_turns", DEFAULT_TURNS)),
                          progress=lambda s: st.update(last_step=s), write=bool(a.get("write")),
                          web=bool(a.get("web")), multi=True, notes=a.get("notes") or None,
                          checks=a.get("checks"), preload=a.get("preload"), spec=spec, pack=a["pack"] if "pack" in a else "auto")
                st.update(status="done", result=r)
            except Exception as e:
                st.update(status="done", result={"result": "error", "answer": "%s: %s" % (type(e).__name__, e)})
            json.dump(st, open(_job_file(jid), "w", encoding="utf-8"), indent=1)
    threading.Thread(target=run, daemon=True).start()
    return st


def job_status(jid):
    st = _JOBS.get(jid)
    if st is None and os.path.exists(_job_file(jid)):
        st = json.load(open(_job_file(jid), encoding="utf-8"))
        if st.get("status") != "done":
            st["status"] = "lost (the MCP server restarted while it ran; start it again)"
    return st


def mcp():
    def send(obj):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue  # notification
        if method == "initialize":
            res = {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "fuv-gemini", "version": "1.0"}}
        elif method == "tools/list":
            res = {"tools": [TOOL, AGENT_TOOL, RESULT_TOOL, NOTES_TOOL]}
        elif method == "tools/call":
            a = msg["params"].get("arguments", {})
            name = msg["params"].get("name")
            if name == "gemini_notes":
                try:
                    res = {"content": [{"type": "text", "text": notes_call(a)}]}
                except Exception as e:
                    res = {"content": [{"type": "text", "text": "Error: %s" % e}], "isError": True}
                send({"jsonrpc": "2.0", "id": mid, "result": res})
                continue
            if name in ("gemini_agent", "gemini_agent_result"):
                try:
                    if name == "gemini_agent":
                        if a.get("write") and a.get("web"):
                            raise ValueError("write and web can't be in one job; research first, then a write job")
                        st = start_job(a)
                        text = "Started job %s (%s). Check it with gemini_agent_result in a few minutes." % (
                            st["job"], "queued: 2 jobs already running" if st["status"] == "queued" else "running")
                        res = {"content": [{"type": "text", "text": text}]}
                    else:
                        st = job_status(str(a.get("job", "")))
                        if st is None:
                            raise ValueError("no such job")
                        res = {"content": [{"type": "text", "text": json.dumps(st, indent=1)}],
                               "isError": st["status"] == "done" and st["result"].get("result") not in ("final", "blocked")}
                except Exception as e:
                    res = {"content": [{"type": "text", "text": "Error: %s" % e}], "isError": True}
                send({"jsonrpc": "2.0", "id": mid, "result": res})
                continue
            try:
                out, sess = ask(a["question"], a.get("session"), bool(a.get("web")), a.get("model"))
                res = {"content": [{"type": "text", "text": out + "\n\n[session: %s]" % sess}]}
            except Exception as e:
                res = {"content": [{"type": "text", "text": "Error: %s" % e}], "isError": True}
        elif method == "ping":
            res = {}
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method"}})
            continue
        send({"jsonrpc": "2.0", "id": mid, "result": res})

