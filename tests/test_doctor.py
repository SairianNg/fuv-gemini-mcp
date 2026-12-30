"""Offline tests for fuv-gemini doctor and fuv-gemini login."""
import contextlib, io, json, os, subprocess, sys, tempfile, urllib.error, urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import auth, cli, config, doctor as D, transport

_login_dir = tempfile.TemporaryDirectory()
LOGIN_FILE = os.path.join(_login_dir.name, "login.json")      # usable sign-in settings, made up
with open(LOGIN_FILE, "w", encoding="utf-8") as _f:
    _f.write('{"audience": "made-up"}')
fails = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


class _FakeResp:
    def __init__(self, payload, headers=None):
        self._raw = json.dumps(payload).encode()
        self.headers = headers or {}
    def read(self): return self._raw
    def __enter__(self): return self
    def __exit__(self, *exc): return False


def _http_err(code):
    return urllib.error.HTTPError("https://example.invalid", code, "HTTP %d" % code, {}, io.BytesIO(b""))


def _forbid(*a, **kw):
    raise AssertionError("doctor must never call auth.token() or auth.auto_login()")


def run_doctor(**overrides):
    saved = {
        "login_config": auth.LOGIN_CONFIG,
        "url": config.URL,
        "project": config.PROJECT,
        "which": D.shutil.which,
        "print_token": auth._print_token,
        "login_warning": auth.login_warning,
        "token": auth.token,
        "auto_login": auth.auto_login,
        "open": transport._open,
        "urlopen": D._local_open,
        "editors": D._editor_paths,
    }
    try:
        config.URL = overrides.get("url", "https://example.invalid/v1/assistants/default:streamAssist")
        config.PROJECT = "test-project"
        auth.LOGIN_CONFIG = overrides.get("login_config", LOGIN_FILE)
        D.shutil.which = overrides.get("which", lambda x: "/usr/bin/gcloud")
        auth._print_token = overrides.get("print_token", lambda: "secret-token-value")
        auth.login_warning = overrides.get("login_warning", lambda: None)
        auth.token = _forbid
        auth.auto_login = _forbid
        transport._open = overrides.get("open", lambda req, timeout=0: _FakeResp({"modelConfigs": {}}))
        D._local_open = overrides.get("urlopen", lambda url, timeout=0: _FakeResp({"data": [{"id": "neon"}]}))
        D._editor_paths = overrides.get("editors", lambda: [])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = D.doctor(overrides.get("port", 8799))
        return rc, buf.getvalue()
    finally:
        config.URL = saved["url"]
        config.PROJECT = saved["project"]
        auth.LOGIN_CONFIG = saved["login_config"]
        D.shutil.which = saved["which"]
        auth._print_token = saved["print_token"]
        auth.login_warning = saved["login_warning"]
        auth.token = saved["token"]
        auth.auto_login = saved["auto_login"]
        transport._open = saved["open"]
        D._local_open = saved["urlopen"]
        D._editor_paths = saved["editors"]


# 1. All ok -> exit 0, never prints token, never calls auth.token()/auto_login()
rc, out = run_doctor()
ok(rc == 0 and "FIX" not in out and "ok   settings" in out and "ok   gcloud" in out and "ok   signed in" in out and "ok   Google reachable" in out and "ok   fuv-gemini serve is running on port 8799" in out, "doctor: all ok exits 0")
ok("secret-token-value" not in out, "doctor: never prints the token")

# 2. HTTP 403 from Google still counts as reachable; login_warning is a note, not a failure
rc, out = run_doctor(open=lambda req, timeout=0: (_ for _ in ()).throw(_http_err(403)),
                     login_warning=lambda: "signed in 11.0 h ago")
ok(rc == 0 and "ok   Google reachable" in out and "note signed in 11.0 h ago" in out, "doctor: 403 is reachable and login_warning is a note")

# 3. Signed out -> FIX line and exit 1, Google check skipped
google_called = []
rc, out = run_doctor(print_token=lambda: "", open=lambda req, timeout=0: google_called.append(1))
ok(rc == 1 and "FIX  signed out: run fuv-gemini login" in out and not google_called, "doctor: signed out prints FIX and exits 1")

# 4. Serve down -> FIX line and exit 1
rc, out = run_doctor(urlopen=lambda url, timeout=0: (_ for _ in ()).throw(urllib.error.URLError("refused")), port=9000)
ok(rc == 1 and "FIX  fuv-gemini serve is not running on port 9000" in out, "doctor: serve down prints FIX and exits 1")

