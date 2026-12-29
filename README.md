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
| Code with Gemini in OpenCode | `fuv-gemini opencode` ([OpenCode guide](docs/OPENCODE.md)) |
| Let Gemini find code faster in OpenCode | [Repo map](#repo-map), below |
| Let Claude Code or Codex ask Gemini | [Add it to your agent](#add-it-to-claude-code-or-codex) |
| Give Gemini a longer job | [Jobs guide](docs/JOBS.md) |
| Find out what's wrong | `fuv-gemini doctor` |
| See how many Gemini requests you use | `fuv-gemini stats` |
| See every terminal command | `fuv-gemini help` |

## Rules

1. **One person, one seat.** Sign in as yourself. Don't share your sign-in, run this for other people, or make
   extra accounts for more quota.
2. **Keep `fuv-settings.json` private.** It holds FUV's ids. Send it only to FUV students. Never post or commit it.
3. **Check Gemini's work.** It makes mistakes, so check its answers and read every change before you use it.
4. **It can read your Outlook.** Don't use it to dig through mail for others.
5. **Turn off "Reference saved memories"** in the Gemini web app. It corrupts answers.

## Set it up

**You need:**

- git and Python 3.9 or newer
- the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) (`gcloud`)
- FUV's settings. The easy way is `fuv-settings.json`, a private file. Ask an FUV student who already uses fuv-gemini to run
  `fuv-gemini setup --share` and send you the file. No file? See [Set up without the file](#set-up-without-the-file).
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

#### Set up without the file

Run the installer without a path at the end. It asks you for FUV's sign-in address. To find the address:

1. Open Gemini Enterprise in your browser and sign in with your Fulbright account.
2. Sign out of Gemini Enterprise.
3. Copy the whole address that the browser shows now. It has `workforcePools` and `providers` in it.

Paste it when the installer asks. The normal Gemini Enterprise link does not work here. After you sign in (step 2),
fuv-gemini finds FUV's project. **One setting is still missing: the engine id.** Google does not show it to students, so you
get it from another student's `fuv-settings.json`. (The id after `cid` in the address is a different id.)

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

## Repo map

Gemini cannot see your project. In OpenCode, it must search for files and open them before it can answer. The repo map
gives Gemini a start. At each step, your computer finds the functions that match your last messages. Then it sends Gemini
a list of your files and the code of up to 4 of these functions. In our tests, Gemini used 12 to 42% fewer steps.

**To turn it on,** run `fuv-gemini opencode` in your project. The first time, it asks you. Type `y` and press Enter.

| Command (in the project folder) | Result |
| --- | --- |
| `fuv-gemini map --allow` | The map is on for this project. |
| `fuv-gemini map --never` | The map is off. You do not see the question again. |
| `fuv-gemini map --forget` | Your answer is deleted. You see the question the next time. |
| `fuv-gemini map --list` | You see all your answers. |
| `fuv-gemini map "your question"` | You see what the map sends for this question. This command sends nothing. |

The map sends nothing until you say yes. After that, it sends code from this project to FUV's Gemini and does not ask
again. It does not send secret files (`.env`, keys) or other git projects inside this one. Do not use it in a folder of private documents.
[More about the map](docs/OPENCODE.md#repo-map)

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
| `No FUV settings yet` or `NOT READY` | Run `fuv-gemini setup`. It asks for what is missing ([where to find it](#set-up-without-the-file)). |
| `the engine id` is missing | Get `fuv-settings.json` from another FUV student, then run `fuv-gemini setup path/to/fuv-settings.json` |
| `HTTP 403 PERMISSION_DENIED` | Your account has no access. Ask FUV's Gemini Enterprise admin; don't borrow a sign-in. |
| `HTTP 403` only with `--models` | Normal for some accounts. Questions still work. |
| `ECONNREFUSED` in OpenCode | Start `fuv-gemini serve` (or launch with `fuv-gemini opencode`). Check `fuv-gemini doctor` if it persists. |
| `OpenCode did not start` and a line about `serve` | Stop the `fuv-gemini serve` that runs, then try again |
| `the file with your answers is damaged` | Delete the file in the message. Then answer the repo map question again. |
| `The token '&&' is not a valid statement separator` in OpenCode | Install PowerShell 7 ([what you need](#set-it-up)), then restart OpenCode |

## More

- [OpenCode](docs/OPENCODE.md): setup, pictures, the repo map, long chats
- [Jobs](docs/JOBS.md): longer tasks, editing safely, running your tests
- [Sign-in help](docs/SIGN-IN.md)
- [Every tool, command and limit](SPEC.md)
- Changing the code: [architecture and review rules](docs/ARCHITECTURE.md)
- Letting an AI agent install it for you: [AGENTS.md](AGENTS.md)
