"""Offline tests for CLI command routing, ask, clean, and apply (issue #14)."""
import contextlib, importlib, io, os, re, shutil, subprocess, sys, tempfile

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

# 1b. The same with options after the word (issue #43); run_cli fails if anything reaches Gemini
for argv, want in [
    (["maps", "--allow"], 'Unknown command "maps". Did you mean: fuv-gemini map --allow\nTo ask Gemini, use: fuv-gemini ask "maps --allow"'),
    (["maps", "--dir", "my project", "--allow"], 'Did you mean: fuv-gemini map --dir "my project" --allow'),
    (["logn", "--remote"], "Did you mean: fuv-gemini login --remote"),
    (["Maps", "--allow"], "Did you mean: fuv-gemini map --allow"),
    (["xyzzy", "--foo", "-b"], 'Unknown command "xyzzy".\nTo ask Gemini'),
]:
    r = run_cli(argv)
    ok(r["code"] != 0 and want in r["exit"] and not r["asked"], "%r: stopped, says %r" % (argv, want[:60]))
real_platform = sys.platform
try:
    for plat, cases in (("linux", (("a.py", "a.py"), ("my(project)", '"my(project)"'), ("a b", '"a b"'), ("$HOME", "'$HOME'"), ("it's $5", "'it'\\''s $5'"), ("", '""'))),
                        ("win32", (("C:\\a", "C:\\a"), ("my(project)", '"my(project)"'), ("a;b", '"a;b"'), ("$x", "'$x'"), ("it's $5", "'it''s $5'")))):
        sys.platform = plat
        for text, want in cases:
            ok(cli._quoted(text) == want, "%s: %r is shown as %s" % (plat, text, want))
finally:
    sys.platform = real_platform
r = run_cli(["maps", "--dir", "my(project)", "--allow"])
ok('fuv-gemini map --dir "my(project)" --allow' in r["exit"], "the corrected command can be pasted into the shell")
for argv in (["maps", "of", "Vietnam"], ["explain", "-rf", "in", "rm"], ["math", "-", "what", "is", "it"], ["maps of Vietnam --allow"],
             ["maps", "of", "Vietnam", "--allow"], ["temperature", "-5", "in", "Fahrenheit"]):
    r = run_cli(argv, ask_fn=lambda q, *a, **k: ("got: " + q, None))
    ok("got: " + " ".join(argv) in r["out"], "%r is still a question" % argv)
r = run_cli(["ask", "hi"], ask_fn=lambda *a, **k: (cli._transport.GREETING, None))
ok(cli._transport.GREETING in r["out"] and "fuv-gemini help" in r["out"], "a skipped greeting: points to the list of commands")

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
    class _LoopPath(type(_old_path())):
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

