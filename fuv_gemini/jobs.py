"""Background agent jobs for the MCP server: start one, 2 at a time, and read its state later."""
import json, os, threading, time as _time, uuid as _uuid
from .config import DEFAULT_TURNS, RUNS
from .auth import login_warning, renew_if_old, token
from .notes import notes_names
from .checks import check_specs
from .jobspec import FIELDS, job_spec
from .loop import agent

_JOBS = {}
_SLOTS = threading.Semaphore(2)


def _job_file(jid):
    return os.path.join(RUNS, "job-%s.json" % jid)


def start_job(a):
    """Run an agent job in a background thread (max 2 at once); state goes to RUNS/job-<id>.json."""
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
