"""What Gemini can do inside a job. Each skill lives in skills/; this class holds the job state and routes calls."""
import json, os, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import DENY
from .skills import SKILLS


class _Tools:
    def __init__(self, root, write=False, web=False, model=None):
        self.web, self.model, self.sources, self.claim_urls = web, model, [], set()
        self.root = _Path(root).resolve()
        self.read = []
        self.write = write
        self.seen = set()      # files it has read (edits need a read first)
        self.changed = []
        self.changes = 0       # successful edits so far (loop detection + "checked since the last edit?")
        self.last_change = {}  # path -> turn of its last edit (older reads of it are stale)
        self.turn = 0
        self.checker = None    # _Checker when the caller gave checks
        self.check_calls = 0

    def _path(self, rel):
        p = (self.root / str(rel or ".").lstrip("/")).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError("path is outside the project folder")
        r = p.relative_to(self.root).as_posix()
        if r != "." and DENY.search(r):
            raise ValueError("path is off-limits (secrets/data/vcs)")
        return p, r

    def run(self, name, a):
        try:
            fn, when = SKILLS.get(name, (None, None))
            if fn and when(self):
                return fn(self, a)
            usable = sorted(n for n, (_, w) in SKILLS.items() if w(self))
            return {"error": "unknown tool %r; use one of: %s" % (name, ", ".join(usable))}
        except Exception as e:
            return {"error": "%s: %s" % (type(e).__name__, e)}

