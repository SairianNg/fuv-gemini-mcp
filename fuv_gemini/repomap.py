"""Shared parts of the repo map (issue #37): the on/off switch, which folder the chat is about, which folders are
refused, and safe file reading. The map itself is built in askmap.py.
"""
import os, re, stat, tempfile
from pathlib import Path
from . import config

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

_CTRL_OR_TAG = re.compile(r"[\x00-\x1f\x7f<>]+")
_ENV_WORKSPACE = re.compile(r"^\s*Workspace root folder:\s*(.+?)\s*$", re.M)
_ENV_WORKDIR = re.compile(r"^\s*Working directory:\s*(.+?)\s*$", re.M)
_ENV_GIT = re.compile(r"^\s*Is directory a git repo:\s*(yes|true)\s*$", re.M | re.I)
_CWD_CHANGE = re.compile(r"^The working directory has been changed to ([^\n]+?)\.(?:\n<system-update>|\s*$)")
_AUTO_USER_PREFIX = ("<background-result", "<system-update>", "<conversation-checkpoint>", "The working directory has been changed to ")
_ABS_WIN = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]:[/\\][^\s\"'`<>|),;]+)")
_HOME_PATH = re.compile(r"(?<![A-Za-z0-9_.:/~])(~[/\\][^\s\"'`<>|),;]+)")
_ABS_POSIX = re.compile(r"(?<![A-Za-z0-9_.:/~])(/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+)")
_FILE_END = re.compile(r"\.[A-Za-z]\w{0,9}\.?$|/(?:Makefile|Dockerfile|Containerfile|Jenkinsfile|Vagrantfile|Procfile|Gemfile|Rakefile|Brewfile|LICENSE|README)\.?$")


def map_enabled(flag=None):
    """False when the map is switched off everywhere (--no-map or FUV_GEMINI_MAP=0). Otherwise each folder still needs
    the person's yes (mapaccess.py)."""
    if flag is not None:
        return bool(flag)
    return os.environ.get("FUV_GEMINI_MAP", "").strip().lower() not in ("0", "false", "no", "off")


def _clean_text(text):
    return _CTRL_OR_TAG.sub("", str(text or "")).strip()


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


def map_root(folder):
    """The project a folder belongs to: its git repository, or the folder itself. None when it must not be mapped."""
    return _safe_root(folder) or _safe_root(folder, require_git=False)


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


def _read_regular_bounded(path, max_bytes, root):
    """Read at most max_bytes of a regular file. The file that was opened must be the one inside root (a resolved
    folder), so swapping a parent folder for a link can't lead outside."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        fst = os.fstat(fd)
        real = os.path.realpath(path)
        if (not stat.S_ISREG(fst.st_mode) or fst.st_size > max_bytes or Path(root) not in Path(real).parents
                or not os.path.samestat(fst, os.stat(real, follow_symlinks=False))):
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
    # /api/users is a web address, unless it ends in a file name or the disk has an /api folder.
    # So /new-project/main, with no ending and no such folder yet, is taken for one too (docs/OPENCODE.md says so).
    found = _ABS_WIN.findall(latest) + _HOME_PATH.findall(latest) + [p for p in _ABS_POSIX.findall(latest)
                                        if _FILE_END.search(p) or os.path.isdir("/" + p.split("/")[1])]
    for raw in found:
        cleaned = raw.rstrip(".,:;!?)")
        try:
            cand = Path(cleaned).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if cand != root and root not in cand.parents:
            return True
    return False
