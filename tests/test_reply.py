"""Reading Gemini's reply: one reader, and what each caller makes of it: python3 tests/test_reply.py"""
import atexit, glob, os, shutil, sys, tempfile
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import fuv_gemini as fg
from fuv_gemini import config as _cfg, parse, transport as T
_TEST_LOG_DIR = tempfile.mkdtemp(prefix="fuv-reply-test-")
atexit.register(shutil.rmtree, _TEST_LOG_DIR, True)
_cfg.REQUESTS_LOG = os.path.join(_TEST_LOG_DIR, "requests.jsonl")

fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg); c or fails.append(msg)


def part(text=None, refs=None, segs=None, **content):
    g = {"content": dict(content, **({"text": text} if text is not None else {}))}
    if refs is not None:
        g["textGroundingMetadata"] = {"references": [{"documentMetadata": r} for r in refs], "segments": segs or []}
    return {"groundedContent": g}


def chunk(*parts, state=None, skipped=None, session=None):
    a = {"replies": list(parts)}
    if state: a["state"] = state
    if skipped: a["assistSkippedReasons"] = skipped
    return dict({"answer": a}, **({"sessionInfo": {"session": session}} if session else {}))


def reply(*chunks):
    """The next request to Gemini gets these chunks."""
    T._urlopen_auth = lambda *a, **k: list(chunks)
T.URL = "https://example.invalid/assist"

# one reader
src = "".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(ROOT, "fuv_gemini", "**", "*.py"), recursive=True))
ok([src.count('"%s"' % k) for k in ("groundedContent", "textGroundingMetadata", "documentMetadata")] == [1, 1, 1], "only one place knows the shape of the reply")
ok(src.count("def _red(") == 1 and fg._red is parse._red and not hasattr(T, "_red"), "_red has one home, parse.py")
ok(fg._red("write to an.b+c@mail.example now") == "write to [email] now", "_red hides an email address")

# text: joined over parts and chunks, thoughts left out, ends stripped
reply(chunk(part(" a"), part("hidden", thought=True), state="IN_PROGRESS"), chunk(part("b ")), chunk(state="SUCCEEDED", session="s/2"))
ok(T._assist_raw("q", "neon") == ("ab", "SUCCEEDED", False), "_assist_raw: three values, thoughts left out, last state")
ok(T.ask("q", "s/1") == ("ab", "s/2"), "ask: the text and the new session")
ok(T._chunk_text(chunk(part(" a"), part("x", thought=True), part("b "))) == " ab ", "_chunk_text: not stripped, so words stay apart while streaming")

# sources: every caller keeps its own rules
docs = [{"title": "A", "uri": "https://a"}, {"title": "A", "uri": "https://a"}, {"uri": "memory://m"}, {}, {"title": "only a title"}, {"title": "A", "uri": "https://a"}]
segs = [{"text": "claim", "referenceIndices": [0, 2, 9, "x"]}, {"text": "", "referenceIndices": [0]}, {"text": "none"}, {"text": "minus", "referenceIndices": [-1]}]
reply(chunk(part("t", docs, segs)))
ok(T.ask("q")[0] == "t\n\nSources:\n- A https://a\n- memory://m\n- only a title", "ask: lists sources once each, saved memories too")
ok(T._assist_raw("q", "neon", web=True) == ("t", None, True, [{"title": "A", "url": "https://a"}, {"title": "only a title", "url": ""}], [{"text": "claim", "urls": ["https://a"]}, {"text": "none", "urls": []}, {"text": "minus", "urls": []}]),
   "_assist_raw web: five values, a memory is a flag and never a source, bad indices skipped")
ok(T._assist_raw("q", "neon")[2] is True, "_assist_raw: the memory flag is set")
reply(chunk(part("t", [{"uri": "https://a"}])))
ok(T._assist_raw("q", "neon")[2] is True, "_assist_raw: without web, any source raises the flag")
reply(chunk(part("t", [{"uri": "https://%d" % i} for i in range(20)])))
ok(T.ask("q")[0].count("\n- ") == 10 and len(T._assist_raw("q", "neon", web=True)[3]) == 12, "ask shows 10 sources, _assist_raw keeps 12")
reply(chunk(part("1", [{"uri": "https://a"}], [{"text": "x", "referenceIndices": [0]}]), part("2", [{"uri": "https://b"}], [{"text": "y", "referenceIndices": [0]}])))
ok([s["urls"] for s in T._assist_raw("q", "neon", web=True)[4]] == [["https://a"], ["https://b"]], "a segment points into its own part's sources")

# skipped, painted, cut
reply(chunk(skipped=["NON_ASSIST_SEEKING_QUERY_IGNORED"], state="SKIPPED"))
ok("looked like a greeting" in T.ask("hi")[0], "ask: explains a skipped greeting")
reply(chunk(skipped=["OTHER"], state="SKIPPED"))
ok(T.ask("hi")[0] == "(no answer, state SKIPPED: OTHER)", "ask: says why there is no answer")
painted = part(file={"fileId": "f"})
for chunks, want, msg in (([chunk(painted, part(" seen "))], "seen", "painted and described"), ([chunk(part("seen"))], None, "nothing painted"),
                          ([chunk(painted, part("seen"), skipped=["OTHER"])], None, "skipped"), ([chunk(painted, part("  "))], None, "no words")):
    reply(*chunks)
    ok(T.look("p") == want, "look: " + msg)
reply(chunk(part('{"final": "a"} and more'), state="IN_PROGRESS"), {"_cut": True})
ok(T._assist_raw("q", "neon") == ('{"final": "a"}', "CUT", False), "a cut reply keeps its first whole JSON object")
reply({"answer": {"replies": [{"groundedContent": {"content": {"text": "t"}, "textGroundingMetadata": None}}], "assistSkippedReasons": None}, "sessionInfo": None}, {})
ok(T.ask("q") == ("t", None) and T._assist_raw("q", "neon") == ("t", None, False), "empty fields are not an error")

reply(chunk(painted, {"groundedContent": {"content": {"text": "t"}, "textGroundingMetadata": {"references": None, "segments": None}}}))
ok(T.look("p") == "t" and T._assist_raw("q", "neon")[0] == "t", "empty source lists are not an error")

def raw(refs, segs):
    reply(chunk({"groundedContent": {"content": {"text": "t"}, "textGroundingMetadata": {"references": refs, "segments": segs}}}))
    try:
        return T._assist_raw("q", "neon")
    except RuntimeError as e:
        return "incomplete sources" in str(e)
points = [{"text": "x", "referenceIndices": [0]}]
ok(raw(None, points) is True and raw([None], points) is True and raw([None], None) is True, "a used source that is missing stops the answer: it could be a saved memory")
ok(raw([{}], points) == ("t", None, False) and raw([], points) == ("t", None, False), "an empty source list or an unnamed source does not, as before")

empty_first = part("t", [{}, {"uri": "https://b"}], [{"text": "x", "referenceIndices": [1]}])
empty_first["groundedContent"]["textGroundingMetadata"]["references"][0] = {}
reply(chunk(empty_first))
ok(T._assist_raw("q", "neon", web=True)[4] == [{"text": "x", "urls": ["https://b"]}], "an empty source keeps its number")

if fails:
    print("FAILED: %d" % len(fails)); sys.exit(1)
print("ALL PASS")
