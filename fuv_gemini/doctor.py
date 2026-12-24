"""fuv-gemini doctor: read-only check of settings, gcloud, sign-in, Google, serve, and editor configs."""
import json, os, shutil, socket, sys, urllib.error, urllib.request
from . import auth, config, serve, transport


def _editor_paths():
    out = []
    for name in ("opencode.json", "opencode.jsonc"):
        p = os.path.expanduser(os.path.join("~/.config/opencode", name))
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


def _check_serve(port):
    url = "http://127.0.0.1:%d/v1/models" % port
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError:
        return False, "FIX  port %d is answered by another program, not fuv-gemini serve: stop it or run fuv-gemini serve --port %d" % (port, port + 1)
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError):
        return False, "FIX  fuv-gemini serve is not running on port %d: run fuv-gemini serve and leave that window open" % port
    except ValueError:
        return False, "FIX  port %d is answered by another program, not fuv-gemini serve: stop it or run fuv-gemini serve --port %d" % (port, port + 1)
    models = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict)] if isinstance(data, dict) else []
    if "neon" in models:
        return True, "ok   fuv-gemini serve is running on port %d" % port
    return False, "FIX  port %d is answered by another program, not fuv-gemini serve: stop it or run fuv-gemini serve --port %d" % (port, port + 1)


def doctor(port=None):
    if port is None:
        port = serve.PORT
    failed = False

    if config.URL:
        print("ok   settings")
    else:
        print("FIX  no settings: run fuv-gemini setup fuv-settings.json")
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
            else:
                print("note %s (%s) does not point at %s" % (name, path, target))

    return 1 if failed else 0
