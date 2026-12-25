"""Offline tests for CLI command routing, ask, clean, and apply (issue #14)."""
import contextlib, importlib, io, os, shutil, subprocess, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import cli
snap_mod = importlib.import_module("fuv_gemini.snapshot")

fails = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def run_cli(argv, stdin_text="", isatty=False, inputs=None, ask_fn=None, login_fn=None, doctor_fn=None, chat_fn=None):
    """Run cli.main() with patched sys.argv, stdio, and forbidden Gemini/auth calls by default."""
    asked = []
    logged_in = []
    doctored = []
    chatted = []

    def _default_ask(q, session=None, web=False, model=None):
        asked.append((q, session, web, model))
        return "fake-reply", None

    def _forbid_ask(*a, **kw):
        raise AssertionError("Gemini ask() must not be called for %r" % (argv,))

    def _default_login(phone=False):
        logged_in.append(phone)
        return 0

    def _default_doctor(port=None):
        doctored.append(port)
        return 0

    def _default_chat(folder=".", write=False, model=None):
        chatted.append((folder, write, model))

    class _FakeStdin(io.StringIO):
        def isatty(self):
            return isatty

    in_iter = iter(inputs or [])
    old_input = __builtins__["input"] if isinstance(__builtins__, dict) else __builtins__.input
    def _fake_input(prompt=""):
        print(prompt, end="")
        try:
            val = next(in_iter)
            return val() if callable(val) else val
        except StopIteration:
            raise EOFError()

    out, err = io.StringIO(), io.StringIO()
    old = (sys.argv, sys.stdin, cli.ask, cli.login, cli.doctor, cli.chat)
    exit_code = 0
    exit_msg = ""
    try:
        sys.argv = ["fuv-gemini"] + list(argv)
        sys.stdin = _FakeStdin(stdin_text)
        cli.ask = ask_fn if ask_fn is not None else _forbid_ask
        cli.login = login_fn if login_fn is not None else _default_login
        cli.doctor = doctor_fn if doctor_fn is not None else _default_doctor
        cli.chat = chat_fn if chat_fn is not None else _default_chat
        if isinstance(__builtins__, dict):
            __builtins__["input"] = _fake_input
        else:
            __builtins__.input = _fake_input
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                cli.main()
            except SystemExit as e:
                if isinstance(e.code, int):
                    exit_code = e.code
                elif e.code is None:
                    exit_code = 0
                else:
                    exit_code = 1
                    exit_msg = str(e.code)
    finally:
        sys.argv, sys.stdin, cli.ask, cli.login, cli.doctor, cli.chat = old
        if isinstance(__builtins__, dict):
            __builtins__["input"] = old_input
        else:
            __builtins__.input = old_input

    return {
        "code": exit_code,
        "exit": exit_msg,
        "out": out.getvalue(),
        "err": err.getvalue(),
        "asked": asked,
        "logged_in": logged_in,
        "doctored": doctored,
        "chatted": chatted,
    }


# 1. A: Unknown single words stop with a hint and never reach Gemini
for word, want_guess in [("logn", "login"), ("doctro", "doctor"), ("status", None), ("version", None)]:
    r = run_cli([word])
    ok(r["code"] != 0 and ('Unknown command "%s"' % word) in r["exit"]
       and ('fuv-gemini ask "%s"' % word) in r["exit"],
       "single unknown word %r stopped with ask hint" % word)
    if want_guess:
        ok(("Did you mean %s?" % want_guess) in r["exit"], "typo %r suggests %s" % (word, want_guess))

# 2. B: Explicit `ask` always asks Gemini, even for a single word or a command name
for argv, want_q in [
    (["ask", "logn"], "logn"),
    (["ask", "login"], "login"),
    (["ask", "login", "page", "ideas"], "login page ideas"),
    (["ask", "-c", "yes"], "yes"),
    (["ask", "--web", "entropy"], "entropy"),
    (["-c", "yes"], "yes"),
    (["what is entropy"], "what is entropy"),
    (["what", "is", "entropy"], "what is entropy"),
]:
    seen = []
    r = run_cli(argv, ask_fn=lambda q, s=None, w=False, m=None: (seen.append((q, s, w, m)) or ("ok", None)))
    ok(r["code"] == 0 and len(seen) == 1 and seen[0][0] == want_q, "asks Gemini for %r -> %r" % (argv, want_q))

