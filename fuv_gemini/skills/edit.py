"""write_file, append_file, edit_file: only in write=true jobs, only inside the snapshot copy."""
from ..config import MAX_WRITE_LINES
from ..jobspec import touch_refused
from . import skill


def _write(job, name, a):
    p, r = job._path(a.get("path"))
    g = touch_refused(r, getattr(job, "dont_touch", None))
    if g:
        return {"error": "%s is in the job's don't-touch list (%s); leave it as it is" % (r, g)}
    if any(x in str(v) for v in a.values() for x in ("[email]",)):
        return {"error": "your text contains [email] (a redaction marker). Leave lines with emails alone."}
    if name == "write_file":
        content = str(a.get("content", ""))
        if p.exists() and len(open(p, encoding="utf-8", errors="replace").read().splitlines()) > MAX_WRITE_LINES:
            return {"error": "file exists and is long; use edit_file for changes"}
        if content.count("\n") > MAX_WRITE_LINES:
            return {"error": "too long; write at most %d lines, then append_file the rest" % MAX_WRITE_LINES}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        job.seen.add(r)
    elif name == "append_file":
        content = str(a.get("content", ""))
        if not p.exists():
            return {"error": "no such file; write_file it first"}
        if content.count("\n") > MAX_WRITE_LINES:
            return {"error": "too long; append at most %d lines per call" % MAX_WRITE_LINES}
        with open(p, "a", encoding="utf-8") as f:
            f.write(content)
    else:
        old, new = str(a.get("old", "")), str(a.get("new", ""))
        if not p.exists():
            return {"error": "no such file"}
        if r not in job.seen:
            return {"error": "read_file this part of %s first, then edit" % r}
        if not old:
            return {"error": "old is empty; give the exact text to replace"}
        if max(old.count("\n"), new.count("\n")) > MAX_WRITE_LINES:
            return {"error": "edit too big; split it into smaller edits"}
        text = p.read_text(encoding="utf-8", errors="replace")
        n = text.count(old)
        if n != 1:
            return {"error": "old text found %d times (need exactly 1). read_file again and copy it exactly, "
                    "with more surrounding lines if it repeats" % n}
        p.write_text(text.replace(old, new, 1), encoding="utf-8")
    if r not in job.changed:
        job.changed.append(r)
    job.changes += 1
    job.last_change[r] = job.turn
    return {"ok": True, "path": r, "lines_now": len(p.read_text(encoding="utf-8", errors="replace").splitlines())}


@skill("write_file", when=lambda job: job.write)
def write_file(job, a):
    return _write(job, "write_file", a)


@skill("append_file", when=lambda job: job.write)
def append_file(job, a):
    return _write(job, "append_file", a)


@skill("edit_file", when=lambda job: job.write)
def edit_file(job, a):
    return _write(job, "edit_file", a)
