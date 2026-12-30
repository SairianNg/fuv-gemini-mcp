"""The terminal command fuv-gemini."""
import difflib, json, os, signal, subprocess, sys, tempfile, urllib.error
import re as _re, time as _time, urllib.parse as _urlparse, uuid as _uuid
import shutil as _shutil
from pathlib import Path as _Path
from .config import AGENT_MODEL, DEFAULT_MODEL, DEFAULT_TURNS, SNAPS, STATE, carbon_note
from .transport import ask, list_models, list_projects
from .snapshot import snap_clean, snap_list, snap_path
from .apply import apply_diff, diff_of
from .loop import agent
from .askmap import build as build_map
from .repomap import map_enabled, map_root
from . import mapaccess
from .serve import PORT, serve
from .stats import format_stats
from .jobspec import TEXT_DONE_WHEN, spec_from_text
from . import auth as _auth, transport as _transport
from .auth import renew_if_old
from .doctor import doctor, probe_serve, serve_status
from .ocfg import configured_port, settings_files
from .batch import batch
from .mcp import mcp
from .notes import notes_call
from .repl import chat


def _save_private(dest, data):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)     # private from the first byte
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        try:
            os.chmod(dest, 0o600)       # a file that was already there keeps its old mode
        except OSError:
            pass
        json.dump(data, f, indent=2)


def _save_ids(**ids):
    """Update project / engine in settings.json and keep your own keys (e.g. "browser")."""
    from .config import SETTINGS
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            mine = dict(json.load(f))
    except (OSError, ValueError, TypeError):
        mine = {}
    _save_private(SETTINGS, dict(mine, **ids))


def _login_config(address):
    """The gcloud sign-in settings for the pool and provider in a Google sign-in address, or None. The other fields are
    what `gcloud iam workforce-pools create-login-config` writes for every pool."""
    address = address.strip().strip("'\"")
    try:
        u = _urlparse.urlsplit(address)
        host = (u.hostname or "").lower()
    except ValueError:
        return None
    if u.scheme.lower() != "https" or not ("." + host).endswith((".cloud.google", ".cloud.google.com")):
        return None
    text = address
    for _ in range(3):      # the path can be inside another address, encoded once or twice
        m = _re.search(r"locations/global/workforcePools/([a-z0-9-]+)/providers/([a-z0-9-]+)(?![\w-])", text)
        if m:
            return {"universe_domain": "googleapis.com", "universe_cloud_web_domain": "cloud.google",
                    "type": "external_account_authorized_user_login_config",
                    "audience": "//iam.googleapis.com/locations/global/workforcePools/%s/providers/%s" % m.groups(),
                    "auth_url": "https://auth.cloud.google/authorize",
                    "token_url": "https://sts.googleapis.com/v1/oauthtoken",
                    "token_info_url": "https://sts.googleapis.com/v1/introspect",
                    "revoke_url": "https://cloudoauth.googleapis.com/v1/common/revoke"}
        text = _urlparse.unquote(text)
    return None


def _setup_address(address):
    from .config import ADDRESS_STEPS, LOGIN_CONFIG
    found = _login_config(address)
    if not found:
        print("fuv-gemini setup: this address does not have FUV's workforce pool and provider in it. The normal Gemini "
              "Enterprise link does not work here.\n" + ADDRESS_STEPS, file=sys.stderr)
        return 1
    _save_private(LOGIN_CONFIG, found)
    print("Sign-in address saved. Next, sign in: fuv-gemini login")
    return 0