# 5. Another program on the serve port -> distinct FIX line (including non-list data)
rc, out = run_doctor(urlopen=lambda url, timeout=0: _FakeResp({"data": [{"id": "other"}]}))
ok(rc == 1 and "another program" in out, "doctor: non-fuv server on port is identified")
rc, out = run_doctor(urlopen=lambda url, timeout=0: _FakeResp({"data": 1}))
ok(rc == 1 and "another program" in out, "doctor: non-list data from another program is classified as other")

# 6. Network error reaching Google -> FIX line
rc, out = run_doctor(open=lambda req, timeout=0: (_ for _ in ()).throw(urllib.error.URLError("offline")))
ok(rc == 1 and "FIX  can't reach Google: check your internet connection" in out, "doctor: network error prints FIX")

# 7. Editor config check (notes only, never causes failure)
with tempfile.TemporaryDirectory() as td:
    cfg = os.path.join(td, "opencode.jsonc")
    with open(cfg, "w", encoding="utf-8") as f:
        f.write('// comment\n{"baseURL": "http://127.0.0.1:8799/v1"}\n')
    rc, out = run_doctor(editors=lambda: [("OpenCode", cfg)])
    ok(rc == 0 and "points at 127.0.0.1:8799" in out, "doctor: editor config pointing at serve port")
    rc, out = run_doctor(port=8800, editors=lambda: [("OpenCode", cfg)])
    ok(rc == 0 and "does not point at 127.0.0.1:8800" in out, "doctor: editor config mismatch is a note, not a failure")
    with open(cfg, "w", encoding="utf-8") as f:
        f.write('{"api_url": "http://localhost:8799/v1"}\n')
    rc, out = run_doctor(editors=lambda: [("Zed", cfg)])
    ok(rc == 0 and "points at 127.0.0.1:8799" in out and "does not" not in out and "127.0.0.1:8799/v1" in out, "doctor: localhost:PORT counts as pointing at serve and warns about IPv6")

# 8. CLI login and doctor argument parsing (with sign-in faked; never runs real gcloud)
saved_auto = auth.auto_login
saved_pt = auth._print_token
saved_argv = sys.argv[:]
saved_env = os.environ.get("FUV_GEMINI_AUTO_LOGIN")
saved_doc = cli.doctor
saved_cfg, auth.LOGIN_CONFIG = auth.LOGIN_CONFIG, LOGIN_FILE
saved_ids, (config.PROJECT, config.ENGINE) = (config.PROJECT, config.ENGINE), ("p", "e")   # saved: login looks nothing up
try:
    calls = []
    os.environ["FUV_GEMINI_AUTO_LOGIN"] = "0"
    def fake_auto(why, force=False):
        calls.append((why, force))
        return True
    auth.auto_login = fake_auto
    auth._print_token = lambda: "tok-after-login"
    sys.argv = ["fuv-gemini", "login"]
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            cli.main()
        code = 0
    except SystemExit as e:
        code = e.code
    ok(code == 0 and calls == [("signing in", True)] and buf.getvalue().strip() == "signed in", "cli login: calls auto_login(force=True) and exits 0")

    auth._print_token = lambda: ""
    sys.argv = ["fuv-gemini", "login"]
    err_buf = io.StringIO()
    try:
        with contextlib.redirect_stderr(err_buf):
            cli.main()
        code = 0
    except SystemExit as e:
        code = e.code
    ok(code == 1 and "no access token" in err_buf.getvalue(), "cli login: exits 1 when no token after sign-in")

    sys.argv = ["fuv-gemini", "login", "--bogus"]
    try:
        cli.main()
        code = 0
    except SystemExit as e:
        code = e.code
    ok(isinstance(code, str) and "usage: fuv-gemini login" in code, "cli login: rejects extra args")

    doc_ports = []
    cli.doctor = lambda p: (doc_ports.append(p) or 0)
    sys.argv = ["fuv-gemini", "doctor", "--port", "9123"]
    try:
        cli.main()
        code = 0
    except SystemExit as e:
        code = e.code
    ok(code == 0 and doc_ports == [9123], "cli doctor: passes --port to doctor()")
finally:
    auth.auto_login = saved_auto
    auth._print_token = saved_pt
    sys.argv = saved_argv
    cli.doctor = saved_doc
    auth.LOGIN_CONFIG = saved_cfg
    config.PROJECT, config.ENGINE = saved_ids
    if saved_env is None:
        os.environ.pop("FUV_GEMINI_AUTO_LOGIN", None)
    else:
        os.environ["FUV_GEMINI_AUTO_LOGIN"] = saved_env

