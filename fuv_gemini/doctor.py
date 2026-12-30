"""fuv-gemini doctor: read-only check of settings, gcloud, sign-in, Google, serve, and editor configs."""
import json, os, shutil, socket, sys, urllib.error, urllib.request
from . import auth, config, ocfg, serve, transport

_local_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def _editor_paths():
    out = []
    for p in ocfg.config_files():
        if os.path.isfile(p):
            out.append(("OpenCode", p))
    zed = (os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Zed", "settings.json")
           if sys.platform == "win32" else os.path.expanduser("~/.config/zed/settings.json"))
    if os.path.isfile(zed):
        out.append(("Zed", zed))
    return out


def _check_google(tok):
    base = config.URL.split("/assistants/")[0]
    hdrs = {"Authorization": "Bearer " + tok, "x-goog-user-project": config.PROJECT or ""}
    req = urllib.request.Request(base, headers=hdrs)
    try:
        with transport._open(req, timeout=config.CONNECT_TIMEOUT):
            return True, "ok   Google reachable"
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return True, "ok   Google reachable"
        if e.code == 401:
            return False, "FIX  signed out (HTTP 401): run fuv-gemini login (no browser here: fuv-gemini login --remote)"
        return False, "FIX  Google returned HTTP %s" % e.code
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError):
        return False, "FIX  can't reach Google: check your internet connection"


def probe_serve(port):
    """Probe 127.0.0.1:port (bypassing proxies) -> (status, repo_map_bool_or_None)."""
    url = "http://127.0.0.1:%d/v1/models" % port
    try:
        with _local_open(url, timeout=3) as r:
            hdrs = getattr(r, "headers", None)
            rmap_raw = hdrs.get("X-Fuv-Repo-Map") if hdrs is not None else None
            data = json.loads(r.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError:
        return "other", None
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError):
        return "down", None
    except ValueError:
        return "other", None
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return "other", None
    models = [m.get("id") for m in items if isinstance(m, dict)]
    if "neon" not in models:
        return "other", None
    rmap = True if rmap_raw == "1" else False if rmap_raw == "0" else None
    return "running", rmap


def serve_status(port):
    """Check what is listening on 127.0.0.1:port (bypassing proxies): 'running', 'down', or 'other'."""
    return probe_serve(port)[0]


def serve_repo_map(port):
    """Return True/False if the running fuv-gemini serve on port reports X-Fuv-Repo-Map, else None."""
    return probe_serve(port)[1]


def _check_serve(port):
    st = serve_status(port)
    if st == "running":
        return True, "ok   fuv-gemini serve is running on port %d" % port
    if st == "down":
        return False, "FIX  fuv-gemini serve is not running on port %d: run fuv-gemini serve (or fuv-gemini opencode)" % port
    return False, "FIX  port %d is answered by another program, not fuv-gemini serve: stop it or run fuv-gemini serve --port %d" % (port, port + 1)


def doctor(port=None):
    if port is None:
        port = serve.PORT
    failed = False

    can_sign_in = config.has_login_config(auth.LOGIN_CONFIG)
    if config.URL and can_sign_in:
        print("ok   settings")
    else:
        print("FIX  " + config.NO_SETTINGS)
        failed = True

    has_gcloud = bool(shutil.which(auth.GCLOUD) or os.path.isfile(auth.GCLOUD))
    if has_gcloud:
        print("ok   gcloud")
    else:
        print("FIX  gcloud not found: install the Google Cloud CLI (https://cloud.google.com/sdk/docs/install)")
        failed = True

    tok = ""
    if has_gcloud:
        try:
            tok = auth._print_token()
        except OSError:
            tok = ""
    if tok:
        print("ok   signed in")
        warn = auth.login_warning()
        if warn:
            print("note " + warn)
    elif not can_sign_in:
        print("FIX  signed out: fix the settings first, then run fuv-gemini login")
        failed = True
    else:
        print("FIX  signed out: run fuv-gemini login (no browser here: fuv-gemini login --remote)")
        failed = True

    if tok and config.URL:
        good, line = _check_google(tok)
        print(line)
        if not good:
            failed = True

    good, line = _check_serve(port)
    print(line)
    if not good:
        failed = True

    target = "127.0.0.1:%d" % port
    editors = _editor_paths()
    if not editors:
        print("note no editor config found (OpenCode or Zed)")
    else:
        for name, path in editors:
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                print("note %s config could not be read: %s" % (name, path))
                continue
            if target in text or "localhost:%d" % port in text:
                print("note %s (%s) points at %s" % (name, path, target))
                if "localhost:%d" % port in text:
                    print("note %s uses localhost:%d; prefer http://127.0.0.1:%d/v1 to avoid IPv6 ::1 connection errors" % (name, port, port))
            else:
                print("note %s (%s) does not point at %s" % (name, path, target))

    return 1 if failed else 0