def setup_guided():
    """`fuv-gemini setup` without a file: ask for what is still missing."""
    from .config import ADDRESS_STEPS, LOGIN_CONFIG, NO_ADDRESS, NO_PROJECT, PROJECT, has_login_config
    if not has_login_config(LOGIN_CONFIG):
        address = ""
        if sys.stdin and sys.stdin.isatty():
            print(ADDRESS_STEPS + "\n")
            try:
                address = input("Paste the address here and press Enter: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
        if not address:
            print("NOT READY: fuv-gemini cannot sign in yet.\n" + NO_ADDRESS, file=sys.stderr)
            return 1
        return _setup_address(address)
    print("FUV settings: already saved" if PROJECT else NO_PROJECT)
    return 0


def _find_project(tok):
    """After sign-in: save FUV's project when this account sees exactly one."""
    try:
        projects = list_projects(tok)
    except (OSError, ValueError) as e:
        print("fuv-gemini login: could not look up FUV's project: %s" % e, file=sys.stderr)
        return
    if len(projects) == 1:
        try:
            _save_ids(project=projects[0])
        except OSError as e:
            print("fuv-gemini login: you are signed in, but FUV's project could not be saved: %s" % e, file=sys.stderr)
            return
        print("FUV's project: found and saved")
    else:
        print("fuv-gemini login: expected one Google project for this account, found %d, so none was saved. "
              "Use fuv-settings.json from another FUV student." % len(projects), file=sys.stderr)


def setup(path):
    """Save FUV's ids and sign-in settings from the privately shared fuv-settings.json, or a Google sign-in address."""
    from .config import LOGIN_CONFIG
    if path.strip().lower().startswith(("http://", "https://")):
        return _setup_address(path)
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        login = d["login_config"]
        if not (isinstance(login, dict) and login.get("audience") and d["project"] and d["engine"]):
            raise ValueError("incomplete")
    except (OSError, ValueError, KeyError, TypeError):
        print("fuv-gemini setup: %s is missing or not a valid fuv-settings.json" % path, file=sys.stderr)
        return 1
    _save_ids(project=d["project"], engine=d["engine"])
    _save_private(LOGIN_CONFIG, login)
    print("FUV settings saved. Next, sign in: fuv-gemini login")
    return 0


def share_settings(path=None):
    """Write fuv-settings.json again from the saved settings, for another FUV student. It holds no sign-in or token."""
    from .config import ENGINE, LOGIN_CONFIG, PROJECT
    path = path or os.path.join(os.path.expanduser("~"), "fuv-settings.json")   # not the current folder: it may be a git repo
    try:
        with open(LOGIN_CONFIG, encoding="utf-8") as f:
            login_config = json.load(f)
        if not (PROJECT and login_config.get("audience")):
            raise ValueError("incomplete")
    except (OSError, ValueError, AttributeError):
        print("fuv-gemini setup --share: this computer has no complete FUV settings to share", file=sys.stderr)
        return 1
    made = False
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        made = True
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"project": PROJECT, "engine": ENGINE, "login_config": login_config}, f, indent=2)
    except FileExistsError:
        print("fuv-gemini setup --share: %s already exists; send that file, or move it and try again" % path, file=sys.stderr)
        return 1
    except OSError as e:
        if made:        # half a file would block the next try
            try:
                os.remove(path)
            except OSError:
                pass
        print("fuv-gemini setup --share: could not write the file: %s" % e, file=sys.stderr)
        return 1
    print("Saved %s\nSend it privately, and only to FUV students. Do not post or commit it. It does not contain your "
          "sign-in: each person signs in with their own account." % path)
    return 0


def login(phone=False):
    from .config import NO_ADDRESS, PROJECT, has_login_config
    if not has_login_config(_auth.LOGIN_CONFIG):   # gcloud cannot sign in to FUV without it
        print("fuv-gemini login: cannot sign in yet.\n" + NO_ADDRESS, file=sys.stderr)
        return 1
    if not (_auth.phone_login() if phone else _auth.auto_login("signing in", force=True)):
        print("fuv-gemini login: sign-in did not complete", file=sys.stderr)
        return 1
    try:
        tok = _auth._print_token()
    except OSError as e:
        print("fuv-gemini login: %s" % e, file=sys.stderr)
        return 1
    if tok:
        print("signed in")
        if not PROJECT:
            _find_project(tok)
        return 0
    print("fuv-gemini login: sign-in finished, but no access token was found", file=sys.stderr)
    return 1


AGENT_VALUES = ("--dir", "-m", "--model", "--max-turns", "--notes", "--checks", "--run", "--pack", "--preload", "--spec",
                "--goal", "--done-when", "--item", "--brief", "--start", "--dont-touch")


