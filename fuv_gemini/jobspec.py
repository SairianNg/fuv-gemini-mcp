"""The job spec: a brief with fields instead of free prose.

Write jobs must say what should be true when done (goal) and how to tell (done_when). Read-only and web
jobs may still be one free-text question. The spec is turned into the <TASK> block, which is shown in
every prompt; brief_files are pinned in WORKSPACE (never closed), start_files are opened before turn 1.
"""
import fnmatch

FIELDS = {
    "goal": "one sentence: what should be true when the job is done",
    "items": "1-5 short steps or sub-goals, in order (optional)",
    "done_when": "how you will tell it is done: a check name, a probe, or a sentence",
    "brief_files": "up to 4 files that hold the brief or facts it must keep seeing (pinned every turn)",
    "start_files": "up to 4 files or path:START-END it should start with (opened before turn 1)",
    "dont_touch": "paths or globs it must not edit (the harness refuses edits there)",
    "context": "free text: why, constraints, what was tried (optional)",
}
NEED_WRITE = ("goal", "done_when")
WRITE_HELP = ("write jobs take a job spec instead of free text. Fill: goal (%s) and done_when (%s). "
              "Optional: items, brief_files, start_files, dont_touch, context (put free text there)."
              % (FIELDS["goal"], FIELDS["done_when"]))


def _str(spec, k, n):
    v = spec.get(k)
    if v is None:
        return None
    if not isinstance(v, str) or not v.strip():
        raise ValueError("%s must be a non-empty string: %s" % (k, FIELDS[k]))
    if len(v) > n:
        raise ValueError("%s is %d chars; max %d. %s" % (k, len(v), n,
                         "One goal per job: put steps in items." if k == "goal" else ""))
    return v.strip()


def _list(spec, k, most, each=300):
    v = spec.get(k)
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise ValueError("%s must be a list of strings: %s" % (k, FIELDS[k]))
    if len(v) > most:
        raise ValueError("%s has %d entries; max %d.%s" % (k, len(v), most,
                         " More than that is more than one job: split it." if k == "items" else ""))
    if any(len(x) > each for x in v):
        raise ValueError("%s: each entry max %d chars" % (k, each))
    return [x.strip() for x in v]


def job_spec(spec, task=None, write=False):
    """spec: dict of FIELDS (or None). task: free text. -> dict with goal/items/... and "text" (the TASK body).
    Raises ValueError that names the field to fill."""
    spec = dict(spec or {})
    bad = sorted(set(spec) - set(FIELDS))
    if bad:
        raise ValueError("unknown spec field(s) %s; fields are: %s" % (", ".join(bad), ", ".join(FIELDS)))
    if task and str(task).strip():
        if spec.get("context"):
            raise ValueError("give free text either as task or as context, not both")
        spec["context"] = str(task).strip()
    s = {"goal": _str(spec, "goal", 300), "done_when": _str(spec, "done_when", 500),
         "context": _str(spec, "context", 4000), "items": _list(spec, "items", 5),
         "brief_files": _list(spec, "brief_files", 4), "start_files": _list(spec, "start_files", 4),
         "dont_touch": _list(spec, "dont_touch", 20)}
    if s["goal"] and "\n" in s["goal"]:
        raise ValueError("goal must be one line; put steps in items")
    if write and not all(s[k] for k in NEED_WRITE):
        miss = [k for k in NEED_WRITE if not s[k]]
        raise ValueError("missing %s. %s" % (" and ".join(miss), WRITE_HELP))
    if not write and s["dont_touch"]:
        raise ValueError("dont_touch only means something in write jobs")
    if not s["goal"] and not s["context"]:
        raise ValueError("give a task (free text) or a goal")
    if not s["goal"]:      # plain question: the text is the task, as before
        s["text"] = s["context"]
        return s
    t = ["GOAL: " + s["goal"]]
    if s["items"]:
        t.append("ITEMS:\n" + "\n".join("  %d. %s" % (i, x) for i, x in enumerate(s["items"], 1)))
    if s["done_when"]:
        t.append("DONE WHEN: " + s["done_when"])
    if s["dont_touch"]:
        t.append("DON'T TOUCH (edits there are refused): " + ", ".join(s["dont_touch"]))
    if s["brief_files"]:
        t.append("BRIEF FILES (pinned in WORKSPACE): " + ", ".join(s["brief_files"]))
    if s["context"]:
        t.append("CONTEXT:\n" + s["context"])
    s["text"] = "\n".join(t)
    return s


TEXT_DONE_WHEN = "the student request is done and the changed files are consistent"


def spec_from_text(text):
    """A write brief from one plain sentence, for a person typing (chat, `agent --write "..."`).
    Agents calling over MCP still have to fill goal and done_when themselves."""
    return {"goal": " ".join(str(text).split())[:300], "done_when": TEXT_DONE_WHEN}


def touch_refused(path, dont_touch):
    for g in dont_touch or []:
        g = g.strip("/")
        if path == g or fnmatch.fnmatch(path, g) or path.startswith(g.rstrip("*").rstrip("/") + "/"):
            return g
    return None
