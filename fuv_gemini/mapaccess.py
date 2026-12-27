"""Which folders the person has allowed the repo map to send code from. No answer, or an unreadable file, means no."""
import json, os, sys
from . import config, repomap, stats


def _file():
    return os.path.join(config.DATA_DIR, "map-folders.json")


def read():
    """{folder: True (on) or False (never)}. OSError when the file is there but can't be read or is damaged."""
    try:
        with open(_file(), encoding="utf-8") as f:
            saved = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError:
        saved = None
    if not isinstance(saved, dict) or not all(isinstance(v, bool) for v in saved.values()):
        raise OSError("the file with your answers is damaged. Delete it to start again: %s" % _file())
    return saved


def folders():
    """All answers, or none when they can't be read: then nothing is allowed."""
    try:
        return read()
    except OSError:
        return {}


def answer_for(root):
    """True, False or None (not asked yet) for exactly this project folder: a yes doesn't cover folders above or below it."""
    return folders().get(os.path.normcase(str(root)))


def save(root, answer, first=False):
    """Remember an answer; None forgets it. `first`: only if there is no answer yet. Returns the answer that now counts.
    OSError when it could not be saved; the other answers are then left as they were."""
    os.makedirs(config.DATA_DIR, exist_ok=True)
    with stats._file_lock(_file()):     # other terminals too: a late write must not bring back an answer changed since
        saved, key = read(), os.path.normcase(str(root))
        if first and key in saved:
            return saved[key]
        saved.pop(key, None)
        if answer is not None:
            saved[key] = answer
        tmp = "%s.%d.tmp" % (_file(), os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(saved, f, indent=1, ensure_ascii=False)
        os.replace(tmp, _file())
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
    _say(INTRO % root)
    print("Use the repo map in this project? [y = yes, n = never, Enter = not now] ", end="", file=sys.stderr, flush=True)
    try:
        reply = input().strip().lower()
    except EOFError:
        reply = ""
    said = True if reply in ("y", "yes") else False if reply in ("n", "no", "never") else None
    if said is not None and save(root, said, first=True) != said:
        _say("You answered this question in a different terminal. That answer stays: the repo map is %s." % ("off" if said else "on"))
    elif said:
        _say("The repo map is on. It starts with your first message. To turn it off, run: fuv-gemini map --never")
    elif said is False:
        _say("The repo map is off for this project. You will not see this question here again. To turn it on, run: fuv-gemini map --allow")
    else:
        _say("The repo map is off. You will see this question again the next time.")
