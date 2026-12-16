"""Caller-defined checks: page checks (Node + Playwright) and sandboxed commands."""
import json, os, shlex, subprocess, sys, urllib.error, urllib.request
import re as _re, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import NODE, PW_MODULES
from .transport import _red
from . import config


SANDBOX_MSG = ("command checks need the bubblewrap sandbox, and AppArmor blocks it on this machine "
               "(one-time admin step needed); page checks still work")
_SANDBOX = None


def _sandbox_ok():
    global _SANDBOX
    if _SANDBOX is None:
        try:
            _SANDBOX = subprocess.run(["bwrap", "--unshare-all", "--die-with-parent", "--ro-bind", "/", "/",
                                       "--dev", "/dev", "--proc", "/proc", "true"],
                                      capture_output=True, timeout=10).returncode == 0
        except Exception:
            _SANDBOX = False
    return _SANDBOX


def check_specs(checks):
    """Validate the caller's checks; returns a list of dicts. Raises ValueError on bad input."""
    if isinstance(checks, str):
        checks = json.loads(checks)
    out, names, roots = [], set(), set()
    for i, c in enumerate(checks or []):
        if not isinstance(c, dict):
            raise ValueError("each check is an object with page or cmd")
        c = dict(c)
        c.setdefault("name", "check%d" % (i + 1))
        if not _re.fullmatch(r"[a-z0-9_-]{1,30}", str(c["name"])) or c["name"] in names:
            raise ValueError("check names: unique, lowercase letters, digits, - or _")
        names.add(c["name"])
        if "sandbox" in c:
            raise ValueError("sandbox can only be turned off by the student with /run or --run")
        if "page" in c and "cmd" in c:
            raise ValueError("a check is either page or cmd, not both")
        if "page" in c:
            c["root"] = _Path(str(c.get("root", "site/public")).strip("/") or ".").as_posix()
            if ".." in _Path(c["root"]).parts:
                raise ValueError("root must be inside the project")
            if roots and c["root"] not in roots:
                raise ValueError("all page checks must use the same root")
            roots.add(c["root"])
            acts = []
            for a in c.get("actions", []):
                if not isinstance(a, dict) or not set(a) <= {"upload", "click", "click_center", "wait"}:
                    raise ValueError("actions: upload, click, click_center or wait")
                if "upload" in a:
                    a = dict(a, upload=[str(a["upload"][0]), str(a["upload"][1]).lstrip("/")])
                acts.append(a)
            c["actions"] = acts
            if not str(c["page"]).startswith("/") or not str(c.get("baseline_page", "/")).startswith("/"):
                raise ValueError("page (and baseline_page) is a url path such as /beta/cnc/")
            if "probe" in c:
                if not isinstance(c["probe"], str) or not c["probe"].strip() or len(c["probe"]) > 2000:
                    raise ValueError("probe must be a non-empty string of at most 2000 chars")
            if "look" in c and not isinstance(c["look"], bool):
                raise ValueError("look is true or false")
            if "timeout_s" in c and not (isinstance(c["timeout_s"], (int, float)) and 5 <= c["timeout_s"] <= 90):
                raise ValueError("timeout_s is seconds for page load and probe, 5 to 90")
        elif "cmd" in c:
            if "probe" in c:
                raise ValueError("probe is only supported on page checks")
            if not (isinstance(c["cmd"], list) and c["cmd"] and all(isinstance(x, str) for x in c["cmd"])):
                raise ValueError("cmd is a list of strings, e.g. [\"npm\", \"test\"]")
            if "timeout" in c:
                t = c["timeout"]
                if not (isinstance(t, int) and not isinstance(t, bool) and 5 <= t <= 600):
                    raise ValueError("timeout must be an int between 5 and 600 seconds")
            if not _sandbox_ok():
                raise ValueError(SANDBOX_MSG)
        else:
            raise ValueError("a check needs page or cmd")
        out.append(c)
    return out


def split_cmd(cmd):
    """Split a shell-style command string into argv; strip surrounding quotes on Windows."""
    parts = shlex.split(cmd, posix=(os.name != "nt"))
    if os.name == "nt":
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]
    return parts


def run_check(cmd):
    """Build an unsandboxed cmd check spec for a user-confirmed command string."""
    return {"name": "run", "cmd": split_cmd(cmd), "sandbox": False, "timeout": 60}


def _trim(text, head=30, tail=40, cap=3500):
    """Keep the first `head` lines and last `tail` lines, then cap total characters keeping the start."""
    lines = text.splitlines()
    if len(lines) > head + tail:
        cut = len(lines) - head - tail
        lines = lines[:head] + ["... (%d lines cut) ..." % cut] + lines[-tail:]
    return "\n".join(lines)[:cap]


def _inside(base, rel):
    p = (_Path(base) / str(rel).lstrip("/")).resolve()
    if p != _Path(base).resolve() and _Path(base).resolve() not in p.parents:
        raise ValueError("path outside the project: %s" % rel)
    return p


