# fuv-gemini v1: what it does and its limits

This is the whole surface. Anything not listed here is not allowed.

## Rule zero: one person, one seat

Each user runs the MCP on their own computer, signed in with **their own** FUV Gemini Enterprise
licence (`gcloud auth login` through FUV's workforce sign-in). Never a shared seat, a shared token,
a server that runs jobs for others, or extra accounts to get more quota. Reason: the licence is
per person, and Gemini's Outlook grounding reads the signed-in person's mail.

Open (admin decision, not ours): who can get a licence, and the access each user needs on the Gemini
Enterprise project (calls are billed to it through `x-goog-user-project`). Until that is answered,
"community" means people who already have a seat.

## MCP tools (v1, the whole surface)

| Tool | What it does | Inputs |
|---|---|---|
| `ask_fuv_gemini` | One question to Gemini; can continue a session | `question`, `session`?, `web`?, `model`? |
| `gemini_agent` | Starts a background job, returns a job id at once | `dir`, `task`, `goal` and `done_when` (needed for write), `items`?, `brief_files`?, `start_files`?, `dont_touch`?, `write`?, `web`?, `model`?, `max_turns`?, `notes`?, `preload`?, `pack`?, `checks`? |
| `gemini_agent_result` | Job status: queued / running (last step) / done (answer, diff, checks) | `job` |
| `gemini_notes` | Short checked facts shown to Gemini in later jobs | `action` (list/read/add/remove), `name`, `text`, `number` |

## What Gemini can do inside a job (the only "commands")

| Command | When | Limit |
|---|---|---|
| `list_dir`, `read_file`, `grep`, `query_html` | always | inside `dir` only; `.git`, `node_modules`, `.env`, keys, databases hidden; 150 lines per read, 40 grep matches, 12,000 chars per result; up to 4 reads per step |
| `web_search` | `web=true` jobs | answers come with the URLs Google matched; the caller checks them |
| `write_file`, `append_file`, `edit_file` | `write=true` jobs | **only in a throwaway git copy**, never the real files; 250 lines per call; edit needs a read first; result is a diff the caller must review |
| `check` | `write=true` jobs given `checks` | runs only the checks **the caller** wrote; Gemini picks none; max 4 calls + 1 automatic at the end |

Gemini cannot run code, a shell, or any command of its own. It cannot open web pages itself or touch
anything outside the job's folder or copy.

### Checks (caller-defined)
- **page**: `{"name","page","root","widths","actions","baseline_page"?}`. A browser opens the page
  from a local server holding only the copy's `root`; all network is blocked. It reports only **new**
  problems against before the edits (or against `baseline_page`): JS/console errors, sideways scroll,
  cut-off text, controls that now wrap, text under 3:1 contrast or .58 alpha, controls gone.
  Static files only: no API data, no signed-in view.
  Optional `"probe"` (since 7 Dec): a behaviour test **the caller** writes, the body of an async JS
  function (≤ 2,000 chars) run in the page after the actions, returning `{ok: bool, ...numbers}`.
  Gemini sees its source and result but can't change it. A failed probe is always a problem (not
  compared with before); a passing one shows its numbers. 10 s limit; not run on the baseline.
  **Picture measurements** (since 16 Dec): Gemini can't be sent images (the session upload method
  answers 404), so a page whose canvas covers 20% of the window gets two screenshots a second apart,
  measured and reported as text: edge width, empty share, movement, main colours, a coarse tile map,
  and what changed versus before the edits. Taken after `actions`, before `probe`. Information only,
  never a failure. `"look": true` measures any page's window, `false` turns it off.
  **Picture zoom in serve** (since 19 Dec): the model may call `zoom_picture` (picture id, area in percent,
  question); serve runs it, OpenCode never sees it. A close-up is 4-12 greys at full sharpness plus a colour
  layer 4x smaller, at most ~16.5K characters (27K timed out). Soft pictures (smoke, skies) get 16 greys on
  fewer pixels when that is clearly closer to the original. At most 2 zooms per reply; a bad request counts as
  a failed try. Tested on 12 kinds of pictures: 11 read well in 58-108 s; smoke was misread until the soft
  mode. Camera photos fit only at about 180 px wide, so they need small areas.
- **command** (e.g. `npm test`): needs the bubblewrap sandbox (no network, home hidden, throwaway
  folder). It is **refused on this machine** because AppArmor blocks it until an admin adds a profile.

## Limits (by design, keep them)

