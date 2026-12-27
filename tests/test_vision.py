"""Vision encoding, shrinking, transport.look, and pictures.py look integration (offline)."""
import math
import base64, contextlib, io, json, os, re, shutil, struct, sys, tempfile, threading, time, zlib
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import pictures as P, serve as S, transport as T, vision as V

fails = []
def ok(c, msg):
    print(("PASS " if c else "FAIL ") + msg)
    if not c:
        fails.append(msg)


def make_png(w, h, color_type, rows, plte=None, trns=None, filter_types=None):
    """Build a minimal valid 8-bit non-interlaced PNG with per-row filter_types."""
    def chunk(ctype, data):
        crc = zlib.crc32(ctype + data) & 0xffffffff
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)
    bpp = {0: 1, 2: 3, 3: 1, 6: 4}[color_type]
    stride = w * bpp
    raw = bytearray()
    prev = bytearray(stride)
    for y, row in enumerate(rows):
        ft = filter_types[y] if filter_types else 0
        raw.append(ft)
        cur = bytearray(row)
        if ft == 0:
            raw.extend(cur)
        elif ft == 1:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                raw.append((cur[i] - a) & 0xff)
        elif ft == 2:
            for i in range(stride):
                raw.append((cur[i] - prev[i]) & 0xff)
        elif ft == 3:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                raw.append((cur[i] - ((a + prev[i]) >> 1)) & 0xff)
        elif ft == 4:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                raw.append((cur[i] - pr) & 0xff)
        prev = cur
    out = bytearray(b"\x89PNG\r\n\x1a\n")
    out.extend(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)))
    if plte is not None:
        out.extend(chunk(b"PLTE", plte))
    if trns is not None:
        out.extend(chunk(b"tRNS", trns))
    out.extend(chunk(b"IDAT", zlib.compress(bytes(raw))))
    out.extend(chunk(b"IEND", b""))
    return bytes(out)


# 1. grid_size on extreme shapes
ok(V.grid_size(10, 10) == (10, 10), "grid_size: small image stays unchanged")
w, h = V.grid_size(1920, 1200)
ok(w == 96 and h == 60, "grid_size: 16:10 -> 96x60 (%dx%d)" % (w, h))
for W, H in [(4000, 100), (100, 4000), (10000, 200), (3000, 3000)]:
    gw, gh = V.grid_size(W, H)
    ok(gw >= 16 and gh >= 16 and gw * gh <= int(V.TARGET_PIXELS * 1.15), "grid_size: extreme %dx%d -> %dx%d" % (W, H, gw, gh))

