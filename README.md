# fuv-gemini

Use your own **FUV Gemini Enterprise** account (included with your Fulbright account) from **OpenCode**, **Claude Code**, **Codex**, or your terminal. It can serve Gemini as a local model for OpenCode, answer quick questions, or run sandboxed background jobs that edit a **throwaway copy** of your project and check the result in a browser before anything touches your real files.

**For FUV students only.** It runs on *your own* FUV Gemini Enterprise licence and nothing else.

## Rules (read these first)

1. **One person, one seat.** Sign in with your own FUV account. Never share your sign-in, a token, or run it for other people. No extra accounts to get more quota.
2. **Keep `fuv-settings.json` inside FUV.** The code is public; FUV's IDs and sign-in settings are not in it. They come in a small private file, `fuv-settings.json`, that you get from another FUV student. Never commit or post it.
3. **Gemini makes mistakes.** Check its answers and review every diff before you use it.
4. **Outlook access.** Gemini can read your Outlook through the FUV app. Don't ask it to dig through mail for others.
5. **Turn off Gemini memory.** Keep "Reference saved memories" off in the Gemini Enterprise web app; it corrupts answers.

## The shortest workflow on a configured machine

1. Start the local server in its own terminal:

   ```bash
   fuv-gemini serve
   ```

2. Open your code folder in **OpenCode** and select **Neon** (`fuv/neon`).
3. Chat normally — OpenCode runs file reads, edits, and shell commands locally under its own permission prompts.

| What you want to do | Command / Action |
| --- | --- |
| Use Gemini as your model in OpenCode | Run `fuv-gemini serve`, then select `fuv/neon` in OpenCode (`/models`). |
| Ask a quick terminal question | `fuv-gemini "your question"` (add `-c` to continue, `--web` for web search). |
| Interactive terminal chat (sandboxed) | Run `fuv-gemini` or `fuv-gemini chat [--dir DIR] [--write] [-m MODEL]`. |
| Run a sandboxed background job from Claude Code / Codex | Register the MCP server (`--mcp`) and call `gemini_agent` / `gemini_agent_result`. |
| Run your own tests inside a write job | Pass `--write --run "pytest"` (or type `/run pytest` in chat mode). |
| Apply a finished sandbox diff to real files | `fuv-gemini apply SNAPSHOT_ID [--dir DIR]` (chat mode prompts `[y/N/d]`). |
| Check setup or diagnose issues | `fuv-gemini doctor` |
| Sign in again (login lasts ~12 hours) | `fuv-gemini login` (or `fuv-gemini login --phone` on SSH/headless machines). |

> **Carbon is not meant for daily use.** Use **Neon** for everyday work; `fuv-gemini` reminds you when you run Carbon.

## First-time setup (Linux, macOS, or Windows)

**You need:** `git`, Python 3.9+, the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) (`gcloud`), and the private `fuv-settings.json` file from another FUV student. Node 18+ is optional (enables browser page checks; rerun the installer if you add Node later).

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

Downloaded a ZIP instead? Unzip it, open a terminal in `fuv-gemini-mcp`, and skip `git clone`. If the installer tells you to add `~/.local/bin` (Windows: `%LOCALAPPDATA%\fuv-gemini\bin`) to your `PATH`, do that and open a new terminal before step 2.

### 2. Sign in with your own FUV account

```bash
fuv-gemini login
```

A browser tab opens; sign in with your Fulbright Microsoft account. On a server/SSH session or if the tab won't open, run `fuv-gemini login --phone` to sign in on your phone and paste the code back.

If you prefer `gcloud` directly:

```bash
# Linux / macOS
gcloud auth login --login-config=$HOME/.config/gcloud/fuv-wif-login.json
```

```powershell
# Windows (PowerShell)
gcloud auth login --login-config="$env:APPDATA\gcloud\fuv-wif-login.json"
```

