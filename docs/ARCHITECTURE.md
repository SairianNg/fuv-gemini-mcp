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
| 1 base | `config` `parse` `jobspec` `ocfg` `vision` `apply` | settings and pure helpers; import nothing of ours |
| 2 local | `auth` `rules` `notes` `snapshot` | sign-in, prompt text, notes files, the throwaway copy |
| 3 gemini | `transport` | the only module that sends requests to Gemini |
| 4 job parts | `checks` `context` `skills` `tools` `pictures` | what a job is built from |
| 5 job | `loop` | one agent job, start to finish |
| 6 ways to run it | `batch` `jobs` `repl` `serve` | many jobs, background jobs, chat, the OpenCode server |
| 7 ways in | `doctor` `mcp_tools` `mcp` `cli` | what a person or an editor talks to |

## Where a change goes

| To add or change | Do it in |
|---|---|
| an MCP tool | a schema and a function under `@tool` in `mcp_tools.py`, and its row in SPEC.md |
| something Gemini can call in a job | a file in `skills/` with `@skill`, an import in `skills/__init__.py`, SPEC.md |
| a limit | `config.py`, and SPEC.md's table |
| how a request to Gemini looks | `transport.py` |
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
