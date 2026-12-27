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
