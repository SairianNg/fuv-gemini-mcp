"""Fixed settings: models, limits, paths, and FUV's ids loaded from settings.json. Change limits here only."""
import json, os, sys
import re as _re
import shutil as _shutil


STATE = os.path.expanduser("~/.cache/fuv-gemini-session")
GCLOUD = _shutil.which("gcloud") or "gcloud"
GCLOUD_DIR = (os.environ.get("CLOUDSDK_CONFIG")
              or (os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "gcloud")
                  if sys.platform == "win32" else os.path.expanduser("~/.config/gcloud")))
DATA_DIR = (os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "fuv-gemini")
            if sys.platform == "win32" else os.path.expanduser("~/.local/share/fuv-gemini"))
# FUV's project, workforce pool and provider are not in this repo: `fuv-gemini setup` and `login` save them on this computer.
# FUV_GEMINI_PROJECT / FUV_GEMINI_ENGINE override the saved ones.
SETTINGS = os.path.join(DATA_DIR, "settings.json")
LOGIN_CONFIG = os.path.join(GCLOUD_DIR, "fuv-wif-login.json")


def _settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def has_login_config(path):
    """Whether the sign-in settings are there and usable: an empty or damaged file counts as missing."""
    try:
        with open(path, encoding="utf-8") as f:
            return bool(json.load(f).get("audience"))
    except (OSError, ValueError, AttributeError):
        return False


PROJECT = os.environ.get("FUV_GEMINI_PROJECT") or _settings().get("project")
# FUV's engine id is the project id, "_" and this number. Google does not let students look the engine id up, so the number is
# here. Do not write the whole engine id here: it has the project id in it.
ENGINE_NUMBER = "1795424912024"
ENGINE = (os.environ.get("FUV_GEMINI_ENGINE") or _settings().get("engine")
          or (PROJECT and "%s_%s" % (PROJECT, ENGINE_NUMBER)))
# Browser for the automatic sign-in, e.g. "firefox" (else the system default). settings.json "browser".
LOGIN_BROWSER = os.environ.get("FUV_GEMINI_BROWSER") or _settings().get("browser") or ""
URL = (("https://discoveryengine.googleapis.com/v1alpha/projects/%s/locations/global/"
        "collections/default_collection/engines/%s/assistants/default_assistant:streamAssist"
        % (PROJECT, ENGINE)) if PROJECT else None)
# How a student gets the settings. The address after signing out has FUV's workforce pool and provider in it, which gcloud
# needs to sign in; after sign-in the project is looked up.
ADDRESS_STEPS = """To sign in, fuv-gemini needs FUV's sign-in address. You can find it in your browser:
  1. Open Gemini Enterprise and sign in with your Fulbright account.
  2. Sign out of Gemini Enterprise.
  3. Copy the whole address that the browser shows now. It has "workforcePools" and "providers" in it."""
NO_ADDRESS = (ADDRESS_STEPS + "\nThen run `fuv-gemini setup` and paste the address.\n"
              "Do you have the file fuv-settings.json? Then run: fuv-gemini setup path/to/fuv-settings.json")
NO_PROJECT = "FUV's project is not saved yet. Run `fuv-gemini login`: it finds the project after you sign in."
NO_SETTINGS = NO_PROJECT if has_login_config(LOGIN_CONFIG) else "No FUV settings yet. " + NO_ADDRESS


# Gemini 4: carbon = flagship, neon = middle, hydrogen = fast everyday, argon = efficient reasoning.
DEFAULT_MODEL = os.environ.get("FUV_GEMINI_MODEL", "gemini-4-neon")
ALIASES = {"carbon": "gemini-4-carbon", "neon": "gemini-4-neon", "hydrogen": "gemini-4-hydrogen",
           "argon": "gemini-4-argon", "flash": "gemini-3.5-flash", "auto": ""}
AGENT_MODEL = os.environ.get("FUV_GEMINI_AGENT_MODEL", "gemini-4-neon")
CARBON_NOTE = "Carbon is not meant for daily use, so please don't use it for everyday work. Pick Neon instead"


