import atexit, contextlib, io, json, os, shutil, sys, tempfile, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fuv_gemini.auth as auth
import fuv_gemini.config as config
import fuv_gemini.transport as transport

_LOG_DIR = tempfile.mkdtemp(prefix="fuv-auth-test-")     # these fake requests must not reach the real log
atexit.register(shutil.rmtree, _LOG_DIR, True)
config.REQUESTS_LOG = os.path.join(_LOG_DIR, "requests.jsonl")

fails = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


class _FakeProc:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.returncode = stdout, returncode


class _FakeResp:
    def __init__(self, payload):
        self._buf = io.BytesIO(json.dumps(payload).encode())
    def read(self, n=-1): return self._buf.read(n)
    def read1(self, n=-1): return self._buf.read(n)
    def __enter__(self): return self
    def __exit__(self, *exc): return False


class _DummyLock:
    def __init__(self, path, on_wait=None): self.path = path
    def __enter__(self): return self
    def __exit__(self, *exc): return False


def _http_err(code, body="err"):
    return urllib.error.HTTPError("https://example.invalid", code, "HTTP %d" % code, {}, io.BytesIO(body.encode()))


# Isolate from real gcloud, real credentials.db, and real network.
_TMP = tempfile.TemporaryDirectory()
_CRED = os.path.join(_TMP.name, "credentials.db")
open(_CRED, "wb").close()
os.utime(_CRED, (1000, 1000))
auth.GCLOUD_DIR = _TMP.name
_RealLock, auth._Lock = auth._Lock, _DummyLock
transport.URL = "https://example.invalid/v1/assistants/default:streamAssist"
transport.PROJECT = "test-project"

_orig_monotonic = time.monotonic
_now = [1000.0]
_gcloud_calls, _gcloud_tokens, _gcloud_hook = [], [], [None]


def _fake_subproc_run(cmd, *a, **kw):
    _gcloud_calls.append(list(cmd))
    if _gcloud_hook[0] is not None:
        return _gcloud_hook[0](cmd, *a, **kw)
    if "print-access-token" in cmd:
        tok = _gcloud_tokens.pop(0) if _gcloud_tokens else "tok-default"
        if isinstance(tok, Exception):
            raise tok
        return _FakeProc("", 1) if tok is None else _FakeProc(tok + "\n", 0)
    return _FakeProc("", 0)


auth.subprocess.run = _fake_subproc_run


def _reset(tokens=None, now=1000.0, hook=None, fake_clock=True):
    auth.clear_token()
    _gcloud_calls.clear()
    _gcloud_tokens[:] = list(tokens or [])
    _gcloud_hook[0] = hook
    _now[0] = now
    time.monotonic = (lambda: _now[0]) if fake_clock else _orig_monotonic
    os.utime(_CRED, (1000, 1000))
    os.environ["FUV_GEMINI_AUTO_LOGIN"] = "0"


# 1. Reuse within TTL
_reset(["t1", "t2"])
a, b = auth.token(), auth.token()
_now[0] += auth.TOKEN_TTL - 0.1
c = auth.token()
ok(a == "t1" and b == "t1" and c == "t1", "token reused within TTL")
ok(len(_gcloud_calls) == 1, "gcloud called once within TTL")

# 2. Expiry at/after TTL
_now[0] += 0.2
d = auth.token()
ok(d == "t2" and len(_gcloud_calls) == 2, "expired token triggers fresh gcloud call")

# 3. 401 then success (ask, _assist_raw, list_models)
_reset(["stale-1", "fresh-1"])
seen_auth = []


def _urlopen_401_once(req, timeout=0):
    seen_auth.append(req.get_header("Authorization"))
    if len(seen_auth) == 1:
        raise _http_err(401, '{"error":{"message":"expired"}}')
    return _FakeResp([{"answer": {"state": "SUCCEEDED", "replies": [{"groundedContent": {"content": {"text": "hello"}}}]}}])


transport._open = _urlopen_401_once
out, _ = transport.ask("hi")
ok(out == "hello", "ask succeeds after single 401 retry")
ok(seen_auth == ["Bearer stale-1", "Bearer fresh-1"], "ask retries with refreshed token")
ok(len(_gcloud_calls) == 2, "gcloud called twice on 401 recovery")
ok(auth.token() == "fresh-1" and len(_gcloud_calls) == 2, "fresh token cached after 401 recovery")