def _agent_cmd(args):
    folder, model, turns, write, web, multi, notes, checks, preload = ".", None, DEFAULT_TURNS, False, False, True, None, None, []
    run_cmd = None
    pack = []
    no_pack = False
    spec = {}
    while args and args[0].startswith("-"):
        f = args.pop(0)
        if f in AGENT_VALUES and not args:
            raise ValueError("%s needs a value" % f)
        if f == "--dir":
            folder = args.pop(0)
        elif f in ("-m", "--model"):
            model = args.pop(0)
        elif f == "--max-turns":
            turns = int(args.pop(0))
        elif f == "--write":
            write = True
        elif f == "--web":
            web = True
        elif f == "--multi":    # grouped reads are on by default now; kept so old commands still work
            multi = True
        elif f == "--one-read":  # one tool per reply (the old default)
            multi = False
        elif f == "--no-pack":  # never open the folder up front; read as needed
            no_pack = True
        elif f == "--notes":
            notes = args.pop(0)
        elif f == "--checks":   # a JSON file holding a list of checks
            checks = json.load(open(args.pop(0), encoding="utf-8"))
        elif f == "--run":      # confirmed unsandboxed cmd check for write jobs
            run_cmd = args.pop(0)
        elif f == "--pack":     # repeatable: a file or folder, opened whole before turn 1 (instead of the auto choice)
            pack.append(args.pop(0))
        elif f == "--preload":  # repeatable: path or path:START-END
            preload.append(args.pop(0))
        elif f == "--spec":     # a JSON file: goal, items, done_when, brief_files, start_files, dont_touch, context
            spec.update(json.load(open(args.pop(0), encoding="utf-8")))
        elif f in ("--goal", "--done-when"):
            spec[f[2:].replace("-", "_")] = args.pop(0)
        elif f in ("--item", "--brief", "--start", "--dont-touch"):   # repeatable
            k = {"--item": "items", "--brief": "brief_files", "--start": "start_files", "--dont-touch": "dont_touch"}[f]
            spec.setdefault(k, []).append(args.pop(0))
        else:
            raise ValueError("unknown option %s. Run fuv-gemini --help" % f)
    if run_cmd is not None and not write:
        print("fuv-gemini agent: --run requires --write", file=sys.stderr)
        sys.exit(1)
    if not os.path.isdir(folder):
        raise ValueError("no such folder: %s" % folder)
    task = " ".join(args) or (None if spec.get("goal") or sys.stdin.isatty() else sys.stdin.read())
    if not (task or "").strip() and not spec.get("goal"):
        raise ValueError('say what to do, for example: fuv-gemini agent %s--dir . "fix the typo in index.html"'
                         % ("--write " if write else ""))
    if write and task:   # a plain sentence is enough; fields given as options win
        auto = spec_from_text(task)
        if spec.get("goal"):
            auto.pop("goal")
        spec = dict(auto, **spec)
        if spec["goal"] == " ".join(task.split()):
            task = None   # the goal already says all of it
    elif write:
        spec.setdefault("done_when", TEXT_DONE_WHEN)
    if carbon_note(model, AGENT_MODEL):
        print(carbon_note(model, AGENT_MODEL), file=sys.stderr)
    renew_if_old()   # long jobs: sign in again before, not mid-job
    r = agent(task, folder, model, turns, progress=lambda s: print("  " + s, file=sys.stderr, flush=True),
              write=write, web=web, multi=multi, notes=notes,
              checks=checks, preload=preload, spec=spec or None, pack=None if no_pack else (pack or "auto"), run_cmd=run_cmd)
    if r.get("suggested_notes"):
        print("suggested notes (check before: fuv-gemini notes %s add ...):\n  - %s" % (
            notes, "\n  - ".join(r["suggested_notes"])), file=sys.stderr)
    if write:
        print("snapshot: %s\n%s" % (r["snapshot"], r["diffstat"] or "(no changes)"))
    print("[%s] %s, %d turns, %ds\n\n%s\n\nread: %s\nlog: %s" % (
        r["result"], r["model"], r["turns"], r["seconds"], r["answer"], ", ".join(r["files_read"]) or "-", r["log"]))
    return


