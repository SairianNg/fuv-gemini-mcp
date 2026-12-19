"""Interactive chat mode: a terminal prompt loop where each message runs one agent() job."""
import json, os, sys, threading, time
from . import config
from .apply import apply_diff
from .auth import prefetch_token, renew_if_old
from .checks import run_check
from .config import AGENT_MODEL, carbon_note
from .jobspec import spec_from_text
from .loop import agent

HISTORY_LIMIT = 6
ANSWER_CLIP = 600
CONTEXT_LIMIT = 4000
TIMER_TICK = 1.0
HELP_TEXT = (
    "Commands:\n"
    "  /help      show this help\n"
    "  /write     switch to write mode (edits go to a throwaway copy)\n"
    "  /read      switch to read-only mode\n"
    "  /run CMD   set a command to check write jobs (asks before allowing)\n"
    "  /run       show the current run command\n"
    "  /run off   clear the run command\n"
    "  /clear     forget the conversation so far\n"
    "  exit       leave chat (or 'quit', Ctrl+D, Ctrl+C)"
)


def _load_run_cmds():
    path = os.path.join(config.DATA_DIR, "run_cmds.json")
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_run_cmd(folder_key, cmd):
    path = os.path.join(config.DATA_DIR, "run_cmds.json")
    d = _load_run_cmds()
    if cmd:
        d[folder_key] = cmd
    else:
        d.pop(folder_key, None)
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)
    except OSError:
        pass


def _print_step(s):
    print("  " + s, flush=True)


class _Waiter:
    """Live 'thinking... Ns' timer on TTY stdout, sharing a lock with step output."""

    def __init__(self, stream=None, tick=None):
        self._stream = sys.stdout if stream is None else stream
        self._tick = TIMER_TICK if tick is None else tick
        self._tty = bool(getattr(self._stream, "isatty", None) and self._stream.isatty())
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._since = 0.0
        self._shown = 0
        self._thread = None

    def _clear_locked(self):
        if self._shown:
            self._stream.write("\r" + (" " * self._shown) + "\r")
            self._stream.flush()
            self._shown = 0

    def _draw_locked(self):
        n = max(0, int(time.monotonic() - self._since + 0.05))
        text = "thinking... %ds" % n
        pad = max(0, self._shown - len(text))
        self._stream.write("\r" + text + (" " * pad))
        self._stream.flush()
        self._shown = len(text)

    def _run(self):
        while not self._stop.is_set():
            with self._lock:
                if self._stop.is_set():
                    break
                self._draw_locked()
            if self._stop.wait(self._tick):
                break

    def start(self):
        self._since = time.monotonic()
        if not self._tty:
            return self
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def step(self, s):
        with self._lock:
            self._clear_locked()
            self._stream.write("  " + s + "\n")
            self._stream.flush()
            self._since = time.monotonic()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=max(0.5, self._tick * 2))
        with self._lock:
            self._clear_locked()


def _build_task(history, message):
    """Build task text with a <CONVERSATION> block of up to the last 6 exchanges."""
    recent = list(history[-HISTORY_LIMIT:])
    while recent:
        turns = "\n\n".join("you: %s\nassistant: %s" % (u, a[:ANSWER_CLIP]) for u, a in recent)
        text = "<CONVERSATION>\n%s\n</CONVERSATION>\n\n%s" % (turns, message)
        if len(text) <= CONTEXT_LIMIT:
            return text
        recent.pop(0)
    return message[:CONTEXT_LIMIT]


def chat(folder=".", write=False, model=None):
    """Run an interactive prompt loop where each message executes one agent() job."""
    history = []
    folder_key = os.path.abspath(folder)
    run_cmd = _load_run_cmds().get(folder_key)
    print("fuv-gemini chat (%s mode, dir=%s). Type /help for commands, exit to quit." % (
        "write" if write else "read", folder))
    if carbon_note(model, AGENT_MODEL):
        print(carbon_note(model, AGENT_MODEL))
    if run_cmd:
        print("run command: %s (/run off to stop)" % run_cmd)
    while True:
        prefetch_token()   # gcloud takes 2-4 s: fetch while the student types (no-op while still fresh)
        try:
            line = input("you> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        msg = line.strip()
        if not msg:
            continue
        if msg.lower() in ("exit", "quit"):
            break
        if msg == "/help":
            print(HELP_TEXT)
            continue
        if msg == "/write":
            write = True
            print("mode: write (edits go to a throwaway copy; your real files will not be changed)")
            continue
        if msg == "/read":
            write = False
            print("mode: read (read-only)")
            continue
        if msg == "/run":
            print("run command: %s" % (run_cmd or "(none)"))
            continue
        if msg == "/run off":
            run_cmd = None
            _save_run_cmd(folder_key, None)
            print("run command cleared")
            continue
        if msg.startswith("/run "):
            cand = msg[5:].strip()
            if not cand:
                print("run command: %s" % (run_cmd or "(none)"))
                continue
            try:
                if not run_check(cand)["cmd"]:
                    raise ValueError("empty command")
            except ValueError as e:
                print("invalid command: %s" % e)
                continue
            try:
                ans = input("This runs `%s` in throwaway copies of your project, with your normal user rights and network. Allow? [y/N] " % cand).strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                ans = ""
            if ans == "y":
                run_cmd = cand
                _save_run_cmd(folder_key, run_cmd)
                print("run command set: %s" % run_cmd)
            else:
                print("not set")
            continue
        if msg == "/clear":
            history.clear()
            print("conversation cleared")
            continue
        task = _build_task(history, msg)
        spec = None
        waiter = _Waiter()
        try:
            if write:
                spec = spec_from_text(msg)
            waiter.start()
            renew_if_old()
            r = agent(task, folder, model=model, write=write, multi=True, pack="auto", progress=waiter.step, spec=spec,
                      run_cmd=run_cmd if write else None)
        except KeyboardInterrupt:
            waiter.stop()
            print("cancelled")
            continue
        except Exception as e:
            waiter.stop()
            print("error: %s" % " ".join(str(e).split()))
            continue
        finally:
            waiter.stop()
        ans = r.get("answer") or ""
        print("\n" + ans)
        print("[%s, %d turns, %d s]" % (r.get("result", "?"), r.get("turns", 0), r.get("seconds", 0)))
        if write:
            snap = r.get("snapshot", "-")
            print(r.get("diffstat") or "(no changes)")
            print("snapshot: %s (your real files were not changed)" % snap)
            diff = r.get("diff") or ""
            if diff and r.get("result") == "final":
                while True:
                    try:
                        choice = input("Apply to your real files? [y/N/d] ").strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        print()
                        print("not applied; the changes stay in %s" % snap)
                        break
                    if choice == "d":
                        print(diff)
                        continue
                    if choice == "y":
                        _ok, amsg = apply_diff(folder, diff)
                        print(amsg)
                        break
                    print("not applied; the changes stay in %s" % snap)
                    break
            elif r.get("result") != "final":
                print("job did not finish; not offering to apply. Changes are in %s" % snap)
        history.append((msg, ans))
