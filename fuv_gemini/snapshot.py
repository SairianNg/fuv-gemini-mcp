"""Throwaway git copies that write jobs edit (never the real checkout)."""
import json, os, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import DENY, SNAPS


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=fuv-gemini", "-c", "user.email=agent@localhost"]
                          + list(a), capture_output=True, text=True, check=True).stdout


def snapshot(repo, rid):
    """Throwaway copy of `repo`: a local clone of HEAD (remote removed) + the uncommitted files,
    minus secrets/data, then a baseline commit. Returns the snapshot path."""
    import shutil
    repo = _Path(_git(repo, "rev-parse", "--show-toplevel").strip())
    snap = _Path(SNAPS) / rid
    snap.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--local", str(repo), str(snap)], check=True, capture_output=True)
    _git(snap, "remote", "remove", "origin")
    raw = _git(repo, "status", "--porcelain", "-z", "-uall").split("\0")
    i = 0
    while i < len(raw):
        e = raw[i]; i += 1
        if len(e) < 4:
            continue
        code, path = e[:2], e[3:]
        if code[0] in "RC":
            i += 1        # skip the rename source
        if DENY.search(path) or path.startswith("accounts/"):
            continue
        src, dst = repo / path, snap / path
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        elif not src.exists() and dst.exists():
            dst.unlink()
    _git(snap, "add", "-A")
    _git(snap, "commit", "-q", "--allow-empty", "-m", "baseline: live checkout incl. uncommitted files")
    return snap


def snap_diff(snap):
    _git(snap, "add", "-A")
    return _git(snap, "diff", "--cached", "--stat"), _git(snap, "diff", "--cached")


def snap_clean(which):
    import shutil
    names = os.listdir(SNAPS) if which == "--all" and os.path.isdir(SNAPS) else [which]
    for n in names:
        d = _Path(SNAPS) / os.path.basename(n)
        if d.is_dir():
            shutil.rmtree(d)
            print("removed", d)

