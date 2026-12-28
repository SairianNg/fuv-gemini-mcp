"""Raising the old README context limit in OpenCode's config (ocfg.py), on temporary files only."""
import os, shutil, sys, tempfile, json
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import ocfg
fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg); c or fails.append(msg)

tmp = tempfile.mkdtemp()
def write(name, text, crlf=False):
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace("\n", "\r\n") if crlf else text)
    return p
def read(p):
    with open(p, encoding="utf-8", newline="") as f:
        return f.read()

JSONC = """{
  // my settings
  "$schema": "https://opencode.ai/config.json",
  "model": "fuv/neon", /* default */
  "provider": {
    "fuv": {
      "npm": "@ai-sdk/openai-compatible",
      "options": { "baseURL": "http://127.0.0.1:8799/v1" },
      "models": {
        "neon": { "name": "Neon // not a comment", "limit": { "context": 200000, "output": 32000 } },
        "argon": {
          "limit": {
            "context": 200000,
            "output": 32000
          }
        },
        "carbon": { "limit": { "context": 120000, "output": 32000 } },
      },
    },
    "other": {
      "options": { "baseURL": "https://api.example.com/v1" },
      "models": { "big": { "limit": { "context": 200000, "output": 8000 } } }
    }
  },
  "mcp": { "x": { "timeout": 200000 } }
}
"""
p = write("opencode.jsonc", JSONC, crlf=True)
done = ocfg.raise_limits(8799, [p])
new = read(p)
ok(len(done) == 1 and sorted(done[0][1]) == ["argon", "neon"], "the old 200000 is raised for this serve's models: %s" % done)
ok(new.count("250000") == 2 and "120000" in new, "a limit the user set themselves is kept")
ok('"big": { "limit": { "context": 200000' in new, "another provider's models are left alone")
ok('"timeout": 200000' in new, "other numbers that happen to be 200000 are left alone")
ok("// my settings" in new and "/* default */" in new and "Neon // not a comment" in new, "comments and strings are kept")
ok("\r\n" in new and "\n" not in new.replace("\r\n", ""), "Windows line endings are kept")
ok(new.replace("250000", "200000") == JSONC.replace("\n", "\r\n") and read(done[0][2]) == JSONC.replace("\n", "\r\n"),
   "only the two numbers changed, and the old file is kept as a backup")
ok(ocfg.raise_limits(8799, [p]) == [], "the second start finds nothing to change")

p2 = write("opencode.json", json.dumps({"provider": {"fuv": {"options": {"baseURL": "http://localhost:8799/v1/"},
     "models": {"neon": {"limit": {"context": 200000, "output": 32000}}}}}}))
ok(len(ocfg.raise_limits(8799, [p2])) == 1 and json.load(open(p2))["provider"]["fuv"]["models"]["neon"]["limit"]["context"] == 250000,
   "plain JSON, localhost address")
p3 = write("other-port.json", json.dumps({"provider": {"fuv": {"options": {"baseURL": "http://127.0.0.1:8798/v1"},
     "models": {"neon": {"limit": {"context": 200000}}}}}}))
ok(ocfg.raise_limits(8799, [p3]) == [] and "200000" in read(p3), "a serve on another port is not this one")
p4 = write("broken.jsonc", '{"provider": {"fuv": {"options": {"baseURL": "http://127.0.0.1:8799/v1"}, "models": {"neon": {"limit": {"context": 200000')
ok(ocfg.raise_limits(8799, [p4]) == [] and read(p4).endswith("200000"), "a broken file is left alone")
ok(ocfg.raise_limits(8799, [os.path.join(tmp, "missing.json")]) == [], "no config file: nothing happens")
ok(ocfg.configured_port(8799, [p3]) == 8798, "configured_port reads custom fuv port")
ok(ocfg.configured_port(9999, [p4, p2]) == 8799, "configured_port skips broken file and reads valid localhost port")
p5 = write("bad-opts.json", json.dumps({"provider": {"fuv": {"options": "not-an-object"}}}))
ok(ocfg.configured_port(9999, [p5]) == 9999, "configured_port skips provider with non-object options")
p6 = write("unicode-url.json", '{"provider": {"fuv": {"options": {"baseURL": "http://localhost\\u003a8080/v1"}}}}')
ok(ocfg.configured_port(9999, [p6]) == 8080, "configured_port decodes JSON unicode escapes in baseURL")
def _cfg_at(port, *path):
    f = os.path.join(tmp, "s", *path)
    os.makedirs(os.path.dirname(f), exist_ok=True)
    with open(f, "w", encoding="utf-8") as h:
        h.write('{"provider": {"fuv": {"options": {"baseURL": "http://127.0.0.1:%d/v1"}}}}' % port)
os.makedirs(os.path.join(tmp, "s", "g", ".git"))
_cfg_at(8101, "opencode.json")
_kid = os.path.join(tmp, "s", "g", "kid")
os.makedirs(_kid)
_env = os.environ.pop("OPENCODE_CONFIG", None)
_port = lambda: ocfg.configured_port(None, [f for f in ocfg.settings_files(_kid) if f.startswith(tmp)])
_ports = [_port()]
for _p, _where in ((8102, ("g", "opencode.json")), (8103, ("g", "opencode.jsonc")), (8104, ("g", "kid", "opencode.json")), (8105, ("g", ".opencode", "opencode.json"))):
    _cfg_at(_p, *_where)
    _ports.append(_port())
if _env is not None:
    os.environ["OPENCODE_CONFIG"] = _env
ok(_ports == [None, 8102, 8103, 8104, 8105], "settings_files: the same order as OpenCode, and nothing above the git project: %s" % _ports)
ok(ocfg.configured_port(8799, [os.path.join(tmp, "missing.json")]) == 8799, "configured_port falls back to default when missing")
os.environ["XDG_CONFIG_HOME"] = tmp
ok(ocfg.config_files()[0] == os.path.join(tmp, "opencode", "opencode.json"), "follows XDG_CONFIG_HOME like OpenCode")
shutil.rmtree(tmp)
print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
