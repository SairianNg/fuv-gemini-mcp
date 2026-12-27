"""Raise the old README context limit in the user's OpenCode config, once, when serve starts.

The README used to say "context": 200000. OpenCode shortens the chat at context minus output (168K tokens
by serve's count), well under what Gemini takes, and after shortening it sends an automatic "Continue"
that can keep a finished run busy. Only that exact old value is changed, only for providers that point
at this serve, and the file is backed up first; comments and layout are kept (the file is JSONC)."""
import json, os, re, shutil

OLD_CONTEXT = 200000
NEW_CONTEXT = 250000      # OpenCode shortens at 250K - 32K = 218K tokens, about 872K characters: under the 986K that went through


def config_files():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return [os.path.normpath(os.path.join(base, "opencode", n)) for n in ("opencode.json", "opencode.jsonc")]


def settings_files(folder="."):
    """Every settings file OpenCode 1.18 reads for a project folder, the one that wins first."""
    dirs, d = [], os.path.abspath(folder)
    while True:
        dirs.append(d)
        up = os.path.dirname(d)
        if up == d or os.path.lexists(os.path.join(d, ".git")):
            break
        d = up
    names = ("opencode.jsonc", "opencode.json")
    own = os.environ.get("OPENCODE_CONFIG")
    return ([os.path.join(d, ".opencode", n) for d in dirs for n in names] + [os.path.join(d, n) for d in dirs for n in names]
            + ([own] if own else []) + config_files()[::-1])


class _Parser:
    """Just enough JSONC (comments, trailing commas) to know where each number sits in the text."""

    def __init__(self, text):
        self.t, self.i, self.numbers = text, 0, []    # numbers: (path, start, end, value)

    def _skip(self):
        t = self.t
        while self.i < len(t):
            c = t[self.i]
            if c in " \t\r\n,:":
                self.i += 1
            elif t.startswith("//", self.i):
                j = t.find("\n", self.i)
                self.i = len(t) if j < 0 else j
            elif t.startswith("/*", self.i):
                j = t.find("*/", self.i + 2)
                if j < 0:
                    raise ValueError("unclosed comment")
                self.i = j + 2
            else:
                return

    def _string(self):
        m = re.compile(r'"((?:[^"\\]|\\.)*)"', re.S).match(self.t, self.i)
        if not m:
            raise ValueError("bad string at %d" % self.i)
        self.i = m.end()
        try:
            return json.loads(m.group(0))
        except ValueError:
            return re.sub(r"\\(.)", lambda x: {"n": "\n", "t": "\t"}.get(x.group(1), x.group(1)), m.group(1))

    def value(self, path=()):
        self._skip()
        c = self.t[self.i:self.i + 1]
        if c == "{":
            self.i += 1
            out = {}
            while True:
                self._skip()
                if self.t[self.i:self.i + 1] == "}":
                    self.i += 1
                    return out
                key = self._string()
                out[key] = self.value(path + (key,))
        if c == "[":
            self.i += 1
            out = []
            while True:
                self._skip()
                if self.t[self.i:self.i + 1] == "]":
                    self.i += 1
                    return out
                out.append(self.value(path + (len(out),)))
        if c == '"':
            return self._string()
        m = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?|true|false|null").match(self.t, self.i)
        if not m:
            raise ValueError("unexpected text at %d" % self.i)
        self.i = m.end()
        word = m.group(0)
        if word in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[word]
        num = float(word) if m.group(1) or m.group(2) else int(word)
        self.numbers.append((path, m.start(), m.end(), num))
        return num


def _ours(provider, port):
    url = str(((provider or {}).get("options") or {}).get("baseURL") or "")
    return re.match(r"https?://(127\.0\.0\.1|localhost):%d(/|$)" % port, url) is not None


def configured_port(default=None, files=None):
    """Return the local port configured for fuv-gemini serve in OpenCode's config, or default."""
    paths = list(files) if files is not None else settings_files()
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                cfg = _Parser(f.read()).value()
        except (OSError, ValueError, IndexError, UnicodeDecodeError):
            continue
        providers = cfg.get("provider") if isinstance(cfg, dict) else None
        if not isinstance(providers, dict):
            continue
        ordered = [providers["fuv"]] if "fuv" in providers else []
        ordered += [v for k, v in providers.items() if k != "fuv"]
        for prov in ordered:
            if not isinstance(prov, dict):
                continue
            opts = prov.get("options")
            if not isinstance(opts, dict):
                continue
            url = str(opts.get("baseURL") or "")
            m = re.match(r"https?://(?:127\.0\.0\.1|localhost):(\d+)(?:/|$)", url)
            if not m:
                continue
            models = prov.get("models")
            if prov is providers.get("fuv") or (isinstance(models, dict) and "neon" in models):
                port = int(m.group(1))
                if 1 <= port <= 65535:
                    return port
    return default


def raise_limits(port, files=None):
    """Change "context": 200000 to 250000 for this serve's models. Returns [(file, [model, ...], backup)]."""
    done = []
    for path in files or config_files():
        try:
            with open(path, encoding="utf-8", newline="") as f:      # keep the file's own line endings
                text = f.read()
            p = _Parser(text)
            cfg = p.value()
        except (OSError, ValueError, IndexError, UnicodeDecodeError):
            continue                                  # missing or unreadable: leave it alone
        providers = cfg.get("provider") if isinstance(cfg, dict) else None
        if not isinstance(providers, dict):
            continue
        spots = [(path_, a, b) for path_, a, b, v in p.numbers
                 if v == OLD_CONTEXT and len(path_) == 6 and path_[0] == "provider" and path_[2] == "models"
                 and path_[4:] == ("limit", "context") and _ours(providers.get(path_[1]), port)]
        if not spots:
            continue
        for _, a, b in sorted(spots, key=lambda s: -s[1]):
            text = text[:a] + str(NEW_CONTEXT) + text[b:]
        backup = path + ".fuv-backup"
        try:
            shutil.copy2(path, backup)
            tmp = path + ".fuv-tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            os.replace(tmp, path)
        except OSError:
            continue
        done.append((path, [s[0][3] for s in spots], backup))
    return done
