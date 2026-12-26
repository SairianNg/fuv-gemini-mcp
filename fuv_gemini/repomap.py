"""Static structural repo map for opt-in OpenCode orientation (issue #37).

Builds a compact, untrusted-data-safe <REPO_MAP> block of relative paths, line counts,
and top-level symbol line numbers for a git repository. Zero Gemini requests, in-memory
(mtime_ns, size) cache, strict config.DENY and link checks, and a 250 ms time cutoff.
"""
import ast, os, re, stat, tempfile, threading, time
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
_SOURCE_EXT = _CODE_EXT | frozenset({
    ".cjs", ".jsx", ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp",
    ".java", ".kt", ".cs", ".rb", ".php", ".swift", ".scala",
    ".sh", ".bash", ".ps1", ".sql", ".css", ".scss", ".html", ".vue", ".svelte",
})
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
_ENV_WORKSPACE = re.compile(r"^\s*Workspace root folder:\s*(.+?)\s*$", re.M)
_ENV_WORKDIR = re.compile(r"^\s*Working directory:\s*(.+?)\s*$", re.M)
_ENV_GIT = re.compile(r"^\s*Is directory a git repo:\s*(yes|true)\s*$", re.M | re.I)
_CWD_CHANGE = re.compile(r"^The working directory has been changed to ([^\n]+?)\.(?:\n<system-update>|\s*$)")
_AUTO_USER_PREFIX = ("<background-result", "<system-update>", "<conversation-checkpoint>", "The working directory has been changed to ")
_ABS_WIN = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]:[/\\][^\s\"'`<>|),;]+)")
_ABS_POSIX = re.compile(r"(?<![A-Za-z0-9_.:/])(/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+)")

_CACHE_LOCK = threading.Lock()
_FILE_CACHE = {}   # (root_str, rel) -> (mtime_ns, size, n_lines, tuple((name, lineno), ...))
_CACHE_MAX = 2000
_MAX_IDENT_LEN = 40
_MAX_SYMS_PER_FILE = 6
_NON_CODE_DIR_LIMIT = 2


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


def _blocked_roots():
    blocked = set()
    try:
        blocked.add(Path.home().resolve())
    except (OSError, RuntimeError):
        pass
    try:
        blocked.add(Path(tempfile.gettempdir()).resolve())
    except OSError:
        pass
    return blocked


def _safe_root(folder, require_git=True):
    """Resolve and validate a repository root (walking up to .git if inside a subdir), or return None if refused."""
    if not folder:
        return None
    try:
        p = Path(folder).expanduser()
        if not p.exists() or not p.is_dir():
            return None
        resolved = p.resolve()
    except OSError:
        return None
    blocked = _blocked_roots()
    if resolved == resolved.parent or resolved in blocked:
        return None
    if not require_git:
        return resolved
    cur = resolved
    while cur != cur.parent and cur not in blocked:
        if (cur / ".git").exists():
            return cur
        cur = cur.parent
    return None


def _is_link_or_reparse(ent):
    """Return True for symlinks, Windows NTFS junctions, or reparse points."""
    try:
        if ent.is_symlink():
            return True
        is_junc = getattr(ent, "is_junction", None)
        if callable(is_junc) and is_junc():
            return True
        if os.name == "nt":
            st = ent.stat(follow_symlinks=False)
            if getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                return True
    except OSError:
        return True
    return False


def _extract_py_symbols(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, TypeError, RecursionError):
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