_reset(["stale-2", "fresh-2"])
seen_auth.clear()
txt, state, _ = transport._assist_raw("hi", "pro")
ok(txt == "hello" and state == "SUCCEEDED", "_assist_raw succeeds after single 401 retry")
ok(seen_auth == ["Bearer stale-2", "Bearer fresh-2"], "_assist_raw retries with refreshed token")

_reset(["stale-3", "fresh-3"])
seen_auth.clear()


def _urlopen_models_401(req, timeout=0):
    seen_auth.append(req.get_header("Authorization"))
    if len(seen_auth) == 1:
        raise _http_err(401, "unauthorized")
    return _FakeResp({"modelConfigs": {"gemini-2.5-pro": "MODEL_ENABLED"}})


transport._open = _urlopen_models_401
with contextlib.redirect_stdout(io.StringIO()):
    transport.list_models()
ok(seen_auth == ["Bearer stale-3", "Bearer fresh-3"], "list_models retries once on 401")

# 4. 401 twice -> error, no third try
_reset(["bad-1", "bad-2", "unused-3"])
seen_auth.clear()


def _urlopen_always_401(req, timeout=0):
    seen_auth.append(req.get_header("Authorization"))
    raise _http_err(401, '{"error":{"message":"still bad"}}')


transport._open = _urlopen_always_401
for fn, label in [(lambda: transport.ask("hi"), "ask"), (lambda: transport._assist_raw("hi", "pro"), "_assist_raw")]:
    _reset(["bad-1", "bad-2", "unused-3"])
    seen_auth.clear()
    err_msg = ""
    try:
        fn()
    except RuntimeError as e:
        err_msg = str(e)
    ok("HTTP 401" in err_msg, label + " raises HTTP 401 after second 401")
    ok(len(seen_auth) == 2 and len(_gcloud_calls) == 2, label + " retries 401 at most once")

# 5. New sign-in forgets cached token (credentials.db mtime change AND auto_login success)
_reset(["before-db", "after-db"])
ok(auth.token() == "before-db", "initial token fetched before credentials.db change")
os.utime(_CRED, (2000, 2000))
ok(auth.token() == "after-db" and len(_gcloud_calls) == 2, "credentials.db change invalidates cached token")

_reset(["before-login", "after-login"])
ok(auth.token() == "before-login", "initial token fetched before auto_login")
os.environ["FUV_GEMINI_AUTO_LOGIN"] = "1"
old_desktop = auth._desktop_env
auth._desktop_env = lambda: {"DISPLAY": ":0"}
real_login, auth._run_login = auth._run_login, lambda env: 0
with contextlib.redirect_stderr(io.StringIO()):
    logged_in = auth.auto_login("test renew")
auth._desktop_env, auth._run_login = old_desktop, real_login
ok(logged_in is True, "auto_login succeeds with fake gcloud")
ok(auth.token() == "after-login", "auto_login success invalidates cached token")

# 6. Two threads call token() at once -> only one gcloud call
_reset(fake_clock=False)
entered, release, concurrent_calls, results = threading.Event(), threading.Event(), [0], []


def _slow_gcloud(cmd, *a, **kw):
    concurrent_calls[0] += 1
    entered.set()
    release.wait(timeout=2.0)
    return _FakeProc("shared-tok\n", 0)


_gcloud_hook[0] = _slow_gcloud
t1 = threading.Thread(target=lambda: results.append(auth.token()))
t2 = threading.Thread(target=lambda: results.append(auth.token()))
t1.start()
entered.wait(timeout=2.0)
t2.start()
time.sleep(0.05)
release.set()
t1.join(timeout=2.0)
t2.join(timeout=2.0)
ok(results == ["shared-tok", "shared-tok"], "both threads receive the same token")
ok(concurrent_calls[0] == 1, "two concurrent threads invoke gcloud only once")

# 7. prefetch_token: daemon thread warms cache, and fails quietly without browser/print/raise
_reset(["prefetched-tok"], fake_clock=False)
th = auth.prefetch_token()
ok(th is not None and th.daemon, "prefetch_token uses a daemon thread")
th.join(timeout=2.0)
ok(auth.token() == "prefetched-tok" and len(_gcloud_calls) == 1, "prefetch_token warms cache for token()")