COMMANDS = ("ask", "chat", "agent", "batch", "serve", "opencode", "map", "stats", "login", "doctor", "setup", "clean", "apply", "notes", "help")


def _usage_hint(usage, raw_args):
    if any(not a.startswith("-") for a in raw_args[1:]):
        return '%s\nTo ask Gemini a question, use: fuv-gemini ask "%s"' % (usage, " ".join(raw_args))
    return usage


def _quoted(text, always=False):
    """`text` as one argument to paste into the shell (PowerShell on Windows): "..." where that is safe, else '...'."""
    if not always and _re.fullmatch(r"[\w./:\\=+-]+" if sys.platform == "win32" else r"[\w./:=+-]+", text):
        return text
    if not _re.search(r'["$`]' if sys.platform == "win32" else r'["$`\\!]', text):
        return '"%s"' % text
    return "'%s'" % text.replace("'", "''" if sys.platform == "win32" else "'\\''")


def _mistyped(args):
    """What to say when `args` looks like a mistyped command (`logn`, `maps --allow`), or None when it is a question."""
    if not args or len(args[0].split()) != 1:
        return None
    word, rest = args[0], args[1:]
    guess = difflib.get_close_matches(word.lower(), COMMANDS, n=1, cutoff=0.6)
    options = [bool(_re.match(r"--?[A-Za-z]", a)) for a in rest]
    # `maps of Vietnam` is a question; an option right after the word means a command was meant
    if rest and not (options[0] and (guess or all(options))):
        return None
    typed = " ".join(_quoted(a) for a in rest)
    hint = "" if not guess else " Did you mean: fuv-gemini %s %s" % (guess[0], typed) if rest else " Did you mean %s?" % guess[0]
    return 'Unknown command "%s".%s%sTo ask Gemini, use: fuv-gemini ask %s' % (
        word, hint, "\n" if rest else " ", _quoted(" ".join(args), always=True))


def _clean_cmd(args, raw_args):
    if not args:
        names = snap_list()
        if not names:
            print("no saved copies")
            return
        print("Saved copies (%d):\n  %s" % (len(names), "\n  ".join(names)))
        try:
            ans = input("Remove all %d copies? [y/N] " % len(names)).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            ans = ""
        if ans == "y":
            for n in names:
                snap_clean(n)
        else:
            print("nothing removed")
        return
    if len(args) > 1:
        sys.exit(_usage_hint("usage: fuv-gemini clean [SNAPSHOT_ID|--all]", raw_args))
    if args[0] == "--all":
        snap_clean("--all")
        return
    if not snap_clean(args[0]):
        sys.exit("fuv-gemini clean: snapshot not found: %s" % args[0])