# 3. C: Obvious variants (help, signin, log in, capital letters) work without calling Gemini
r = run_cli(["help"])
ok(r["code"] == 0 and "fuv-gemini" in r["out"], "help prints usage")

r = run_cli(["Doctor"])
ok(r["code"] == 0 and len(r["doctored"]) == 1, "Doctor (capitalized) runs doctor")

r = run_cli(["signin"])
ok(r["code"] == 0 and r["logged_in"] == [False], "signin runs login")

r = run_cli(["log", "in"])
ok(r["code"] == 0 and r["logged_in"] == [False], "log in runs login")

for flag in ("--remote", "--ssh", "--phone"):
    r = run_cli(["login", flag])
    ok(r["code"] == 0 and r["logged_in"] == [True], "login %s runs remote login" % flag)

r = run_cli(["log", "in", "--remote"])
ok(r["code"] == 0 and r["logged_in"] == [True], "log in --remote runs remote login")

# 4. D: Commands refuse unknown extra words and suggest `fuv-gemini ask`
for argv in [
    ["chat", "about", "history"],
    ["login", "page", "ideas"],
    ["clean", "up", "my", "essay"],
    ["doctor", "who"],
    ["apply", "for", "a", "job"],
]:
    r = run_cli(argv)
    ok(r["code"] != 0 and "fuv-gemini ask" in r["exit"] and not r["chatted"] and not r["logged_in"] and not r["doctored"],
       "command %r refuses extra words and suggests ask" % (argv,))

# 5. E: `clean` alone lists copies and asks first; `clean --all` deletes without asking;
#       `clean .` / `clean ..` and `apply .` / `apply ..` never touch outside SNAPS
tmp_cache = tempfile.mkdtemp(prefix="fuv-cli-test-")
old_snaps = snap_mod.SNAPS
try:
    snaps_dir = os.path.join(tmp_cache, "snap")
    os.makedirs(snaps_dir)
    keep_log = os.path.join(tmp_cache, "runs.jsonl")
    with open(keep_log, "w", encoding="utf-8") as f:
        f.write("keep\n")
    os.makedirs(os.path.join(snaps_dir, "copy-a"))
    os.makedirs(os.path.join(snaps_dir, "copy-b"))
    snap_mod.SNAPS = snaps_dir

    # clean . and clean .. must be refused and leave everything intact
    for bad in [".", "..", "../snap", "copy-a/../copy-b", "nonexistent"]:
        r = run_cli(["clean", bad])
        ok(r["code"] != 0 and "not found" in r["exit"], "clean %r rejected" % bad)
    ok(os.path.isfile(keep_log), "clean .. did not delete parent cache folder")
    ok(os.path.isdir(os.path.join(snaps_dir, "copy-a")) and os.path.isdir(os.path.join(snaps_dir, "copy-b")),
       "clean . did not delete saved copies")

    # apply . and apply .. must also be refused
    for bad in [".", "..", tmp_cache]:
        r = run_cli(["apply", bad])
        ok(r["code"] != 0 and "not found" in r["exit"], "apply %r rejected" % bad)

    # clean alone with 'n' lists copies and deletes nothing
    r = run_cli(["clean"], inputs=["n"])
    ok(r["code"] == 0 and "copy-a" in r["out"] and "copy-b" in r["out"] and "nothing removed" in r["out"],
       "clean alone lists copies and respects N")
    ok(os.path.isdir(os.path.join(snaps_dir, "copy-a")), "copy-a still exists after clean N")

    # clean one specific copy
    r = run_cli(["clean", "copy-a"])
    ok(r["code"] == 0 and not os.path.exists(os.path.join(snaps_dir, "copy-a"))
       and os.path.isdir(os.path.join(snaps_dir, "copy-b")),
       "clean copy-a removes only copy-a")

    # clean alone with 'y' removes only the copies listed before confirmation
    late_copy = os.path.join(snaps_dir, "copy-late")
    def _add_late_and_confirm():
        os.makedirs(late_copy)
        return "y"
    r = run_cli(["clean"], inputs=[_add_late_and_confirm])
    ok(r["code"] == 0 and not os.path.exists(os.path.join(snaps_dir, "copy-b"))
       and os.path.isdir(late_copy),
       "clean alone with y removes listed copies and keeps copies created during prompt")

    # snap_path handles RuntimeError (e.g. symlink loops on Python 3.9-3.12) without traceback
    _old_path = snap_mod._Path
    class _LoopPath(_old_path):
        def resolve(self, strict=False):
            if self.name == "loop-snap":
                raise RuntimeError("Symlink loop from %s" % self)
            return super().resolve(strict=strict)
    try:
        snap_mod._Path = _LoopPath
        r = run_cli(["clean", "loop-snap"])
        ok(r["code"] != 0 and "not found" in r["exit"], "clean handles symlink loop RuntimeError cleanly")
    finally:
        snap_mod._Path = _old_path

    # clean --all removes without prompting (including late_copy)
    os.makedirs(os.path.join(snaps_dir, "copy-c"))
    r = run_cli(["clean", "--all"])
    ok(r["code"] == 0 and not os.path.exists(os.path.join(snaps_dir, "copy-c"))
       and not os.path.exists(late_copy),
       "clean --all removes without asking")