auto_login_called = [0]
old_auto_login = auth.auto_login
auth.auto_login = lambda why: (auto_login_called.__setitem__(0, auto_login_called[0] + 1) or False)
for fail_val, label in [(None, "gcloud non-zero"), (OSError("no gcloud"), "gcloud OSError")]:
    _reset([fail_val], fake_clock=False)
    out_buf, err_buf = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        th = auth.prefetch_token()
        if th:
            th.join(timeout=2.0)
    ok(auto_login_called[0] == 0, "prefetch never calls auto_login on " + label)
    ok(out_buf.getvalue() == "" and err_buf.getvalue() == "", "prefetch prints nothing on " + label)
auth.auto_login = old_auto_login
time.monotonic = _orig_monotonic

# --- fuv-gemini login --phone: gcloud's no-browser sign-in, typed into this terminal
class _TTY(io.StringIO):
    def __init__(self, tty): super().__init__(); self._t = tty
    def isatty(self): return self._t
class _P:
    made = []
    def __init__(self, cmd, **kw): _P.made.append((cmd, kw)); self.pid = 1; self.killed = False
    def wait(self, timeout=None):
        if _P.mode == "slow" and not self.killed: raise auth.subprocess.TimeoutExpired("gcloud", timeout)
        return 0 if _P.mode == "ok" else 1
    def kill(self): self.killed = True
real_popen, real_stdin, real_run = auth.subprocess.Popen, sys.stdin, auth.subprocess.run
auth.subprocess.Popen = _P; auth.subprocess.run = lambda *a, **k: auth.subprocess.CompletedProcess(a, 0, "", "")   # no DISPLAY: it asks systemctl
try:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        sys.stdin = _TTY(False); ok(auth.phone_login() is False and not _P.made, "--phone without a terminal: refuses, starts nothing")
        sys.stdin = _TTY(True); _P.mode = "ok"
        ok(auth.phone_login() is True, "--phone: sign-in finished -> True")
        cmd, kw = _P.made[-1]
        ok(cmd[-1] == "--no-launch-browser" and any(c.startswith("--login-config=") for c in cmd), "--phone runs gcloud's no-browser sign-in with the FUV login config")
        ok("stdin" not in kw and "stdout" not in kw, "--phone shows the link and reads the code in this terminal")
        _P.mode = "fail"; ok(auth.phone_login() is False, "--phone: gcloud failed -> False")
        _P.mode = "slow"; ok(auth.phone_login() is False and "did not finish" in err.getvalue(), "--phone: nobody pastes the code -> stopped after the wait")
    from fuv_gemini import cli
    calls = []
    real_pl, real_al, real_pt = auth.phone_login, auth.auto_login, auth._print_token
    auth.phone_login = lambda: calls.append("phone") or True
    auth.auto_login = lambda why, force=False: calls.append("browser") or True
    auth._print_token = lambda: "tok"
    from fuv_gemini import config as _config
    _login_dir = tempfile.TemporaryDirectory()
    login_file = os.path.join(_login_dir.name, "login.json")
    with open(login_file, "w", encoding="utf-8") as f:
        f.write('{"audience": "made-up"}')
    real_cfg, auth.LOGIN_CONFIG = auth.LOGIN_CONFIG, login_file
    real_ids, (_config.PROJECT, _config.ENGINE) = (_config.PROJECT, _config.ENGINE), ("p", "e")   # saved: login looks nothing up
    with contextlib.redirect_stdout(io.StringIO()):
        ok(cli.login(phone=True) == 0 and cli.login() == 0 and calls == ["phone", "browser"], "login --phone uses the phone sign-in, plain login the browser")
    auth.phone_login, auth.auto_login, auth._print_token = real_pl, real_al, real_pt
    auth.LOGIN_CONFIG = real_cfg
    _config.PROJECT, _config.ENGINE = real_ids
finally:
    auth.subprocess.Popen, sys.stdin, auth.subprocess.run = real_popen, real_stdin, real_run

_TMP.cleanup()
# A job start renews the sign-in while a question asks for a token: each needs what the other holds.
_home = tempfile.TemporaryDirectory()
_cred2 = os.path.join(_home.name, "credentials.db")
open(_cred2, "wb").close()
_keep_dir, auth.GCLOUD_DIR = auth.GCLOUD_DIR, _home.name
_done, _opened, _logins, _got = [False], threading.Event(), [], []
def _slow_login(env):
    _logins.append(1); _opened.set(); time.sleep(.3); _done[0] = True; os.utime(_cred2); return 0