The login lasts about 12 hours; after that, `fuv-gemini` reopens sign-in automatically when needed. To pick a specific browser for automatic sign-in, add `"browser": "firefox"` (or its full path) to `settings.json` in `~/.local/share/fuv-gemini/` (Windows: `%LOCALAPPDATA%\fuv-gemini\`), or prefix `BROWSER=firefox ` on Linux/macOS.

### 3. Configure OpenCode (`fuv-gemini serve`)

`fuv-gemini serve` exposes FUV's Gemini as a local OpenAI-compatible provider on `http://127.0.0.1:8799/v1` (loopback only). Add this to `opencode.json` in your project, or to `~/.config/opencode/opencode.json` globally:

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

Start `fuv-gemini serve` in one terminal, then run `opencode` (tested with OpenCode 1.18 and 2.5).

- **Real files:** OpenCode edits your real files and runs commands itself under its own permission prompts (unlike `fuv-gemini agent --write`, which uses a throwaway copy).
- **Turn cadence:** Each step is one stateless request to Gemini (~10–80 s) and arrives all at once. What OpenCode reads (files, command output) is sent to FUV's Gemini; OpenCode's skills list is omitted.
- **Long chats:** OpenCode compacts at `context - output` (218K tokens above). If your config still has the old `"context": 200000`, `fuv-gemini serve` upgrades it to `250000` on startup and saves a `.fuv-backup` copy. When OpenCode sends an automatic "Continue" right after a final answer, `serve` replies immediately so `opencode run` finishes cleanly.
- **Pictures & zoom:** For attached images, a separate Gemini call inspects a shrunk copy (~1 min per new image) for layout, colours, and rough visual issues while your computer runs local OCR for exact text (Windows/macOS built-in; Linux needs `tesseract`, plus `ffmpeg` or ImageMagick for non-PNGs; set `FUV_GEMINI_LOOK=0` to disable). When a small detail matters, Gemini can call `zoom_picture` for a sharp crop (~1–2 min, up to 3 rounds per reply and 8 zooms per picture; works best on screenshots, charts, and text pages). Saved copies and looks are purged after a day on next server start.

### 4. Add it to Claude Code or Codex (MCP)

**Claude Code (Linux / macOS):**

```bash
claude mcp add --scope user fuv-gemini -- ~/.local/bin/fuv-gemini --mcp
```

**Claude Code (Windows PowerShell):**

```powershell
claude mcp add --scope user fuv-gemini -- "$env:LOCALAPPDATA\fuv-gemini\bin\fuv-gemini.cmd" --mcp
```

**Codex (`~/.codex/config.toml`):**

```toml
[mcp_servers.fuv-gemini]
command = "/home/YOU/.local/bin/fuv-gemini"
# macOS:   "/Users/YOU/.local/bin/fuv-gemini"
# Windows: 'C:\Users\YOU\AppData\Local\fuv-gemini\bin\fuv-gemini.cmd'
args = ["--mcp"]
```

Restart the agent (or run `/mcp` in Claude Code). You should see 4 tools: `ask_fuv_gemini`, `gemini_agent`, `gemini_agent_result`, and `gemini_notes`.

## Sandboxed jobs, chat mode, and running tests

- **Background jobs (`gemini_agent` / `fuv-gemini agent`):** When a folder fits in context (up to 900K chars for read jobs, 500K for write jobs), Gemini receives it up front so questions often finish in 1 step; larger folders are read as needed (`--no-pack` or `"pack": []` disables packing). Two jobs run at once; more queue. With `write: true`, edits happen in a throwaway git copy under `~/.cache/fuv-gemini/snap/<id>` (`fuv-gemini clean` removes old copies). Optional `checks` can open a page in a network-blocked browser, run a JS `probe`, and measure canvas screenshots.
- **Chat mode (`fuv-gemini` or `fuv-gemini chat`):** Interactive terminal chat where each message runs an agent job with recent context. Use `/write` or `/read` to switch modes, `/clear` to reset, `/help` for commands, or `exit` to quit. After a write job with edits, chat prompts `[y/N/d]` before applying the diff.
- **Running your code (`--run` / `/run`):** Write jobs can run your own test or build command (e.g. `pytest`, `npm test`) inside the throwaway copy with a 60-second limit (`--write --run "pytest"` or `/run pytest` in chat mode; `/run off` clears it). The command runs **unsandboxed** with your normal user rights and network, so use a command that finishes and exits.

Full list of tools, commands, and limits: [SPEC.md](SPEC.md).

## Verify your setup

- **CLI & sign-in:** Run `fuv-gemini "say hi in five words"` — you should get a short reply.
- **Health check:** Run `fuv-gemini doctor` — checks settings, `gcloud`, sign-in, Google reachability, `serve`, and OpenCode/Zed config.
- **OpenCode server:** With `fuv-gemini serve` running, check `http://127.0.0.1:8799/v1/models` — it should list `neon`, `carbon`, `argon`, and `hydrogen`.
- **MCP tools:** In Claude Code, run `/mcp` and confirm `ask_fuv_gemini`, `gemini_agent`, `gemini_agent_result`, and `gemini_notes` appear.

*(Note: `fuv-gemini --models` may return 403 on some FUV accounts; questions, chat, and `serve` still work.)*

## Local files and common problems

| Location or symptom | Purpose or fix |
| --- | --- |
| `~/.local/share/fuv-gemini/settings.json` (`%LOCALAPPDATA%\fuv-gemini\settings.json`) | Private FUV project/engine IDs and optional `"browser"` setting. |
| `~/.config/gcloud/fuv-wif-login.json` (`%APPDATA%\gcloud\fuv-wif-login.json`) | Workforce sign-in config written by `install.sh` / `install.ps1` / `fuv-gemini setup`. |
| `~/.cache/fuv-gemini/snap/<id>` | Throwaway git copies for `write: true` jobs; clean with `fuv-gemini clean`. |
| `~/.config/opencode/opencode.json` | Global OpenCode provider config (a project-local `opencode.json` can override it). |
| `No FUV settings yet` | Run `fuv-gemini setup path/to/fuv-settings.json`. |
| `Not signed in` / `HTTP 401` | Run `fuv-gemini login` (or `fuv-gemini login --phone`). Logins expire after ~12 h. |
| `HTTP 403 PERMISSION_DENIED` | Your account lacks Gemini Enterprise access on FUV's project — ask the FUV admin. |
| `ECONNREFUSED` in OpenCode | Start `fuv-gemini serve` and verify port `8799` matches your `baseURL`. |
| "Gemini used saved memory" | Turn off **Reference saved memories** in the Gemini Enterprise web app settings. |
| Still stuck | Run `fuv-gemini doctor`. |

## Tests

```bash
python3 tests/test_harness.py      # offline, scripted fake model; page tests need Node + Playwright
```