def _read_regular_bounded(path, max_bytes):
    """Open a regular file without following symlinks and read at most max_bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > max_bytes:
            os.close(fd)
            return None
        with os.fdopen(fd, "rb") as f:
            raw = f.read(max_bytes + 1)
    except OSError:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    if len(raw) > max_bytes:
        return None
    return raw.decode("utf-8", errors="replace")


def _inspect_file(root_str, rel, path, ext, max_bytes, st=None):
    """Read line count and top-level symbols for one file, using the in-memory (mtime_ns, size) cache."""
    try:
        if st is None:
            st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None, ()
    if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
        return None, ()
    key = (root_str, rel)
    with _CACHE_LOCK:
        cached = _FILE_CACHE.get(key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2], cached[3]
    try:
        if Path(root_str) not in Path(path).resolve().parents:
            return None, ()
    except OSError:
        return None, ()
    text = _read_regular_bounded(path, max_bytes)
    if text is None:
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
    rel, _n_lines, syms, is_code = item
    base = rel.rsplit("/", 1)[-1].lower()
    is_entry = 0 if base in _ENTRYPOINTS else 1
    has_syms = 0 if syms else 1
    return (0 if is_code else 1, is_entry, has_syms, rel.count("/"), rel.lower())


def _pick_syms(syms):
    if len(syms) <= _MAX_SYMS_PER_FILE:
        return syms
    pub = [s for s in syms if not s[0].startswith("_")]
    priv = [s for s in syms if s[0].startswith("_")]
    chosen = (pub + priv)[:_MAX_SYMS_PER_FILE]
    chosen.sort(key=lambda s: s[1])
    return chosen


def _format_entry(rel, n_lines, syms):
    safe_rel = _red(_clean_text(rel))
    if not safe_rel:
        return ""
    head = "%s (%dL)" % (safe_rel, n_lines) if n_lines is not None else safe_rel
    if not syms:
        return head
    picked = _pick_syms(syms)
    shown = ["%s:%d" % (name, line) for name, line in picked]
    if len(syms) > len(picked):
        shown.append("+%d" % (len(syms) - len(picked)))
    return "%s: %s" % (head, ", ".join(shown))


def _order_balanced(entries):
    """Order entries round-robin across top-level directories so one folder cannot starve the rest."""
    groups = {}
    for item in entries:
        rel = item[0]
        top = rel.split("/", 1)[0] if "/" in rel else ""
        groups.setdefault(top, []).append(item)
    for items in groups.values():
        items.sort(key=_rank_key)

    def _dir_sort(top):
        items = groups[top]
        code_n = sum(1 for x in items if x[3])
        return (0 if top == "" else 1, 0 if code_n else 1, -code_n, top.lower())

    ordered_dirs = sorted(groups, key=_dir_sort)
    queues = []
    for top in ordered_dirs:
        items = groups[top]
        has_code = any(x[3] for x in items)
        if top and not has_code and len(items) > _NON_CODE_DIR_LIMIT:
            shown = [(_format_entry(r, n, s), 1) for r, n, s, _ in items[:_NON_CODE_DIR_LIMIT]]
            omitted = len(items) - _NON_CODE_DIR_LIMIT
            safe_top = _red(_clean_text(top)) or "dir"
            shown.append(("%s/ (+%d more files)" % (safe_top, omitted), omitted))
            queues.append(shown)
        else:
            queues.append([(_format_entry(r, n, s), 1) for r, n, s, _ in items])

    out = []
    idx = 0
    while True:
        added = False
        for q in queues:
            if idx < len(q):
                line, count = q[idx]
                if line:
                    out.append((line, count))
                added = True
        if not added:
            break
        idx += 1
    return out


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
        subdirs = []
        try:
            with os.scandir(cur_dir) as it:
                for ent in it:
                    scanned += 1
                    if scanned > scan_max or (time_limit > 0 and (time.monotonic() - t0) > time_limit):
                        timed_out = scanned <= scan_max
                        break
                    name = ent.name
                    if _is_link_or_reparse(ent):
                        continue
                    try:
                        is_dir = ent.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    rel = (rel_prefix + "/" + name) if rel_prefix else name
                    if is_dir:
                        if name.startswith(".") or name in _EXTRA_SKIP_DIRS or config.DENY.search(rel):
                            continue
                        try:
                            if root not in Path(ent.path).resolve().parents:
                                continue
                        except OSError:
                            continue
                        subdirs.append((ent.path, rel))
                    else:
                        if config.DENY.search(rel):
                            continue
                        try:
                            st = ent.stat(follow_symlinks=False)
                            if not stat.S_ISREG(st.st_mode):
                                continue
                            real = Path(ent.path).resolve()
                            if root not in real.parents:
                                continue
                        except OSError:
                            continue
                        candidates.append((rel, str(real), os.path.splitext(name)[1].lower(), st))
        except OSError:
            continue
        if scanned > scan_max or timed_out:
            break
        for sub in sorted(subdirs, key=lambda x: x[1], reverse=True):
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
        is_code = ext in _SOURCE_EXT
        if parsed < files_max and ext in _TEXT_EXT and not (time_limit > 0 and (time.monotonic() - t0) > time_limit):
            n_lines, syms = _inspect_file(root_str, rel, full_path, ext, max_bytes, st=st)
            parsed += 1
        else:
            n_lines, syms = None, ()
        entries.append((rel, n_lines, syms, is_code))

    rendered = _order_balanced(entries)
    root_label = _red(_clean_text(root.name)) or "repo"
    header = '<REPO_MAP root="%s">' % root_label
    footer = "</REPO_MAP>"
    overhead = len(header) + len(footer) + 2
    if max_chars <= overhead + 10:
        return ""

    lines = []
    used = overhead
    remaining = sum(count for _, count in rendered)
    for line, count in rendered:
        after = remaining - count
        reserve = len("... (+%d more files)\n" % max(1, remaining)) if after > 0 else 0
        if used + len(line) + 1 + reserve > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
        remaining = after

    if not lines:
        return ""
    if remaining > 0:
        tail = "... (+%d more files)" % remaining
        if used + len(tail) + 1 <= max_chars:
            lines.append(tail)
    return "\n".join([header] + lines + [footer])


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
                dm = _ENV_WORKSPACE.search(block) or _ENV_WORKDIR.search(block)
                if dm:
                    ws_dir = dm.group(1).strip()
                if _ENV_GIT.search(block):
                    is_git = True
        elif role == "user":
            cm = _CWD_CHANGE.match(text.lstrip())
            if cm:
                ws_dir = cm.group(1).strip()
                is_git = True
    return ws_dir, is_git


def targets_external_path(messages, workspace_dir):
    """Return True if the latest user prompt explicitly references an absolute path outside workspace_dir."""
    if not workspace_dir:
        return False
    root = _safe_root(workspace_dir, require_git=True)
    if root is None:
        try:
            root = Path(workspace_dir).expanduser().resolve()
        except OSError:
            return False
    latest = ""
    for m in reversed(messages or ()):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = _msg_text(m.get("content")).lstrip()
        if not text or text.startswith(_AUTO_USER_PREFIX):
            continue
        latest = text
        break
    if not latest:
        return False
    # /api/users is a web address unless the disk has an /api folder
    found = _ABS_WIN.findall(latest) + [p for p in _ABS_POSIX.findall(latest) if os.path.isdir("/" + p.split("/")[1])]
    for raw in found:
        cleaned = raw.rstrip(".,:;!?)")
        try:
            cand = Path(cleaned).resolve()
        except OSError:
            continue
        if cand != root and root not in cand.parents:
            return True
    return False