# 8b. Without the FUV settings: say which file is missing, and never start a sign-in that cannot work
with tempfile.TemporaryDirectory() as tmp:
    missing = os.path.join(tmp, "fuv-wif-login.json")
    for over in ({"url": None}, {"login_config": missing}, {"url": None, "login_config": missing}):
        rc, out = run_doctor(print_token=lambda: "", **over)
        ok(rc == 1 and "FIX  " + config.NO_SETTINGS in out and "ok   settings" not in out, "doctor: names the missing file (%s)" % sorted(over))
    ok("fix the settings first" in out, "doctor: says to fix the settings before signing in")
    keep = auth.LOGIN_CONFIG, auth.auto_login, auth.phone_login
    try:
        auth.LOGIN_CONFIG = missing
        started = []
        auth.auto_login = lambda *a, **k: started.append(1)
        auth.phone_login = lambda *a, **k: started.append(1)
        for phone in (False, True):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = cli.login(phone=phone)
            ok(rc == 1 and not started and config.NO_ADDRESS in err.getvalue(), "login without the sign-in settings: explains, starts no sign-in (phone=%s)" % phone)
    finally:
        auth.LOGIN_CONFIG, auth.auto_login, auth.phone_login = keep

    keep = config.SETTINGS, config.LOGIN_CONFIG, config.PROJECT, config.ENGINE
    try:
        config.SETTINGS, config.LOGIN_CONFIG = os.path.join(tmp, "a", "settings.json"), os.path.join(tmp, "b", "login.json")
        shared = os.path.join(tmp, "fuv-settings.json")
        def quiet(fn, *a):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                return fn(*a), out.getvalue() + err.getvalue()
        path = "locations/global/workforcePools/pool-1/providers/prov-1"
        good = "https://auth.cloud.google/signin/" + path
        def enc(a): return urllib.parse.quote(a, safe="")
        # what the browser shows after signing out: the ids are only in the query, after an "&"
        signed_out = ("https://auth.cloud.google/select-session?continueUrl=" + enc("https://vertexaisearch.cloud.google/home/cid/1?csesidx=2")
                      + "&provider_name=" + enc(path) + "&wiffid=abc")
        for bad in ("https://vertexaisearch.cloud.google.com/home/cid/1", "https://auth.cloud.google/signin", "https://example.invalid/" + path,
                    "https://auth.cloud.google.example.invalid/" + path, "https://evilcloud.google/" + path, "http://auth.cloud.google/" + path,
                    "https://[bad/" + path):
            rc, said = quiet(cli.setup, bad)
            ok(rc == 1 and config.ADDRESS_STEPS in said and not os.path.exists(config.LOGIN_CONFIG), "setup refuses %s and shows the steps" % bad[:60])
        for a in (signed_out, good, good + "?continueUrl=https://vertexaisearch.cloud.google/home/cid/1&hl=en", ' "%s" ' % good,
                  "https://auth.cloud.google/x?next=" + enc(good), "https://auth.cloud.google/x?next=" + enc(enc(good))):
            made = cli._login_config(a)
            ok(made and made["audience"] == "//iam.googleapis.com/" + path and made["auth_url"].startswith("https://auth.cloud.google/"), "reads pool and provider: %s" % a[:70])

        class _In(io.StringIO):
            def isatty(self): return True
        def guided(typed):
            old, sys.stdin = sys.stdin, typed
            try:
                return quiet(cli.setup_guided)
            finally:
                sys.stdin = old
        config.PROJECT, config.ENGINE = None, None
        for typed, name in ((io.StringIO(good + "\n"), "no terminal"), (_In(""), "input closed"), (_In("\n"), "only Enter")):
            rc, said = guided(typed)
            ok(rc == 1 and "NOT READY" in said and config.ADDRESS_STEPS in said and not os.path.exists(config.LOGIN_CONFIG), "guided setup, %s: says what to do, fails" % name)
        rc, said = guided(_In(signed_out + "\n"))
        ok(rc == 0 and os.path.exists(config.LOGIN_CONFIG) and "fuv-gemini login" in said and "missing" not in said, "guided setup saves the pasted address; nothing else is asked for")
        rc, said = guided(_In(""))
        ok(rc == 0 and config.NO_PROJECT in said and "Paste" not in said, "guided setup does not ask again for a saved address")
        for broken in ("", "{}", "[]", "not json"):
            with open(config.LOGIN_CONFIG, "w", encoding="utf-8") as f:
                f.write(broken)
            rc, said = guided(_In(""))
            ok(rc == 1 and "NOT READY" in said, "guided setup asks again when the saved sign-in settings are %r" % broken)
        rc, said = guided(_In(signed_out + "\n"))
        ok(rc == 0 and config.has_login_config(config.LOGIN_CONFIG), "and the pasted address repairs them")
        if os.name == "posix":
            ok(os.stat(config.LOGIN_CONFIG).st_mode & 0o777 == 0o600, "the sign-in settings are private")
            modes, real_dump = [], json.dump
            json.dump = lambda d, f, **k: (modes.append(os.fstat(f.fileno()).st_mode & 0o777), real_dump(d, f, **k))
            try:
                cli._save_private(os.path.join(tmp, "c", "new.json"), {"a": 1})
            finally:
                json.dump = real_dump
            ok(modes == [0o600], "a new settings file is private before anything is written")
        config.PROJECT, config.ENGINE = "p", "e"
        rc, said = guided(_In(""))
        ok(rc == 0 and said.strip() == "FUV settings: already saved", "guided setup with everything saved asks nothing")

        cli._save_private(config.SETTINGS, {"browser": "firefox"})
        config.PROJECT, config.ENGINE = None, None
        keep_login = auth.LOGIN_CONFIG, auth.auto_login, auth._print_token, transport._open
        try:
            auth.LOGIN_CONFIG, auth.auto_login, auth._print_token = config.LOGIN_CONFIG, lambda *a, **k: True, lambda: "tok"
            for projects, want in (([], None), (["a", "b"], None), (["a"], "a")):
                transport._open = lambda req, timeout=0: _FakeResp({"projects": [{"projectId": p, "lifecycleState": "ACTIVE"} for p in projects] + [{"projectId": "old", "lifecycleState": "DELETE_REQUESTED"}]})
                rc, said = quiet(cli.login)
                ok(rc == 0 and config._settings().get("project") == want and config._settings()["browser"] == "firefox", "login with %d projects saves %s and keeps your own settings" % (len(projects), want))
            transport._open = lambda req, timeout=0: (_ for _ in ()).throw(_http_err(403))
            rc, said = quiet(cli.login)
            ok(rc == 0 and "could not look up" in said, "login: a failed project lookup does not undo the sign-in")
            pages = [{"projects": [{"projectId": "a", "lifecycleState": "ACTIVE"}], "nextPageToken": "t&2"},
                     {"projects": [{"projectId": "b", "lifecycleState": "ACTIVE"}]}]
            urls = []
            transport._open = lambda req, timeout=0: (urls.append(req.full_url), _FakeResp(pages[len(urls) - 1]))[1]
            ok(transport.list_projects("tok") == ["a", "b"] and urls[1].endswith("?pageToken=t%262"), "the project lookup reads every page")
            transport._open = lambda req, timeout=0: _FakeResp(pages[1])
            real_save, cli._save_ids = cli._save_ids, lambda **k: (_ for _ in ()).throw(PermissionError("read-only"))
            try:
                rc, said = quiet(cli.login)
            finally:
                cli._save_ids = real_save
            ok(rc == 0 and "could not be saved" in said and "found and saved" not in said, "login: a failed save does not undo the sign-in")
        finally:
            auth.LOGIN_CONFIG, auth.auto_login, auth._print_token, transport._open = keep_login
        os.remove(config.SETTINGS); os.remove(config.LOGIN_CONFIG)
        config.PROJECT, config.ENGINE = None, None
        rc, said = quiet(cli.share_settings, shared)
        ok(rc == 1 and not os.path.exists(shared), "setup --share without settings: writes nothing")
        first = {"project": "p-1", "engine": "e-1", "login_config": {"audience": "aud-1", "auth_url": "u"}}
        src = os.path.join(tmp, "first.json")
        with open(src, "w", encoding="utf-8") as f:
            json.dump(first, f)
        rc, said = quiet(cli.setup, src)
        config.PROJECT, config.ENGINE = config._settings()["project"], config._settings()["engine"]
        real_dump, json.dump = json.dump, lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        try:
            rc2, said = quiet(cli.share_settings, shared)
        finally:
            json.dump = real_dump
        ok(rc2 == 1 and not os.path.exists(shared), "setup --share leaves no half-written file")
        rc2, said = quiet(cli.share_settings, shared)
        with open(shared, encoding="utf-8") as f:
            ok(rc == rc2 == 0 and json.load(f) == first, "setup --share gives back the file that setup read")
        ok(not any(v in said for v in ("p-1", "e-1", "aud-1")), "setup --share does not print the ids")
        with open(shared, "w", encoding="utf-8") as f:
            f.write("mine")
        rc, said = quiet(cli.share_settings, shared)
        with open(shared, encoding="utf-8") as f:
            ok(rc == 1 and f.read() == "mine", "setup --share never overwrites a file")
    finally:
        config.SETTINGS, config.LOGIN_CONFIG, config.PROJECT, config.ENGINE = keep

