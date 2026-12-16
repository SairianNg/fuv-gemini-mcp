"""query_html: find elements in a saved HTML file with a CSS selector. Read-only, always on.

Gemini kept guessing a page's markup from prose briefs (wrong ids, elements that are not in the DOM,
panels put in fixed-height boxes). This gives it the real thing: matches, their ancestors, a cut
outerHTML and the CSS rules (in-file <style> + local linked .css) that name the element's id/classes.
Stdlib only; supports tag, #id, .class, [attr], [attr=v], [attr*=v], [attr^=v], descendant " ",
child ">", and "a, b" groups. No pseudo-classes.
"""
import re as _re
from html.parser import HTMLParser
from ..config import DENY
from ..transport import _red
from . import skill

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
MAX_MATCH, MAX_OUTER, MAX_RULES = 8, 1200, 12
_COMPOUND = _re.compile(r"""([a-zA-Z][\w-]*|\*)?((?:[#.][\w-]+|\[[^\]]+\])*)$""")
_PART = _re.compile(r"""[#.][\w-]+|\[\s*([\w-]+)\s*(?:([*^$~|]?=)\s*["']?([^"'\]]*)["']?)?\s*\]""")


class _El:
    __slots__ = ("tag", "attrs", "parent", "kids", "start", "end", "line")

    def __init__(self, tag, attrs, parent, start, line):
        self.tag, self.attrs, self.parent, self.kids = tag, attrs, parent, []
        self.start, self.end, self.line = start, None, line

    def classes(self):
        return (self.attrs.get("class") or "").split()

    def label(self):
        s = self.tag + ("#" + self.attrs["id"] if self.attrs.get("id") else "")
        return s + "".join("." + c for c in self.classes()[:4])


