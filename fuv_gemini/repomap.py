"""Static structural repo map for opt-in OpenCode orientation (issue #37).

Builds a compact, untrusted-data-safe <REPO_MAP> block of relative paths, line counts,
and top-level symbol line numbers for a git repository. Zero Gemini requests, in-memory
(mtime_ns, size) cache, strict config.DENY and symlink checks, and a 50 ms time cutoff.
"""
import ast, os, re, tempfile, threading, time
from pathlib import Path
from . import config
from .parse import _red

_EXTRA_SKIP_DIRS = frozenset({
    "node_modules", "__pycache__", "pb_data", "dist", "build",
    "target", ".next", "vendor", "coverage",
})
_PY_EXT = frozenset({".py"})
_JS_EXT = frozenset({".js", ".mjs", ".ts", ".tsx"})
_CODE_EXT = _PY_EXT | _JS_EXT
_TEXT_EXT = frozenset(config.PACK_EXT) | _CODE_EXT
_ENTRYPOINTS = frozenset({
    "readme.md", "claude.md", "agents.md", "spec.md", "package.json", "pyproject.toml",
    "cargo.toml", "go.mod", "makefile", "main.py", "app.py", "cli.py", "serve.py",
    "server.py", "__init__.py", "index.ts", "index.tsx", "index.js", "main.ts", "main.js",
})

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CTRL_OR_TAG = re.compile(r"[\x00-\x1f\x7f<>]+")
_JS_SYMBOL_RES = (
    re.compile(r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"^(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_][A-Za-z0-9_]*)\s*=>"),
    re.compile(r"^(?:export\s+)?(?:interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)\b"),
)
_ENV_DIR = re.compile(r"^\s*(?:Working directory|Workspace root folder):\s*(.+?)\s*$", re.M)
_ENV_GIT = re.compile(r"^\s*Is directory a git repo:\s*(yes|true)\s*$", re.M | re.I)
_CWD_CHANGE = re.compile(r"The working directory has been changed to ([^\n]+?)\.?(?:\n|$)")
_ABS_WIN = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]:[/\\][^\s\"'`<>|),;]+)")
_ABS_POSIX = re.compile(r"(?<![A-Za-z0-9_./])(/(?:Users|home|opt|var|etc|srv|mnt|tmp)/[^\s\"'`<>|),;]+)")

_CACHE_LOCK = threading.Lock()
_FILE_CACHE = {}   # (root_str, rel) -> (mtime_ns, size, n_lines, tuple((name, lineno), ...))
_CACHE_MAX = 2000
_MAX_IDENT_LEN = 40
_MAX_SYMS_PER_FILE = 12


def map_enabled(flag=None):
    """Return True when opt-in repo mapping is enabled via flag or FUV_GEMINI_MAP."""
    if flag is not None:
        return bool(flag)
    return os.environ.get("FUV_GEMINI_MAP", "").strip().lower() in ("1", "true", "yes", "on")


def _clean_text(text):
    return _CTRL_OR_TAG.sub("", str(text or "")).strip()


def _clean_ident(name):
    if not isinstance(name, str) or len(name) > _MAX_IDENT_LEN:
        return None
    return name if _IDENT.match(name) else None


def _safe_root(folder, require_git=True):
    """Resolve and validate a repository root, or return None if refused."""
    if not folder:
        return None
    try:
        p = Path(folder).expanduser()
        if not p.exists() or not p.is_dir():
            return None
        resolved = p.resolve()
    except OSError:
        return None
    if resolved == resolved.parent:
        return None
    try:
        if resolved == Path.home().resolve():
            return None
    except (OSError, RuntimeError):
        pass
    try:
        if resolved == Path(tempfile.gettempdir()).resolve():
            return None
    except OSError:
        pass
    if require_git and not (resolved / ".git").exists():
        return None
    return resolved


def _extract_py_symbols(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, TypeError):
        return ()
    out = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            name = _clean_ident(node.name)
            if name:
                out.append((name, int(getattr(node, "lineno", 0) or 0)))
    return tuple(out)


