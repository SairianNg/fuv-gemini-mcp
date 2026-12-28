# Use Gemini in OpenCode

`fuv-gemini serve` makes FUV's Gemini look like a model running on your computer. [Set up fuv-gemini](../README.md#set-it-up)
first.

## Set it up

**1. Add this to `~/.config/opencode/opencode.json`** (or to `opencode.json` in one project):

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

**2. Start OpenCode** with the launcher (starts `fuv-gemini serve` automatically if it isn't running, and stops it when you exit):

```bash
fuv-gemini opencode
```

Or run `fuv-gemini serve` in its own terminal and start `opencode` separately (recommended if you keep multiple OpenCode windows open at once, so closing the first doesn't stop `serve`). Pick a model with `/models`. Tested with OpenCode 1.18 and 2.5.

Use **Neon** for everyday work. Carbon is not meant for daily use, and fuv-gemini reminds you when you run it.

## Good to know

- **OpenCode changes your real files** and runs commands, under its own permission settings.
- **What OpenCode reads is sent to FUV's Gemini:** your files and the output of commands.
- **A step takes about 10 to 80 seconds.** The answer arrives all at once.
- Only programs on your own computer can use the server.
- OpenCode's skills list is left out.

## Pictures

When you attach a picture:

- your computer reads the exact text in it
- a separate Gemini call looks at a small, blurry copy for the layout, colours and obvious problems. This takes
  about a minute per new picture.
- the original is saved on your computer for a day, and Gemini is told where, so it can measure it with code

**If a small detail matters, say where to look** ("check the bottom left for cracks") or attach a close-up. Gemini
can zoom in, but not on something it missed in the blurry copy.

| | |
| --- | --- |
| A zoom costs | one more Gemini call, about 1 to 2 minutes |
| Limits | 3 rounds per reply with up to 2 zooms each, 8 zooms per picture |
| Works best on | screenshots, charts, pages of text, drawings |
| Treat as a guess | anything it says about photos |
| Turn the look off | set `FUV_GEMINI_LOOK=0` |

Windows and macOS can read text in pictures already. On Linux, install `tesseract`, plus `ffmpeg` or ImageMagick for
pictures that aren't PNG. This has only been tested on Windows so far. Saved pictures are deleted the next time the
server starts, once they're a day old.

## Repo map

Gemini cannot see your project. It must search for files and open them before it can answer. The repo map gives Gemini a start, so it searches less. In our tests, Neon used 12 to 42% fewer steps.

**How it works.** At each step, your computer:

1. compares your last 3 messages with the code in the project
2. finds the functions that match best
3. sends Gemini a list of your files, the names of up to 14 of these functions, and the code of up to 4

For example, you ask "why does the login fail?". The map finds functions such as `login` or `check_password` and sends their code. Gemini can often answer without a search. The compare step runs on your computer and does not use Gemini requests. If the project is very small (up to 8 text files, 16 KB together), the map sends all the text files. It only lists other files, such as `.csv`.

The map helps most when Gemini must find its way, such as at the start of a new chat. It does not help much with follow-up messages.

**Turn it on.** Run `fuv-gemini opencode` in your project. The first time, it asks if you want the map. Type `y` and press Enter. If you start OpenCode or `serve` a different way, the first answer in the chat tells you what to do.

To change your answer, run one of these commands in the project folder:

| Command | Result |
| --- | --- |
| `fuv-gemini map --allow` | The map is on for this project. |
| `fuv-gemini map --never` | The map is off. You do not see the question again. |
| `fuv-gemini map --forget` | Your answer is deleted. You see the question the next time. |
| `fuv-gemini map --list` | You see all your answers. |

To turn the map off for all projects, start with `--no-map` or set `FUV_GEMINI_MAP=0`. If a `fuv-gemini serve` with the map on already runs, OpenCode does not start. Stop that `serve` first. OpenCode also does not start if an older `serve` runs that cannot check your answer.

This is only for `fuv-gemini opencode`. If you start `serve` and OpenCode yourself, `serve` controls the map: start it with `fuv-gemini serve --no-map`, or set `FUV_GEMINI_MAP=0` before you start it.

**What the map sends.** Run this command to see it. The command sends nothing:

```bash
fuv-gemini map [--dir DIR] "your question"
```

- The map sends nothing until you say yes. OpenCode's permission settings do not control the map, because `serve` reads the files.
- After you say yes, the map sends code to FUV's Gemini and does not ask again.
- `--allow` works only in a terminal, so an agent cannot say yes for you by accident. This is not a lock. A program with your user rights can change the file with your answers.
- Your answer is for one project: the full git repository, or one folder without git. It is not for the folders around it.
- A git project inside your project, such as a submodule, needs its own yes. The map leaves it out. In a folder without git, it also leaves out a folder inside it if you answered `--never` for that folder. In a git project, one answer counts for the full project, also if you run the command in a folder inside it.
- If you replace a project with a different one at the same path, the map asks again. It looks at the folder, not at the files: if you keep the folder and put different files in it, your yes stays. Run `fuv-gemini map --forget` first. On a very old Linux system, the map cannot always see the difference.
- On macOS, type a path with the same capital letters as the folder. If not, the map can miss your answer.
- If you turn the map off, or change the answer for a folder inside it, while Gemini works, the next request does not contain the map. A request that is already sent cannot be stopped.
- The map does not send secret files (`.env`, keys). It shows only the names of `settings.json`, `fuv-settings.json` and `fuv-wif-login.json`.
- A folder without git can have a maximum of 300 files. Secret files and folders such as `node_modules` do not count. Do not use the map in a folder of private documents.
- If your message names a path outside the project, the map sends nothing for that step. On Linux and macOS there is one exception: `/new-project/main` looks the same as a web address such as `/api/users`. If the path has no file ending and its top folder does not exist, the map still sends code from the current project.

`fuv-gemini stats` shows if a step used the map, so you can compare `steps/msg` with and without it.

## Long chats

OpenCode shortens a chat when it reaches about 218,000 tokens with the settings above.

- **Old settings are updated for you.** If your config still says `"context": 200000`, `serve` changes it to 250000 when
  it starts and keeps the old file, with `.fuv-backup` added to its name. Numbers you chose yourself are left alone.
- **`opencode run` finishes properly.** If OpenCode shortens the chat right after the final answer and sends its automatic
  "Continue", `serve` answers it at once so the work doesn't start again.

## Check that it works

With `serve` running, open <http://127.0.0.1:8799/v1/models>. It should list neon, carbon, argon and hydrogen. If not, run
`fuv-gemini doctor`.

If OpenCode retries with `ECONNREFUSED`:

- **`fuv-gemini serve` isn't running** — launch with `fuv-gemini opencode`, or start `fuv-gemini serve` in another terminal.
- **Port mismatch** — check that `baseURL` in `opencode.json` matches the port `serve` is listening on.
- **`localhost` instead of `127.0.0.1`** — use `http://127.0.0.1:8799/v1` so OpenCode doesn't try IPv6 `::1`.
- **Proxy env vars** — if `HTTP_PROXY` / `ALL_PROXY` is set, add `127.0.0.1,localhost` to `NO_PROXY`.
