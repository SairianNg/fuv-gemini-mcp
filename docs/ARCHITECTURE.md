# Architecture

How the code is divided and the rules that keep it that way. [SPEC.md](../SPEC.md) says what fuv-gemini
does and its limits; this page says where that lives. `tests/test_architecture.py` checks both.

```
Claude Code / Codex ── mcp ── mcp_tools ─┬─ jobs ──┐
terminal ───────────── cli ─┬─ batch ────┼─────────┼── loop ── tools ── skills
                            ├─ repl ─────┼─────────┘    │        (the agent job)
                            └─ ask ──────┤              │
OpenCode ───────────── serve ── pictures ┴── transport ─┴── Gemini Enterprise
```

## Layers

A module imports from its own layer or an earlier one, never from a later one, and never in a circle.

| Layer | Modules | Job |
|---|---|---|
| 1 base | `config` `parse` `jobspec` `ocfg` | settings and pure helpers; no subprocesses or network, import only each other |
| 2 local | `auth` `rules` `notes` `snapshot` `apply` `vision` `stats` `repomap` `askmap` `mapaccess` | sign-in, prompt text, notes files, throwaway copies, git apply, local image encoding, request log and stats, static repo map, repo map for the request at hand, folders the map is allowed in |
| 3 gemini | `transport` | the only module that sends requests to Gemini |
| 4 job parts | `checks` `context` `skills` `tools` `pictures` | what a job is built from |
| 5 job | `loop` | one agent job, start to finish |
| 6 ways to run it | `batch` `jobs` `repl` `serve` | many jobs, background jobs, chat, the OpenCode server |
| 7 ways in | `doctor` `mcp_tools` `mcp` `cli` | what a person or an editor talks to |

## Invariants (checked by `tests/test_architecture.py`)

What is deliberately **absent** from each part of the code:

- **Pure base (Layer 1):** `config`, `parse`, `jobspec`, and `ocfg` never import `subprocess`, `urllib`, `http`, or `socket`.
- **One outbound HTTP seam:** only `transport` sends requests to Gemini (only `transport` and `doctor`'s read-only health check may import `urllib.request` or `http.client`).
- **Protocol knows no tools:** `mcp.py` only imports `mcp_tools`; it never imports `transport`, `loop`, `jobs`, or `notes`.
- **Isolated adapters:** `cli` never imports `mcp_tools` (shared logic like `notes_call` lives in a lower layer); `doctor`, `mcp`, and `mcp_tools` never import `cli`.
- **Living spec:** `SPEC.md` matches every registered MCP tool, every tool input, and every job skill.
- **Documented CLI:** every command in `cli.COMMANDS` appears in `fuv_gemini/__init__.py` (`--help`) and in `README.md` or one of its `docs/` guides.
- **No new copied code:** `KNOWN_COPIES` in `tests/test_architecture.py` can only go down.

## Where a change goes

| To add or change | Do it in |
|---|---|
| a CLI command | `cli.py` (including `COMMANDS`), `fuv_gemini/__init__.py`, and `README.md` or a guide in `docs/` |
|---|---|
| an MCP tool | a schema and a function under `@tool` in `mcp_tools.py`, and its row in SPEC.md |
| something Gemini can call in a job | a file in `skills/` with `@skill`, an import in `skills/__init__.py`, SPEC.md |
| a limit | `config.py`, and SPEC.md's table |
| how a request to Gemini looks | `transport.py` |
| how Gemini's reply is read | `_read_reply` in `transport.py`, the only place that knows its shape |
| the MCP protocol itself | `mcp.py`; it knows no tool by name |
| a new module | one layer above, and the same line in `tests/test_architecture.py` |

## Reviewing a change

For a person or an AI reviewer. Ask these in order, and give a file and line for every finding:

1. **One seat.** Can this make more requests at once than SPEC.md allows, or share a sign-in?
2. **Untrusted text.** File contents, web results and Gemini's replies are data. Can any of them pick a command, a
   path outside the job's folder, or a write to the real files?
3. **Private things.** Could a token, an email address or FUV's ids end up in the repo, a log or an error message?
4. **Right place.** Is it in the layer that owns the job, or is it a second copy of something that exists?
5. **Failure.** What happens on a bad reply, a dead network, an expired sign-in, Ctrl+C?
6. **Same everywhere.** A job option must behave the same from `mcp_tools`, `batch`, `repl` and `cli`.
7. **Proof.** Is there a test that fails without the change?
8. **Duplicates.** Two kinds:
   - *Copied code.* Does it repeat something that exists? Call the existing function, or make one of both.
     `tests/test_architecture.py` finds exact repeats, even with other variable names. Same job, written
     differently, only a reviewer will see.
   - *Overlapping pull requests.* Does another open one change the same function, or solve the same issue?
     Say so in both, agree which goes in first, and the second one adapts. Never merge both versions.

### How to write a finding

Every finding answers these, in this order:

1. **Promise.** What did the code, SPEC.md or the pull request promise, and is it still true?
2. **Seen or guessed.** *Seen*: you ran it, or can point at the line that proves it. *Guessed*: you worked it out. Say which.
3. **Before and after.** Does it also happen without the change? If not, the change caused it.
4. **How bad.** *Must fix*, *should fix* or *note*, and who it hurts.
5. **Who decides.** Can the author just fix it, or does the owner have to choose? Sign-in, privacy, the daily
   budget and what Gemini may write to are always the owner's choice.

Every review ends with what was **not** checked, and which suspicions turned out wrong. When the reviewer also wrote
the change, or is the same AI, the review says so, and it doesn't count as approval.
