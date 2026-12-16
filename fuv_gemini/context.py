"""What Gemini sees each turn: the job's current state, not a chat log trimmed by age.

WORKSPACE  file views it has open. Ranges are merged and read fresh from disk every turn, so they are
           never stale and never shown twice. Brief files are pinned (never closed). When the views
           pass the budget, the least recently used unpinned range closes and leaves a ledger line.
LEDGER     one line per past step and per closed view (what it found, not "read again").
RECENT     the last few steps in full; a read's result points to WORKSPACE instead of repeating text.
"""
import json
from . import config
from .config import WRITE_TOOLS
from .transport import _red

LINE_CUT = 2000   # one very long line (minified HTML/CSS) is cut, the rest of the view stays


def _merge(rs):
    out = []
    for s, e, used in sorted(rs):
        if out and s <= out[-1][1] + 1:
            out[-1] = [out[-1][0], max(out[-1][1], e), max(out[-1][2], used)]
        else:
            out.append([s, e, used])
    return out


class Workspace:
    def __init__(self, tools, budget=None):
        self.t = tools
        self.views = {}      # path -> [[start, end, last_used_turn], ...] merged
        self.pinned = set()
        self.closed = []     # ledger lines for closed views
        self.budget = budget
        self.marked = {}     # path -> set of line numbers changed by the last step's writes
        self.marked_turn = 0

    def mark(self, path, s, e):
        self.marked.setdefault(path, set()).update(range(s, e + 1))

    def _lines(self, path):
        try:
            p, _ = self.t._path(path)
            return open(p, encoding="utf-8", errors="replace").read().splitlines()
        except (OSError, ValueError):
            return None

    def open(self, path, s, e, turn):
        """Open lines s-e of path. Returns how many of them were not open already."""
        have = self.views.get(path, [])
        new = sum(1 for n in range(s, e + 1) if not any(a <= n <= b for a, b, _ in have))
        for r in have:   # touching an open range counts as using it
            if r[0] <= e and s <= r[1]:
                r[2] = turn
        self.views[path] = _merge(have + [[s, e, turn]])
        return new

    def pin(self, path, turn=0):
        lines = self._lines(path)
        if lines is None:
            raise ValueError("brief file not found: %s" % path)
        self.pinned.add(path)
        self.open(path, 1, max(1, len(lines)), turn)

    def _view(self, path, s, e, lines):
        e = min(e, len(lines))
        m = self.marked.get(path, ())
        body = "\n".join("%d%s|%s" % (n, "*" if n in m else "", l if len(l) <= LINE_CUT else l[:LINE_CUT] + " …(line cut, %d chars)" % len(l))
                         for n, l in zip(range(s, e + 1), lines[s - 1:e]))
        return '<VIEW path="%s" lines="%d-%d" of="%d"%s>\n%s\n</VIEW>' % (
            path, s, e, len(lines), " pinned" if path in self.pinned else "", _red(body))

    def render(self, turn):
        budget = config.WORKSPACE_BUDGET if self.budget is None else self.budget
        while True:
            parts, size = [], 0
            for path in sorted(self.views, key=lambda p: (p not in self.pinned, p)):
                lines = self._lines(path)
                if lines is None:
                    self.closed.append("%s: file is gone (closed turn %d)" % (path, turn))
                    del self.views[path]
                    break
                for s, e, used in self.views[path]:
                    if s > len(lines):
                        continue
                    v = self._view(path, s, e, lines)
                    parts.append((path, s, e, used, len(v), v))
                    size += len(v)
            else:
                cands = [x for x in parts if x[0] not in self.pinned and x[3] < turn]
                if size <= budget or not cands:
                    break
                path, s, e, used = min(cands, key=lambda x: (x[3], -x[4]))[:4]
                self.views[path] = [r for r in self.views[path] if not (r[0] == s and r[1] == e)]
                if not self.views[path]:
                    del self.views[path]
                self.closed.append("%s %d-%d: closed at turn %d to make room (last used turn %d); "
                                   "read_file reopens it" % (path, s, min(e, len(self._lines(path) or [])), turn, used))
        head = "<WORKSPACE open=\"%dK of %dK chars\">" % (size // 1000, budget // 1000)
        if any(self.marked.values()):
            head += ("\nLines shown as N*| are the ones your edits in turn %d changed: check them first."
                     % self.marked_turn)
        if not parts:
            return head + "\nnothing open yet: read_file opens lines here.\n</WORKSPACE>"
        return head + "\n" + "\n".join(p[5] for p in parts) + "\n</WORKSPACE>"


# ---------- one-line summaries of past steps ----------
def _args_short(name, a):
    a = a or {}
    if name == "read_file":
        s = int(a.get("start", 1) or 1)
        return "%s %d-%d" % (a.get("path"), s, s + int(a.get("lines", config.MAX_LINES) or config.MAX_LINES) - 1)
    if name == "grep":
        return "/%s/ in %s" % (a.get("pattern"), a.get("path", "."))
    if name == "query_html":
        return "%s %r" % (a.get("path"), a.get("selector"))
    if name == "web_search":
        return repr(a.get("query"))
    return str(a.get("path", a.get("name", "")))


def _out_short(name, out):
    if not isinstance(out, dict):
        return str(out)[:200]
    if "error" in out:
        return "ERROR " + str(out["error"])[:200]
    if name == "read_file":
        return out.get("ws", "opened")
    if name == "grep":
        m = out.get("matches") or []
        locs = ", ".join(x.split(": ", 1)[0] for x in m[:12])
        return "%d hits%s: %s" % (len(m), "+" if out.get("truncated") else "", locs)
    if name == "query_html":
        if not out.get("matches"):
            return "0 matches"
        return "%d matches: %s" % (out["matches"], "; ".join("line %s %s" % (r.get("line"), r.get("element"))
                                                            for r in out.get("results", [])[:6]))
    if name == "list_dir":
        return ", ".join(out.get("entries", [])[:15])[:400]
    if name == "web_search":
        return "%d claims" % len(out.get("claims", []))
    if name == "check":
        return "ok=%s %s" % (out.get("ok"), str(out.get("report", ""))[:200].replace("\n", " | "))
    if name in WRITE_TOOLS:
        return "ok, %s lines now" % out.get("lines_now", "?")
    return json.dumps(out)[:200]


def ledger_line(it):
    if it.get("err") is not None:
        return "t%d: bad reply: %s" % (it["turn"], str(it["err"]).split(".")[0][:160])
    if not it["calls"]:
        return "t%d: %s" % (it["turn"], "saved a note" if (it.get("act") or {}).get("note") else json.dumps(it.get("act"))[:160])
    return "t%d: " % it["turn"] + " · ".join("%s %s → %s" % (n, _args_short(n, a), _out_short(n, o)) for n, a, o in it["calls"])


def _shrink_act(act):
    if isinstance(act, dict) and isinstance(act.get("tools"), list):
        return {"tools": [_shrink_act(c) for c in act["tools"]]}
    if isinstance(act, dict) and act.get("tool") in WRITE_TOOLS and isinstance(act.get("args"), dict):
        a = dict(act["args"])
        for k in ("content", "old", "new"):
            if k in a:
                a[k] = "[%d lines, already applied]" % (str(a[k]).count("\n") + 1)
        return {"tool": act["tool"], "args": a}
    return act


def _full(it, turn):
    if it.get("err") is not None:
        return '<YOU>%s</YOU>\n<ERROR>%s</ERROR>%s' % (it["raw"][:300], it["err"], it.get("note", ""))
    act = it["act"] if turn - it["turn"] <= 1 else _shrink_act(it["act"])
    outs = [dict({k: v for k, v in o.items() if k != "text"}) if n == "read_file" and isinstance(o, dict) else o
            for n, _a, o in it["calls"]]
    if not outs:
        return "<YOU>%s</YOU>%s" % (json.dumps(act), it.get("note", ""))
    tag = "TOOL_RESULTS" if len(outs) > 1 else "TOOL_RESULT"
    return "<YOU>%s</YOU>\n<%s>%s</%s>%s" % (json.dumps(act), tag, json.dumps(outs if len(outs) > 1 else outs[0]), tag, it.get("note", ""))


def build(ws, hist, turn, recent=None):
    """-> (workspace_block, ledger_block, recent_texts)."""
    recent = config.RECENT_STEPS if recent is None else recent
    old, new = hist[:max(0, len(hist) - recent)], hist[max(0, len(hist) - recent):]
    wsb = ws.render(turn)
    lines = [ledger_line(it) for it in old if not it.get("pre")] + ws.closed
    led = "<LEDGER what you did before the steps below>\n%s\n</LEDGER>" % "\n".join(lines) if lines else ""
    return wsb, led, [_full(it, turn) for it in new if not it.get("pre")]
