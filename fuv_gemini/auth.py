"""Sign-in: the gcloud token, automatic sign-in when it has expired, and the 10 h renew/warning."""
import json, os, subprocess, sys
import re as _re, threading as _threading, time as _time, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import GCLOUD, GCLOUD_DIR, LOGIN_BROWSER, LOGIN_CONFIG


LOGIN_CMD = [GCLOUD, "auth", "login", "--login-config=" + LOGIN_CONFIG]
LOGIN_HINT = "fuv-gemini login"
LOGIN_WAIT = 300          # seconds to finish the sign-in in the browser
LOGIN_COOLDOWN = 300      # seconds to wait after a timed-out auto sign-in before trying again
LOGIN_AGE_RENEW = 10      # hours: renew before a job starts (FUV's login lasts about 12 h)
TOKEN_TTL = 300           # seconds to reuse the access token in memory

_TOKEN_LOCK = _threading.RLock()
_TOKEN = ""
_TOKEN_AT = 0.0
_TOKEN_SIGNIN = 0
_LOGIN_COOLDOWN_UNTIL = 0.0


def _print_token():
    r = subprocess.run([GCLOUD, "auth", "print-access-token"], capture_output=True, text=True)
    return r.stdout.strip() if not r.returncode else ""


DESKTOP_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY")
REMOTE_VARS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")


def _is_remote(env=None):
    """True when running inside an SSH or remote editor terminal (e.g. Zed Remote SSH)."""
    env = os.environ if env is None else env
    return any(env.get(k) for k in REMOTE_VARS)


def _desktop_env():
    """The environment with the desktop session's display added when it is missing (MCP servers and
    agent shells often start without DISPLAY; gcloud then falls back to asking for a pasted code)."""
    env = dict(os.environ)
    if not sys.platform.startswith("linux") or env.get("DISPLAY") or env.get("WAYLAND_DISPLAY") or _is_remote(env):
        return env
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return env
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k in DESKTOP_VARS and v and not env.get(k):
            env[k] = v
    return env


class _Lock:
    def __init__(self, path, on_wait=None):
        self.path = path
        self.on_wait = on_wait

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        if sys.platform == "win32":
            import msvcrt
            self.fh = open(self.path, "a+b")
            self.fh.seek(0)
            waited = False
            while True:
                try:
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if not waited and self.on_wait:
                        waited = True
                        self.on_wait()
                    _time.sleep(0.2)
        else:
            import fcntl
            self.fh = open(self.path, "w")
            try:
                fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if self.on_wait:
                    self.on_wait()
                fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self.fh

    def __exit__(self, *exc):
        try:
            if sys.platform == "win32":
                import msvcrt
                self.fh.seek(0)
                try:
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            self.fh.close()


def _run_login(env):
    """Run the sign-in; when nobody finishes it in time, stop all of it. On Windows gcloud is a .cmd that
    starts Python, and stopping only the .cmd left that Python waiting in memory for days."""
    p = subprocess.Popen(LOGIN_CMD, stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, env=env)
    try:
        return p.wait(timeout=LOGIN_WAIT)
    except BaseException:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.kill()
        p.wait()
        raise


def auto_login(why, force=False):
    """Sign in, then forget the old token. Lock order: token() holds _TOKEN_LOCK while it waits for the login
    file, so nothing may take _TOKEN_LOCK while it holds that file; clear_token() waits until it is released."""
    done = _login_once(why, force)
    if done:
        clear_token()
    return done


def _login_once(why, force):
    """Run the official gcloud sign-in: it opens the browser, and the FUV Microsoft sign-in goes through
    when the browser is already signed in. No clicking or scraping by us. One at a time (lock file);
    a second job waiting on the lock just reuses the new sign-in. Off with FUV_GEMINI_AUTO_LOGIN=0."""
    global _LOGIN_COOLDOWN_UNTIL
    if not force and os.environ.get("FUV_GEMINI_AUTO_LOGIN", "1") == "0":
        return False
    if not force and _time.monotonic() < _LOGIN_COOLDOWN_UNTIL:
        return False
    lock = os.path.expanduser("~/.cache/fuv-gemini/login.lock")
    before = _signin_time()
    def _say_waiting():
        sys.stderr.write("fuv-gemini: another sign-in is already running (can take up to %d s); "
                         "waiting... (or run: fuv-gemini login --remote)\n" % LOGIN_WAIT)
        sys.stderr.flush()
    with _Lock(lock, on_wait=_say_waiting):
        if _signin_time() != before and _print_token():   # someone else signed in while we waited
            _LOGIN_COOLDOWN_UNTIL = 0.0
            return True
        if not force and _time.monotonic() < _LOGIN_COOLDOWN_UNTIL:
            return False
        try:
            env = _desktop_env()
            if LOGIN_BROWSER and not env.get("BROWSER"):
                env["BROWSER"] = LOGIN_BROWSER + " %s"
            if sys.platform.startswith("linux"):
                if LOGIN_BROWSER and _shutil.which("systemd-run"):
                    env["BROWSER"] = "systemd-run --user --quiet --collect " + LOGIN_BROWSER + " %s"
                elif not env.get("BROWSER") and _shutil.which("systemd-run"):
                    # open the tab from the desktop session, not as a child of this process: a browser started
                    # from a sandboxed shell or MCP server can crash before it shows (seen 8 Dec: zygote error)
                    env["BROWSER"] = "systemd-run --user --quiet --collect xdg-open %s"
                if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
                    sys.stderr.write("fuv-gemini: no desktop session found, so no browser can open; run: fuv-gemini login --remote\n")
                    return False
            if _is_remote():
                sys.stderr.write("fuv-gemini: remote terminal detected; if no browser opens on your screen, "
                                 "run: fuv-gemini login --remote\n")
            sys.stderr.write("fuv-gemini: %s; opening the FUV sign-in in your browser (waits %d s)...\n"
                             % (why, LOGIN_WAIT))
            ok = _run_login(env) == 0
            if ok:
                _LOGIN_COOLDOWN_UNTIL = 0.0
            return ok
        except subprocess.TimeoutExpired as e:
            _LOGIN_COOLDOWN_UNTIL = _time.monotonic() + LOGIN_COOLDOWN
            sys.stderr.write("fuv-gemini: sign-in did not finish: %s\n" % e)
            return False
        except OSError as e:
            sys.stderr.write("fuv-gemini: sign-in did not finish: %s\n" % e)
            return False


