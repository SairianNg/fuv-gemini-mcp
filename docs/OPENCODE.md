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

## Opt-in repo map

By default, `fuv-gemini serve` never reads your project files on its own. The opt-in repo map saves discovery turns (`glob` / `grep` / `read`): with each step it sends a short file tree, the functions that best match the words of your last messages, and the code of up to 4 of them. A new project that is still tiny (up to 8 text files, 16 KB together) is sent whole. The matching runs on your computer and costs no Gemini requests:

```bash
fuv-gemini opencode --map
# or
fuv-gemini serve --map
# or set FUV_GEMINI_MAP=1
```

With the map on, that code goes to Gemini without OpenCode asking you first. This includes a folder without git if it has at most 300 files, so don't start OpenCode with the map on in a folder of private documents. Secret files (`.env`, keys) are never included. `settings.json`, `fuv-settings.json` and `fuv-wif-login.json` are listed by name only. `serve` answers any program on this computer, and that program says which folder it is working in, so the same applies to every folder your account can read. Leave the map off for a project whose code Gemini shouldn't see unasked.

When your message names a path outside the project, that step gets no map. One case is missed: on Linux and macOS, a path like `/new-project/main` looks the same as a web address such as `/api/users`. If it has no file ending and its top folder doesn't exist yet, the map of the current project is still sent.

To preview the exact `<REPO_MAP>` block that `serve` sends for a request, run:

```bash
fuv-gemini map [--dir DIR] "what you would ask"
```

`fuv-gemini stats` records whether each step had the repo map enabled so you can compare `steps/msg` with and without `--map`.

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