def _extract_js_symbols(lines):
    out = []
    for lineno, line in enumerate(lines, 1):
        if not line or line[0].isspace():
            continue
        for rx in _JS_SYMBOL_RES:
            m = rx.match(line)
            if m:
                name = _clean_ident(m.group(1))
                if name:
                    out.append((name, lineno))
                break
    return tuple(out)


def _inspect_file(root_str, rel, path, ext, max_bytes, st=None):
    """Read line count and top-level symbols for one file, using the in-memory (mtime_ns, size) cache."""
    try:
        if st is None:
            st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None, ()
    if st.st_size > max_bytes:
        return None, ()
    key = (root_str, rel)
    with _CACHE_LOCK:
        cached = _FILE_CACHE.get(key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2], cached[3]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None, ()
    lines = text.splitlines()
    n_lines = max(1, len(lines)) if text else 0
    if ext in _PY_EXT:
        syms = _extract_py_symbols(text)
    elif ext in _JS_EXT:
        syms = _extract_js_symbols(lines)
    else:
        syms = ()
    with _CACHE_LOCK:
        if len(_FILE_CACHE) >= _CACHE_MAX:
            _FILE_CACHE.clear()
        _FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, n_lines, syms)
    return n_lines, syms


def _rank_key(item):
    rel, _n_lines, syms = item
    depth = rel.count("/")
    base = rel.rsplit("/", 1)[-1].lower()
    is_entry = 0 if base in _ENTRYPOINTS else 1
    has_syms = 0 if syms else 1
    return (depth, is_entry, has_syms, rel.lower())


def _format_entry(rel, n_lines, syms):
    safe_rel = _clean_text(rel)
    if not safe_rel:
        return ""
    head = "%s (%dL)" % (safe_rel, n_lines) if n_lines is not None else safe_rel
    if not syms:
        return head
    shown = ["%s:%d" % (name, line) for name, line in syms[:_MAX_SYMS_PER_FILE]]
    if len(syms) > _MAX_SYMS_PER_FILE:
        shown.append("+%d" % (len(syms) - _MAX_SYMS_PER_FILE))
    return "%s: %s" % (head, ", ".join(shown))


