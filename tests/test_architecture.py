"""Keeps the code and its documents in step (docs/ARCHITECTURE.md): python3 tests/test_architecture.py"""
import ast, collections, glob, os, re, sys
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import fuv_gemini  # noqa: F401
from fuv_gemini.mcp_tools import TOOLS
from fuv_gemini.skills import SKILLS

# A module imports from its own layer or the ones before it, never from a later one.
LAYERS = (
    ("base", "config parse jobspec ocfg vision apply"),
    ("local", "auth rules notes snapshot"),
    ("gemini", "transport"),
    ("job parts", "checks context skills tools pictures"),
    ("job", "loop"),
    ("ways to run it", "batch jobs repl serve"),
    ("ways in", "doctor mcp_tools mcp cli"),
)
WHERE = {m: i for i, (_, mods) in enumerate(LAYERS) for m in mods.split()}

fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg); c or fails.append(msg)


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def imports(path, inside):
    """The package's own modules a file imports, at any depth. inside: it is in a subpackage."""
    out = set()
    for n in ast.walk(ast.parse(read(path))):
        full = [n.module or ""] if isinstance(n, ast.ImportFrom) and not n.level else \
            [a.name for a in n.names] if isinstance(n, ast.Import) else []
        for name in full:       # import fuv_gemini.loop, from fuv_gemini.loop import x, from fuv_gemini import loop
            if name == "fuv_gemini" and isinstance(n, ast.ImportFrom):
                out |= {a.name for a in n.names}
            elif name.startswith("fuv_gemini."):
                out.add(name.split(".")[1])
        if isinstance(n, ast.ImportFrom) and n.level:
            if inside and n.level == 1:
                continue
            out |= {n.module.split(".")[0]} if n.module else {a.name for a in n.names}
    return out


graph = {}
for path in glob.glob(os.path.join(ROOT, "fuv_gemini", "**", "*.py"), recursive=True):
    rel = os.path.relpath(path, os.path.join(ROOT, "fuv_gemini")).replace(os.sep, "/")
    if rel in ("__init__.py", "__main__.py"):
        continue
    name = rel.split("/")[0].replace(".py", "")
    graph.setdefault(name, set()).update(imports(os.path.join("fuv_gemini", rel), "/" in rel) - {name})

ok(set(graph) == set(WHERE), "every module has a layer %s" % (sorted(set(graph) ^ set(WHERE)) or ""))
up = ["%s imports %s" % (m, d) for m, ds in sorted(graph.items()) for d in sorted(ds) if WHERE.get(d, 99) > WHERE.get(m, 99)]
ok(not up, "no module imports from a later layer %s" % (up or ""))


def cycle(m, trail=()):
    if m in trail:
        return trail[trail.index(m):] + (m,)
    return next((c for c in (cycle(d, trail + (m,)) for d in sorted(graph.get(m, ()))) if c), None)
loops = {c for c in map(cycle, sorted(graph)) if c}
ok(not loops, "no import cycles %s" % (loops or ""))

# Copied code: the same statement twice, whatever its variables are called. Copies that were here before the rule
# are counted per file (how many extra copies); a number only goes down. A new copy: make one function of it and call that.
COPY_SIZE = 22      # syntax nodes; smaller repeats are ordinary Python
KNOWN_COPIES = {"apply.py": 2, "auth.py": 2, "checks.py": 2, "cli.py": 1, "cli.py + repl.py": 1, "loop.py": 2, "pictures.py": 1, "vision.py": 14}


def shape(stmt):
    stmt = ast.parse(ast.unparse(stmt))
    for n in ast.walk(stmt):
        if isinstance(n, ast.Name): n.id = "_"
        elif isinstance(n, ast.arg): n.arg = "_"
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)): n.name = "_"
    return ast.dump(stmt)


same = collections.defaultdict(list)
for path in sorted(glob.glob(os.path.join(ROOT, "fuv_gemini", "**", "*.py"), recursive=True)):
    rel = os.path.relpath(path, os.path.join(ROOT, "fuv_gemini")).replace(os.sep, "/")
    for n in ast.walk(ast.parse(read(path))):
        if isinstance(n, ast.stmt) and not isinstance(n, (ast.Import, ast.ImportFrom, ast.ClassDef)) and sum(1 for _ in ast.walk(n)) >= COPY_SIZE:
            same[shape(n)].append((rel, n.lineno))
copies, extra = collections.defaultdict(list), collections.Counter()
for places in same.values():
    if len(places) > 1:
        where = " + ".join(sorted({f for f, _ in places}))
        copies[where].append(" = ".join("%s:%d" % p for p in places)); extra[where] += len(places) - 1
for where in sorted(set(copies) | set(KNOWN_COPIES)):
    now, known = extra[where], KNOWN_COPIES.get(where, 0)
    ok(now <= known, "no new copied code in %s %s" % (where, "" if now <= known else "(%d, was %d): %s" % (now, known, "; ".join(sorted(copies[where])))))
    ok(now >= known, "KNOWN_COPIES is up to date for %s %s" % (where, "" if now >= known else "(lower it to %d)" % now))

doc = read("docs", "ARCHITECTURE.md")
rows = {r[0].strip(): set(re.findall(r"`(\w+)`", r[1])) for r in re.findall(r"^\| \d ([^|]+)\|([^|]+)\|", doc, re.M)}
ok(rows == {n: set(m.split()) for n, m in LAYERS}, "docs/ARCHITECTURE.md lists the same layers")

# SPEC.md says it is "the whole surface": hold it to that.
spec = read("SPEC.md")
table = {m[0]: set(re.findall(r"`(\w+)`", m[1])) for m in re.findall(r"^\| `(\w+)` \|[^|]*\|([^|]*)\|", spec.split("## MCP tools")[1].split("\n## ")[0], re.M)}
ok(set(table) == set(TOOLS), "SPEC.md lists every MCP tool")
for name, (schema, _fn, _lane) in TOOLS.items():
    odd = sorted(table.get(name, set()) ^ set(schema["inputSchema"]["properties"]))
    ok(not odd, "SPEC.md lists every input of %s %s" % (name, odd or ""))
commands = set(re.findall(r"`(\w+)`", "".join(re.findall(r"^\|([^|]*)\|", spec.split("## What Gemini can do inside a job")[1].split("\n### ")[0], re.M))))
ok(commands == set(SKILLS), "SPEC.md lists everything Gemini can do in a job %s" % (sorted(commands ^ set(SKILLS)) or ""))

if fails:
    print("FAILED: %d" % len(fails)); sys.exit(1)
print("ALL PASS")