# 8c. The engine id is made from the project id: the sign-in address and the project are enough. A saved or set one still wins.
with tempfile.TemporaryDirectory() as tmp:
    base = {k: v for k, v in os.environ.items() if not k.startswith("FUV_GEMINI_")}
    base.update(LOCALAPPDATA=tmp, HOME=tmp, USERPROFILE=tmp, FUV_GEMINI_PROJECT="p-1")
    for more, want in (({}, "p-1_" + config.ENGINE_NUMBER), ({"FUV_GEMINI_ENGINE": "e-1"}, "e-1")):
        r = subprocess.run([sys.executable, "-c", "from fuv_gemini import config; print(config.URL)"], env=dict(base, **more),
                           cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), capture_output=True, text=True)
        ok("/projects/p-1/" in r.stdout and "/engines/%s/" % want in r.stdout, "engine id: %s" % ("set by hand" if more else "made from the project"))

# 9. auto_login(force=True) ignores FUV_GEMINI_AUTO_LOGIN=0
saved_env = os.environ.get("FUV_GEMINI_AUTO_LOGIN")
saved_desktop = auth._desktop_env
saved_run = auth._run_login
saved_lock = auth._Lock
class _NoLock:
    def __init__(self, p, *a, **kw): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
try:
    os.environ["FUV_GEMINI_AUTO_LOGIN"] = "0"
    auth._desktop_env = lambda: {"DISPLAY": ":0"}
    ran = []
    auth._run_login = lambda env: (ran.append(True) or 0)
    auth._Lock = _NoLock
    ok(auth.auto_login("test") is False and not ran, "auto_login(force=False) respects FUV_GEMINI_AUTO_LOGIN=0")
    with contextlib.redirect_stderr(io.StringIO()):
        res = auth.auto_login("test", force=True)
    ok(res is True and ran == [True], "auto_login(force=True) runs even when FUV_GEMINI_AUTO_LOGIN=0")