def _stop_proc(proc):
    if proc is None or proc.poll() is not None:
        return
    if sys.platform == "win32":
        taskkill = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")
        try:
            subprocess.run([taskkill, "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        except OSError:
            proc.terminate()
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (OSError, AttributeError):
            proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        if sys.platform != "win32":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, AttributeError):
                proc.kill()
        else:
            proc.kill()
        proc.wait()


def _with_no_proxy(env):
    out = dict(env)
    for key in ("NO_PROXY", "no_proxy"):
        items = [x.strip() for x in out.get(key, "").split(",") if x.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in items:
                items.append(host)
        out[key] = ",".join(items)
    return out


def _map_access_cmd(flag, folder):
    """fuv-gemini map --allow | --never | --forget | --list"""
    if flag == "--list":
        try:
            saved = mapaccess.answers()
        except OSError as e:
            sys.exit("fuv-gemini map: %s" % e)
        print("\n".join("%s  %s" % ("on   " if v else "never" if v is False else "ask  ", k) for k, v in sorted(saved.items())) or "You did not turn the repo map on or off for a folder yet.")
        return
    root = map_root(folder)
    if root is None:
        sys.exit("fuv-gemini map: you cannot use the repo map in %s. The folder does not exist, or it is your home folder, the temp folder or a whole drive." % folder)
    if flag == "--allow" and not mapaccess.at_terminal():
        sys.exit("fuv-gemini map: this command works only in a terminal. Run it yourself. On Windows, use PowerShell.")
    try:
        mapaccess.save(root, {"--allow": True, "--never": False, "--forget": None}[flag])
    except OSError as e:
        sys.exit("fuv-gemini map: your answer was not saved: %s" % e)
    print({"--allow": "The repo map is on for %s. It sends code from this project to FUV's Gemini. OpenCode does not ask you each time.",
           "--never": "The repo map is off for %s. You will not see the question here again.",
           "--forget": "Your answer for %s is deleted. The repo map is off. You will see the question the next time you run fuv-gemini opencode."}[flag] % root)


# OpenCode commands that never send a chat. Any other one, also a new one, counts as one that can send code.
_NO_CHAT = {"completion", "mcp", "debug", "providers", "auth", "agent", "upgrade", "uninstall", "models", "stats", "export", "import", "session",
            "plugin", "plug", "db", "-h", "--help", "-v", "--version"}


_CHAT = {"run", "web", "serve", "acp", "attach", "pr", "github"}


def _launch_folder(args):
    """The project folder in OpenCode's arguments, else the current one."""
    if args and (args[0] in _CHAT or args[0] in _NO_CHAT):       # here a word is not a folder, even if there is one with that name
        found = [b for a, b in zip(args, args[1:]) if a == "--dir"] + [a[6:] for a in args if a.startswith("--dir=")]
    else:
        found = [a for a in args if not a.startswith("-")]
    return next((a for a in found if os.path.isdir(a)), ".")


def _map_refusal(port, st, running_map, want_map, folder):
    """Why OpenCode must not start with the serve on this port, or None."""
    if st != "running":
        return None
    if not want_map and running_map is not False:
        return ("You asked for no repo map, but fuv-gemini serve already runs on port %d with the map on, or is too old to tell. "
                "Stop that serve and run this command again. To turn the map off only for this project, run: fuv-gemini map --never" % port)
    if running_map is None and not mapaccess.answer_for(map_root(folder)):
        return ("An older fuv-gemini serve runs on port %d. It does not ask before it sends code, and you did not turn on the repo map for this folder. "
                "Stop that serve and run this command again." % port)
    return None


def _opencode_cmd(args):
    """Ensure fuv-gemini serve is running on PORT, run opencode, and stop serve on exit if we started it."""
    port, use_map = None, None     # use_map: True --map, False --no-map, None neither
    usage = "usage: fuv-gemini opencode [--port %d] [--no-map] [--] [OPENCODE_ARGS...]" % PORT
    args = list(args)
    while args:
        if args[0] == "--":
            args = args[1:]
            break
        if args[0] in ("--map", "--no-map"):
            use_map = args[0] == "--map"
            args = args[1:]
        elif args[0] == "--port" or args[0].startswith("--port="):
            raw = args[0].split("=", 1)[1] if "=" in args[0] else (args[1] if len(args) >= 2 else "")
            step = 1 if "=" in args[0] else 2
            try:
                port = int(raw)
                if not 1 <= port <= 65535:
                    raise ValueError()
            except ValueError:
                print(usage, file=sys.stderr)
                return 1
            args = args[step:]
        else:
            break
    folder = _launch_folder(args)
    if port is None:
        port = configured_port(PORT, settings_files(folder))
    opencode_bin = _shutil.which("opencode")
    if not opencode_bin:
        print("fuv-gemini opencode: 'opencode' was not found on PATH. Install OpenCode first, then try again.", file=sys.stderr)
        return 1
    st, running_map = probe_serve(port)
    if st == "other":
        print("fuv-gemini opencode: port %d is answered by another program, not fuv-gemini serve. "
              "Stop it, or update baseURL in opencode.json to port %d and run: fuv-gemini opencode --port %d" % (port, port + 1, port + 1), file=sys.stderr)
        return 1
    want_map = map_enabled(use_map)
    codes = not args or args[0] not in _NO_CHAT
    if codes:
        used = configured_port(files=settings_files(folder))        # --port only says where serve listens: OpenCode goes by its own settings
        why = _map_refusal(port, st, running_map, want_map, folder)
        if not why and used and used != port:
            why = _map_refusal(used, *probe_serve(used), want_map, folder)
        if why:
            print("fuv-gemini opencode: OpenCode did not start. " + why, file=sys.stderr)
            return 1
    if codes and want_map and (st == "down" or running_map):      # not for `opencode auth login` and the like
        try:
            mapaccess.offer(folder, hint=bool(use_map))
        except KeyboardInterrupt:
            return 130
        except OSError as e:
            print("fuv-gemini opencode: your answer was not saved, so the repo map is off: %s" % e, file=sys.stderr)
    if st == "running":
        expects = want_map and (use_map or mapaccess.answer_for(map_root(folder)))
        if expects and running_map is False:
            print("fuv-gemini opencode: the repo map is off, because fuv-gemini serve already runs on port %d with the map off. "
                  "To use the map, stop that serve and start it again without --no-map and FUV_GEMINI_MAP=0." % port, file=sys.stderr)
        elif expects and running_map is None:
            print("fuv-gemini opencode: an older fuv-gemini serve runs on port %d, so the repo map can be off. "
                  "To use the map, stop that serve and run this command again." % port, file=sys.stderr)
    proc, log_fh = None, None
    try:
        if st == "down":
            pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            env = dict(os.environ)
            env["PYTHONPATH"] = pkg_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            log_fh = tempfile.TemporaryFile()
            popen_kw = {"stdin": subprocess.DEVNULL, "stdout": log_fh, "stderr": subprocess.STDOUT,
                        "env": env, "cwd": pkg_root}
            if sys.platform == "win32":
                popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                popen_kw["start_new_session"] = True
            serve_cmd = [sys.executable, "-m", "fuv_gemini", "serve", "--port", str(port)] + (["--map"] if want_map else ["--no-map"])
            proc = subprocess.Popen(serve_cmd, **popen_kw)
            deadline = _time.monotonic() + 10.0
            ready = False
            while _time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                st, running_map = probe_serve(port)
                if st == "running":
                    ready = True
                    break
                _time.sleep(0.1)
            if not ready:
                st, running_map = probe_serve(port)
                if st == "running":
                    ready = True
                    if proc.poll() is not None:
                        proc = None
            if not ready:
                _stop_proc(proc)
                proc = None
                log_fh.seek(0)
                detail = log_fh.read().decode("utf-8", errors="replace").strip()
                print("fuv-gemini opencode: failed to start fuv-gemini serve on port %d%s" % (
                    port, (": " + detail.splitlines()[-1]) if detail else ""), file=sys.stderr)
                return 1
            why = _map_refusal(port, st, running_map, want_map, folder) if codes else None
            if why:     # another serve took the port while this one started
                print("fuv-gemini opencode: OpenCode did not start. " + why, file=sys.stderr)
                return 1
        return subprocess.run([opencode_bin] + list(args), env=_with_no_proxy(os.environ)).returncode
    except KeyboardInterrupt:
        return 130
    finally:
        _stop_proc(proc)
        if log_fh is not None:
            log_fh.close()


def _utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main():
    _utf8_stdio()
    args = sys.argv[1:]
    raw_args = list(args)
    if not args and sys.stdin.isatty():
        return chat()
    cmd = args[0].lower() if args else ""
    if cmd == "help":
        print(sys.modules[__package__].__doc__)
        return
    if cmd == "chat":
        args.pop(0)
        folder, write, model = ".", False, None
        usage = "usage: fuv-gemini chat [--dir DIR] [--write] [-m MODEL]"
        while args and args[0].startswith("-"):
            f = args.pop(0)
            if f == "--dir" and args:
                folder = args.pop(0)
            elif f == "--write":
                write = True
            elif f in ("-m", "--model") and args:
                model = args.pop(0)
            else:
                sys.exit(usage)
        if args:
            sys.exit(_usage_hint(usage, raw_args))
        return chat(folder=folder, write=write, model=model)
    if args[:1] == ["--mcp"]:
        return mcp()
    if cmd == "setup":
        if len(args) > 2 or (args[1:] and args[1].startswith("-") and args[1] != "--share"):
            sys.exit(_usage_hint("usage: fuv-gemini setup [PATH | ADDRESS | --share]", raw_args))
        if args[1:] == ["--share"]:
            sys.exit(share_settings())
        if len(args) == 1 and not os.path.isfile("fuv-settings.json"):
            sys.exit(setup_guided())
        sys.exit(setup(args[1] if len(args) > 1 else "fuv-settings.json"))
    if cmd in ("login", "signin") or (cmd == "log" and len(args) >= 2 and args[1].lower() == "in"):
        rest = args[2:] if cmd == "log" else args[1:]
        remote_flags = ("--remote", "--ssh", "--phone")
        if rest and not (len(rest) == 1 and rest[0] in remote_flags):
            usage = "usage: fuv-gemini login [--remote]   (--remote: print a link to open on any device, paste the code back; also --ssh, --phone)"
            sys.exit(_usage_hint(usage, raw_args) if any(not a.startswith("-") for a in rest) else usage)
        sys.exit(login(phone=bool(rest)))
    if cmd == "doctor":
        args.pop(0)
        port = PORT
        if args[:1] == ["--port"] and len(args) == 2:
            try:
                port = int(args[1])
            except ValueError:
                sys.exit("usage: fuv-gemini doctor [--port %d]" % PORT)
        elif args:
            sys.exit(_usage_hint("usage: fuv-gemini doctor [--port %d]" % PORT, raw_args))
        sys.exit(doctor(port))
    if cmd == "clean":
        return _clean_cmd(args[1:], raw_args)
    if cmd == "apply":
        args.pop(0)
        folder, snap_arg = ".", None
        usage = "usage: fuv-gemini apply SNAPSHOT_ID [--dir DIR]"
        while args:
            f = args.pop(0)
            if f == "--dir" and args:
                folder = args.pop(0)
            elif not f.startswith("-") and snap_arg is None:
                snap_arg = f
            else:
                sys.exit(_usage_hint(usage, raw_args))
        if not snap_arg:
            sys.exit(usage)
        snap = snap_path(snap_arg, allow_abs=True)
        if not snap:
            sys.exit("fuv-gemini apply: snapshot not found: %s" % snap_arg)
        diff = diff_of(snap)
        if not diff.strip():
            print("nothing to apply")
            return
        stat = subprocess.run(["git", "-C", str(snap), "diff", "HEAD", "--stat"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
        print(stat, end="" if stat.endswith("\n") else "\n")
        try:
            ans = input("Apply to %s? [y/N] " % folder).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            ans = ""
        if ans == "y":
            ok, msg = apply_diff(folder, diff)
            print(msg)
            if not ok:
                sys.exit(1)
        else:
            print("not applied; the changes stay in %s" % snap)
        return
    if cmd == "notes":
        # fuv-gemini notes | notes NAME | notes NAME add "fact" | notes NAME rm N
        a = {"action": "list"} if len(args) == 1 else {"action": "read", "name": args[1]}
        if len(args) > 2:
            a.update(action={"add": "add", "rm": "remove"}.get(args[2], args[2]))
            a.update(text=" ".join(args[3:])) if a["action"] == "add" else a.update(number=int(args[3]))
        print(notes_call(a))
        return
    if cmd == "batch":
        args.pop(0)
        par, out = 2, None
        while args and args[0].startswith("-"):
            f = args.pop(0)
            if f == "--parallel":
                par = int(args.pop(0))
            elif f == "--out":
                out = args.pop(0)
        d, summary = batch(args[0], par, out)
        for s in summary:
            print("%-12s %-9s %3s turns %4ss" % (s["id"], s["result"], s["turns"], s["seconds"]))
        print("results: " + d)
        return
    if cmd == "agent":
        try:
            return _agent_cmd(args[1:])
        except KeyboardInterrupt:
            sys.exit("\nfuv-gemini agent: stopped")
        except Exception as e:   # one clear line for a person; FUV_DEBUG=1 shows the whole error
            if os.environ.get("FUV_DEBUG"):
                raise
            sys.exit("fuv-gemini agent: %s" % (" ".join(str(e).split()) or type(e).__name__))
    if cmd == "serve":
        args.pop(0)
        port, use_map = PORT, None
        usage = "usage: fuv-gemini serve [--port %d] [--no-map]" % PORT
        try:
            while args:
                f = args.pop(0)
                if f in ("--map", "--no-map"):
                    use_map = f == "--map"
                elif f == "--port" and args:
                    port = int(args.pop(0))
                elif f.startswith("--port="):
                    port = int(f.split("=", 1)[1])
                else:
                    raise ValueError(usage)
            if not 1 <= port <= 65535:
                raise ValueError(usage)
            return serve(port, repo_map=use_map)
        except Exception as e:
            if os.environ.get("FUV_DEBUG"):
                raise
            sys.exit("fuv-gemini serve: %s" % (" ".join(str(e).split()) or type(e).__name__))
    if cmd == "opencode":
        return sys.exit(_opencode_cmd(args[1:]))
    if cmd == "map":
        args.pop(0)
        folder = "."
        usage = 'usage: fuv-gemini map [--dir DIR] ["what you would ask" | --allow | --never | --forget | --list]'
        if args[:1] == ["--dir"] and len(args) > 1:
            folder, args = args[1], args[2:]
        if len(args) == 1 and args[0] in ("--allow", "--never", "--forget", "--list"):
            return _map_access_cmd(args[0], folder)
        if args[:1] and args[0].startswith("-"):
            sys.exit(_usage_hint(usage, raw_args))
        out = build_map(folder, [" ".join(args)])
        if not out:
            sys.exit("fuv-gemini map: there is no map for %s. The folder must have a file that is not secret. Without git, it can have a maximum of 300 files. "
                     "Your home folder and a whole drive cannot have a map." % folder)
        print(out)
        return
    if cmd == "stats":
        args.pop(0)
        days = 7
        usage = "usage: fuv-gemini stats [--days N]"
        if args[:1] == ["--days"] and len(args) == 2:
            try:
                days = int(args[1])
                if days < 1:
                    raise ValueError()
            except ValueError:
                sys.exit(usage)
        elif args:
            sys.exit(_usage_hint(usage, raw_args))
        print(format_stats(days=days))
        return
    explicit_ask = cmd == "ask"
    if explicit_ask:
        args.pop(0)
    web = cont = has_ask_flag = False
    model = None
    while args and args[0].startswith("-"):
        f = args.pop(0)
        if f == "--web":
            web = has_ask_flag = True
        elif f in ("-c", "--continue"):
            cont = has_ask_flag = True
        elif f in ("-m", "--model"):
            if not args:
                sys.exit("fuv-gemini: %s needs a value" % f)
            model = args.pop(0)
            has_ask_flag = True
        elif f == "--models":
            try:
                return list_models()
            except urllib.error.HTTPError as e:
                if os.environ.get("FUV_DEBUG"):
                    raise
                if e.code == 403:
                    sys.exit("fuv-gemini --models: this FUV account is not allowed to list models; questions and chat still work.")
                reason = " ".join(str(getattr(e, "reason", "") or "").split())
                sys.exit("fuv-gemini --models: HTTP %s%s" % (e.code, (": " + reason) if reason else ""))
            except Exception as e:
                if os.environ.get("FUV_DEBUG"):
                    raise
                sys.exit("fuv-gemini --models: %s" % (" ".join(str(e).split()) or type(e).__name__))
        else:
            print(sys.modules[__package__].__doc__)
            return
    mistyped = None if explicit_ask or has_ask_flag else _mistyped(args)
    if mistyped:
        sys.exit(mistyped)
    if not args and sys.stdin.isatty():
        print(sys.modules[__package__].__doc__)
        return
    q = " ".join(args) if args else sys.stdin.read()
    if not q.strip():
        print(sys.modules[__package__].__doc__)
        return
    if carbon_note(model, DEFAULT_MODEL):
        print(carbon_note(model, DEFAULT_MODEL), file=sys.stderr)
    session = open(STATE, encoding="utf-8").read().strip() if cont and os.path.exists(STATE) else None
    try:
        out, sess = ask(q, session, web, model)
    except Exception as e:
        sys.exit("fuv-gemini: %s" % e)
    if sess:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        open(STATE, "w", encoding="utf-8").write(sess)
    print(out)
    if out == _transport.GREETING:
        print("For the list of commands, use: fuv-gemini help")

