"""Vision encoding, shrinking, transport.look, and pictures.py look integration (offline)."""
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

    # 5. transport.look unit tests (offline via fake _urlopen_auth)
    orig_url, orig_urlopen = T.URL, T._urlopen_auth
    try:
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
        T.URL, T._urlopen_auth = orig_url, orig_urlopen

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
            with contextlib.redirect_stdout(io.StringIO()):
                out[idx] = P.describe(url1)
        t1 = threading.Thread(target=worker, args=(0,))
        t2 = threading.Thread(target=worker, args=(1,))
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
    finally:
        P._dir, P._ocr, V.shrink, T.look = orig_dir, orig_ocr, orig_shrink, orig_look
        if orig_env_look is None:
            os.environ.pop("FUV_GEMINI_LOOK", None)
        else:
            os.environ["FUV_GEMINI_LOOK"] = orig_env_look
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n%d FAILED" % len(fails) if fails else "\nALL PASS")
sys.exit(bool(fails))