_keep = auth._Lock, auth._run_login, auth._print_token, os.environ.get("HOME"), os.environ.get("USERPROFILE"), os.environ.get("DISPLAY"), os.environ.get("FUV_GEMINI_AUTO_LOGIN")
auth._Lock, auth._run_login, auth._print_token = _RealLock, _slow_login, lambda: "tok-new" if _done[0] else ""
os.environ.update(HOME=_home.name, USERPROFILE=_home.name, DISPLAY=":0", FUV_GEMINI_AUTO_LOGIN="1")
os.utime(_cred2, (time.time() - 11 * 3600,) * 2)
auth.clear_token()
with contextlib.redirect_stderr(io.StringIO()):
    _a = threading.Thread(target=auth.renew_if_old, daemon=True); _a.start(); _opened.wait(5)
    _b = threading.Thread(target=lambda: _got.append(auth.token()), daemon=True); _b.start()
    _a.join(5); _b.join(5)
ok(not _a.is_alive() and not _b.is_alive() and _got == ["tok-new"] and len(_logins) == 1, "renewing and asking for a token at once: no deadlock, one sign-in")
auth._Lock, auth._run_login, auth._print_token = _keep[:3]
auth.GCLOUD_DIR = _keep_dir
_home.cleanup()
for _k, _v in zip(("HOME", "USERPROFILE", "DISPLAY", "FUV_GEMINI_AUTO_LOGIN"), _keep[3:]):
    os.environ.pop(_k, None) if _v is None else os.environ.update({_k: _v})