finally:
    auth._desktop_env = saved_desktop
    auth._run_login = saved_run
    auth._Lock = saved_lock
    if saved_env is None:
        os.environ.pop("FUV_GEMINI_AUTO_LOGIN", None)
    else:
        os.environ["FUV_GEMINI_AUTO_LOGIN"] = saved_env

ok(auth.LOGIN_HINT == "fuv-gemini login", "auth.LOGIN_HINT is 'fuv-gemini login'")

# 10. probe_serve / serve_repo_map parses X-Fuv-Repo-Map header ('1', '0', missing, other, down)
_saved_lo = D._local_open
try:
    D._local_open = lambda url, timeout=0: _FakeResp({"data": [{"id": "neon"}]}, {"X-Fuv-Repo-Map": "1"})
    ok(D.probe_serve(8799) == ("running", True) and D.serve_repo_map(8799) is True, "probe_serve: parses X-Fuv-Repo-Map: 1")
    D._local_open = lambda url, timeout=0: _FakeResp({"data": [{"id": "neon"}]}, {"X-Fuv-Repo-Map": "0"})
    ok(D.probe_serve(8799) == ("running", False) and D.serve_repo_map(8799) is False, "probe_serve: parses X-Fuv-Repo-Map: 0")
    D._local_open = lambda url, timeout=0: _FakeResp({"data": [{"id": "neon"}]})
    ok(D.probe_serve(8799) == ("running", None) and D.serve_repo_map(8799) is None, "probe_serve: returns None when header missing")
    D._local_open = lambda url, timeout=0: _FakeResp({"data": [{"id": "other"}]}, {"X-Fuv-Repo-Map": "1"})
    ok(D.probe_serve(8799) == ("other", None), "probe_serve: ignores header for non-fuv server")
    D._local_open = lambda url, timeout=0: (_ for _ in ()).throw(urllib.error.URLError("refused"))
    ok(D.probe_serve(8799) == ("down", None), "probe_serve: returns ('down', None) on connection error")
finally:
    D._local_open = _saved_lo

print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
sys.exit(bool(fails))
