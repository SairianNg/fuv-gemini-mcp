"""fuv-gemini: talk to FUV's Gemini Enterprise app from the terminal or as an MCP tool.

Uses your FUV Microsoft sign-in through gcloud (workforce identity), so it runs on
your own Gemini Enterprise licence. Sign in once with:
  fuv-gemini login

Terminal:  fuv-gemini [ask] "question"      new chat (use ask for a single word or a phrase starting with a command)
           fuv-gemini -c "follow-up"         continue the last chat
           fuv-gemini --web "question"       also search the web
           fuv-gemini -m argon "question"     pick a model (default neon)
           fuv-gemini --models                list the models FUV has switched on
Chat:      fuv-gemini [chat [--dir DIR] [--write] [-m MODEL]]   interactive agent chat
Batch:     fuv-gemini batch [--parallel 2] [--out DIR] JOBS.jsonl   (one {"id","task","dir"} per line)
Research:  fuv-gemini agent --web --dir DIR "task"   (adds a web_search tool; sources listed)
Write:     fuv-gemini agent --write --dir DIR "task"   (edits a throwaway copy; prints snapshot + diff)
Apply:     fuv-gemini apply SNAPSHOT_ID [--dir DIR]    (apply a write job's snapshot to your real files)
Clean:     fuv-gemini clean [SNAPSHOT_ID|--all]        (no argument lists copies and asks first)
Notes:     fuv-gemini notes [NAME [add "fact"|rm N]]   manage short checked facts for jobs
Agent:     fuv-gemini agent --dir DIR [-m neon] [--max-turns 40] "task"   (read-only)
           the folder is opened whole up front when it fits, else read as needed; --no-pack or --pack PATH
           to choose. Up to 4 reads per step; --one-read for one.
Serve:     fuv-gemini serve [--port 8799] [--no-map]  local model server for OpenCode (neon, carbon, argon, hydrogen)
OpenCode:  fuv-gemini opencode [--port 8799] [--no-map] [ARGS...]  start serve if needed, run OpenCode, stop serve on exit;
           the first time in a project, it asks if you want the repo map
Map:       fuv-gemini map [--dir DIR] ["what you would ask"]   show what the repo map sends for this question (sends nothing)
           fuv-gemini map [--dir DIR] --allow|--never|--forget   turn the map on, turn it off, or delete your answer (--list: all folders)
Stats:     fuv-gemini stats [--days 7]       daily and weekly Gemini request and retry counts
Setup:     fuv-gemini setup                  asks for what is missing and shows where to find it
           fuv-gemini setup PATH             save FUV ids from fuv-settings.json
           fuv-gemini setup ADDRESS          save FUV's sign-in from the address after you sign out
           fuv-gemini setup --share          make fuv-settings.json again, for another FUV student
Login:     fuv-gemini login [--remote]       sign in in the browser (or --remote/--ssh to paste a code)
Doctor:    fuv-gemini doctor [--port 8799]   check settings, sign-in, Google, serve and editor configs
Help:      fuv-gemini help                   show this usage summary
MCP:       fuv-gemini --mcp                  stdio server with tool ask_fuv_gemini
"""
from . import config, auth, stats, repomap, askmap, mapaccess, transport, rules, notes, tools, snapshot, parse, checks, context, jobspec, loop, batch, jobs, mcp_tools, mcp, apply, repl, vision, pictures, serve, doctor, cli
from .config import AGENT_MODEL, ALIASES, CHECK_PAGE, DEFAULT_MODEL, DENY, EMAIL, ENGINE, GROUPABLE, MAX_CHECKS, MAX_FIX_TRIES, MAX_LINES, MAX_OUT, MAX_REPLY, MAX_WRITE_LINES, MAX_WRITE_REPLY, NODE, NOTES_DIR, NOTES_MAX, NOTES_TOTAL, NOTE_MAX, PROJECT, PW_MODULES, RECENT_STEPS, RUNS, SNAPS, STALL_STOP, STATE, STUCK_ERRORS, URL, WORKSPACE_BUDGET, WRITE_TOOLS, _first_path
from .auth import login_warning, token
from .transport import _RESOLVED, _assist_raw, _chunk_text, _first_json_end, _read_stream, _resolve, ask, list_models, look
from .rules import AGENT_RULES, CHECK_RULES, MULTI_RULES, NOTES_RULES, WEB_RULES, WRITE_RULES
from .notes import _notes_path, notes_add, notes_block, notes_call, notes_lines, notes_list, notes_names, notes_read, notes_remove, notes_write
from .tools import _Tools
from .snapshot import _git, snap_clean, snap_diff, snapshot
from .parse import _parse, _red
from .checks import SANDBOX_MSG, _Checker, _SANDBOX, _inside, _page_diff, _page_facts, _sandbox_ok, check_specs
from .context import Workspace, _shrink_act, build, ledger_line
from .jobspec import FIELDS, job_spec, touch_refused
from .loop import _pad_text, _pad_update, _preload_args, agent
from .batch import batch
from .jobs import _JOBS, _job_file, job_status, start_job
from .mcp_tools import AGENT_TOOL, NOTES_TOOL, RESULT_TOOL, TOOL, TOOLS
from .mcp import mcp
from .apply import apply_diff, diff_of
from .repl import chat
from .cli import main