# --- Issue #13: remote terminal sign-in (waiting notice, --phone skips lock, SSH hint, timeout cooldown)
_rhome = tempfile.TemporaryDirectory()
_rcred = os.path.join(_rhome.name, "credentials.db")
open(_rcred, "wb").close()
_rkeep = (
    auth.GCLOUD_DIR, auth._Lock, auth._run_login, auth._print_token,
    auth.subprocess.Popen, sys.stdin, auth.LOGIN_WAIT, auth.LOGIN_COOLDOWN,
    os.environ.get("HOME"), os.environ.get("USERPROFILE"), os.environ.get("DISPLAY"),
    os.environ.get("SSH_CONNECTION"), os.environ.get("FUV_GEMINI_AUTO_LOGIN"),
)
try:
    auth.GCLOUD_DIR = _rhome.name
    auth._Lock = _RealLock
    os.environ.update(HOME=_rhome.name, USERPROFILE=_rhome.name, DISPLAY=":0", FUV_GEMINI_AUTO_LOGIN="1")
    os.environ.pop("SSH_CONNECTION", None)
    auth._LOGIN_COOLDOWN_UNTIL = 0.0
    auth.clear_token()

    # 13a & 13b: while a browser sign-in holds the lock, another login announces the wait at once,
    # and login --phone does NOT wait behind the lock.
    lock_path = os.path.expanduser("~/.cache/fuv-gemini/login.lock")
    phone_ran = threading.Event()
    class _PhoneP:
        def __init__(self, cmd, **kw): self.pid = 2
        def wait(self, timeout=None): phone_ran.set(); return 0
        def kill(self): pass
    auth.subprocess.Popen = _PhoneP
    sys.stdin = _TTY(True)
    auth._run_login = lambda env: 0
    auth._print_token = lambda: ""

    wait_err = io.StringIO()
    with _RealLock(lock_path):
        # phone_login must finish immediately even while login.lock is held
        with contextlib.redirect_stderr(io.StringIO()):
            pt = threading.Thread(target=auth.phone_login, daemon=True)
            pt.start()
            pt.join(timeout=2.0)
        ok(not pt.is_alive() and phone_ran.is_set(), "login --phone does not wait behind a held login lock")

        # a second browser sign-in prints a waiting message right away with the timeout
        auth.LOGIN_WAIT = 300
        def _waiter():
            with contextlib.redirect_stderr(wait_err):
                auth.auto_login("signing in", force=True)
        wt = threading.Thread(target=_waiter, daemon=True)
        wt.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and "another sign-in" not in wait_err.getvalue():
            time.sleep(0.05)
        ok("another sign-in is already running" in wait_err.getvalue() and "300 s" in wait_err.getvalue()
           and "login --remote" in wait_err.getvalue(),
           "waiting on login lock announces it at once with wait time and --remote hint")
    wt.join(timeout=2.0)

    # 13c: SSH / remote terminal suggests --remote
    os.environ["SSH_CONNECTION"] = "10.0.0.1 54321 10.0.0.2 22"
    ssh_err = io.StringIO()
    with contextlib.redirect_stderr(ssh_err):
        auth.auto_login("signing in", force=True)
    ok("login --remote" in ssh_err.getvalue(), "SSH session suggests fuv-gemini login --remote")
    os.environ.pop("SSH_CONNECTION", None)

    # 13d: after a sign-in times out, serve/token does not open another one during cooldown
    auth._LOGIN_COOLDOWN_UNTIL = 0.0
    auth.LOGIN_COOLDOWN = 300
    auth.clear_token()
    attempts = [0]
    def _timeout_login(env):
        attempts[0] += 1
        raise auth.subprocess.TimeoutExpired("gcloud", 300)
    auth._run_login = _timeout_login
    auth._print_token = lambda: ""
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            auth.token()
            ok(False, "first timed-out token() raises Not signed in")
        except RuntimeError as e:
            ok("Not signed in" in str(e), "first timed-out token() raises Not signed in")
        try:
            auth.token()
            ok(False, "second token() during cooldown raises Not signed in")
        except RuntimeError as e:
            ok("Not signed in" in str(e), "second token() during cooldown raises Not signed in")
    ok(attempts[0] == 1, "after a timeout, auto_login is skipped during cooldown (1 attempt, not 2)")

    # explicit force=True still runs even during cooldown, and success clears cooldown
    auth._run_login = lambda env: (attempts.__setitem__(0, attempts[0] + 1) or 0)
    with contextlib.redirect_stderr(io.StringIO()):
        ok(auth.auto_login("signing in", force=True) is True and attempts[0] == 2,
           "explicit login (force=True) runs during cooldown and clears it")
    ok(auth._LOGIN_COOLDOWN_UNTIL == 0.0, "successful login resets cooldown")

    # remote recovery: if credentials.db updates while auto_login fails, token() picks it up and clears cooldown
    auth._LOGIN_COOLDOWN_UNTIL = 0.0
    auth.clear_token()
    def _fail_after_remote(env):
        os.utime(_rcred, (time.time() + 10,) * 2)
        raise auth.subprocess.TimeoutExpired("gcloud", 300)
    auth._run_login = _fail_after_remote
    tok_calls = [0]
    def _tok_after_remote():
        tok_calls[0] += 1
        return "" if tok_calls[0] == 1 else "tok-from-remote"
    auth._print_token = _tok_after_remote
    with contextlib.redirect_stderr(io.StringIO()):
        got = auth.token()
    ok(got == "tok-from-remote" and auth._LOGIN_COOLDOWN_UNTIL == 0.0,
       "token() picks up remote sign-in after browser timeout and clears cooldown")

    # prefetch_token clears cooldown when it finds a valid token
    auth._LOGIN_COOLDOWN_UNTIL = time.monotonic() + 300
    auth.clear_token()
    auth._print_token = lambda: "tok-prefetched"
    th = auth.prefetch_token()
    if th:
        th.join(timeout=2.0)
    ok(auth._LOGIN_COOLDOWN_UNTIL == 0.0, "prefetch_token clears cooldown on valid token")
finally:
    (auth.GCLOUD_DIR, auth._Lock, auth._run_login, auth._print_token,
     auth.subprocess.Popen, sys.stdin, auth.LOGIN_WAIT, auth.LOGIN_COOLDOWN) = _rkeep[:8]
    auth._LOGIN_COOLDOWN_UNTIL = 0.0
    for _k, _v in zip(("HOME", "USERPROFILE", "DISPLAY", "SSH_CONNECTION", "FUV_GEMINI_AUTO_LOGIN"), _rkeep[8:]):
        os.environ.pop(_k, None) if _v is None else os.environ.update({_k: _v})
    _rhome.cleanup()

if fails:
    print("FAILED: %d" % len(fails))
    sys.exit(1)
print("ALL PASSED")
