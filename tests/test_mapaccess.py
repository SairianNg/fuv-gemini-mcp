"""Offline tests: the repo map sends nothing from a folder until the person allows it."""
import contextlib, io, json, os, shutil, sys, tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import cli, config, mapaccess, repomap, serve

fails = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


tmp = Path(tempfile.mkdtemp(prefix="fuv-mapaccess-test-"))
old_data, old_tty, old_argv = config.DATA_DIR, mapaccess.at_terminal, sys.argv
config.DATA_DIR = str(tmp / "data")
try:
    for name, git in (("proj", True), ("other", True), ("loose", False)):
        (tmp / name / "sub").mkdir(parents=True)
        (tmp / name / "app.py").write_text("def private_code(): pass\n", encoding="utf-8")
        (tmp / name / "sub" / "b.py").write_text("def below(): pass\n", encoding="utf-8")
        if git:
            (tmp / name / ".git").mkdir()
    proj, other, loose = tmp / "proj", tmp / "other", tmp / "loose"

    def sent(folder, header=False, meta=None):
        env = [] if header else [{"role": "system", "content": "<env>\n  Working directory: %s\n</env>" % folder}]
        return serve._repo_map_for(env + [{"role": "user", "content": "private code"}], [{}], enabled=True, meta=meta,
                                   header_folder=str(folder) if header else None)

    def asks(folder, reply, tty=True):
        prompts, out, err = [], io.StringIO(), io.StringIO()
        real, mapaccess.at_terminal = mapaccess.at_terminal, lambda: tty
        def fake():
            prompts.append(1)
            if reply is EOFError:
                raise EOFError
            return reply
        mapaccess.input = fake
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                mapaccess.offer(str(folder), hint=True)
        finally:
            mapaccess.at_terminal = real
            del mapaccess.input
        return len(prompts), out.getvalue(), err.getvalue()

    def run(*args, tty=True):
        out, real = io.StringIO(), mapaccess.at_terminal
        sys.argv, mapaccess.at_terminal = ["fuv-gemini", "map"] + list(args), lambda: tty
        try:
            with contextlib.redirect_stdout(out):
                cli.main()
            return 0, out.getvalue()
        except SystemExit as e:
            return e.code or 0, out.getvalue()
        finally:
            mapaccess.at_terminal = real

    meta = {}
    ok(sent(proj, meta=meta) == "" and meta.get("map_ask"), "a folder nobody allowed: nothing is sent, and the chat is told")
    ok(sent(proj, header=True) == "", "nor when a program names the folder itself")
    n, _, out = asks(proj, "")
    ok(n == 1 and str(proj.resolve()) in out and mapaccess.answer_for(proj.resolve()) is None, "Enter means not now, and names the folder")
    ok(asks(proj, EOFError)[0] == 1 and asks(proj, "maybe")[0] == 1 and sent(proj) == "", "no reply or an unclear one isn't a yes")
    n, _, err = asks(proj, "y", tty=False)
    ok(n == 0 and "map --allow" in err and sent(proj) == "", "without a terminal it doesn't ask, and stays off")
    ok(asks(proj / "sub", "y")[0] == 1 and "private_code" in sent(proj), "a yes from a subfolder allows its whole git project")
    ok("private_code" in sent(proj, header=True), "and the header works too")
    ok(asks(proj, "y")[0] == 0, "it asks only once")
    ok("The repo map is on for" in asks(proj, "y")[2], "after that it says the map is on")
    ok(not asks(proj, "y")[1], "nothing goes to stdout, which may be a file")
    ok(sent(other) == "" and sent(loose) == "", "a yes for one project doesn't cover others")

    asks(loose, "y")
    ok("private_code" in sent(loose), "a folder without git can be allowed")
    ok(sent(loose / "sub") == "", "but not the folders below it")
    ok(asks(other, "n")[0] == 1 and asks(other, "y")[0] == 0, "never means it doesn't ask again")
    meta = {}
    ok(sent(other, meta=meta) == "" and not meta, "nor mention it in the chat")

    ok(run("--dir", str(other), "--allow", tty=False)[0] != 0 and sent(other) == "", "a program can't allow a folder with the command")
    ok(run("--dir", str(other), "--allow")[0] == 0 and "private_code" in sent(other), "a person can, even after never")
    listed = run("--list")[1]
    ok(listed.count("on   ") == 3 and os.path.normcase(str(other.resolve())) in listed, "--list shows the folders")
    run("--dir", str(other), "--forget")
    ok(sent(other) == "" and mapaccess.answer_for(other.resolve()) is None, "--forget turns it off again")
    ok(run("--dir", str(other), "private code")[1].count("private_code") >= 1, "the preview still works: it sends nothing")
    ok(run("--dir", str(tmp / "missing"), "--allow")[0] != 0, "a missing folder can't be allowed")

    intro = asks(other, "")[2]
    ok("compares your last messages" in intro and "BEFORE YOU SAY YES" in intro and "secret files" in intro, "the question explains the map first")

    path = Path(mapaccess._file())
    for bad in ("{broken", "[]", json.dumps({os.path.normcase(str(proj.resolve())): "yes"})):
        path.write_text(bad, encoding="utf-8")
        ok(sent(proj) == "", "a damaged file counts as no: %s" % bad[:8])
        code = run("--dir", str(other), "--never")[0]
        ok("damaged" in str(code) and path.read_text(encoding="utf-8") == bad, "and saving an answer doesn't replace it")
        ok("damaged" in str(run("--list")[0]), "and --list says so")
    path.unlink()

    # Two terminals at once
    import subprocess
    prog = ("import sys; sys.path.insert(0, %r)\nfrom fuv_gemini import config, mapaccess\nconfig.DATA_DIR = %r\n"
            "for i in range(15): mapaccess.save(sys.argv[1] + str(i), False)" % (os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."), config.DATA_DIR))
    procs = [subprocess.Popen([sys.executable, "-c", prog, n]) for n in ("a", "b", "c")]
    ok([p.wait() for p in procs] == [0, 0, 0] and len(mapaccess.never()) == 45, "answers saved at the same time are all kept")
    path.unlink()
    mapaccess.at_terminal = lambda: True
    mapaccess.input = lambda: mapaccess.save(proj.resolve(), False) is None or "y"      # "never" elsewhere while the question is open
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        mapaccess.offer(str(proj))
    del mapaccess.input
    ok(mapaccess.answer_for(proj.resolve()) is False and "different terminal" in err.getvalue(), "a question left open can't undo a newer answer")

    # A project inside an allowed one needs its own yes
    outer = tmp / "outer"
    for sub, name, git in (("", "outer_fn", ".git"), ("inner", "inner_fn", ".git"), ("module", "module_fn", "file"), ("plain", "plain_fn", None)):
        (outer / sub).mkdir(parents=True, exist_ok=True)
        (outer / sub / "x.py").write_text("def %s(): pass\n" % name, encoding="utf-8")
        if git == "file":
            (outer / sub / ".git").write_text("gitdir: ../.git/modules/module\n", encoding="utf-8")
        elif git:
            (outer / sub / ".git").mkdir()
    mapaccess.save(outer.resolve(), True)
    got = sent(outer)
    ok("outer_fn" in got and "plain_fn" in got and "inner" not in got and "module" not in got, "a yes doesn't cover git projects or submodules inside")
    ok("inner" not in run("--dir", str(outer), "inner fn")[1].replace(str(outer), ""), "the preview shows the same")
    mapaccess.save((outer / "inner").resolve(), True)
    ok("inner_fn" in sent(outer / "inner"), "the inner project can have its own yes")
    (tmp / "wide" / "private").mkdir(parents=True)
    (tmp / "wide" / "a.py").write_text("def wide_fn(): pass\n", encoding="utf-8")
    (tmp / "wide" / "private" / "b.py").write_text("def hidden_fn(): pass\n", encoding="utf-8")
    mapaccess.save((tmp / "wide").resolve(), True)
    mapaccess.save((tmp / "wide" / "private").resolve(), False)
    ok("wide_fn" in sent(tmp / "wide") and "hidden_fn" not in sent(tmp / "wide"), "never also counts for a folder without git inside an allowed one")

    # Another project at the same path
    spot = tmp / "spot"
    def project(name):
        (spot / ".git").mkdir(parents=True)
        (spot / ".git" / "description").write_text("x", encoding="utf-8")
        (spot / "x.py").write_text("def %s(): pass\n" % name, encoding="utf-8")
    project("old_fn")
    mapaccess.save(spot.resolve(), True)
    ok("old_fn" in sent(spot), "the project that was allowed is sent")
    (spot / "y.py").write_text("y = 1\n", encoding="utf-8")
    ok("old_fn" in sent(spot), "also after its files change")
    spot.rename(tmp / "moved")
    project("new_fn")
    ok(sent(spot) == "" and "ask  " in run("--list")[1], "a different project at that path needs its own yes, and --list says so")
    fresh = tmp / "fresh"
    fresh.mkdir()
    (fresh / "x.py").write_text("def fresh_fn(): pass\n", encoding="utf-8")
    mapaccess.save(fresh.resolve(), True)
    (fresh / ".git").mkdir()
    (fresh / ".git" / "description").write_text("x", encoding="utf-8")
    ok("fresh_fn" in sent(fresh), "git init in an allowed folder keeps the yes")
    path.write_text(json.dumps({os.path.normcase(str(proj.resolve())): True, os.path.normcase(str(other.resolve())): False}), encoding="utf-8")
    ok(sent(proj) == "" and mapaccess.answer_for(proj.resolve()) is None and mapaccess.answer_for(other.resolve()) is False, "from the first version: a yes is asked again, a never stays")

    # Turned off in the middle of a step
    from fuv_gemini import transport
    tools = [{"type": "function", "function": {"name": "read", "description": "r", "parameters": {}}}]
    keep = transport._open, transport.URL, transport._auth.token, transport._time.sleep, config.REQUESTS_LOG
    config.REQUESTS_LOG = str(tmp / "requests.jsonl")
    transport.URL, transport._auth.token, transport._time.sleep = "https://example.invalid", lambda *a, **k: "t", lambda s: None
    import urllib.error
    try:
        for when in ("before the first request", "before a retry"):
            bodies = []
            mapaccess.save(proj.resolve(), True)
            def fake_open(req, timeout=None):
                bodies.append(req.data.decode())
                if len(bodies) == 1 and when == "before a retry":
                    mapaccess.save(proj.resolve(), False)
                    raise urllib.error.HTTPError("https://example", 503, "busy", {}, io.BytesIO(b""))
                raise urllib.error.HTTPError("https://example", 400, "enough", {}, io.BytesIO(b""))
            transport._open = fake_open
            real_build = serve.build_prompt
            def build(*a, **k):
                out = real_build(*a, **k)
                if when == "before the first request":
                    mapaccess.save(proj.resolve(), False)
                return out
            serve.build_prompt = build
            try:
                serve.answer({"model": "neon", "tools": tools, "messages": [{"role": "user", "content": "private code"}]}, header_folder=str(proj), map_enabled=True)
            except RuntimeError as e:
                ended = str(e)
            finally:
                serve.build_prompt = real_build
            ok("HTTP 400" in ended and "private_code" not in bodies[-1] and len(bodies) == (1 if when.endswith("first request") else 2)
               and (len(bodies) == 1 or "private_code" in bodies[0]), "turned off %s: the step goes on without the map" % when)
    finally:
        transport._open, transport.URL, transport._auth.token, transport._time.sleep, config.REQUESTS_LOG = keep

    # The folder becomes part of a bigger git project between the check and the map
    (tmp / "big" / "part").mkdir(parents=True)
    (tmp / "big" / "part" / "x.py").write_text("def mine(): pass\n", encoding="utf-8")
    (tmp / "big" / "above.py").write_text("def above_only(): pass\n", encoding="utf-8")
    mapaccess.save((tmp / "big" / "part").resolve(), True)
    real_answer = mapaccess.answer_for
    def then_git(root):
        (tmp / "big" / ".git").mkdir(exist_ok=True)
        return real_answer(root)
    mapaccess.answer_for = then_git
    try:
        got = sent(tmp / "big" / "part")
    finally:
        mapaccess.answer_for = real_answer
    ok("mine" in got and "above" not in got, "the map stays in the folder that was allowed")
    ok(sent(tmp / "big" / "part") == "", "and the bigger project needs its own yes")

    body = {"model": "neon", "messages": [{"role": "user", "content": "hi"}]}
    said = serve.with_note(body, ("done", [], 5, 5), map_ask=True)
    ok("map --allow" in said[0] and said[0].endswith("done"), "the chat note says how to allow it")
    body["messages"] += [{"role": "assistant", "content": said[0]}, {"role": "user", "content": "more"}]
    ok(serve.with_note(body, ("done", [], 5, 5), map_ask=True)[0] == "done", "once per chat")
    ok(serve.with_note({"model": "neon", "messages": []}, ("", [("read", {})], 5, 5), map_ask=True)[0] == "", "never on a tool step")
finally:
    config.DATA_DIR, mapaccess.at_terminal, sys.argv = old_data, old_tty, old_argv
    shutil.rmtree(tmp, ignore_errors=True)

print("ALL PASS" if not fails else "%d FAILED" % len(fails))
sys.exit(1 if fails else 0)