def _page_facts(top, specs):
    """Run check-page.js for the page checks against repo copy `top`; returns its JSON list."""
    import tempfile
    pages = []
    root = None
    for c in specs:
        r = _inside(top, c.get("root", "site/public"))
        if root not in (None, r):
            raise ValueError("all page checks must use the same root")
        root = r
        acts = []
        for a in c.get("actions", []):
            a = dict(a)
            if "upload" in a:
                a["upload"] = [a["upload"][0], str(_inside(top, a["upload"][1]))]
            acts.append(a)
        entry = {"name": c["name"], "path": c["page"], "widths": c.get("widths", [390, 1280]), "actions": acts}
        if "probe" in c:
            entry["probe"] = c["probe"]
        if "timeout_s" in c:
            entry["timeout_s"] = c["timeout_s"]
        if "look" in c:
            entry["look"] = c["look"]
        pages.append(entry)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as f:
        json.dump({"root": str(root), "pages": pages}, f)
    try:
        slow = sum(2 * p.get("timeout_s", 0) * len(p["widths"]) for p in pages)   # load + probe per width
        r = subprocess.run([NODE, config.CHECK_PAGE, f.name], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240 + slow,
                           cwd=tempfile.gettempdir(), env=dict(os.environ, NODE_PATH=PW_MODULES))
    finally:
        os.unlink(f.name)
    if r.returncode != 0:
        raise RuntimeError("page check crashed: " + (r.stderr or r.stdout)[-400:])
    return json.loads(r.stdout)


def _look_text(p, before=None):
    """The picture measurements as a few lines for a model that can't see images. Never a failure."""
    k = p["look"]
    if "error" in k:
        return "%s picture (%dpx): could not be measured: %s" % (p["path"], p["width"], k["error"])
    def was(key, unit):
        old = (before or {}).get(key)
        return "" if old is None or old == k[key] else " (was %s%s before your edits)" % (old, unit)
    edge = "no strong edges" if k["edge_px"] is None else "edges typically %spx wide%s, softest tenth %spx or more" % (
        k["edge_px"], was("edge_px", "px"), k["edge_px_soft"])
    return ("%s picture of the %s (%dpx): %s; %s%% of it is empty%s, %s%% along its border%s; "
            "%s%% of pixels changed in about 1 s%s; colours %s\n"
            "  map (main colour per tile, lowercase = empty tile):\n  %s" % (
                p["path"], k["of"], p["width"], edge, k["empty"], was("empty", "%"), k["rim_empty"],
                was("rim_empty", "%"), k["moved"], was("moved", "%"),
                ", ".join("%s=%s %d%%" % tuple(c) for c in k["colours"]), "\n  ".join(k["map"])))


def _page_diff(base, cur):
    """Problems in `cur` that `base` (same page, same width) did not have, plus probe info lines."""
    def k(x):
        return x.rsplit(" (", 1)[0]
    bmap = {(p["name"], p["width"]): p for p in base}
    out, info = [], []
    for p in cur:
        b = bmap.get((p["name"], p["width"]), {})
        at = "%s @%dpx: " % (p["path"], p["width"])
        if p.get("fatal"):
            out.append(at + "page did not load or an action failed: " + p["fatal"])
            continue
        if b.get("fatal") or not b:   # nothing to compare with: say so instead of calling old problems new
            at += "(no before-edit result to compare, so this lists ALL problems) "
            b = {}
        out += [at + e for e in p.get("errors", []) if e not in b.get("errors", [])]
        if p.get("overflow") and not b.get("overflow"):
            out.append(at + "page now scrolls sideways (content %dpx wide)" % p["overflow"])
        bc = {k(x) for x in b.get("clipped", [])}
        out += [at + "text cut off: " + x for x in p.get("clipped", []) if k(x) not in bc]
        bl = b.get("lines", {})
        out += [at + "%s now wraps to %d lines (was %d)" % (key, n, bl[key])
                for key, n in p.get("lines", {}).items() if key in bl and n > bl[key]]
        bw = {k(x) for x in b.get("low", [])}
        out += [at + "hard to read: " + x for x in p.get("low", []) if k(x) not in bw]
        gone = [v for v in b.get("visible", []) if v not in set(p.get("visible", []))]
        out += [at + "control no longer visible: " + v for v in gone]
        if p.get("look"):
            info.append(_look_text(p, b.get("look")))
        pr = p.get("probe")
        if pr is not None:
            detail = pr["error"] if "error" in pr else pr.get("value", "")
            if pr.get("ok"):
                info.append("%s probe ok (%dpx): %s" % (p["path"], p["width"], detail))
            else:
                out.append("%s probe failed (%dpx): %s" % (p["path"], p["width"], detail))
    return out, info


