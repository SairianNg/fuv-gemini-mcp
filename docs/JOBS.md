# Jobs and chat

A job is a longer task: Gemini reads a folder, works in several steps and can check its own result. **Your real files
don't change until you apply the result yourself.**

## Chat in the terminal

```bash
fuv-gemini chat --dir my-project
```

| Type | To |
| --- | --- |
| `/write` | let Gemini edit a throwaway copy |
| `/read` | go back to reading only |
| `/run pytest` | test its edits with your own command |
| `/clear` | start the conversation again |
| `/help` | see every command |
| `exit` | quit |

After an edit, chat shows a short summary and asks `Apply to your real files? [y/N/d]`. **Type `d` to see every change**, then `y`
to use them. Anything else leaves your files alone.

## One job

**Editing needs a folder that uses git.** If yours doesn't yet, run `git init` in it first.

```bash
fuv-gemini agent --dir my-project "find out why the login test fails"
fuv-gemini agent --write --dir my-project "fix the login test"
```

The first only reads. The second edits a copy and prints where it is, with a short summary. The id is the last part of
that path. Read every change first, then apply it:

```bash
git -C ~/.cache/fuv-gemini/snap/SNAPSHOT_ID diff HEAD    # see every change
fuv-gemini apply SNAPSHOT_ID --dir my-project            # use them
fuv-gemini clean SNAPSHOT_ID                             # delete this copy when you're done
```

> **`fuv-gemini clean` without an id lists every copy and asks before deleting**; use `fuv-gemini clean --all` in scripts to delete them without asking.

From Claude Code or Codex, ask your agent to give Gemini a job. It uses `gemini_agent` to start one and
`gemini_agent_result` to read the progress and the result.

## Many jobs and saved notes

Run a list of jobs from a JSONL file (one `{"id", "task", "dir"}` per line, up to 2 at a time):

```bash
fuv-gemini batch --parallel 2 --out results/ jobs.jsonl
```

Keep short checked facts to pass into later jobs (`--notes NAME`):

```bash
fuv-gemini notes                          # list note files
fuv-gemini notes myproj add "uses pytest" # add a fact
fuv-gemini notes myproj                   # read numbered notes
fuv-gemini notes myproj rm 1              # remove note 1
```

## Good to know

- **Jobs take minutes.** A step is 10 to 70 seconds. Two jobs run at a time, and the rest wait.
- **Small folders are sent whole:** up to 900,000 characters for reading, 500,000 for editing. Bigger ones are read piece
  by piece. `--no-pack` (or `"pack": []` in a tool call) turns this off.
- **Copies live in** `~/.cache/fuv-gemini/snap/<id>`.

## Let Gemini test its work

**With your own command**, for example `pytest` or `npm test`:

```bash
fuv-gemini agent --write --run "pytest" --dir my-project "fix the login test"
```

> **This command is not sandboxed.** It runs inside the copy, but with your normal rights and internet access. It must
> finish by itself within 60 seconds, so don't start a server.

**In a browser**, through `checks` in a `gemini_agent` call (needs Node):

- A page check opens the page with the network blocked and reports new problems.
- A `probe` is your own JavaScript test.
- Canvas pages are also measured from a screenshot: blur, empty space, movement and colours.

Look at the page yourself at the end too.

Every option and limit is in [SPEC.md](../SPEC.md).