| Limit | Value | Why |
|---|---|---|
| Jobs at once | 2 per person (more wait in a queue) | seat fair use |
| Step time | 10–70 s per step; jobs usually 3–15 min | each step resends the whole job |
| Turns | 40 by default; time limit 36 s per turn for read jobs, 72 s for write jobs (24 / 48 min at 40) | raised 14 Dec 2026; each job adds a line to `~/.cache/fuv-gemini/runs.jsonl` so the limit can be set from real use |
| Request log (`fuv-gemini stats`) | `~/.cache/fuv-gemini/requests.jsonl`, capped at 5 MB / 30 days (then trimmed to 4 MB / 29 days); a request waits 2 s at most for another process's write, then drops its line | one JSONL line per Gemini HTTP request (all callers, retries included) and per `serve` step; counts, timings, model names, tool names and fixed reason/result codes only (never prompts, replies, tool arguments, paths, raw errors, emails or FUV ids). `fuv-gemini stats [--days N]` reports daily and weekly requests per user message (typed messages only: not the ones OpenCode writes itself, such as finished background commands, chat summaries and its automatic "Continue", nor pictures from tools or tasks given to subagents; a message OpenCode has to summarise the chat before answering is missed), what started each `serve` step, retries by reason, single-shell streaks and repeated shell commands |
| Stuck stop | 4 steps in a row that add nothing new, or 4 failed steps in a row | stop wasted turns |
| Reply size | 3,000 chars for reads and final; write steps uncapped, 250 lines per write call | small steps |
| Open files (WORKSPACE) | 1,000,000 chars; least recently used view closes beyond it | 8 Dec 2026 test: a 1.5M-char prompt (69 files) answered 5/5 recall questions in 51 s; Google's cap is 800,000 tokens per chat. Was 70,000, which made jobs re-read files |
| `pack` | files or folders opened whole before turn 1; folder files over 200K chars skipped. Left out: the whole `dir` is opened when it fits (read jobs up to 90% of WORKSPACE, write jobs up to 75%), else it reads as it goes; `[]` (CLI `--no-pack`) turns it off. Over 90% it reads as it goes instead of failing | no turns spent reading: read jobs 1 turn and about 35 s instead of 4 turns and about 80 s |
| Reply parsing | strict JSON, then raw newlines in strings and unknown `\x` escapes are accepted | 5 of 6 big "broken" writes (8 Dec) were whole replies with these slips |
| Transcript | old write payloads dropped after 2 turns; oldest reads dropped past 40,000 chars | speed and focus |
| Repo map | only in folders the person allowed in a terminal (`fuv-gemini opencode` asks once per project; the terminal check prevents accidents, it is not a lock); a git project inside an allowed one, or a different project later at the same path, needs its own yes; the answer is checked again before every request; off everywhere with `--no-map` or `FUV_GEMINI_MAP=0`; git repos, and folders without git up to 300 files, not counting secret files and skipped folders such as `node_modules` (never the home folder, the temp folder or a whole drive); max 30,000 scanned entries, 400 KB per file, 2,500 chars of file tree, 14 best-matching functions, code of up to 4 (60 lines each, 6,000 chars together), 1.5 s to scan, 1.5 s to read and 1.5 s to match up to 100 words of the request; a folder with up to 8 text files (16,000 bytes together, 40 files in all) is shown whole; other files, such as `.csv`, are only listed | gives OpenCode the code a request is most likely about without extra Gemini requests; off in each folder until allowed because it sends that code without a file permission prompt |
| Notes | up to 3 names + `general`; 6,000 chars per file | resent every step |
| Preload | up to 4 files | |
| `web` + `write` | never in one job | web text must not steer edits |
| Gemini "memory" settings | off | they corrupt answers |
| Sign-in | warns after 10 h | |
| Trust | Gemini's claims and diffs are checked by the caller before use | it misreports itself |

## Later: the nicer package
- Installable (`uv tool install` / pip) with one command per client (`claude mcp add`, Codex config).
- A config file instead of hard-coded project/engine/model names; per-user notes and job folders.
- `fuv-gemini doctor`: checks sign-in, seat, Node + Playwright for page checks, sandbox for commands.
- This spec as the README, plus a versioned tool list (v1 = the tables above).
- Test the agent's "up to 4 reads in one reply" cap (rules.py MULTI_RULES, loop.py): it was picked by hand
  and never tested. On 19 Dec in OpenCode, an 8-read cap cost 50-75% more requests on a 26-file folder
  than no cap, so 4 may be slowing big jobs. Test 4 vs 8 vs no cap on the a-z folder before changing it.
