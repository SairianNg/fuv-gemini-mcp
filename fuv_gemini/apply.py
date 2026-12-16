"""Apply a write job's unified diff to the real git checkout using git apply."""
import subprocess


def diff_of(snapshot_path):
    """Return the snapshot's diff against its baseline commit (HEAD)."""
    p = subprocess.run(["git", "-C", str(snapshot_path), "diff", "HEAD"],
                       capture_output=True, text=True, encoding="utf-8", errors="surrogateescape", check=True)
    return p.stdout


def apply_diff(folder, diff):
    """Check and apply a unified diff to the real git checkout containing `folder`."""
    if not diff or not diff.strip():
        return False, "nothing to apply"
    top_p = subprocess.run(["git", "-C", str(folder), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    if top_p.returncode != 0:
        err = "\n".join((top_p.stderr or "").strip().splitlines()[:3])
        return False, "could not apply: %s" % (err or "not a git repository")
    top = top_p.stdout.strip()
    # bytes, not text: on Windows text-mode stdin turns \n into \r\n and every hunk then fails to match
    data = diff.encode("utf-8", "surrogateescape")
    chk = subprocess.run(["git", "apply", "--check"], input=data, cwd=top, capture_output=True)
    if chk.returncode != 0:
        err = "\n".join((chk.stderr or b"").decode("utf-8", "replace").strip().splitlines()[:3])
        return False, ("could not apply: %s. Your real files changed since the job started; "
                       "nothing was applied." % err)
    res = subprocess.run(["git", "apply"], input=data, cwd=top, capture_output=True)
    if res.returncode != 0:
        err = "\n".join((res.stderr or b"").decode("utf-8", "replace").strip().splitlines()[:3])
        return False, ("could not apply: %s. Your real files changed since the job started; "
                       "nothing was applied." % err)
    n = sum(1 for line in diff.splitlines() if line.startswith("diff --git"))
    return True, "applied: %d files" % n