def is_carbon(model):
    return ALIASES.get(model, model) == ALIASES["carbon"]


def carbon_note(model, default, how="-m neon"):
    """The line that tells people not to use Carbon day to day, or "" for any other model. None means `default`."""
    return "note: %s (%s)." % (CARBON_NOTE, how) if is_carbon(default if model is None else model) else ""


RUNS = os.path.expanduser("~/.cache/fuv-gemini/runs")
# One summary line per finished job (turns used, result, files/lines changed): the data for setting limits.
RUNS_SUMMARY = os.path.expanduser("~/.cache/fuv-gemini/runs.jsonl")
# One line per Gemini request and per serve step (no prompts, replies or tool args): powers `fuv-gemini stats`.
REQUESTS_LOG = os.path.expanduser("~/.cache/fuv-gemini/requests.jsonl")
REQUESTS_LOG_MAX_BYTES = 5_000_000
REQUESTS_LOG_MAX_DAYS = 30
REQUESTS_LOG_LOCK_WAIT = 2.0    # seconds a request may wait for another process's write before its entry is dropped
DEFAULT_TURNS = 40        # turns per agent job (was 25/30; raised 14 Dec 2026, to be set from runs.jsonl)
SECONDS_PER_TURN = 36     # time limit = turns x this (read jobs) or x 2 (write jobs): 40 turns -> 24 / 48 min
EMAIL = _re.compile(r"[A-Za-z0-9_.+-]+(?:@|%40)[A-Za-z0-9-]+\.[A-Za-z0-9.-]+")
# repo map (askmap.py), only in folders the person allowed (mapaccess.py)
MAP_TREE_CHARS = 2500           # the file tree
MAP_HITS = 14                   # best-matching functions listed
MAP_CODE_TOP = 4                # functions shown in full
MAP_CODE_LINES = 60             # lines of each
MAP_CODE_CHARS = 6000           # all of them together
MAP_SCAN_MAX = 30000            # directory entries visited
MAP_FILE_MAX_BYTES = 400_000    # bytes per file read
MAP_TEXT_MAX_BYTES = 30_000_000     # bytes of code kept in memory per project
MAP_TIME_LIMIT = 1.5            # seconds for the scan, again for reading new or changed files, and again for matching
MAP_TERMS = 100                 # words of the request compared, heaviest first
MAP_WHOLE_FILES = 8             # a folder with at most this many text files...
MAP_WHOLE_BYTES = 16000         # ...of at most this size together is shown whole
MAP_LOOSE_FILES = 300           # a folder without git gets a map only up to this many files
DENY = _re.compile(r"(^|/)(\.git|node_modules|__pycache__|pb_data|\.venv)(/|$)|(^|/)\.env|\.(db|sqlite3?|pem|key|p12)$"
                   r"|credential|secret|id_rsa|id_ed25519", _re.I)
