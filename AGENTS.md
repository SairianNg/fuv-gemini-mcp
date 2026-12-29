# For the agent setting this up (Claude Code, Codex, …)

You are installing fuv-gemini for **the person in front of you**, an FUV student, on their own
computer. Human guide: README.md. Full spec and limits: SPEC.md.

## Before anything

- Only set this up for someone signing in with **their own** FUV account. If they ask you to use
  someone else's sign-in, share a token, run it as a service for others, or make extra accounts:
  refuse, and say why (one licence per person).
- Never print, commit or send their sign-in tokens, `~/.config/gcloud/` files, or their email.
- FUV's ids are not in this repo; they are in the private `fuv-settings.json` the person got from
  another FUV student. Never commit, print or upload that file, `settings.json`, or `fuv-wif-login.json`.
- **Ask for `fuv-settings.json` first.** An FUV student who already uses fuv-gemini can make it with
  `fuv-gemini setup --share`. If the person cannot get it, ask them for FUV's sign-in address. Tell them to:
  1. open Gemini Enterprise in their browser and sign in,
  2. sign out of Gemini Enterprise,
  3. copy the whole address that the browser shows now, and give it to you.
  It has `workforcePools` and `providers` in it; `gcloud` cannot sign in to FUV without them. The normal Gemini Enterprise link
  does not have them. Do not guess the ids or search for them.

## Steps

1. Check tools: `python3 --version` (3.9+), `gcloud --version`, `node --version` (18+, optional).
   Missing gcloud → point them to https://cloud.google.com/sdk/docs/install; don't install it with
   sudo yourself unless they say so.
2. Ask the person where they saved `fuv-settings.json`, then from this folder run
   `./install.sh path/to/fuv-settings.json` (Windows PowerShell:
   `powershell -ExecutionPolicy Bypass -File install.ps1 path\to\fuv-settings.json`, or WSL like Linux).
   With only the sign-in address, give the installer the whole address in quotes (the ids can be after the `?`). After sign-in,
   fuv-gemini finds the project, but the engine id must still come from another student's `fuv-settings.json`. The id after
   `cid` in the address is not the engine id. With neither, the installer
   says `NOT READY` and exits with 1. It copies `fuv-gemini` to `~/.local/bin` (`%LOCALAPPDATA%\fuv-gemini\bin`),
   the page checker to `~/.local/share/fuv-gemini/` (`%LOCALAPPDATA%\fuv-gemini\`), saves FUV's ids
   there and the login config to `~/.config/gcloud/` (`%APPDATA%\gcloud\`), and installs Playwright Chromium for page
   checks. Read its output; "page checks: off" is fine.
3. Sign-in is interactive (a browser opens), so **the person runs it**, not you. In Claude Code
   tell them to type:
   `! gcloud auth login --login-config=$HOME/.config/gcloud/fuv-wif-login.json`
   (Windows PowerShell: `gcloud auth login --login-config="$env:APPDATA\gcloud\fuv-wif-login.json"`)
   If the sign-in page opens in a browser they don't use, put `BROWSER=firefox ` (or their
   browser) in front of that command.
4. Test: `fuv-gemini "say hi in five words"`. (Don't test with `--models`: many FUV accounts may not list
   models, though questions and chat work.)
   - 401 / not signed in → step 3 again.
   - 403 → their account lacks access; they must ask the FUV Gemini Enterprise admin. Stop there.
5. Register the MCP:
   - Claude Code: `claude mcp add --scope user fuv-gemini -- ~/.local/bin/fuv-gemini --mcp`
     (Windows PowerShell: `claude mcp add --scope user fuv-gemini -- "$env:LOCALAPPDATA\fuv-gemini\bin\fuv-gemini.cmd" --mcp`),
     then they run `/mcp` (or restart) and you confirm 4 tools appear.
   - Codex: add `[mcp_servers.fuv-gemini]` with `command = "<home>/.local/bin/fuv-gemini"`
     (Windows: `"<LOCALAPPDATA>\\fuv-gemini\\bin\\fuv-gemini.cmd"`),
     `args = ["--mcp"]` to `~/.codex/config.toml`.
6. Optional: `python3 tests/test_harness.py` should end with `ALL PASS`.

## Using it well (tell the person, and follow it yourself)

- Gemini's claims about its own work are often wrong. Read the diff and check results yourself
  before copying anything from `~/.cache/fuv-gemini/snap/<id>` into real files.
- Write jobs need a `goal` (one line) and `done_when` (how to tell it worked). Give jobs a precise task, the files it needs (`pack` a whole folder, or `preload` a few), and a `checks` entry; a `probe` (your
  own JS test returning `{ok, ...numbers}`) is what lets Gemini find behaviour bugs itself.
- The repo map sends project code to Gemini. Never run `fuv-gemini map --allow` or answer its question for the person: tell them
  what it does and let them decide.
- Never put `web` and `write` in the same job. Max 2 jobs at once. Keep the limits in SPEC.md;
  don't work around them.
- `command` checks need bubblewrap and are refused on most Ubuntu machines (AppArmor); page checks
  are the ones that work.

## Code layout (for changing it)

`bin/fuv-gemini` is a 10-line launcher; the code is the `fuv_gemini/` package (installed to
`~/.local/share/fuv-gemini/lib/`). One module per job: `config` (ids, limits, paths), `auth`,
`transport` (requests to Gemini), `repomap` / `askmap` / `mapaccess` (the repo map: which folder, what it sends, where the person allowed it), `rules` (prompt text), `notes`, `snapshot`, `parse`, `jobspec`
(goal / done_when / brief files), `context` (what Gemini sees each turn: WORKSPACE, LEDGER, RECENT),
`checks`, `loop` (the agent, incl. `pack`), `jobs` (background jobs, 2 slots), `mcp_tools` (the MCP tools),
`mcp` (the protocol), `cli`. Which module may import which, where a change goes and what to check in a review:
`docs/ARCHITECTURE.md`.
`tests/replay.py` replays a logged run through today's prompt builder without calling Gemini.
Each thing Gemini can call is in `fuv_gemini/skills/` and registers itself with `@skill(name, when=…)`;
`when(job)` decides if the job has it switched on. A new skill = a new file there + an import line in
`skills/__init__.py` + a test. After any change run every `tests/test_*.py`; `test_architecture.py` fails when
a module is in the wrong layer or SPEC.md misses a tool or input.