PHONE_WAIT = 600          # seconds to open the link on another device and paste the code back


def phone_login():
    """Sign in from another device: gcloud prints a link, you open it on a phone (or any browser), sign in
    with FUV, and paste the code it shows back here. Needs a terminal to type into. Returns True when done."""
    global _LOGIN_COOLDOWN_UNTIL
    if not (sys.stdin and sys.stdin.isatty()):
        sys.stderr.write("fuv-gemini: --remote needs a terminal to paste the code into; run it in a terminal window\n")
        return False
    sys.stderr.write("fuv-gemini: open the link below on your phone or any browser, sign in with your FUV account,\n"
                     "then paste the code it shows here and press Enter (waits %d s).\n" % PHONE_WAIT)
    p = subprocess.Popen(LOGIN_CMD + ["--no-launch-browser"])
    try:
        code = p.wait(timeout=PHONE_WAIT)
    except subprocess.TimeoutExpired:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.kill(); p.wait()
        sys.stderr.write("fuv-gemini: sign-in did not finish in %d s\n" % PHONE_WAIT)
        return False
    except BaseException:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.kill(); p.wait()
        raise
    if code == 0:
        _LOGIN_COOLDOWN_UNTIL = 0.0
        clear_token()
        return True
    return False


def clear_token(bad=None):
    """Forget the remembered access token (if bad is given, only when it still matches bad)."""
    global _TOKEN, _TOKEN_AT, _TOKEN_SIGNIN
    with _TOKEN_LOCK:
        if bad is None or _TOKEN == bad:
            _TOKEN, _TOKEN_AT, _TOKEN_SIGNIN = "", 0.0, 0


def _cached_token(signin):
    if _TOKEN and (_time.monotonic() - _TOKEN_AT) < TOKEN_TTL and signin == _TOKEN_SIGNIN:
        return _TOKEN
    return ""


def token():
    global _TOKEN, _TOKEN_AT, _TOKEN_SIGNIN, _LOGIN_COOLDOWN_UNTIL
    with _TOKEN_LOCK:
        signin = _signin_time()
        t = _cached_token(signin)
        if t:
            _LOGIN_COOLDOWN_UNTIL = 0.0
            return t
        _TOKEN, _TOKEN_AT, _TOKEN_SIGNIN = "", 0.0, 0
        t = _print_token()
        if t:
            _LOGIN_COOLDOWN_UNTIL = 0.0
        if not t:
            if auto_login("not signed in") or _signin_time() != signin:
                signin = _signin_time()
                t = _print_token()
                if t:
                    _LOGIN_COOLDOWN_UNTIL = 0.0
        if not t:
            raise RuntimeError("Not signed in. Run: " + LOGIN_HINT)
        _TOKEN, _TOKEN_AT, _TOKEN_SIGNIN = t, _time.monotonic(), signin
        return t


def prefetch_token():
    """Fetch the access token in a daemon background thread; never signs in, prints, or raises."""
    def _run():
        global _TOKEN, _TOKEN_AT, _TOKEN_SIGNIN, _LOGIN_COOLDOWN_UNTIL
        try:
            with _TOKEN_LOCK:
                signin = _signin_time()
                if _cached_token(signin):
                    _LOGIN_COOLDOWN_UNTIL = 0.0
                    return
                t = _print_token()
                if t:
                    _LOGIN_COOLDOWN_UNTIL = 0.0
                    _TOKEN, _TOKEN_AT, _TOKEN_SIGNIN = t, _time.monotonic(), signin
        except Exception:
            pass
    try:
        th = _threading.Thread(target=_run, daemon=True)
        th.start()
        return th
    except Exception:
        return None


def _signin_time():
    f = os.path.join(GCLOUD_DIR, "credentials.db")
    return os.path.getmtime(f) if os.path.exists(f) else 0


def renew_if_old():
    """Before a job: sign in again when the login is near its ~12 h end, so it doesn't expire mid-job."""
    t = _signin_time()
    if t and (_time.time() - t) / 3600 > LOGIN_AGE_RENEW:
        auto_login("signed in %.1f h ago (login lasts about 12 h)" % ((_time.time() - t) / 3600))


def login_warning():
    """FUV's federated login lasts about 12 h from sign-in (seen 7 Dec 2026). Warn when little is left.
    Sign-in time = when gcloud last wrote its credentials file (a sign-in rewrites it)."""
    f = os.path.join(GCLOUD_DIR, "credentials.db")
    if not os.path.exists(f):
        return None
    age = (_time.time() - os.path.getmtime(f)) / 3600
    if age > 10:
        return ("signed in %.1f h ago; the FUV login lasts about 12 h, so it may expire during this job. "
                "Sign in again first: %s" % (age, LOGIN_HINT))
    return None