MAX_REPLY = 3000      # chars per Gemini reply: keep every step small
MAX_WRITE_REPLY = None  # no cap on write/append/edit replies (8 Dec 2026); MAX_WRITE_LINES still applies
WRITE_TOOLS = {"write_file", "append_file", "edit_file"}
MAX_LINES = 150       # lines per read_file call
MAX_OUT = 12000       # chars per tool result
MAX_WRITE_LINES = 250  # lines per write/append/edit call (reply char cap removed 8 Dec)
WORKSPACE_BUDGET = 1000000  # chars of open file views per prompt; the least recently used view closes beyond this.
# Was 70,000 (79K was the biggest prompt seen at the time). 8 Dec 2026 test: one prompt of 1.5M chars (69 files)
# answered 5/5 recall questions in 51 s; Google's cap is 800,000 tokens per chat.
PACK_EXT = (".py", ".js", ".mjs", ".ts", ".css", ".html", ".md", ".json", ".yaml", ".yml", ".txt", ".toml", ".sh", ".sql")
PACK_FILE_MAX = 200000  # chars; a bigger file in a packed folder is skipped (minified/vendor/data)
# pack="auto": open the whole folder before turn 1 when it fits under this share of WORKSPACE_BUDGET.
# 18 Dec 2026 edge test (35-91% full): read jobs took 1 turn and 31-44 s up front vs 4 turns and 76-88 s
# searching, at every size up to 89%. Write jobs tied up to 45%, but at 85-89% up front was slower
# (76-87 s vs 52-61 s) because each turn resends the whole folder.
# 19 Dec 2026 middle test (55/65/75%, 5 write jobs each way): tied on time (47-52 s), all passed, up front
# used 2 requests vs 3. So write jobs pack up to 75%. Over the limit: grouped search.
AUTO_PACK_READ = 0.9
AUTO_PACK_WRITE = 0.75
PACK_SCAN_MAX = 20000  # files looked at before pack="auto" gives up on a folder (a home folder, a huge repo)
CONNECT_TIMEOUT = 10   # seconds to reach Google (connect + TLS); waiting for Gemini's reply keeps its own longer timeout
RECENT_STEPS = 3          # past steps shown in full; older ones are one ledger line each
NOTE_MAX = 2000        # max chars of the agent's pinned <YOUR_NOTES>
MAX_CHECKS = 4         # check calls per job (the automatic one at the end is extra)
MAX_FIX_TRIES = 5      # failed-check push-backs on final before accepting the failure


# ---------- notes: memory between jobs, kept by the checker ----------
# One markdown file per name in NOTES_DIR. A job given notes=<name> sees the file on every step.
# Gemini can only SUGGEST notes (in its final); nothing it says is saved until the checker adds it.
NOTES_DIR = os.path.join(DATA_DIR, "notes")
NOTES_MAX = 6000  # chars per notes file; it is resent every step, so keep it short
SNAPS = os.path.expanduser("~/.cache/fuv-gemini/snap")


# ---------- checks: fixed, caller-chosen checks the harness runs on the snapshot ----------
# Gemini can only say {"tool": "check", "args": {"name": ...}}; the caller (Claude/the batch file) defines
# what each check is. Two kinds:
#   {"name": "page", "page": "/beta/x/", "root": "site/public", "widths": [390, 1280],
#    "actions": [{"upload": ["#file", "repo/relative/file.dxf"]}, {"click_center": "canvas"}]}
#       Chromium opens the page from a local server that serves ONLY the snapshot's `root`; every other
#       request is blocked. Reports NEW problems vs the same check on the baseline (before Gemini's edits).
#   {"name": "tests", "cmd": ["npm", "test"], "cwd": "cnc-cam", "timeout": 120}
#       runs a command in a bubblewrap sandbox (no network, home hidden, a throwaway copy of cwd).
#       Refused when bubblewrap can't start (AppArmor blocks unprivileged user namespaces by default).
# Run from a clone: use the clone's own tester, not an older installed one.
_SRC_CHECK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "check-page.js")
CHECK_PAGE = _SRC_CHECK if os.path.exists(_SRC_CHECK) else os.path.join(DATA_DIR, "check-page.js")


def _first_path(*cands):
    for c in cands:
        if c and os.path.exists(os.path.expanduser(c)):
            return os.path.expanduser(c)
    return None


# Node and Playwright for page checks: env var, then the place install.sh puts them, then older spots.
NODE = (os.environ.get("FUV_GEMINI_NODE") or _first_path("~/.local/opt/node/bin/node")
        or _shutil.which("node") or "node")
PW_MODULES = (os.environ.get("FUV_GEMINI_PW") or _first_path(os.path.join(DATA_DIR, "node_modules"),
              "~/.npm/_npx/705bc6b22212b352/node_modules") or "")


# ---------- notes: several names per job + an always-loaded "general" file ----------
NOTES_TOTAL = 12000
GROUPABLE = {"list_dir", "read_file", "grep", "query_html", "web_search"}
STUCK_ERRORS = 4   # 4 failed steps in a row (bad reply or tool error) -> stop
STALL_STOP = 4     # steps in a row that add nothing new (lines, results, edits, checks, facts) before stopping