finally:
    snap_mod.SNAPS = old_snaps
    shutil.rmtree(tmp_cache, ignore_errors=True)

# 6. Piped stdin still asks Gemini even for a single word
seen = []
r = run_cli([], stdin_text="hello\n", isatty=False,
            ask_fn=lambda q, s=None, w=False, m=None: (seen.append(q) or ("ok", None)))
ok(r["code"] == 0 and seen == ["hello\n"], "piped stdin asks Gemini")

# 7. Non-ASCII replies (e.g. '≈', '→') do not crash when stdout/stderr default to cp1252 (issue #26)
repo_root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
env_cp1252 = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONUTF8", "PYTHONIOENCODING")}
env_cp1252["PYTHONIOENCODING"] = "cp1252"

ask_code = (
    "import sys; "
    "sys.path.insert(0, %r); "
    "from fuv_gemini import cli; "
    "cli.ask = lambda *a, **k: ('about 5 \u2248 5.0 \u2192 ok', None); "
    "sys.argv = ['fuv-gemini', 'ask', 'x']; "
    "cli.main()"
) % repo_root
p_ask = subprocess.run([sys.executable, "-c", ask_code], capture_output=True, env=env_cp1252)
out_ask = p_ask.stdout.decode("utf-8", "strict") if p_ask.returncode == 0 else ""
ok(p_ask.returncode == 0 and "about 5 \u2248 5.0 \u2192 ok" in out_ask,
   "ask writes UTF-8 reply under PYTHONIOENCODING=cp1252")

agent_tmp = tempfile.mkdtemp(prefix="fuv-cli-agent-utf8-")
try:
    agent_code = (
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "from fuv_gemini import cli\n"
        "cli.renew_if_old = lambda: None\n"
        "def _fake_agent(task, folder, model, turns, progress=None, **kw):\n"
        "    progress and progress('step \u2248 1')\n"
        "    return {'result': 'final', 'model': 'neon', 'turns': 1, 'seconds': 1,\n"
        "            'answer': 'about 5 \u2248 5.0 \u2264 6', 'files_read': ['a.py'], 'log': 'log.txt'}\n"
        "cli.agent = _fake_agent\n"
        "sys.argv = ['fuv-gemini', 'agent', '--dir', %r, 'x']\n"
        "cli.main()\n"
    ) % (repo_root, agent_tmp)
    p_agent = subprocess.run([sys.executable, "-c", agent_code], capture_output=True, env=env_cp1252)
    out_agent = p_agent.stdout.decode("utf-8", "strict") if p_agent.returncode == 0 else ""
    err_agent = p_agent.stderr.decode("utf-8", "strict") if p_agent.returncode == 0 else ""
    ok(p_agent.returncode == 0 and "about 5 \u2248 5.0 \u2264 6" in out_agent and "step \u2248 1" in err_agent,
       "agent writes UTF-8 answer and progress under PYTHONIOENCODING=cp1252")
finally:
    shutil.rmtree(agent_tmp, ignore_errors=True)

print("ALL PASS" if not fails else "FAILED: %d" % len(fails))
sys.exit(1 if fails else 0)