def build_map(folder, *, max_chars=None, min_files=None, time_limit=None,
              scan_max=None, files_max=None, max_bytes=None, require_git=True):
    """Build a compact <REPO_MAP> string for a git repo, or '' if skipped/refused."""
    root = _safe_root(folder, require_git=require_git)
    if root is None:
        return ""
    max_chars = config.MAP_MAX_CHARS if max_chars is None else int(max_chars)
    min_files = config.MAP_MIN_FILES if min_files is None else int(min_files)
    time_limit = config.MAP_TIME_LIMIT if time_limit is None else float(time_limit)
    scan_max = config.MAP_SCAN_MAX if scan_max is None else int(scan_max)
    files_max = config.MAP_FILES_MAX if files_max is None else int(files_max)
    max_bytes = config.MAP_FILE_MAX_BYTES if max_bytes is None else int(max_bytes)

    t0 = time.monotonic()
    root_str = str(root)
    candidates = []
    scanned = 0
    timed_out = False
    stack = [(root_str, "")]

    while stack:
        if time_limit > 0 and (time.monotonic() - t0) > time_limit:
            timed_out = True
            break
        cur_dir, rel_prefix = stack.pop()
        try:
            it = sorted(os.scandir(cur_dir), key=lambda e: e.name)
        except OSError:
            continue
        subdirs = []
        for ent in it:
            name = ent.name
            try:
                if ent.is_symlink():
                    continue
                is_dir = ent.is_dir(follow_symlinks=False)
            except OSError:
                continue
            rel = (rel_prefix + "/" + name) if rel_prefix else name
            if is_dir:
                if name.startswith(".") or name in _EXTRA_SKIP_DIRS or config.DENY.search(rel):
                    continue
                subdirs.append((ent.path, rel))
            else:
                scanned += 1
                if scanned > scan_max or (time_limit > 0 and (time.monotonic() - t0) > time_limit):
                    timed_out = scanned <= scan_max
                    break
                if config.DENY.search(rel):
                    continue
                try:
                    st = ent.stat(follow_symlinks=False)
                except OSError:
                    continue
                candidates.append((rel, ent.path, os.path.splitext(name)[1].lower(), st))
        if scanned > scan_max or timed_out:
            break
        for sub in reversed(subdirs):
            stack.append(sub)

    if len(candidates) < min_files:
        return ""

    candidates.sort(key=lambda c: (
        0 if c[2] in _CODE_EXT else 1,
        c[0].count("/"),
        0 if c[0].rsplit("/", 1)[-1].lower() in _ENTRYPOINTS else 1,
        c[0].lower(),
    ))

    entries = []
    parsed = 0
    for rel, full_path, ext, st in candidates:
        if parsed < files_max and ext in _TEXT_EXT and not (time_limit > 0 and (time.monotonic() - t0) > time_limit):
            n_lines, syms = _inspect_file(root_str, rel, full_path, ext, max_bytes, st=st)
            parsed += 1
        else:
            n_lines, syms = None, ()
        entries.append((rel, n_lines, syms))

    entries.sort(key=_rank_key)
    root_label = _clean_text(root.name) or "repo"
    header = '<REPO_MAP root="%s">' % root_label
    footer = "</REPO_MAP>"
    overhead = len(header) + len(footer) + 2
    if max_chars <= overhead + 10:
        return ""

    lines = []
    used = overhead
    remaining = len(entries)
    for idx, (rel, n_lines, syms) in enumerate(entries):
        line = _format_entry(rel, n_lines, syms)
        if not line:
            remaining -= 1
            continue
        more = len(entries) - idx - 1
        reserve = len("... (+%d more files)\n" % (more + 1)) if more > 0 else 0
        if used + len(line) + 1 + reserve > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
        remaining -= 1

    if not lines:
        return ""
    if remaining > 0:
        tail = "... (+%d more files)" % remaining
        if used + len(tail) + 1 <= max_chars:
            lines.append(tail)
    body = "\n".join([header] + lines + [footer])
    return _red(body)


def _msg_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def extract_workspace(messages, header_folder=None):
    """Extract (workspace_dir, is_git_hint) from an explicit header or OpenCode's <env> block."""
    if isinstance(header_folder, str) and header_folder.strip():
        return header_folder.strip(), True
    ws_dir, is_git = None, False
    for m in messages or ():
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        text = _msg_text(m.get("content"))
        if role in ("system", "developer"):
            env_m = re.search(r"<env>(.*?)</env>", text, re.S)
            if env_m:
                block = env_m.group(1)
                dm = _ENV_DIR.search(block)
                if dm:
                    ws_dir = dm.group(1).strip()
                if _ENV_GIT.search(block):
                    is_git = True
        elif role == "user":
            for cm in _CWD_CHANGE.finditer(text):
                ws_dir = cm.group(1).strip()
                is_git = True
    return ws_dir, is_git


def targets_external_path(messages, workspace_dir):
    """Return True if the latest user message explicitly references an absolute path outside workspace_dir."""
    if not workspace_dir:
        return False
    try:
        root = Path(workspace_dir).expanduser().resolve()
    except OSError:
        return False
    recent = []
    for m in reversed(messages or ()):
        if not isinstance(m, dict):
            continue
        if m.get("role") == "assistant":
            break
        if m.get("role") == "user":
            recent.append(_msg_text(m.get("content")))
    if not recent:
        return False
    blob = "\n".join(recent)
    found = _ABS_WIN.findall(blob) + _ABS_POSIX.findall(blob)
    for raw in found:
        cleaned = raw.rstrip(".,:;!?)")
        try:
            cand = Path(cleaned).resolve()
        except OSError:
            continue
        if cand != root and root not in cand.parents:
            return True
    return False
