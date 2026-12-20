# fuv-gemini

Use FUV's Gemini Enterprise (the Gemini you get with your Fulbright account) from Claude Code, Codex
or your terminal. It can answer questions, and it can run small background jobs: read a project,
edit a **throwaway copy** of it, and check its own work in a browser. You review the diff before
anything touches your real files.

**For FUV students only.** It runs on *your own* FUV Gemini Enterprise licence and nothing else.

## Rules (read these first)

1. **One person, one seat.** Sign in with your own FUV account. Never share your sign-in, a token,
   or run it for other people. No extra accounts to get more quota.
2. **Keep `fuv-settings.json` inside FUV.** The code is public; FUV's ids and sign-in settings are
   not in it. They come in a small private file, `fuv-settings.json`, that you get from another FUV
   student. Never commit it or post it.
3. **Gemini makes mistakes.** Check its answers and review every diff before you use it.
4. Gemini can read your Outlook through the FUV app. Don't ask it to dig through mail for others.
5. Keep Gemini's "memory" settings off in the Gemini web app; they corrupt answers.

## Install (Linux, macOS or Windows)

**You need:** git, Python 3.9+, the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install)
(`gcloud`), and the private `fuv-settings.json` file from another FUV student.
Node 18+ is optional: it turns on page checks. If you add Node later, run the installer again.

### 1. Install

**Linux / macOS** (Windows WSL works the same way):

```bash
git clone https://github.com/SairianNg/fuv-gemini-mcp.git && cd fuv-gemini-mcp
./install.sh ~/Downloads/fuv-settings.json      # wherever you saved it
```

**Windows (PowerShell):**

```powershell
git clone https://github.com/SairianNg/fuv-gemini-mcp.git; cd fuv-gemini-mcp
powershell -ExecutionPolicy Bypass -File install.ps1 "$HOME\Downloads\fuv-settings.json"
```

Got a zip instead? Unzip it, open a terminal in the `fuv-gemini-mcp` folder, and skip the
`git clone` line.

If the installer says to add a folder to your PATH (`~/.local/bin`, or on Windows
`%LOCALAPPDATA%\fuv-gemini\bin`), do that and open a new terminal before step 3.

### 2. Sign in with your own FUV account

Run:

```bash
fuv-gemini login
```

A browser tab opens; sign in with your Fulbright Microsoft account. No browser on this computer (a server, an SSH session), or the tab won't open? Run
`fuv-gemini login --phone`: it prints a link, you open it on your phone, sign in, and paste the code it shows
back into the terminal. If you prefer to run `gcloud` directly:

```bash
# Linux / macOS
gcloud auth login --login-config=$HOME/.config/gcloud/fuv-wif-login.json
```

```powershell
# Windows (PowerShell)
gcloud auth login --login-config="$env:APPDATA\gcloud\fuv-wif-login.json"
```