class _Checker:
    def __init__(self, specs, snap, live_top):
        self.specs, self.snap, self.live_top = specs, _Path(snap), _Path(live_top)
        self.base_dir, self.base_facts = None, None
        self.last = None   # (changes, ok, report) of the last full run

    def _baseline(self, pages):
        if self.base_facts is None:
            import shutil, tarfile, io
            self.base_dir = _Path(str(self.snap) + "-base")
            if self.base_dir.exists():
                shutil.rmtree(self.base_dir)
            self.base_dir.mkdir(parents=True)
            want = sorted({c.get("root", "site/public") for c in pages} |
                          {a["upload"][1] for c in pages for a in c.get("actions", []) if "upload" in a})
            tar = subprocess.run(["git", "-C", str(self.snap), "archive", "HEAD", "--"] + want,
                                 capture_output=True, check=True).stdout
            def safe(m, path):   # skip links that point outside (absolute signposts etc.) instead of failing
                try:
                    return tarfile.data_filter(m, path)
                except tarfile.FilterError:
                    return None
            tarfile.open(fileobj=io.BytesIO(tar)).extractall(self.base_dir, filter=safe)
            # "baseline_page": compare with another page before the edits (a new themed copy vs the original)
            bp = [{k: v for k, v in dict(c, page=c.get("baseline_page", c["page"])).items() if k != "probe"}
                  for c in pages]
            facts = _page_facts(self.base_dir, bp)
            self.base_facts = facts   # matched to the current run by check name
        return self.base_facts

    def cleanup(self):
        import shutil
        if self.base_dir:
            shutil.rmtree(self.base_dir, ignore_errors=True)

    def _cmd(self, c):
        import shutil, tempfile
        cwd = _inside(self.snap, c.get("cwd", "."))
        work = _Path(tempfile.mkdtemp(prefix="fuv-check-"))
        try:
            shutil.copytree(cwd, work / "w", symlinks=True,
                            ignore=shutil.ignore_patterns(".git", "node_modules"))
            if c.get("sandbox") is False:
                timeout = int(c.get("timeout", 60))
                cmd = list(c["cmd"])
                if os.name == "nt":
                    cmd[0] = shutil.which(cmd[0]) or cmd[0]
                try:
                    r = subprocess.run(cmd, cwd=str(work / "w"), capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=timeout,
                                       env=dict(os.environ, CI="1", PYTHONDONTWRITEBYTECODE="1"),
                                       stdin=subprocess.DEVNULL)
                    text, ok = (r.stdout + r.stderr), r.returncode == 0
                    return ok, "exit %d\n%s" % (r.returncode, _trim(_red(text)))
                except subprocess.TimeoutExpired:
                    return False, "timed out after %ss (a program waiting for input or a server never ends; use a command that exits)" % timeout
                except FileNotFoundError:
                    return False, "command not found: %s" % c["cmd"][0]
            home = os.path.realpath(os.path.expanduser("~"))
            args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
                    "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                    "--tmpfs", "/tmp", "--tmpfs", home]
            node_dir = os.path.dirname(os.path.dirname(os.path.realpath(NODE)))
            if (os.path.isfile(os.path.realpath(NODE)) and node_dir.startswith(home + os.sep)
                    and len(_Path(node_dir).relative_to(home).parts) >= 2):   # never re-expose / or all of home
                args += ["--ro-bind", node_dir, node_dir]
            args += ["--bind", str(work / "w"), str(cwd)]
            nm = self.live_top / cwd.relative_to(self.snap) / "node_modules"
            if nm.is_dir():
                args += ["--ro-bind", str(nm), str(cwd / "node_modules")]
            args += ["--setenv", "HOME", "/tmp", "--setenv", "CI", "1",
                     "--setenv", "PATH", os.path.dirname(NODE) + ":/usr/bin:/bin", "--chdir", str(cwd)]
            try:
                r = subprocess.run(args + c["cmd"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=int(c.get("timeout", 120)))
                text, ok = (r.stdout + r.stderr), r.returncode == 0
                return ok, "exit %d\n%s" % (r.returncode, _trim(_red(text)))
            except subprocess.TimeoutExpired:
                return False, "timed out after %ss" % c.get("timeout", 120)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def run(self, name=None, changes=0):
        specs = [c for c in self.specs if name in (None, "", c["name"])]
        if not specs:
            return {"error": "no check named %r; checks: %s" % (name, ", ".join(c["name"] for c in self.specs))}
        parts, ok, pictures = [], True, []
        try:
            pages = [c for c in specs if "page" in c]
            if pages:
                base = self._baseline([c for c in self.specs if "page" in c])
                new, info = _page_diff(base, _page_facts(self.snap, pages))
                ok = ok and not new
                head = ("OK, no new problems" if not new else
                        "%d NEW problem(s):\n- " % len(new) + "\n- ".join(new[:25]))
                pictures = [x for x in info if " picture of the " in x or " picture (" in x]
                info = [x for x in info if x not in pictures]
                if info:
                    head += "\n" + "\n".join(info[:25])
                parts.append("page checks: " + head)
            for c in specs:
                if "cmd" in c:
                    cok, text = self._cmd(c)
                    ok = ok and cok
                    parts.append("%s: %s\n%s" % (c["name"], "PASS" if cok else "FAIL", text))
        except Exception as e:
            return {"error": "check could not run: %s: %s" % (type(e).__name__, str(e)[:300])}
        report = "\n".join(parts)[:4000]
        for x in pictures:   # last, and only whole: they must never push a failure out of the report
            if len(report) + len(x) < 6000:
                report += "\n" + x
        if len(specs) == len(self.specs):   # every check ran
            self.last = (changes, ok, report)
        return {"ok": ok, "report": report}