# 8. `fuv-gemini opencode` launcher (issue #35): starts serve if needed, reuses if running, stops on exit
_old_which = cli._shutil.which
_old_status = cli.serve_status
_old_probe = cli.probe_serve
_old_cfg_port = cli.configured_port
_old_popen = cli.subprocess.Popen
_old_run = cli.subprocess.run
_old_sleep = cli._time.sleep
_old_killpg = getattr(cli.os, "killpg", None)
_old_map_env = os.environ.pop("FUV_GEMINI_MAP", None)
try:
    cli.configured_port = lambda default=None, files=None: default
    _probe_rmap = [False]
    cli.probe_serve = lambda port: (cli.serve_status(port), _probe_rmap[0])
    # 8a. missing opencode binary
    cli._shutil.which = lambda name: None
    r = run_cli(["opencode"])
    ok(r["code"] == 1 and "not found on PATH" in r["err"], "opencode: errors clearly when opencode is not on PATH")

    # 8b. invalid --port (both forms)
    cli._shutil.which = lambda name: "/usr/bin/opencode"
    for bad_args in [["opencode", "--port"], ["opencode", "--port="], ["opencode", "--port", "abc"], ["opencode", "--port=70000"]]:
        r = run_cli(bad_args)
        ok(r["code"] == 1 and "usage: fuv-gemini opencode" in r["err"], "opencode: rejects bad port %r" % (bad_args,))

    # 8c. another program on port
    cli.serve_status = lambda port: "other"
    r = run_cli(["opencode"])
    ok(r["code"] == 1 and "another program" in r["err"] and "baseURL" in r["err"],
       "opencode: refuses when another program owns the port and mentions baseURL")

    # 8d. serve already running -> reuses it, sets NO_PROXY, forwards args and nonzero exit code
    popen_calls, run_calls = [], []
    cli.serve_status = lambda port: "running"
    cli.subprocess.Popen = lambda *a, **k: popen_calls.append((a, k))
    rc_box = [0]
    def _fake_run(cmd, **k):
        run_calls.append((cmd, k.get("env")))
        class _R:
            returncode = rc_box[0]
        return _R()
    cli.subprocess.run = _fake_run
    r = run_cli(["opencode", "--", "--continue"])
    ok(r["code"] == 0 and not popen_calls and run_calls[0][0] == ["/usr/bin/opencode", "--continue"]
       and "127.0.0.1" in run_calls[0][1].get("NO_PROXY", ""),
       "opencode: reuses running serve, sets NO_PROXY, and forwards args")
    rc_box[0] = 3
    r = run_cli(["opencode"])
    ok(r["code"] == 3 and not popen_calls, "opencode: forwards nonzero exit code on reuse path")
    rc_box[0] = 0

    # 8e. serve down -> spawns isolated serve in pkg_root (--port=N), waits until ready, then runs opencode and stops serve
    states = iter(["down", "down", "running"])
    events = []
    def _trace_status(port):
        val = next(states)
        events.append(("status", val))
        return val
    cli.serve_status = _trace_status
    cli._time.sleep = lambda s: None
    def _trace_run(cmd, **k):
        events.append(("run", cmd))
        return _fake_run(cmd, **k)
    cli.subprocess.run = _trace_run
    class _FakeProc:
        def __init__(self, cmd, **kw):
            self.cmd = cmd
            self.pid = 4242
            self.alive = True
            events.append(("spawn", cmd, kw))
        def poll(self):
            return None if self.alive else 0
        def terminate(self):
            events.append(("terminate",))
            self.alive = False
        def wait(self, timeout=None):
            self.alive = False
            return 0
        def kill(self):
            events.append(("kill",))
            self.alive = False
    if _old_killpg is not None:
        cli.os.killpg = lambda pid, sig: events.append(("killpg", pid, sig))
    cli.subprocess.Popen = lambda cmd, **kw: _FakeProc(cmd, **kw)
    run_calls.clear()
    r = run_cli(["opencode", "--port=8811", "my-project"])
    spawn_ev = next(e for e in events if e[0] == "spawn")
    spawn_kw = spawn_ev[2]
    isolated = bool(spawn_kw.get("creationflags")) if sys.platform == "win32" else bool(spawn_kw.get("start_new_session"))
    def _was_stopped(pid_str):
        if sys.platform == "win32":
            return any(os.path.isabs(c[0][0]) and c[0][0].lower().endswith("taskkill.exe") and pid_str in c[0] for c in run_calls)
        if _old_killpg is not None:
            return any(e[0] == "killpg" and str(e[1]) == pid_str for e in events)
        return ("terminate",) in events
    stopped = _was_stopped("4242")
    idx_ready = events.index(("status", "running"))
    idx_run = events.index(("run", ["/usr/bin/opencode", "my-project"]))
    exhausted = next(states, None) is None
    ok(r["code"] == 0 and "8811" in spawn_ev[1] and isolated and spawn_kw.get("cwd") == repo_root
       and idx_ready < idx_run and exhausted and stopped,
       "opencode: starts isolated serve in pkg_root, waits for running before opencode, stops serve on exit")

    # 8e2. Ctrl+C during readiness polling still cleans up the spawned serve
    events.clear(); run_calls.clear()
    cli.serve_status = lambda port: "down"
    def _interrupt_sleep(s):
        raise KeyboardInterrupt()
    cli._time.sleep = _interrupt_sleep
    r = run_cli(["opencode"])
    ok(r["code"] == 130 and _was_stopped("4242") and not any(c[0][0] == "/usr/bin/opencode" for c in run_calls),
       "opencode: cleans up managed serve on KeyboardInterrupt during startup polling")
    cli._time.sleep = lambda s: None

    # 8e3. late-starting child becomes ready on final check while still alive -> retains handle and stops on exit
    events.clear(); run_calls.clear()
    late_states = iter(["down", "down", "running"])
    cli.serve_status = lambda port: next(late_states, "running")
    _old_mono = cli._time.monotonic
    mono_vals = iter([0.0, 1.0, 11.0])
    cli._time.monotonic = lambda: next(mono_vals, 11.0)
    try:
        r = run_cli(["opencode"])
    finally:
        cli._time.monotonic = _old_mono
    ok(r["code"] == 0 and _was_stopped("4242"), "opencode: retains and stops late-starting child after polling deadline")
    cli.subprocess.run = _fake_run

    # 8f. startup bind race: child serve exits because another serve won the port -> attaches instead of failing
    race_states = iter(["down", "running"])
    cli.serve_status = lambda port: next(race_states, "running")
    class _RaceProc:
        def __init__(self, cmd, **kw): self.pid = 5151
        def poll(self): return 1
    cli.subprocess.Popen = lambda cmd, **kw: _RaceProc(cmd, **kw)
    run_calls.clear()
    r = run_cli(["opencode"])
    ok(r["code"] == 0 and run_calls[0][0] == ["/usr/bin/opencode"],
       "opencode: handles startup bind race by reusing the running serve")

    # 8g. serve exits immediately on startup and port is still down -> reports error, never runs opencode
    cli.serve_status = lambda port: "down"
    class _DeadProc:
        def __init__(self, cmd, stdout=None, **kw):
            self.pid = 6161
            if stdout is not None:
                stdout.write(b"fuv-gemini serve: No FUV settings yet\n")
                stdout.flush()
        def poll(self):
            return 1
    cli.subprocess.Popen = lambda cmd, **kw: _DeadProc(cmd, **kw)
    run_calls.clear()
    r = run_cli(["opencode"])
    ok(r["code"] == 1 and "failed to start fuv-gemini serve" in r["err"] and "No FUV settings yet" in r["err"] and not run_calls,
       "opencode: reports serve startup failure and does not launch opencode")

    # 8h. defaults to configured_port() when --port is omitted
    seen_ports = []
    cli.configured_port = lambda default=None, files=None: 8822
    cli.serve_status = lambda port: (seen_ports.append(port) or "running")
    run_calls.clear()
    r = run_cli(["opencode"])
    ok(r["code"] == 0 and seen_ports == [8822], "opencode: uses configured_port when --port is omitted")

    # 8i. opencode --map passes --map to spawned serve
    import tempfile as _tf
    from fuv_gemini import config as _config, mapaccess as _access, repomap as _repomap
    _old_data, _config.DATA_DIR = _config.DATA_DIR, _tf.mkdtemp(prefix="fuv-cli-data-")
    cli.probe_serve, _keep_probe = (lambda port: ("running", True)), cli.probe_serve
    here = _repomap.map_root(".")
    r = run_cli(["opencode"], isatty=True, inputs=["n"])
    ok(r["code"] == 0 and "Use the repo map in this project?" in r["err"] and _access.answer_for(here) is False, "opencode: offers the map first, without a flag")
    _access.save(here, None)
    r = run_cli(["opencode", "--map"])
    ok(r["code"] == 0 and "map --allow" in r["err"], "opencode --map: without a terminal, says how to allow the folder")
    for quiet in (["--no-map"], ["auth", "login"], ["--version"]):
        r = run_cli(["opencode"] + quiet, isatty=True)
        ok("Use the repo map" not in r["err"], "opencode %s: doesn't ask" % " ".join(quiet))
    ok(not run_cli(["opencode", "run", "hi"])["err"], "opencode run in a script: silent")
    r = run_cli(["opencode", "run", "hi"], isatty=True, inputs=["y"])
    ok("It starts with your first message" in r["err"] and _access.answer_for(here), "opencode run in a terminal: yes turns it on")
    cli.probe_serve = _keep_probe
    _access.save(here, True)
    map_spawns = []
    map_states = iter(["down", "running"])
    cli.serve_status = lambda port: next(map_states, "running")
    class _MapProc:
        def __init__(self, cmd, **kw):
            self.pid = 7171
            self.alive = True
            map_spawns.append(cmd)
        def poll(self): return None if self.alive else 0
        def terminate(self): self.alive = False
        def wait(self, timeout=None): self.alive = False; return 0
        def kill(self): self.alive = False
    cli.subprocess.Popen = lambda cmd, **kw: _MapProc(cmd, **kw)
    r = run_cli(["opencode", "--map", "--port=8833", "--", "--continue"])
    ok(r["code"] == 0 and map_spawns and "--map" in map_spawns[0] and "8833" in map_spawns[0],
       "opencode --map: forwards --map and --port to spawned serve")
    cli.serve_status = lambda port: "running"
    _probe_rmap[0] = False
    r_reuse_map = run_cli(["opencode", "--map"])
    ok(r_reuse_map["code"] == 0 and "repo map is off" in r_reuse_map["err"],
       "opencode --map: warns when reusing a running serve without --map")
    _probe_rmap[0] = None
    r_reuse_unk = run_cli(["opencode", "--map"])
    ok(r_reuse_unk["code"] == 0 and "an older fuv-gemini serve" in r_reuse_unk["err"],
       "opencode --map: notes unknown mode when older serve lacks X-Fuv-Repo-Map")
    _probe_rmap[0] = True
    r_reuse_ok = run_cli(["opencode", "--map"])
    ok(r_reuse_ok["code"] == 0 and not r_reuse_ok["err"],
       "opencode --map: no warning when reused serve already has --map")
    r_reuse_off = run_cli(["opencode", "--no-map"])
    ok(r_reuse_off["code"] == 1 and "OpenCode did not start" in r_reuse_off["err"] and "map --never" in r_reuse_off["err"],
       "opencode --no-map: stops when the running serve has the map on")
    for cmd in ("web", "serve", "acp", "attach", "pr", "something-new"):
        ok(run_cli(["opencode", "--no-map", cmd])["code"] == 1, "opencode --no-map %s: stops too" % cmd)
    ok(run_cli(["opencode", "--no-map", "auth", "login"])["code"] == 0, "opencode --no-map auth: sends no chat, so it runs")
    _probe_rmap[0] = None
    ok(run_cli(["opencode", "--no-map"])["code"] == 1, "opencode --no-map: stops when an older serve can't tell")
    for answer in (False, None):
        _access.save(here, answer)
        r = run_cli(["opencode"])
        ok(r["code"] == 1 and "older fuv-gemini serve" in r["err"], "opencode: stops when an older serve can send code and the answer is %s" % answer)
    ok(run_cli(["opencode", "models"])["code"] == 0, "opencode models: runs with an older serve")
    _access.save(here, True)
    import tempfile
    keep_probe, keep_port = cli.probe_serve, cli.configured_port
    try:
        cli.configured_port = lambda default=None, files=None: 8799
        cli.probe_serve = lambda port: ("running", port == 8799)
        r = run_cli(["opencode", "--port", "8800", "--no-map"])
        ok(r["code"] == 1 and "port 8799" in r["err"], "opencode --port --no-map: also looks at the port OpenCode really uses")
        cli.configured_port = _old_cfg_port
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "opencode.json"), "w") as f:
                f.write('{"provider": {"fuv": {"options": {"baseURL": "http://127.0.0.1:8855/v1"}}}}')
            cli.probe_serve = lambda port: ("running", port == 8855)
            for args in ([d], ["run", "--dir", d, "hi"]):
                r = run_cli(["opencode", "--port", "8800", "--no-map"] + args)
                ok(r["code"] == 1 and "port 8855" in r["err"], "opencode --no-map: looks at the port in the chosen project's own settings (%d)" % len(args))
        cli.configured_port = keep_port
        states = iter([("down", None)])
        cli.probe_serve = lambda port: next(states, ("running", True))
        ran = len(map_spawns)
        r = run_cli(["opencode", "--no-map"])
        ok(r["code"] == 1 and "did not start" in r["err"] and len(map_spawns) == ran + 1, "opencode --no-map: stops when another serve takes the port first")
    finally:
        cli.probe_serve, cli.configured_port = keep_probe, keep_port
    with tempfile.TemporaryDirectory() as d:
        back = os.getcwd()
        os.chdir(d)
        try:
            for name in ("models", "run", "app"):
                os.mkdir(name)
            got = [cli._launch_folder(a) for a in (["models"], ["run", "app"], ["run", "--dir", "app", "hi"], ["run", "--dir=app"], ["app"], ["-c", "app"], [])]
            ok(got == [".", ".", "app", "app", "app", "app", "."], "opencode: finds the project folder, not a word that is also a folder: %s" % got)
        finally:
            os.chdir(back)
    _probe_rmap[0] = True
    os.environ["FUV_GEMINI_MAP"] = "1"
    try:
        r_env_match = run_cli(["opencode"])
        ok(r_env_match["code"] == 0 and not r_env_match["err"],
           "opencode: FUV_GEMINI_MAP=1 matches running serve with --map without false warning")
        _probe_rmap[0] = False
        r_env_mismatch = run_cli(["opencode"])
        ok(r_env_mismatch["code"] == 0 and "repo map is off" in r_env_mismatch["err"],
           "opencode: FUV_GEMINI_MAP=1 warns when reusing serve without --map")
    finally:
        os.environ.pop("FUV_GEMINI_MAP", None)
    _probe_rmap[0] = False

    cli._shutil.rmtree(_config.DATA_DIR, ignore_errors=True)
    _config.DATA_DIR = _old_data

    # 9. `fuv-gemini map` command prints <REPO_MAP> for a git repo
    r = run_cli(["map", "--dir", repo_root])
    expected_root = '<REPO_MAP root="%s">' % os.path.basename(os.path.abspath(repo_root))
    ok(r["code"] == 0 and expected_root in r["out"] and "</REPO_MAP>" in r["out"],
       "map: prints <REPO_MAP> for a git repo")
    r = run_cli(["map", "--dir", repo_root, "where is", "grid_size"])
    ok(r["code"] == 0 and re.search(r"vision\.py:\d+-\d+ grid_size", r["out"]), "map: shows the best matches for a question")
    r_bad = run_cli(["map", "--bad"])
    ok(r_bad["code"] != 0 and "usage: fuv-gemini map" in (r_bad["exit"] + r_bad["err"]), "map: rejects unknown flags")
finally:
    cli._shutil.which = _old_which
    cli.serve_status = _old_status
    cli.probe_serve = _old_probe
    cli.configured_port = _old_cfg_port
    if _old_map_env is not None:
        os.environ["FUV_GEMINI_MAP"] = _old_map_env
    cli.subprocess.Popen = _old_popen
    cli.subprocess.run = _old_run
    cli._time.sleep = _old_sleep
    if _old_killpg is not None:
        cli.os.killpg = _old_killpg

print("ALL PASS" if not fails else "FAILED: %d" % len(fails))
sys.exit(1 if fails else 0)
