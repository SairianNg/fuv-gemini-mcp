"""Reading the project: list_dir, read_file, grep. Always on."""
import re as _re
from pathlib import Path as _Path
from ..config import DENY, MAX_LINES, MAX_OUT
from ..transport import _red
from . import skill


@skill("list_dir")
def list_dir(job, a):
    p, r = job._path(a.get("path", "."))
    items = []
    for x in sorted(p.iterdir()):
        rel = x.relative_to(job.root).as_posix()
        if DENY.search(rel):
            continue
        items.append(x.name + "/" if x.is_dir() else "%s (%d lines)" % (
            x.name, sum(1 for _ in open(x, encoding="utf-8", errors="replace")) if x.stat().st_size < 2e6 else -1))
    return {"path": r, "entries": items[:200], "more": max(0, len(items) - 200)}


@skill("read_file")
def read_file(job, a):
    p, r = job._path(a.get("path"))
    start = max(1, int(a.get("start", 1)))
    n = min(MAX_LINES, max(1, int(a.get("lines", MAX_LINES))))
    lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
    chunk = lines[start - 1:start - 1 + n]
    job.read.append("%s:%d-%d" % (r, start, start + len(chunk) - 1))
    job.seen.add(r)
    body = "\n".join("%d|%s" % (start + i, l) for i, l in enumerate(chunk))
    return {"path": r, "start": start, "end": start + len(chunk) - 1, "total_lines": len(lines),
            "text": _red(body)[:MAX_OUT]}


@skill("grep")
def grep(job, a):
    p, r = job._path(a.get("path", "."))
    rx = _re.compile(str(a.get("pattern", "")))
    glob = a.get("glob") or "*"
    files = [p] if p.is_file() else sorted(f for f in p.rglob(glob) if f.is_file())
    hits = []
    for f in files:
        rel = f.relative_to(job.root).as_posix()
        if DENY.search(rel) or f.stat().st_size > 2e6:
            continue
        for i, line in enumerate(open(f, encoding="utf-8", errors="replace"), 1):
            if rx.search(line):
                hits.append("%s:%d: %s" % (rel, i, _red(line.strip())[:200]))
                if len(hits) >= 40:
                    return {"matches": hits, "truncated": True}
    return {"matches": hits, "truncated": False}
