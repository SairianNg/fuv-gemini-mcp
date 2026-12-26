# fuv-gemini

Use the Gemini that comes with your Fulbright account in **OpenCode**, **Claude Code**, **Codex** or your
terminal.

**For FUV students only.** It runs on your own FUV Gemini Enterprise licence.

## What do you want to do?

| I want to… | Do this |
| --- | --- |
| Set it up | [Three steps](#set-it-up), below |
| Ask a quick question | `fuv-gemini "your question"` (or `fuv-gemini ask "..."`) |
| Ask a follow-up | `fuv-gemini -c "your follow-up"` |
| Search the web too | `fuv-gemini --web "your question"` |
| Chat about a folder | `fuv-gemini chat --dir my-project` |
| Code with Gemini in OpenCode | [OpenCode guide](docs/OPENCODE.md) |
| Let Claude Code or Codex ask Gemini | [Add it to your agent](#add-it-to-claude-code-or-codex) |
| Give Gemini a longer job | [Jobs guide](docs/JOBS.md) |
| Find out what's wrong | `fuv-gemini doctor` |
| See how many Gemini requests you use | `fuv-gemini stats` |
| See every terminal command | `fuv-gemini help` |

## Rules

1. **One person, one seat.** Sign in as yourself. Don't share your sign-in, run this for other people, or make
   extra accounts for more quota.
2. **Keep `fuv-settings.json` private.** It holds FUV's ids. Never post or commit it.
3. **Check Gemini's work.** It makes mistakes, so check its answers and read every change before you use it.
4. **It can read your Outlook.** Don't use it to dig through mail for others.
5. **Turn off "Reference saved memories"** in the Gemini web app. It corrupts answers.

## Set it up

**You need:**

- git and Python 3.9 or newer
- the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) (`gcloud`)
- `fuv-settings.json`, a private file you get from another FUV student
- optional: Node 18 or newer, so Gemini can test web pages. Added it later? Run the installer again.
- on Windows with OpenCode, recommended: [PowerShell 7](https://learn.microsoft.com/powershell/scripting/install/install-powershell-on-windows)
  (`winget install Microsoft.PowerShell` or `scoop install pwsh`). The PowerShell that comes with Windows breaks some of
  Gemini's commands. Restart OpenCode afterwards; it finds PowerShell 7 by itself.

### 1. Install

If you saved `fuv-settings.json` somewhere other than Downloads, change the path in the last line.

Linux, macOS or WSL:

```bash
git clone https://github.com/SairianNg/fuv-gemini-mcp.git
cd fuv-gemini-mcp
./install.sh ~/Downloads/fuv-settings.json
```

Windows (PowerShell):

```powershell
git clone https://github.com/SairianNg/fuv-gemini-mcp.git
cd fuv-gemini-mcp
powershell -ExecutionPolicy Bypass -File install.ps1 "$HOME\Downloads\fuv-settings.json"
```

If the installer asks you to add a folder to your `PATH`, do that and open a new terminal.

### 2. Sign in

```bash
fuv-gemini login
```

Your browser opens. Sign in with your Fulbright account. The sign-in lasts about 12 hours.

**On a remote computer (SSH, or Zed connected to another machine)?** Use `fuv-gemini login --remote` (or `--ssh`). It prints a
link to open on any device, and you paste the code back into the terminal.

### 3. Try it

```bash
fuv-gemini "say hi in five words"
```

A short reply means it works.

## Add it to Claude Code or Codex

**Claude Code** on Linux or macOS:

```bash
claude mcp add --scope user fuv-gemini -- ~/.local/bin/fuv-gemini --mcp
```

**Claude Code** on Windows (PowerShell):

```powershell
claude mcp add --scope user fuv-gemini -- "$env:LOCALAPPDATA\fuv-gemini\bin\fuv-gemini.cmd" --mcp
```

**Codex:** add this to `~/.codex/config.toml`, with your own path:

```toml
[mcp_servers.fuv-gemini]
command = "/home/YOU/.local/bin/fuv-gemini"
# macOS:   "/Users/YOU/.local/bin/fuv-gemini"
# Windows: 'C:\Users\YOU\AppData\Local\fuv-gemini\bin\fuv-gemini.cmd'
args = ["--mcp"]
```

Restart the agent, then say "ask FUV Gemini …". In Claude Code, `/mcp` should show 4 tools.

## Something wrong?

Run `fuv-gemini doctor` first.

| You see | Do this |
| --- | --- |
| `Not signed in` or `HTTP 401` | `fuv-gemini login` |
| Sign-in hangs, or opens in the wrong browser | [Sign-in help](docs/SIGN-IN.md) |
| `No FUV settings yet` | `fuv-gemini setup path/to/fuv-settings.json` |
| `HTTP 403 PERMISSION_DENIED` | Your account has no access. Ask FUV's Gemini Enterprise admin; don't borrow a sign-in. |
| `HTTP 403` only with `--models` | Normal for some accounts. Questions still work. |
| `ECONNREFUSED` in OpenCode | Start `fuv-gemini serve` (or launch with `fuv-gemini opencode`). Check `fuv-gemini doctor` if it persists. |
| `The token '&&' is not a valid statement separator` in OpenCode | Install PowerShell 7 ([what you need](#set-it-up)), then restart OpenCode |

## More

- [OpenCode](docs/OPENCODE.md): setup, pictures, long chats
- [Jobs](docs/JOBS.md): longer tasks, editing safely, running your tests
- [Sign-in help](docs/SIGN-IN.md)
- [Every tool, command and limit](SPEC.md)
- Changing the code: [architecture and review rules](docs/ARCHITECTURE.md)
- Letting an AI agent install it for you: [AGENTS.md](AGENTS.md)