The login lasts about 12 hours. After that, fuv-gemini opens this sign-in again by itself when a job
starts. If it opens in the wrong browser, put `BROWSER=firefox ` (or your browser) in front of the
Linux/macOS command. To make that automatic sign-in use a particular browser, add `"browser": "firefox"`
(or the full path, e.g. `/snap/bin/firefox`) to `settings.json` in `~/.local/share/fuv-gemini/`
(Windows: `%LOCALAPPDATA%\fuv-gemini\`).

### 3. Test

```bash
fuv-gemini "say hi in five words"
```

### 4. Add it to your coding agent

Claude Code, Linux / macOS:

```bash
claude mcp add --scope user fuv-gemini -- ~/.local/bin/fuv-gemini --mcp
```

Claude Code, Windows (PowerShell):

```powershell
claude mcp add --scope user fuv-gemini -- "$env:LOCALAPPDATA\fuv-gemini\bin\fuv-gemini.cmd" --mcp
```

Codex: add this to `~/.codex/config.toml`, with your own home folder in the path:

```toml
[mcp_servers.fuv-gemini]
command = "/home/YOU/.local/bin/fuv-gemini"
# macOS:   "/Users/YOU/.local/bin/fuv-gemini"
# Windows: 'C:\Users\YOU\AppData\Local\fuv-gemini\bin\fuv-gemini.cmd'
args = ["--mcp"]
```

Restart the agent (or run `/mcp` in Claude Code). You should see 4 tools: `ask_fuv_gemini`,
`gemini_agent`, `gemini_agent_result`, `gemini_notes`.

### OpenCode: use Gemini as the model

`fuv-gemini serve` makes FUV's Gemini look like a local model (the way Ollama does). Leave it running in
its own terminal:

```bash
fuv-gemini serve
```

Add this to `opencode.json` in your project, or to `~/.config/opencode/opencode.json` for every project:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "model": "fuv/neon",
  "provider": {
    "fuv": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "FUV Gemini",
      "options": { "baseURL": "http://127.0.0.1:8799/v1" },
      "models": {
        "neon": { "name": "Neon", "limit": { "context": 250000, "output": 32000 },
          "attachment": true, "modalities": { "input": ["text", "image", "pdf"], "output": ["text"] } },
        "carbon": { "name": "Carbon (not for daily use)", "limit": { "context": 250000, "output": 32000 },
          "attachment": true, "modalities": { "input": ["text", "image", "pdf"], "output": ["text"] } },
        "argon": { "name": "Argon", "limit": { "context": 250000, "output": 32000 },
          "attachment": true, "modalities": { "input": ["text", "image", "pdf"], "output": ["text"] } },
        "hydrogen": { "name": "Hydrogen", "limit": { "context": 250000, "output": 32000 },
          "attachment": true, "modalities": { "input": ["text", "image", "pdf"], "output": ["text"] } }
      }
    }
  }
}
```

**Carbon is not meant for daily use.** Use Neon for everyday work; fuv-gemini reminds you when you run Carbon.

Start `opencode` and switch models with `/models`. Tested with OpenCode 1.18 and 2.5.

- OpenCode edits your **real files** and runs commands itself, under its own permission settings. This is
  not the throwaway copy that `fuv-gemini agent --write` uses.
- Each step is one question to Gemini and takes roughly 10 to 80 seconds. The answer arrives all at once.
- **Long chats:** OpenCode shortens the chat at the context limit minus the output (218K tokens with the
  numbers above). If your config still has the old `"context": 200000` for these models, `fuv-gemini serve`
  raises it to 250000 when it starts and keeps the old file next to it with `.fuv-backup` added to the name (numbers you set
  yourself are left alone). When OpenCode shortens the chat right after the final answer and sends its
  automatic "Continue", serve answers it at once, so `opencode run` finishes instead of starting over.
- What OpenCode reads (your files, command output) is sent to FUV's Gemini.
- **Pictures:** Another Gemini call looks at a small blurry copy (about a minute per new picture) and
  reports the layout, main colours and rough visual issues, while your computer reads the exact text.
  The picture is also saved so the model can measure it with code. Small details and fine text in the
  look are blurry; trust the read text for words. Set `FUV_GEMINI_LOOK=0` to turn the look off.
- **Zooming into a picture:** When the answer depends on a small detail, Gemini can ask for a sharp look at one area
  by itself. Say where to look ("check the bottom left for cracks") or attach a close-up, because it can't
  zoom in on something the blurry look missed. Each zoom costs one more Gemini call and about 1-2 minutes; at most
  3 rounds per reply and 8 zooms per picture. It works best on screenshots, charts, text pages and drawings. Photos
  come out less sharp, so treat what it says about them as a guess.
  Windows and macOS have the text reader and shrinker built in; on Linux install `tesseract` (and
  `ffmpeg` or ImageMagick for non-PNG pictures). Tested on Windows only so far. Saved copies and looks
  are deleted after a day, the next time the server starts.
- OpenCode's skills list is left out.
- The server answers programs on your own computer only. It uses your FUV licence.

## Using it

- Sign in: `fuv-gemini login` (or `fuv-gemini login --phone` to sign in on your phone).
- Check setup: `fuv-gemini doctor`. Stuck? Run `fuv-gemini doctor`.
- Quick question: ask your agent "ask FUV Gemini …", or `fuv-gemini "question"` in a terminal.
- List models: `fuv-gemini --models` (some FUV accounts are not allowed to list models; questions and chat still work).
- A job: your agent calls `gemini_agent` with a task and a folder. It returns a job id at once;
  `gemini_agent_result` shows progress and, at the end, the answer and the diff.
- With `write: true` Gemini edits a git copy in `~/.cache/fuv-gemini/snap/<id>`; your files never
  change. Copy the parts you want after reading the diff. `fuv-gemini clean` deletes old copies.
- `checks` (optional) let Gemini test its work: a page check opens the copy's page in a browser
  with the network blocked and reports new problems; a `probe` is your own JS behaviour test.
  Canvas pages are also measured from a screenshot (blur, empty space, movement, colours), so Gemini
  can catch visual problems it can't see. Someone should still look at the page at the end.
- When the folder is small enough, Gemini gets all of it before the first step (read jobs up to 900,000
  characters, write jobs up to 500,000), so a question often takes one step. A bigger folder is read as
  needed, up to 4 reads per step. `--no-pack` (CLI) or `"pack": []` turns this off.
- Jobs take minutes (each step is 10–70 s). Two run at a time; more wait in a queue.

Full list of tools, commands and limits: [SPEC.md](SPEC.md).

## Chat mode

Run `fuv-gemini` with no arguments (or `fuv-gemini chat [--dir DIR] [--write] [-m MODEL]`) to open an
interactive chat in your terminal. Each message runs an agent job with the recent conversation as
context. Type `/write` or `/read` to switch modes (edits go to a throwaway copy; your real files are
not changed), `/clear` to reset the conversation, `/help` for commands, or `exit` to quit. After a
finished write job with changes, chat asks before applying the diff to your real files (`[y/N/d]`);
for jobs run outside chat, use `fuv-gemini apply SNAPSHOT_ID [--dir DIR]`.

## Running your code

Write jobs can run your own test or build command (e.g. `pytest`, `npm test`) to check Gemini's edits:

- In chat mode: type `/run pytest` (it asks for confirmation once per folder; `/run` shows the current command, `/run off` clears it).
- For a single agent job: pass `--write --run "pytest"` to `fuv-gemini agent`.

The command runs **unsandboxed** (with your normal user rights and network) inside a throwaway copy of the project with a 60-second time limit, so your real files are untouched. Use a command that finishes and exits: commands that wait for input or start a long-running server will time out.

## Sign-in trouble

- `No FUV settings yet` → run `fuv-gemini setup path/to/fuv-settings.json`.
- `Not signed in` → run the sign-in command from step 2. The FUV login lasts about 12 h.
- `HTTP 401` mid-job → your login ran out; sign in again and rerun the job.
- `HTTP 403 PERMISSION_DENIED` → your account has no Gemini Enterprise access on FUV's project.
  Ask the FUV Gemini Enterprise admin. Don't borrow someone else's sign-in.

## Tests

```bash
python3 tests/test_harness.py      # offline, scripted fake model; page tests need Node + Playwright
```
