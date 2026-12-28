"""Repo map built for the request at hand: a compact file tree, the functions that best match the user's words, and
the code of the best few, so Neon can often answer without searching. Local text matching only: no Gemini requests."""
import math, os, re, threading, time
from . import config, mapaccess, repomap as R
from .parse import _red

_PY = re.compile(r"^([ \t]*)(?:async[ \t]+def|def|class)[ \t]+([A-Za-z_]\w*)", re.M)
_NAME = r"([A-Za-z_$][\w$]*)"
_JS = re.compile(r"^()(?:export[ \t]+)?(?:default[ \t]+)?(?:declare[ \t]+)?(?:abstract[ \t]+)?(?:async[ \t]+)?(?:function[ \t]*\*?|class|interface|type|enum)[ \t]+" + _NAME
                 + r"|^()(?:export[ \t]+)?(?:const|let|var)[ \t]+" + _NAME + r"(?=[^=\n]*=[ \t]*(?:async[ \t]*)?(?:\(|function|[\w$]+[ \t]*=>|<))"
                 + r"|^([ \t]{2,4})(?:(?:public|private|protected|static|async|readonly|override|get|set)[ \t]+)*[*#]?" + _NAME + r"[ \t]*(?:<[^>\n]*>)?\((?=[^;]{0,400}?\)[ \t]*(?::[^;{]{0,200})?\{)", re.M)
_ANY = re.compile(r"^([ \t]*)(?:pub(?:\([^)]*\))?[ \t]+|public[ \t]+|private[ \t]+|static[ \t]+|export[ \t]+)*(?:async[ \t]+)?(?:unsafe[ \t]+)?(?:fn|func|struct|enum|trait|class|interface|module|def|function)[ \t]+(?:\([^)\n]*\)[ \t]*)?([A-Za-z_]\w*)", re.M)
_NOT_NAMES = {"if", "for", "while", "switch", "catch", "return", "function", "super", "with", "constructor"}
_WEB = re.compile(_JS.pattern.replace("^()", r"^([ \t]{0,8})").replace("{2,4}", "{2,12}")
                  + r"|^([ \t]{0,6})(?:const|let|var)[ \t]+" + _NAME + r"(?=[ \t]*=[ \t]*(?:\[|\{|Object\.freeze))", re.M)      # JS inside a page is indented