# 2. Encoder round trip: decode text back and compare with palette colours
w, h = 12, 8
colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (240, 240, 245), (10, 20, 30)]
rgb_in = bytearray()
for y in range(h):
    for x in range(w):
        c = colors[(y // 2 + x // 4) % len(colors)]
        rgb_in.extend(c)
encoded = V.encode(bytes(rgb_in), w, h)
lines = encoded.splitlines()
pal = {a: tuple(int(b[i:i + 2], 16) for i in (0, 2, 4)) for a, b in (x.split("=") for x in lines[0].split())}
rows_dec = []
for s in lines[1:]:
    if s[0] == "=":
        rows_dec.extend([rows_dec[-1]] * (int(s[1:]) if len(s) > 1 else 1))
    else:
        r = [pal[c] for c, n in re.findall(r"([A-Za-z])(\d*)", s) for _ in range(int(n) if n else 1)]
        rows_dec.append(r)
ok(len(rows_dec) == h and all(len(r) == w for r in rows_dec), "encoder round trip: decoded dimensions match")
decoded_flat = bytes(ch for r in rows_dec for px in r for ch in px)
ok(decoded_flat == bytes(rgb_in), "encoder round trip: exact palette colours preserved")

pr = V.prompt(bytes(rgb_in), w, h)
ok("plt.show()" in pr and "heavily shrunk" in pr and "must not be reported as defects" in pr, "prompt: contains decoder and shrink caveat")

# 3. Pure Python PNG reader for each colour type (0, 2, 3, 6) and filter (0, 1, 2, 3, 4)
tmp = tempfile.mkdtemp(prefix="fuv-vision-test-")
try:
    # Type 2 (RGB) with all 5 filters (0..4) across 5 rows
    rows_rgb = [
        [10, 20, 30,  40, 50, 60,  70, 80, 90,  100, 110, 120],
        [15, 25, 35,  45, 55, 65,  75, 85, 95,  105, 115, 125],
        [20, 30, 40,  50, 60, 70,  80, 90, 100, 110, 120, 130],
        [25, 35, 45,  55, 65, 75,  85, 95, 105, 115, 125, 135],
        [30, 40, 50,  60, 70, 80,  90, 100, 110, 120, 130, 140],
    ]
    p_rgb = os.path.join(tmp, "t2.png")
    with open(p_rgb, "wb") as f:
        f.write(make_png(4, 5, 2, rows_rgb, filter_types=[0, 1, 2, 3, 4]))
    res = V._shrink_png_pure(p_rgb)
    expected_rgb = bytes(v for r in rows_rgb for v in r)
    ok(res == (expected_rgb, 4, 5), "pure PNG: colour type 2 + all 5 filters")

    # Type 0 (grayscale) with tRNS
    rows_gray = [[0, 128, 255], [50, 100, 200]]
    p_gray = os.path.join(tmp, "t0.png")
    with open(p_gray, "wb") as f:
        f.write(make_png(3, 2, 0, rows_gray, trns=struct.pack(">H", 50), filter_types=[1, 4]))
    res = V._shrink_png_pure(p_gray)
    expected_gray = bytes([0, 0, 0, 128, 128, 128, 255, 255, 255, 255, 255, 255, 100, 100, 100, 200, 200, 200])
    ok(res == (expected_gray, 3, 2), "pure PNG: colour type 0 + tRNS + filters 1,4")

    # Type 3 (indexed) with PLTE + tRNS
    plte = bytes([255, 0, 0,  0, 255, 0,  0, 0, 255])
    trns_idx = bytes([0, 255, 255])  # index 0 transparent -> white
    p_idx = os.path.join(tmp, "t3.png")
    with open(p_idx, "wb") as f:
        f.write(make_png(3, 2, 3, [[0, 1, 2], [2, 1, 0]], plte=plte, trns=trns_idx, filter_types=[2, 3]))
    res = V._shrink_png_pure(p_idx)
    expected_idx = bytes([255, 255, 255, 0, 255, 0, 0, 0, 255, 0, 0, 255, 0, 255, 0, 255, 255, 255])
    ok(res == (expected_idx, 3, 2), "pure PNG: colour type 3 + PLTE + tRNS over white")

    # Type 6 (RGBA) transparency over white
    p_rgba = os.path.join(tmp, "t6.png")
    rows_rgba = [
        [0, 0, 0, 0,   200, 100, 50, 255],
        [0, 0, 0, 255, 100, 100, 100, 128],
    ]
    with open(p_rgba, "wb") as f:
        f.write(make_png(2, 2, 6, rows_rgba, filter_types=[1, 4]))
    res = V._shrink_png_pure(p_rgba)
    ok(res is not None and res[1:] == (2, 2) and res[0][:6] == bytes([255, 255, 255, 200, 100, 50]) and res[0][6:9] == bytes([0, 0, 0]),
       "pure PNG: colour type 6 + alpha over white")

    # 4. Real Windows shrink on a generated PNG
    if sys.platform == "win32":
        W_big, H_big = 200, 100
        big_rows = [[255, 0, 0] * W_big if y < H_big // 2 else [0, 0, 255] * W_big for y in range(H_big)]
        p_win = os.path.join(tmp, "win.png")
        with open(p_win, "wb") as f:
            f.write(make_png(W_big, H_big, 2, big_rows))
        res = V._shrink_windows(p_win)
        ew, eh = V.grid_size(W_big, H_big)
        ok(res is not None and res[1:] == (ew, eh) and len(res[0]) == ew * eh * 3,
           "Windows shrink: real PowerShell System.Drawing on %dx%d PNG -> %dx%d" % (W_big, H_big, ew, eh))
        if res:
            top_px = res[0][:3]
            bot_px = res[0][-3:]
            ok(top_px[0] > 200 and top_px[2] < 50 and bot_px[2] > 200 and bot_px[0] < 50,
               "Windows shrink: top red, bottom blue preserved")
    else:
        ok(True, "Windows shrink: skipped on non-Windows")

    # 4b. Phone photos: the orientation tag is read and applied (a 3x2 picture, every way round)
    def turned(o):
        out, tw, th = V._upright(bytes(v for c in b"ABCDEF" for v in (c, c, c)), 3, 2, o)
        return "/".join(out[::3].decode()[i * tw:(i + 1) * tw] for i in range(th))
    want = {1: "ABC/DEF", 2: "CBA/FED", 3: "FED/CBA", 4: "DEF/ABC", 5: "AD/BE/CF", 6: "DA/EB/FC", 7: "FC/EB/DA", 8: "CF/BE/AD"}
    ok({o: turned(o) for o in want} == want, "phone photo: all 8 orientations are turned upright")
    for e in "<>":
        tiff = (b"II*\0" if e == "<" else b"MM\0*") + struct.pack(e + "IHHHIHH", 8, 1, 0x0112, 3, 1, 6, 0)
        p_jpg = os.path.join(tmp, "phone.jpg")
        with open(p_jpg, "wb") as f:
            f.write(b"\xff\xd8\xff\xe1" + struct.pack(">H", 8 + len(tiff)) + b"Exif\0\0" + tiff + b"\xff\xda")
        ok(V._orientation(p_jpg) == 6, "phone photo: orientation tag read (%s)" % ("little" if e == "<" else "big"))

    # 4c. Close-ups: the area is cut from the right place for every orientation, at full sharpness
    for o in range(1, 9):
        raw = bytes(v for c in b"ABCDEF" for v in (c, c, c))
        up, uw, uh = V._upright(raw, 3, 2, o)
        good = True
        for x in range(uw):
            for y in range(uh):
                cut = V._upright(*V._crop(raw, 3, 2, V._raw_box((x / uw + .01, y / uh + .01, (x + 1) / uw - .01, (y + 1) / uh - .01), o)), o)
                good = good and cut == (up[(y * uw + x) * 3:(y * uw + x) * 3 + 3], 1, 1)
        ok(good, "close-up: the right part is cut out for orientation %d" % o)

    def drawn(p):
        """Run the prompt's own code (no numpy here): rebuild G and C."""
        out = []
        for t in re.findall(r'rows\("""\n(.*?)\n"""', p, re.S):
            D = t.splitlines()
            pal = {a: tuple(int(b[i:i + 2], 16) for i in (0, 2, 4)) for a, b in (x.split("=") for x in D[0].split())}
            R = []
            for s in D[1:]:
                if s[0] == "=":
                    R += [R[-1]] * (int(s[1:]) if len(s) > 1 else 1)
                else:
                    R.append([pal[c] for c, n in re.findall(r"([A-Za-z])(\d*)", s) for _ in range(int(n) if n else 1)])
            out.append(R)
        return out
    W, H = 240, 120         # dark card, a small orange label, a one-pixel white line
    px = [[(30, 40, 55)] * W for _ in range(H)]
    for y in range(20, 26):
        for x in range(200, 216):
            px[y][x] = (240, 110, 40)
    px[90] = [(235, 235, 235)] * W
    p_card = os.path.join(tmp, "card.png")
    with open(p_card, "wb") as f:
        f.write(make_png(W, H, 2, [[v for c in r for v in c] for r in px]))
    G, C = drawn(V.close_up(p_card, (0, 0, 1, 1)))
    ok((len(G[0]), len(G), len(C[0]), len(C)) == (240, 120, 60, 30), "close-up: small pictures are sent at full size, colour 4x smaller")
    ok(G[90][5][0] > 200 and G[89][5][0] < 60 and G[91][5][0] < 60, "close-up: a one-pixel line stays sharp")
    cb, cr = C[5][51][1:]
    ok(cr > 160 and cb < 100, "close-up: a small orange label keeps its colour (Cb %d, Cr %d)" % (cb, cr))
    G, C = drawn(V.close_up(p_card, (.5, 0, 1, .5)))
    ok((len(G[0]), len(G)) == (120, 60) and C[5][21][2] > 160, "close-up: an area is cut out by its share of the picture")
    import random
    rnd = random.Random(1)
    p_noise = os.path.join(tmp, "noise.png")
    with open(p_noise, "wb") as f:
        f.write(make_png(300, 200, 2, [[rnd.randrange(256) for _ in range(900)] for _ in range(200)]))
    q = V.close_up(p_noise, (0, 0, 1, 1), "is it noise?")
    ok(q is not None and len(q) <= V.CLOSE_CHARS + 2500 and "is it noise?" in q, "close-up: a very busy picture is made smaller until it fits (%d)" % len(q or ""))
    p_flat = os.path.join(tmp, "flat.png")
    with open(p_flat, "wb") as f:
        f.write(make_png(40, 30, 2, [[7, 7, 7] * 40] * 30))
    ok(V.close_up(p_flat, (0, 0, 1, 1)) is not None, "close-up: a one-colour picture works")
    p_soft, p_sharp = os.path.join(tmp, "soft.png"), os.path.join(tmp, "sharp.png")
    with open(p_soft, "wb") as f:
        f.write(make_png(300, 300, 2, [[v for x in range(300) for v in [int(250 * math.exp(-((x - 150) ** 2 + (y - 150) ** 2) / 9000))] * 3] for y in range(300)]))
    with open(p_sharp, "wb") as f:
        f.write(make_png(300, 300, 2, [[v for x in range(300) for v in [230 if (x // 3 * 7 + y // 3 * 5) % 11 < 4 else 20] * 3] for y in range(300)]))
    soft, sharp = (len(drawn(V.close_up(p, (0, 0, 1, 1)))[0][0]) for p in (p_soft, p_sharp))
    ok(soft < 210 and len({p[0] for r in drawn(V.close_up(p_soft, (0, 0, 1, 1)))[0] for p in r}) > 12, "close-up: a soft picture gets more greys on fewer pixels")
    ok("=" in V.close_up(p_sharp, (0, 0, 1, 1)) and len({p[0] for r in drawn(V.close_up(p_sharp, (0, 0, 1, 1)))[0] for p in r}) <= 4, "close-up: a hard-edged picture keeps its sharpness")
    ok(V.close_up(os.path.join(tmp, "none.png"), (0, 0, 1, 1)) is None, "close-up: None when the picture can't be opened")

    # 5. transport.look unit tests (offline via fake _urlopen_auth)
    from fuv_gemini import config as _cfg
    orig_url, orig_urlopen, orig_req_log = T.URL, T._urlopen_auth, _cfg.REQUESTS_LOG
    try:
        _cfg.REQUESTS_LOG = os.path.join(tmp, "requests.jsonl")
        T.URL = "https://example.invalid/v1/assistants/default:streamAssist"
        seen_calls = []
        def fake_urlopen(url, timeout, read, data=None, method=None, headers=None):
            seen_calls.append((timeout, json.loads(data.decode())))
            return fake_urlopen.next_resp
        T._urlopen_auth = fake_urlopen

        fake_urlopen.next_resp = [{"answer": {"replies": [
            {"groundedContent": {"content": {"file": {"fileId": "f1"}}}},
            {"groundedContent": {"content": {"text": "A blue card."}}},
        ]}}]
        ok(T.look("p") == "A blue card." and seen_calls[-1][0] == 150 and seen_calls[-1][1]["generationSpec"]["modelId"] == T.ALIASES["neon"],
           "transport.look: returns text when painted, model neon, timeout <= 150s")

        fake_urlopen.next_resp = [{"answer": {"replies": [{"groundedContent": {"content": {"text": "No plot."}}}]}}]
        ok(T.look("p") is None, "transport.look: None when no content.file painted")

        fake_urlopen.next_resp = [{"answer": {"assistSkippedReasons": ["IGNORED"], "replies": [
            {"groundedContent": {"content": {"file": {"fileId": "f1"}}}},
            {"groundedContent": {"content": {"text": "ignored"}}},
        ]}}]
        ok(T.look("p") is None, "transport.look: None when skipped")

        fake_urlopen.next_resp = [{"answer": {"replies": [
            {"groundedContent": {"content": {"file": {"fileId": "f1"}}}},
            {"groundedContent": {"content": {"text": "   "}}},
        ]}}]
        ok(T.look("p") is None, "transport.look: None when empty text")
    finally:
        T.URL, T._urlopen_auth, _cfg.REQUESTS_LOG = orig_url, orig_urlopen, orig_req_log

    # 6. pictures.py: concurrency, failure memory, disk cache, FUV_GEMINI_LOOK=0, note unchanged without look, title no look
    orig_dir, orig_ocr, orig_shrink, orig_look = P._dir, P._ocr, V.shrink, T.look
    orig_env_look = os.environ.get("FUV_GEMINI_LOOK")
    pic_dir = os.path.join(tmp, "pics")
    os.makedirs(pic_dir, exist_ok=True)
    P._dir = lambda: pic_dir
    P._ocr = lambda path: "BUTTON"
    V.shrink = lambda path: (b"\xff\x00\x00" * 4, 2, 2)

    def reset_caches():
        P._OCR.clear()
        P._LOOK.clear()
        for n in os.listdir(pic_dir):
            os.remove(os.path.join(pic_dir, n))

    try:
        os.environ.pop("FUV_GEMINI_LOOK", None)

        # 6a. Two simultaneous requests for the same picture -> one look, second waits
        reset_caches()
        look_calls = []
        barrier = threading.Barrier(2)
        def slow_look(prompt):
            look_calls.append(prompt)
            time.sleep(0.15)
            return "Red square layout"
        T.look = slow_look
        png1 = make_png(2, 2, 2, [[255, 0, 0, 255, 0, 0], [255, 0, 0, 255, 0, 0]])
        url1 = "data:image/png;base64," + base64.b64encode(png1).decode()
        out = [None, None]
        def worker(idx):
            barrier.wait()
            out[idx] = P.describe(url1)
        t1 = threading.Thread(target=worker, args=(0,))
        t2 = threading.Thread(target=worker, args=(1,))
        with contextlib.redirect_stdout(io.StringIO()):      # once, not per thread: it swaps the output for everyone
            t1.start(); t2.start(); t1.join(); t2.join()
        ok(len(look_calls) == 1 and "<PICTURE_LOOK>" in out[0] and "Red square layout" in out[0] and out[0] == out[1],
           "simultaneous requests for same picture: one look, both get it")
        ok("You cannot see it" in out[0] and "Never guess beyond this" in out[0] and "trust PICTURE_TEXT" in out[0],
           "describe note with look: keeps 'You cannot see it', 'Never guess beyond this', and trust PICTURE_TEXT")

        # 6b. Saved on disk (.look.txt) and reused even after memory cache cleared
        look_files = [n for n in os.listdir(pic_dir) if n.endswith(".look.txt")]
        ok(len(look_files) == 1, "look saved on disk as <key>.look.txt")
        P._LOOK.clear()
        T.look = lambda prompt: (_ for _ in ()).throw(AssertionError("should not call Gemini when .look.txt exists"))
        with contextlib.redirect_stdout(io.StringIO()):
            out_disk = P.describe(url1)
        ok("Red square layout" in out_disk, "look reused from .look.txt on disk")

        # 6c. clean() deletes .look.txt after a day
        lp = os.path.join(pic_dir, look_files[0])
        os.utime(lp, (1, 1))
        P.clean()
        ok(not os.path.exists(lp), "clean() deletes old .look.txt")

        # 6d. Failure remembered for 10 minutes (FAIL_KEEP)
        reset_caches()
        fail_calls = []
        def fail_look(prompt):
            fail_calls.append(prompt)
            return None
        T.look = fail_look
        with contextlib.redirect_stdout(io.StringIO()):
            d1 = P.describe(url1)
            d2 = P.describe(url1)
        ok(len(fail_calls) == 1 and "<PICTURE_LOOK>" not in d1 and "Never guess what it shows" in d1,
           "failed look is remembered in memory and note falls back to exact old format")

        # 6e. FUV_GEMINI_LOOK=0 switches look off
        reset_caches()
        os.environ["FUV_GEMINI_LOOK"] = "0"
        T.look = lambda prompt: (_ for _ in ()).throw(AssertionError("should not call look when FUV_GEMINI_LOOK=0"))
        with contextlib.redirect_stdout(io.StringIO()):
            d_off = P.describe(url1)
        ok("<PICTURE_LOOK>" not in d_off and "Never guess what it shows" in d_off and "BUTTON" in d_off,
           "FUV_GEMINI_LOOK=0: no look, note unchanged")

        # 6f. _title in serve.py causes no look or OCR
        reset_caches()
        os.environ.pop("FUV_GEMINI_LOOK", None)
        ocr_called, look_called = [], []
        P._ocr = lambda path: ocr_called.append(path) or "TEXT"
        T.look = lambda prompt: look_called.append(prompt) or "LOOK"
        title_msgs = [
            {"role": "system", "content": "You name conversations so the user"},
            {"role": "user", "content": [
                {"type": "text", "text": "Here is the first message of the conversation:\n<message>hello</message>"},
                {"type": "image_url", "image_url": {"url": url1}},
            ]},
        ]
        title = S._title(title_msgs)
        ok(title == "hello" and not ocr_called and not look_called, "_title causes no look and no OCR")

        # 7. Zoom: Gemini asks serve for a closer look, serve takes it, and asks again with the result
        reset_caches()
        V.shrink = lambda path, target=0, area=None: (b"\xff\x00\x00" * 4, 2, 2)
        T.look = lambda prompt, timeout=150: "blurry look"
        orig_raw, orig_up = T._assist_raw, V.close_up
        TOOLS = [{"type": "function", "function": {"name": "read", "description": "", "parameters": {"required": ["path"]}}}]
        MSG = [{"role": "user", "content": [{"type": "text", "text": "is it cracked?"}, {"type": "image_url", "image_url": {"url": url1}}]}]
        key = __import__("hashlib").sha256(png1).hexdigest()[:16]
        prompts, script, ups = [], [], []
        def raw(q, model, cut=False):
            prompts.append(q)
            return script.pop(0), "SUCCEEDED", False
        def up(path, area, question=""):
            ups.append((area, question))
            return "CLOSE"
        T._assist_raw, V.close_up = raw, up
        def z(area, pic=key, q="crack?"):
            return json.dumps({"tools": [{"tool": "zoom_picture", "args": {"picture": pic, "area": area, "question": q}}]})
        def turn(*replies, **kw):
            prompts.clear(); ups.clear(); script[:] = replies
            with contextlib.redirect_stdout(io.StringIO()):
                return S.answer(dict({"model": "neon", "messages": MSG, "tools": TOOLS}, **kw))
        try:
            T.look = lambda prompt, timeout=150: "a hairline crack" if prompt == "CLOSE" else "blurry look"
            r = turn(z([10, 20, 60, 70]), '{"final": "yes"}')
            ok(r[:2] == ("yes", []) and len(prompts) == 2 and ups == [([.1, .2, .6, .7], "crack?")], "zoom: serve runs it itself, then returns the real answer")
            ok("zoom_picture" in prompts[0] and "id " + key in prompts[0] and "sharper look at one part (" not in prompts[0], "zoom: offered with the picture's id")
            ok("a hairline crack" in prompts[1] and "area 10,20,60,70" in prompts[1], "zoom: its result is in the next prompt")
            r = turn('{"final": "ok"}')
            ok("a hairline crack" in prompts[0] and not ups, "zoom: later messages still have it, without a new look")
            turn(z([10, 20, 60, 70]), '{"final": "ok"}')
            ok(not ups, "zoom: the same area and question is not looked at twice")
            turn(z([60, 20, 10, 70]), '{"final": "ok"}')
            ok("area must be [left, top, right, bottom]" in prompts[1] and not ups, "zoom: a bad area is sent back with what to fix")
            turn(z([0, 0, 9, 9], pic="../../secret"), '{"final": "ok"}')
            ok("no picture with the id" in prompts[1] and not ups, "zoom: an unknown id is refused")
            turn(*[z([0, 0, 50, 10 * i]) for i in (1, 2, 3)], '{"final": "ok"}')
            ok(len(ups) == 3 and "zoom_picture\n" not in prompts[3], "zoom: at most 3 rounds before an answer")
            r = turn('{"tools": [{"tool": "read", "args": {"path": "a"}}]}')
            ok(r[1] == [("read", {"path": "a"})], "zoom: OpenCode's own tools still go through")
            T.look = lambda prompt, timeout=150: (_ for _ in ()).throw(RuntimeError("timed out"))
            turn(z([0, 0, 5, 5]), '{"final": "ok"}')
            ok("failed: timed out" in prompts[1] and "Don't ask for it again" in prompts[1], "zoom: a failure is told to Gemini, not repeated")
            turn('{"final": "ok"}', messages=[{"role": "user", "content": "hi"}])
            ok("zoom_picture" not in prompts[0], "zoom: not offered when there is no picture")
            os.environ["FUV_GEMINI_LOOK"] = "0"
            turn('{"final": "ok"}')
            ok("zoom_picture" not in prompts[0], "zoom: off with FUV_GEMINI_LOOK=0")
            os.environ.pop("FUV_GEMINI_LOOK", None)
            T.look = lambda prompt, timeout=150: "x"
            r = turn(z([60, 20, 10, 70]), z([9, 9, 1, 1]), '{"final": "ok"}')
            ok(r[0] == "ok" and not ups and "zoom_picture\n" not in prompts[2] and "Answer without zoom_picture" in prompts[2],
               "zoom: after two bad requests the last try is for the answer")
            nope = '{"tools": [{"tool": "nope", "args": {}}]}'
            r = turn(nope, nope, z([9, 9, 1, 1]), '{"final": "ok"}')
            ok(r[0] == "ok", "zoom: a bad request on the last try still leaves one for the answer")
            turn(z([10, 20, 60, 70]), '{"final": "ok"}')
            ok("already has the result" in prompts[1], "zoom: asking for a look it already has is pointed out")
            both = json.loads(z([0, 0, 33, 33]))["tools"]
            turn(json.dumps({"tools": both + json.loads(z([80, 80, 20, 20]))["tools"]}), '{"final": "ok"}')
            ok(not ups and "area must be" in prompts[1], "zoom: one bad request of two stops both before any look")
            turn(json.dumps({"tools": both * 3}), '{"final": "ok"}')
            ok(not ups and "at most 2 per reply" in prompts[1], "zoom: more than 2 at once is refused, not silently cut")
            n = len(P._zooms(key))
            part = os.path.join(P._dir(), key + ".zoom-123.txt.part")
            open(part, "w").close()
            ok(len(P._zooms(key)) == n, "zoom: a half-written result is not read")
            os.remove(part)
            f = {"type": "file", "file": {"file_data": "data:image/png;base64,AA=="}}
            ok(S._has_picture([{"role": "user", "content": [f]}]), "zoom: also offered for a picture sent as a file")
            for i in range(10):
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        P.zoom(key, [0, 0, 90, 20 + i])
                except ValueError as e:
                    stopped = str(e)
            ok(len(P._zooms(key)) == P.MAX_ZOOMS and "the most allowed" in stopped, "zoom: at most %d kept per picture" % P.MAX_ZOOMS)
        finally:
            T._assist_raw, V.close_up = orig_raw, orig_up
    finally:
        P._dir, P._ocr, V.shrink, T.look = orig_dir, orig_ocr, orig_shrink, orig_look
        if orig_env_look is None:
            os.environ.pop("FUV_GEMINI_LOOK", None)
        else:
            os.environ["FUV_GEMINI_LOOK"] = orig_env_look

    # OpenCode hangs up while a picture waits for its turn: nothing is sent for it, and it doesn't count as a failed look
    keep = P._dir, V.shrink, V.prompt, V.close_up, T._open, T.URL, T._auth.token, P.zoom_args, os.environ.get("FUV_GEMINI_LOOK"), _cfg.REQUESTS_LOG
    asked = []
    try:
        _cfg.REQUESTS_LOG = os.path.join(tmp, "requests.jsonl")
        os.environ["FUV_GEMINI_LOOK"] = "1"
        P._dir, V.shrink, V.prompt, V.close_up = lambda: tmp, lambda p: (b"", 1, 1), lambda *a: "p", lambda *a: "p"
        T._open, T.URL, T._auth.token = lambda *a, **k: asked.append(1) or 1 / 0, "https://example.invalid", lambda *a, **k: "t"
        P.zoom_args = lambda key, area: ("x.png", [0, 0, 10, 10])
        with contextlib.redirect_stdout(io.StringIO()):
            look, zoomed = P._get_look("gonekey", "x.png", lambda: True), P.zoom("gonekey", [0, 0, 10, 10], gone=lambda: True)
        ok(look is None and zoomed is False and not asked, "hung up: no look or zoom is sent")
        ok(not P._cached_look("gonekey")[0] and not any(v[1] == "gonekey" for v in P._ZOOM_FAIL.values()), "hung up: neither counts as failed")
        with contextlib.redirect_stdout(io.StringIO()):
            P._get_look("gonekey", "x.png", lambda: False)
        ok(len(asked) == 1, "still there: the look is sent")
    finally:
        P._dir, V.shrink, V.prompt, V.close_up, T._open, T.URL, T._auth.token, P.zoom_args = keep[:8]
        _cfg.REQUESTS_LOG = keep[9]
        os.environ.pop("FUV_GEMINI_LOOK", None) if keep[8] is None else os.environ.__setitem__("FUV_GEMINI_LOOK", keep[8])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
sys.exit(bool(fails))
