"""Which folders the person has allowed the repo map to send code from. No answer, or an unreadable file, means no."""
import json, os, struct, sys, time
from . import config, repomap, stats


def _file():
    return os.path.join(config.DATA_DIR, "map-folders.json")


def _patient(do):
    """Windows won't replace a file while someone reads it, nor open one that is being replaced: try again for a second."""
    for left in range(200, -1, -1):
        try:
            return do()
        except PermissionError:
            if os.name != "nt" or not left:
                raise
            time.sleep(.005)


def read():
    """{folder: {"on": True or False (never), "folder": which folder it was}}. OSError when the file can't be read or is damaged."""
    try:
        with _patient(lambda: open(_file(), encoding="utf-8")) as f:
            saved = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:
        saved = None
    if isinstance(saved, dict):     # the first version saved only true or false
        saved = {k: {"on": v, "folder": {}} if isinstance(v, bool) else v for k, v in saved.items()}
    if not isinstance(saved, dict) or not all(isinstance(v, dict) and isinstance(v.get("on"), bool)
                                              and isinstance(v.get("folder"), dict) for v in saved.values()):
        raise OSError("the file with your answers is damaged. Delete it to start again: %s" % _file())
    return saved


def _born(path, st):
    """When this folder was made, or None where the system doesn't say."""
    for name, unit in (("st_birthtime_ns", 1), ("st_birthtime", 10 ** 9)):
        if getattr(st, name, None):
            return int(getattr(st, name) * unit)
    if os.name == "nt":
        return st.st_ctime_ns
    if not sys.platform.startswith("linux"):
        return None
    try:        # os.stat leaves it out on Linux, so ask the C library: statx(AT_FDCWD, path, 0, STATX_BTIME, answer)
        import ctypes
        out = ctypes.create_string_buffer(256)
        if ctypes.CDLL(None).statx(-100, os.fsencode(path), 0, 0x800, out) or not struct.unpack_from("=I", out, 0)[0] & 0x800:
            return None
        sec, nsec = struct.unpack_from("=qI", out, 80)
        return sec * 10 ** 9 + nsec
    except (ImportError, OSError, AttributeError):
        return None


def _identity(root):
    """What tells this folder from a different one put at the same path later. A new folder can get the number of a deleted
    one, so the time it was made counts too."""
    out = {}
    try:
        st = os.stat(root)
        out["number"], born = st.st_ino, _born(root, st)
        if born:
            out["born"] = born
        git = os.path.join(str(root), ".git")
        out["git"] = os.stat(os.path.join(git, "description") if os.path.isdir(git) else git).st_mtime_ns
    except OSError:
        pass
    return out


def _current(root, entry):
    """The saved answer if it was given for the folder that is there now, else None."""
    if entry is None:
        return None
    then, now = entry["folder"], _identity(root)
    both = then.keys() & now.keys()      # `git init` in an allowed folder adds "git": still the same folder
    if not now or any(then[k] != now[k] for k in both) or entry["on"] and (not both or then.keys() - both):
        return None
    return entry["on"]


def answers():
    """{folder: True, False or None (asks again: the folder was replaced or is gone)}. OSError like read()."""
    return {k: _current(k, v) for k, v in read().items()}


def never():
    """Folders with "never", so that the map of a folder around them leaves them out. OSError like read(): then there must be no map."""
    return {k for k, v in read().items() if not v["on"]}


def basis(root):
    """What a map of this folder rests on: the yes, the folder it was given for, and each "never" inside. None when it isn't allowed.
    A map may be sent only while this is the same as before it was built."""
    try:
        saved = read()
    except OSError:
        return None
    key = os.path.normcase(str(root))
    if not _current(root, saved.get(key)):
        return None
    return saved[key], {k for k, v in saved.items() if not v["on"] and k.startswith(key + os.sep)}


def answer_for(root):
    """True, False or None (not asked yet) for exactly this project folder: a yes doesn't cover folders above or below it."""
    try:
        return _current(root, read().get(os.path.normcase(str(root))))
    except OSError:
        return None


def save(root, answer, first=False, folder=None):
    """Remember an answer; None forgets it. `first`: only if there is no answer yet. `folder`: the
    _identity() the person was asked about, when that was earlier. Returns the answer that now counts.
    OSError when it could not be saved; the other answers are then left as they were."""
    os.makedirs(config.DATA_DIR, exist_ok=True)
    with stats._file_lock(_file()):     # other terminals too: a late write must not bring back an answer changed since
        saved, key = read(), os.path.normcase(str(root))
        there = _current(root, saved.get(key))
        if first and there is not None:
            return there
        saved.pop(key, None)
        if answer is not None:
            saved[key] = {"on": answer, "folder": folder or _identity(root)}
        tmp = "%s.%d.tmp" % (_file(), os.getpid())
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(saved, f, indent=1, ensure_ascii=False)
            _patient(lambda: os.replace(tmp, _file()))
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    return answer


def at_terminal():
    """Is this a terminal? It stops an agent's shell tool from saying yes by accident. It is not a lock: a program that
    imitates a terminal, or edits the file itself, gets past it."""
    return bool(sys.stdin and sys.stdin.isatty())


INTRO = """
REPO MAP

Gemini cannot see your project. It must search for files and open them before it can answer.
The repo map gives Gemini a start. At each step, your computer does this:
  1. It compares your last messages with the code in this project.
  2. It finds the functions that match best.
  3. It sends Gemini a list of your files and the code of up to 4 of these functions.
Gemini then searches less. In our tests, it used 12 to 42%% fewer steps.

BEFORE YOU SAY YES
  - The map sends code from this project to FUV's Gemini. OpenCode does not ask you each time.
  - If the project is very small, the map sends all its text files.
  - The map does not send secret files (.env, keys).
  - Do not use the map in a folder of private documents.

Project: %s
"""


def _say(text):
    print(text, file=sys.stderr)       # stdout may be going to a file, as in `opencode run ... > out.txt`


def offer(folder, hint=False):
    """Before OpenCode starts: explain the map and ask, the first time in a project; later just say that it is on.
    `hint`: also say how to allow it when nobody is there to answer."""
    root = repomap.map_root(folder)
    if root is None:
        return
    answer = answer_for(root)
    if not at_terminal():
        if hint and answer is None:
            _say("The repo map is off for %s. To turn it on, open a terminal in that folder and run: fuv-gemini map --allow" % root)
        return
    if answer:
        _say("The repo map is on for %s. To turn it off, run: fuv-gemini map --never" % root)
    if answer is not None:
        return
    asked = _identity(root)
    _say(INTRO % root)
    print("Use the repo map in this project? [y = yes, n = never, Enter = not now] ", end="", file=sys.stderr, flush=True)
    try:
        reply = input().strip().lower()
    except EOFError:
        reply = ""
    said = True if reply in ("y", "yes") else False if reply in ("n", "no", "never") else None
    if said is not None and _identity(root) != asked:
        _say("The project folder changed while you read the question. Your answer was not saved. You will see the question again the next time.")
    elif said is not None and save(root, said, first=True, folder=asked) != said:
        _say("You answered this question in a different terminal. That answer stays: the repo map is %s." % ("off" if said else "on"))
    elif said:
        _say("The repo map is on. It starts with your first message. To turn it off, run: fuv-gemini map --never")
    elif said is False:
        _say("The repo map is off for this project. You will not see this question here again. To turn it on, run: fuv-gemini map --allow")
    else:
        _say("The repo map is off. You will see this question again the next time.")