_WEB_EXT = {".html", ".htm", ".vue", ".svelte"}
_JS_EXT = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts"}
_CODE = R._SOURCE_EXT | _JS_EXT | _WEB_EXT
_SETTINGS = re.compile(r"(^|/)(fuv-)?settings\.json$|(^|/)fuv-wif-login\.json$", re.I)      # listed, never shown: often private
_DOC_PY = re.compile(r'[ \t]*(?:#[^\n]*)?\n[ \t]*[rRuU]?("""|\'\'\')(.{0,400}?)(?:\1|\Z)', re.S)     # from after the header's colon
_HEADER = re.compile(r"""#[^\n]*|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|[()\[\]{}:\n]""")
_WEB_TOKEN = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|</script"""
                        r"""|(?:(?<=[=(,:!&|?;>\[{])[ \t]*|\breturn[ \t]*)/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/|[()\[\]{};]""", re.S | re.I)
_STOP = set("""a an the and or of to in on at by is are be was were it its this that these those which what where when how who why does do did
 with without from for as into out off up down one two all any some each every no not only also just than then so if else but can could should would must may
 file files function functions method methods class code line lines number name path answer use uses used using make makes add adds don't dont tests test
 give gives given get gets same like instead both other another new user users project please i we you my me your find show tell work works out way
 before after next between while raise number unchanged keep keeping its there have has had""".split())
_LOCK, _CACHE = threading.Lock(), {}     # root -> {rel: ((mtime_ns, ctime_ns), size, n_lines, text, lower, defs)}


def _parts(name):
    return [p.lower() for p in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]


def _stem(w):
    for s in ("ations", "ation", "ating", "ings", "ing", "ies", "ied", "ers", "er", "ed", "es", "s", "e"):
        if w.endswith(s) and len(w) - len(s) >= 3:
            w = w[:-len(s)]
            break
    return w[:-1] if len(w) > 3 and w[-1] == w[-2] else w


def _scan(root, never=()):
    """Files, folders nearest the top first, so a big folder can't hide the others. A git project inside this one is left out:
    it needs its own yes. So is a folder in `never`."""
    out, level, seen, t0 = [], [(str(root), "")], 0, time.monotonic()
    while level:
        nxt = []
        for d, pre in level:
            ents, full = [], False
            try:
                if os.path.realpath(d) != d:       # swapped for a link since it was listed
                    continue
                if pre and (os.path.lexists(os.path.join(d, ".git")) or os.path.normcase(d) in never):
                    continue
                with os.scandir(d) as it:
                    for e in it:
                        seen += 1
                        if seen > config.MAP_SCAN_MAX or time.monotonic() - t0 > config.MAP_TIME_LIMIT * .8:     # the rest is for the loop below
                            full = True
                            break
                        ents.append(e)
            except OSError:
                continue
            for e in sorted(ents, key=lambda e: e.name):
                if time.monotonic() - t0 > config.MAP_TIME_LIMIT:
                    full = True
                    break
                rel = pre + e.name
                if config.DENY.search(rel) or R._is_link_or_reparse(e):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        if not e.name.startswith(".") and e.name not in R._EXTRA_SKIP_DIRS:
                            nxt.append((e.path, rel + "/"))
                    else:
                        out.append((rel, e.path, e.stat(follow_symlinks=False)))
                except OSError:
                    continue
            if full:
                return out, True
        level = nxt
    return out, False


def _defs(text, ext):
    """[(line, indent, name, start)] in file order."""
    rx = _PY if ext == ".py" else _JS if ext in _JS_EXT else _WEB if ext in _WEB_EXT else _ANY
    out, line, pos = [], 1, 0
    for m in rx.finditer(text):
        g = [x for x in m.groups() if x is not None]
        if len(g) < 2 or g[1] in _NOT_NAMES or len(g[1]) > 80:
            continue
        line += text.count("\n", pos, m.start())
        pos = m.start()
        out.append((line, len(g[0].expandtabs(4)), g[1], m.start()))
    return out


def _load(root, files, deadline=None):
    deadline = deadline or time.monotonic() + config.MAP_TIME_LIMIT
    with _LOCK:
        old = _CACHE.get(str(root), {})
    new, total = {}, 0
    code_first = sorted(files, key=lambda f: (_is_test(f[0]), f[0].count("/")))
    for rel, path, st in code_first:
        ext = os.path.splitext(rel)[1].lower()
        if ext not in _CODE or st.st_size > config.MAP_FILE_MAX_BYTES or total > config.MAP_TEXT_MAX_BYTES:
            continue
        c = old.get(rel)
        if not (c and c[0] == (st.st_mtime_ns, st.st_ctime_ns) and c[1] == st.st_size):
            if time.monotonic() > deadline:
                continue
            text = R._read_regular_bounded(path, config.MAP_FILE_MAX_BYTES, root)
            if text is None:
                continue
            text = text.replace("\r\n", "\n")
            c = ((st.st_mtime_ns, st.st_ctime_ns), st.st_size, text.count("\n") + 1, text, text.lower(), _defs(text, ext))
        new[rel] = c
        total += c[1]
    with _LOCK:
        if len(_CACHE) > 4:
            _CACHE.clear()
        _CACHE[str(root)] = new
    return new


def _is_test(rel):
    return bool(re.search(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_|_test\.|\.(test|spec)\.", rel))


def _is_web(rel):
    return os.path.splitext(rel)[1].lower() in _WEB_EXT


def _tree(files, budget):
    """One line a folder: all its files while they fit, else a few and a count."""
    dirs = {}
    for rel, _, _ in files:
        d, _, n = rel.rpartition("/")
        dirs.setdefault(d, []).append(n)
    def lines(cap):
        out = []
        for d in sorted(dirs):
            names = sorted(dirs[d], key=lambda n: (os.path.splitext(n)[1].lower() not in _CODE, _is_test(n), n.lower()))
            more = len(names) - cap
            out.append("%s %s%s" % ((d or ".") + "/:", " ".join(names[:cap]), " (+%d)" % more if more > 0 else ""))
        return out
    for cap in (1000, 40, 20, 10, 5, 2, 0):
        L = lines(cap)
        if sum(len(x) + 1 for x in L) <= budget:
            return L
    top = {}
    for d in dirs:
        k = "/".join(d.split("/")[:2])
        top[k] = top.get(k, 0) + len(dirs[d])
    L, used = [], 0
    for k in sorted(top, key=lambda k: (k.count("/"), -top[k])):
        s = "%s/ (%d files)" % (k or ".", top[k])
        if used + len(s) > budget:
            break
        L.append(s); used += len(s) + 1
    return L


def query_of(messages):
    """The last few things the person typed, newest first."""
    out = []
    for m in reversed(messages or ()):
        if isinstance(m, dict) and m.get("role") == "user":
            t = R._msg_text(m.get("content")).lstrip()
            if t and not t.startswith(R._AUTO_USER_PREFIX):
                out.append(t[:4000])
                if len(out) == 3:
                    break
    return out


def _terms(texts, known=None):
    """{word: weight}. A written-out name counts most if the project defines it; one it doesn't (ValueError) counts little."""
    w = {}
    for i, t in enumerate(texts):
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", t):
            ps = _parts(tok)
            if len(ps) > 1 and known is not None and tok.lower() not in known:
                w[tok.lower()] = max(w.get(tok.lower(), 0), .3 / (i + 1))
                if tok.endswith(("Error", "Exception", "Warning")):
                    continue
            elif len(ps) > 1:
                w[tok.lower()] = max(w.get(tok.lower(), 0), 3 / (i + 1))
            for p in ps:
                s = _stem(p)
                if len(p) > 2 and p not in _STOP and len(s) > 2:
                    w[s] = max(w.get(s, 0), 1 / (i + 1))
    return dict(sorted(w.items(), key=lambda x: -x[1])[:config.MAP_TERMS]) if len(w) > config.MAP_TERMS else w


def _rank(data, terms):
    """[(score, rel, def index)] best first. A word counts most in the name, then the doc/path, then the body; rare words count more."""
    rows, df, t0 = [], dict.fromkeys(terms, 0), time.monotonic()
    for rel, (_, _, n, text, low, defs) in data.items():
        if time.monotonic() - t0 > config.MAP_TIME_LIMIT:     # rank what was compared so far; tests come last
            break
        path = "/" + rel.lower()
        base = [_stem(p) for p in _parts(rel)]
        if not any(t in low or t in path for t in terms):
            continue
        for i, (ln, ind, name, start) in enumerate(defs):
            if time.monotonic() - t0 > config.MAP_TIME_LIMIT:
                break
            end = next((d[3] for d in defs[i + 1:i + 60] if d[1] <= ind), len(low)) if ind or i + 1 < len(defs) else len(low)
            is_big = end - start > 6000
            body = low[start:min(end, start + 6000)]
            head = low[max(0, start - 300):start].rpartition("\n\n")[2] + body[:500]
            nm = [_stem(p) for p in _parts(name)]
            nl = name.lower()
            hit = {}
            for t in terms:
                s = 2.0 if t == nl or t in nm else 1.0 if len(t) > 3 and any(x.startswith(t) or (len(x) > 3 and t.startswith(x)) for x in nm) else 0
                if t in head: s += 3
                elif t in body: s += 1
                if t in base: s += .8
                if s: hit[t] = s * (.4 if is_big else 1); df[t] += 1
            if hit:
                rows.append((rel, i, hit, 1 + .2 * math.log(1 + (end - start) / 400)))
    N = len(rows) or 1
    out = []
    for rel, i, hit, length in rows:
        s = sum(v * terms[t] * math.log(1 + N / df[t]) for t, v in hit.items()) * (1 + .15 * len(hit)) / length
        out.append((s * (.45 if _is_test(rel) else 1), rel, i))
    out.sort(key=lambda r: (-r[0], r[1], r[2]))
    return out


def _qual(defs, i):
    ln, ind, name, _ = defs[i]
    for j in range(i - 1, -1, -1):
        if defs[j][1] < ind:
            return _qual(defs, j) + "." + name
    return name


def _doc(text, start):
    """The first words of a Python docstring. Stays in this function's own header: a later one's is not ours."""
    depth = 0
    for t in _HEADER.finditer(text, start, start + 1500):
        g = t.group()
        if g in ("(", "[", "{"):
            depth += 1
        elif g in (")", "]", "}"):
            depth -= 1
        elif not depth and g == ":":
            m = _DOC_PY.match(text, t.end())
            return " ".join(m.group(2).split())[:90] if m else ""
        elif not depth and g == "\n":
            break
    return ""


def _web_end(text, start, a, b):
    """Last line of the function or list that starts at `start` (line a) in a web page: other page text may follow it.
    When unsure it goes on to line b, so code is never called complete when it isn't."""
    depth, line, pos = 0, a, start
    for t in _WEB_TOKEN.finditer(text, start):
        line += text.count("\n", pos, t.start())
        pos, g = t.start(), t.group()
        if line > b:
            break
        if g.lower() == "</script":
            alone = not text[text.rfind("\n", 0, pos) + 1:pos].strip()
            return max(a, line - alone)
        if g in ("(", "[", "{"):
            depth += 1
        elif g in (")", "]", "}"):
            depth -= 1
            if depth <= 0 and g != ")" and not re.match(r"\s*(?:[.{:?|&=)(\[]|=>)", text[t.end():t.end() + 200]):
                return line
        elif g == ";" and depth <= 0:
            return line
    return b


def _span(c, i, web=False):
    lines, defs = c[3].split("\n"), c[5]
    a, ind = defs[i][0], defs[i][1]
    b = next((d[0] - 1 for d in defs[i + 1:] if d[1] <= ind), len(lines))
    if web:
        b = _web_end(c[3], defs[i][3], a, b)
    while a > 1 and re.match(r"\s*(@|//|/?\*|#)", lines[a - 2]):
        a -= 1
    while b > a and (not lines[b - 1].strip() or re.match(r"\s*@", lines[b - 1])):
        b -= 1
    return a, b, lines


def _whole(root, files, deadline=None):
    """Every file with line numbers when the folder is tiny, else ""."""
    text = [f for f in files if not _SETTINGS.search(f[0]) and os.path.splitext(f[0])[1].lower() in R._TEXT_EXT | _CODE | {".svg"}]
    if not text or len(files) > 40 or len(text) > config.MAP_WHOLE_FILES or sum(f[2].st_size for f in text) > config.MAP_WHOLE_BYTES:
        return ""
    out = ["Files (%d):" % len(files)] + [_red(R._CTRL_OR_TAG.sub("", x)) for x in _tree(files, config.MAP_TREE_CHARS)]
    out.append("Current content of the text files, with line numbers (same as a fresh `read`; don't search or read them again):")
    left = config.MAP_WHOLE_BYTES
    deadline = deadline or time.monotonic() + config.MAP_TIME_LIMIT
    for rel, path, _ in text:
        if time.monotonic() > deadline:
            return ""
        t = R._read_regular_bounded(path, left, root)
        if t is None:       # unreadable, or grew past the limit since the scan
            return ""
        left -= len(t.encode("utf-8"))
        out.append(_red("--- %s\n%s" % (R._CTRL_OR_TAG.sub("", rel), "\n".join("%d: %s" % x for x in enumerate(t.replace("\r\n", "\n").rstrip("\n").split("\n"), 1)))).replace("</REPO_MAP", "<\\/REPO_MAP"))
    return "\n".join(out)


def build(folder, texts=()):
    """The <REPO_MAP> block for what the person typed (newest first), or "" when there is nothing to map."""
    root = R.map_root(folder)
    return build_root(root, texts) if root else ""


def build_root(root, texts=()):
    """build() for a folder from map_root(). It isn't looked up again: serve checked the person's answer for exactly this one,
    and _scan and _read_regular_bounded refuse it if it has become a link to somewhere else."""
    try:
        never = mapaccess.never()
    except OSError:     # it can't tell what to leave out
        return ""
    files, cut = _scan(root, never)
    if not files or not (root / ".git").exists() and (cut or len(files) > config.MAP_LOOSE_FILES):
        return ""
    deadline = time.monotonic() + config.MAP_TIME_LIMIT     # for reading files, both ways together
    whole = _whole(root, files, deadline)
    if whole:
        return '<REPO_MAP root="%s">\n%s\n</REPO_MAP>' % (_red(R._clean_text(root.name)) or "repo", whole)
    data = _load(root, files, deadline)
    out = ["Files (%d%s):" % (len(files), "+" if cut else "")] + [_red(R._CTRL_OR_TAG.sub("", x)) for x in _tree(files, config.MAP_TREE_CHARS)]
    terms = _terms(list(texts), {d[2].lower() for c in data.values() for d in c[5]})
    rows = _rank(data, terms)[:config.MAP_HITS] if terms else []
    rows = [r for r in rows if r[0] > .25 * rows[0][0]]
    if rows:
        out.append("Best matches for the words of the request (a local text search; may miss some):")
        for s, rel, i in rows:
            c = data[rel]; a, b, _ = _span(c, i, _is_web(rel)); d = _doc(c[3], c[5][i][3])
            out.append(_red(R._CTRL_OR_TAG.sub("", "%s:%d-%d %s%s" % (rel, c[5][i][0], b, _qual(c[5], i), "  " + d if d else ""))))
        used, shown, L = 0, {}, []
        for s, rel, i in rows[:config.MAP_CODE_TOP + 4]:
            a, b, lines = _span(data[rel], i, _is_web(rel))
            if len(L) >= config.MAP_CODE_TOP or any(a <= y and x <= b for x, y in shown.get(rel, ())):
                continue
            e = min(b, a + config.MAP_CODE_LINES - 1)
            body = "\n".join("%d: %s" % (k, lines[k - 1][:200]) for k in range(a, e + 1))
            if e < b: body += "\n... (to line %d)" % b
            if used + len(body) > config.MAP_CODE_CHARS:
                continue
            shown.setdefault(rel, []).append((a, e)); used += len(body); L.append("--- %s\n%s" % (rel, body))
        if L:
            out.append("Current code of the best ones, with line numbers (same as a fresh `read`; if it answers the request, don't search or read it again):\n" + _red("\n".join(L)).replace("</REPO_MAP", "<\\/REPO_MAP"))
    return '<REPO_MAP root="%s">\n%s\n</REPO_MAP>' % (_red(R._clean_text(root.name)) or "repo", "\n".join(out))
