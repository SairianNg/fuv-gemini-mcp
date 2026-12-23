"""Throwaway git copies that write jobs edit (never the real checkout)."""
import json, os, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import DENY, SNAPS


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=fuv-gemini", "-c", "user.email=agent@localhost"]
                          + list(a), capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout


def repo_root(repo):
    """The git project `repo` is in, or a message a person can act on."""
    try:
        return _Path(_git(repo, "rev-parse", "--show-toplevel").strip())
    except subprocess.CalledProcessError as e:
        if "not a git repository" not in (e.stderr or ""):
            raise RuntimeError("git can't read %s: %s" % (repo, " ".join((e.stderr or "").split())[:300]))
        raise ValueError("write jobs need a folder that uses git (to make a safe copy and show what changed), "
                         "and %s doesn't. Open that folder and run: git init" % _Path(repo).resolve())


def snapshot(repo, rid):
    """Throwaway copy of `repo`: a local clone of HEAD (remote removed) + the uncommitted files,
    minus secrets/data, then a baseline commit. Returns the snapshot path."""
    import shutil
    repo = repo_root(repo)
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


def snap_list():
    """Sorted names of existing throwaway copies in SNAPS."""
    root = _Path(SNAPS)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir())


def snap_path(snap_id, allow_abs=False):
    """Resolve a snapshot id to its directory inside SNAPS, or None if invalid or missing.

    Never accepts '.', '..' or anything outside SNAPS."""
    if not snap_id or snap_id in (".", ".."):
        return None
    root = _Path(SNAPS)
    if not root.is_dir():
        return None
    root_res = root.resolve()
    if os.path.isabs(snap_id):
        if not allow_abs:
            return None
        cand = _Path(snap_id)
    else:
        if "/" in snap_id or "\\" in snap_id or os.path.basename(snap_id) != snap_id:
            return None
        cand = root / snap_id
    try:
        res = cand.resolve()
    except (OSError, RuntimeError):
        return None
    if res.parent != root_res or not res.is_dir():
        return None
    return res


def _rmtree(d):
    if os.name == "nt":   # git's object files are read-only, and Windows won't delete those
        for top, _, files in os.walk(d):
            for f in files:
                os.chmod(os.path.join(top, f), 0o600)
    _shutil.rmtree(d)


def snap_clean(which):
    if which == "--all":
        names = snap_list()
        if not names:
            print("no saved copies")
            return True
        for n in names:
            d = snap_path(n)
            if d:
                _rmtree(d)
                print("removed", d)
        return True
    d = snap_path(which)
    if not d:
        return False
    _rmtree(d)
    print("removed", d)
    return True