class _Tree(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.text, self.offs, n = text, [0], 0
        for l in text.splitlines(keepends=True):
            n += len(l)
            self.offs.append(n)
        self.root = _El("#root", {}, None, 0, 1)
        self.stack, self.all, self.styles, self.links = [self.root], [], [], []
        self.feed(text)
        self.close()

    def _pos(self):
        line, col = self.getpos()
        return self.offs[line - 1] + col, line

    def handle_starttag(self, tag, attrs):
        pos, line = self._pos()
        a = {k: (v or "") for k, v in attrs}
        el = _El(tag, a, self.stack[-1], pos, line)
        self.stack[-1].kids.append(el)
        self.all.append(el)
        if tag == "link" and "stylesheet" in a.get("rel", ""):
            self.links.append(a.get("href", ""))
        if tag in VOID:
            el.end = pos + len(self.get_starttag_text() or "")
        else:
            self.stack.append(el)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.stack.pop().end = self._pos()[0] + len(self.get_starttag_text() or "")

    def handle_endtag(self, tag):
        if not any(e.tag == tag for e in self.stack[1:]):
            return
        pos = self._pos()[0]
        end = self.text.find(">", pos) + 1 or pos
        while self.stack[-1].tag != tag:
            self.stack.pop().end = pos
        self.stack.pop().end = end

    def handle_data(self, data):
        if self.stack[-1].tag == "style":
            self.styles.append(data)


def _compound(sel):
    m = _COMPOUND.match(sel)
    if not m or not sel:
        raise ValueError("can't read selector part %r" % sel)
    tag, rest = (m.group(1) or "*").lower(), m.group(2)
    tests = []
    for p in _PART.finditer(rest):
        t = p.group(0)
        if t[0] == "#":
            tests.append(lambda e, v=t[1:]: e.attrs.get("id") == v)
        elif t[0] == ".":
            tests.append(lambda e, v=t[1:]: v in e.classes())
        else:
            k, op, v = p.group(1).lower(), p.group(2), p.group(3) or ""
            tests.append(lambda e, k=k, op=op, v=v: k in e.attrs and (
                op is None or (op == "=" and e.attrs[k] == v) or (op == "*=" and v in e.attrs[k])
                or (op == "^=" and e.attrs[k].startswith(v)) or (op == "$=" and e.attrs[k].endswith(v))
                or (op == "~=" and v in e.attrs[k].split())))
    return lambda e: (tag == "*" or e.tag == tag) and all(t(e) for t in tests)


def _complex(sel):
    toks = _re.findall(r">|[^\s>]+", sel)
    steps, comb = [], " "
    for t in toks:
        if t == ">":
            comb = ">"
            continue
        steps.append((comb, _compound(t)))
        comb = " "
    if not steps:
        raise ValueError("empty selector")

    def match(el, i=len(steps) - 1):
        comb, test = steps[i]
        if not test(el):
            return False
        if i == 0:
            return True
        p = el.parent
        if steps[i][0] == ">":
            return p is not None and p.tag != "#root" and match(p, i - 1)
        while p is not None and p.tag != "#root":
            if match(p, i - 1):
                return True
            p = p.parent
        return False
    return match


def _css_rules(css):
    css = _re.sub(r"/\*.*?\*/", "", css, flags=_re.S)
    for m in _re.finditer(r"([^{}@][^{}]*)\{([^{}]*)\}", css):
        yield " ".join(m.group(1).split()), " ".join(m.group(2).split())


def _short(s, n):
    s = _re.sub(r"""data:[^"')\s]{40,}""", "data:…", s)
    return s if len(s) <= n else s[:n] + " …(cut, %d chars)" % len(s)


@skill("query_html")
def query_html(job, a):
    p, r = job._path(a.get("path"))
    sel = str(a.get("selector", "")).strip()
    if not sel:
        return {"error": "give a CSS selector, e.g. \"#job-card .btn\""}
    text = open(p, encoding="utf-8", errors="replace").read()
    tests = [_complex(s.strip()) for s in sel.split(",") if s.strip()]
    tree = _Tree(text)
    hits = [e for e in tree.all if any(t(e) for t in tests)]
    job.seen.add(r)
    if not hits:
        return {"path": r, "selector": sel, "matches": 0,
                "note": "0 matches in this file's markup as saved. Scripts did not run, so elements the page "
                        "adds later with JS are not here either."}
    css = "\n".join(tree.styles)
    for href in tree.links:
        if not _re.match(r"^[\w./-]+\.css(\?.*)?$", href):
            continue
        h = href.split("?")[0]
        try:   # "/a/b.css": from the job folder, or its site/public/ (this repo's web root)
            base = [job.root / h.lstrip("/"), job.root / "site/public" / h.lstrip("/")] if h.startswith("/") else [p.parent / h]
            cand = next((b for b in base if b.exists()), base[0])
            cp, crel = job._path(cand.resolve().relative_to(job.root.resolve()).as_posix())
            if not DENY.search(crel) and cp.stat().st_size < 1e6:
                css += "\n" + open(cp, encoding="utf-8", errors="replace").read()
        except (ValueError, OSError):
            pass
    rules = list(_css_rules(css))
    out = []
    for e in hits[:MAX_MATCH]:
        chain, q = [], e.parent
        while q is not None and q.tag != "#root":
            chain.append(q.label() + (' style="%s"' % q.attrs["style"] if q.attrs.get("style") else ""))
            q = q.parent
        names = (["#" + e.attrs["id"]] if e.attrs.get("id") else []) + ["." + c for c in e.classes()]
        hit_rules = [_short("%s { %s }" % (s, b), 300) for s, b in rules
                     if any(_re.search(_re.escape(n) + r"(?![\w-])", s) for n in names)][:MAX_RULES]
        end = e.end if e.end is not None else e.start + MAX_OUTER
        out.append({"line": e.line, "element": e.label(), "ancestors": " < ".join(chain[:6]),
                    "children": len(e.kids), "outerHTML": _red(_short(text[e.start:end], MAX_OUTER)),
                    "css_rules": hit_rules})
    return {"path": r, "selector": sel, "matches": len(hits), "shown": len(out), "results": out}
