"""Pictures and other attachments for `fuv-gemini serve`. FUV's Gemini takes text only, so each one is saved
to a file that the agent's programs can open, any text in a picture is read out on this computer (Windows'
or macOS's own reader, or tesseract on Linux), and a shrunk copy can be looked at by another Gemini call.
The main model is told plainly that it can't see the picture."""
import base64, hashlib, os, re, shutil, struct, subprocess, sys, tempfile, threading, time
from . import transport, vision

KEEP = 24 * 3600       # seconds before a saved attachment (or .look.txt) is deleted
FAIL_KEEP = 600        # seconds a failed look is remembered in memory
OCR_MAX = 8000         # characters of recognised text passed on
EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
       "image/bmp": ".bmp", "application/pdf": ".pdf"}
MAX_ZOOMS = 8           # closer looks kept per picture
ZOOM_TIMEOUT = 240     # seconds; a close-up takes 1-3 minutes
_OCR, _LOOK, _ZOOM_FAIL = {}, {}, {}
_LOCK = threading.Lock()
_FILE_LOCKS, _OCR_LOCKS, _LOOK_LOCKS, _ZOOM_LOCKS = {}, {}, {}, {}
_LOOK_SLOTS = threading.Semaphore(2)

# Windows PowerShell 5.1 can call the Windows.Media.Ocr engine. The picture's path comes in an environment variable.
OCR_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$as = [WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Wait-Op($op, $type) { $t = $as.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(); $t.Result }
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$f = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:FUV_OCR_FILE)) ([Windows.Storage.StorageFile])
$s = Wait-Op ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$d = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
$b = Wait-Op ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($e) { (Wait-Op ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult])).Lines | ForEach-Object { $_.Text } }
"""

# macOS's own reader (the Vision framework, macOS 10.15+), called from the script runner every Mac has.
OCR_MAC = r"""
ObjC.import('Foundation'); ObjC.import('Vision');
function run(argv) {
  const req = $.VNRecognizeTextRequest.alloc.init;
  const h = $.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(argv[0]), $.NSDictionary.dictionary);
  if (!h.performRequestsError($.NSArray.arrayWithObject(req), null)) throw new Error('could not read the picture');
  const out = [];
  for (let i = 0; i < req.results.count; i++)
    out.push(ObjC.unwrap(req.results.objectAtIndex(i).topCandidates(1).objectAtIndex(0).string));
  return out.join('\n');
}
"""


def _dir():
    """OpenCode lets its tools read <temp>/opencode without asking, so use that when it exists."""
    base = os.path.join(tempfile.gettempdir(), "opencode")
    d = os.path.join(base if os.path.isdir(base) else tempfile.gettempdir(), "fuv-gemini-attachments")
    os.makedirs(d, exist_ok=True)
    return d


def clean():
    """Delete attachments older than a day."""
    d = _dir()
    for n in os.listdir(d):
        p = os.path.join(d, n)
        try:
            if time.time() - os.path.getmtime(p) > KEEP:
                os.remove(p)
        except OSError:
            pass


def _readers(path):
    """(command, extra environment) for each text reader this computer may have, best first."""
    if sys.platform == "win32":
        yield ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
               base64.b64encode(OCR_PS.encode("utf-16-le")).decode()], {"FUV_OCR_FILE": path}
    elif sys.platform == "darwin":
        yield ["osascript", "-l", "JavaScript", "-e", OCR_MAC, path], {}
    if shutil.which("tesseract"):       # Linux, or anyone who installed it
        yield ["tesseract", path, "stdout"], {}


def _ocr(path):
    """Text in the picture ('' if none), or None when this computer has no reader that works."""
    for cmd, env in _readers(path):
        try:
            r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=40, env=dict(os.environ, **env),
                               creationflags=0x08000000 if sys.platform == "win32" else 0)     # no console window
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0:
            return r.stdout.decode("utf-8", "replace").strip().replace("\r\n", "\n")
    return None


def _size(raw):
    return "%dx%d " % struct.unpack(">II", raw[16:24]) if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) > 24 else ""


def _key_lock(table, key):
    with _LOCK:
        lk = table.get(key)
        if lk is None:
            lk = threading.Lock()
            table[key] = lk
        return lk


def _save_file(key, path, raw):
    if os.path.exists(path):
        return
    with _key_lock(_FILE_LOCKS, key):
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.write(raw)


def _get_ocr(key, path):
    with _LOCK:
        if key in _OCR:
            return _OCR[key]
    with _key_lock(_OCR_LOCKS, key):
        with _LOCK:
            if key in _OCR:
                return _OCR[key]
        res = _ocr(path)
        with _LOCK:
            _OCR[key] = res
        return res


def _look_enabled():
    return os.environ.get("FUV_GEMINI_LOOK", "1") != "0"


def _cached_look(key):
    with _LOCK:
        entry = _LOOK.get(key)
    if entry is None:
        return False, None
    ts, val = entry
    if val is not None:
        return True, val
    if time.monotonic() - ts < FAIL_KEEP:
        return True, None
    return False, None


def _get_look(key, path, gone=None):
    if not _look_enabled():
        return None
    hit, val = _cached_look(key)
    if hit:
        return val
    with _key_lock(_LOOK_LOCKS, key):
        hit, val = _cached_look(key)
        if hit:
            return val
        look_path = os.path.join(_dir(), key + ".look.txt")
        if os.path.exists(look_path):
            try:
                with open(look_path, encoding="utf-8") as f:
                    val = f.read().strip()
                if val:
                    with _LOCK:
                        _LOOK[key] = (time.monotonic(), val)
                    return val
            except OSError:
                pass
        t0 = time.monotonic()
        val, reason = None, None
        with _LOOK_SLOTS:
            if gone and gone():     # waiting for a turn can take minutes
                return None
            shrunk = vision.shrink(path)
            if shrunk is None:
                reason = "could not shrink"
            else:
                rgb, w, h = shrunk
                try:
                    with transport.request_context(caller="picture_look", gone=gone):
                        ans = transport.look(vision.prompt(rgb, w, h))
                    if ans and ans.strip():
                        val = ans.strip()
                    else:
                        reason = "no answer"
                except transport.HungUp:      # not a failure: the next chat with this picture can ask
                    return None
                except Exception as e:
                    reason = " ".join(str(e).split())[:80] or type(e).__name__
        dt = time.monotonic() - t0
        if val is not None:
            try:
                with open(look_path, "w", encoding="utf-8") as f:
                    f.write(val)
            except OSError:
                pass
            with _LOCK:
                _LOOK[key] = (time.monotonic(), val)
            print("picture: looked (%.0fs)" % dt, flush=True)
            return val
        with _LOCK:
            _LOOK[key] = (time.monotonic(), None)
        print("picture: no look (%s)" % (reason or "unknown"), flush=True)
        return None


def _zooms(key):
    """Closer looks already taken at this picture, oldest first: [(heading, text)]."""
    got = []
    for n in os.listdir(_dir()):
        if n.startswith(key + ".zoom-") and n.endswith(".txt"):      # not a .part still being written
            p = os.path.join(_dir(), n)
            try:
                with open(p, encoding="utf-8") as f:
                    head, _, text = f.read().partition("\n")
                got.append((os.path.getmtime(p), n, head, text))
            except OSError:
                pass
    return [(h, t) for _, _, h, t in sorted(got)]


def zoom_args(key, area):
    """Check a request for a closer look: (picture file, area in percent). ValueError says what to fix."""
    key = str(key)
    path = next((os.path.join(_dir(), n) for n in os.listdir(_dir())
                 if re.fullmatch(r"[0-9a-f]{16}", key) and n.startswith(key + ".") and n[16:] in EXT.values()), None)
    if path is None or path.endswith(".pdf"):
        raise ValueError("there is no picture with the id %r; copy the id from the picture's note" % key)
    try:
        a = [min(100.0, max(0.0, float(v))) for v in area]
    except (TypeError, ValueError):
        a = []
    if len(a) != 4 or a[2] - a[0] < 1 or a[3] - a[1] < 1:
        raise ValueError("area must be [left, top, right, bottom] in percent of the picture, like [50, 0, 100, 40]")
    return path, a


def zoom(key, area, question="", gone=None):
    """A sharp look at one part of a saved picture; area is [left, top, right, bottom] in percent. The answer is
    saved, and describe() shows it with the picture from then on. False when the note already has this look (or
    that it failed just now). ValueError says what to fix in the request."""
    path, a = zoom_args(key, area)
    question = " ".join(str(question or "").split())[:500]
    head = "area %s%s" % (",".join("%g" % round(v, 1) for v in a), ' asked: "%s"' % question if question else "")
    zid = key + ".zoom-" + hashlib.sha256(head.encode()).hexdigest()[:12] + ".txt"
    out = os.path.join(_dir(), zid)
    with _key_lock(_ZOOM_LOCKS, zid):
        if os.path.exists(out):
            return False
        with _LOCK:
            bad = _ZOOM_FAIL.get(zid)
        if bad and time.monotonic() - bad[0] < FAIL_KEEP:
            return False
        if len(_zooms(key)) >= MAX_ZOOMS:
            raise ValueError("this picture already has %d closer looks, the most allowed; answer from those" % MAX_ZOOMS)
        t0, text, reason = time.monotonic(), None, "no answer"
        with _LOOK_SLOTS:
            if gone and gone():
                return False
            try:
                ask = vision.close_up(path, [v / 100 for v in a], question)
                if ask is None:
                    reason = "this computer could not open the picture"
                else:
                    with transport.request_context(caller="picture_zoom", gone=gone):
                        text = (transport.look(ask, timeout=ZOOM_TIMEOUT) or "").strip()
            except transport.HungUp:
                return False
            except Exception as e:
                reason = " ".join(str(e).split())[:80] or type(e).__name__
        if text:
            with open(out + ".part", "w", encoding="utf-8") as f:
                f.write(head + "\n" + text)
            os.replace(out + ".part", out)
        else:
            with _LOCK:
                _ZOOM_FAIL[zid] = (time.monotonic(), key, head, reason)
        print("picture: %s (%.0fs)" % ("zoomed" if text else "no zoom, " + reason, time.monotonic() - t0), flush=True)
    return True


def describe(url, name="", gone=None):
    """A data: URL -> the words that stand in for it in the prompt."""
    m = re.match(r"data:([\w.+/-]+);base64,(.*)", url or "", re.S)
    if not m:
        return "[An attachment that can't be passed on. You cannot see it. Tell the user; never guess what it shows.]"
    try:
        raw = base64.b64decode(m.group(2))
    except ValueError:
        return "[A damaged attachment was left out. Tell the user.]"
    key = hashlib.sha256(raw).hexdigest()[:16]
    picture = m.group(1).startswith("image/")
    path = os.path.join(_dir(), key + EXT.get(m.group(1), ".bin"))
    _save_file(key, path, raw)
    text, look = None, None
    if picture:
        if _look_enabled():
            box = {}
            def _run_look():
                box["look"] = _get_look(key, path, gone)
            th = threading.Thread(target=_run_look, daemon=True)
            th.start()
            text = _get_ocr(key, path)
            th.join()
            look = box.get("look")
        else:
            text = _get_ocr(key, path)
    note = ["[%s%s%s%s, saved at %s" % (_size(raw), "picture" if picture else "attached file (%s)" % m.group(1),
                                        ' "%s"' % name if name else "", ", id " + key if picture and m.group(1) in EXT else "", path.replace("\\", "/")),
            "You cannot see it. You can examine that file with programs (for example Python with Pillow%s)."
            % ("" if picture else " or a PDF library")]
    if text:
        note.append("Text in the picture, read by software, so expect small mistakes:\n<PICTURE_TEXT>\n%s\n</PICTURE_TEXT>" % text[:OCR_MAX])
    elif text == "":
        note.append("The software found no text in it.")
    if look:
        note.append("Another Gemini looked at a small blurry copy (layout and main colours are reliable; "
                    "small details, exact positions and text are not; for words trust PICTURE_TEXT):\n"
                    "<PICTURE_LOOK>\n%s\n</PICTURE_LOOK>" % look)
    zooms = _zooms(key) if picture else []
    for head, seen in zooms:
        note.append("A closer, sharper look at one part (%s). Trust it over the look and the read text for that part; "
                    "it can still misread small letters:\n<PICTURE_ZOOM>\n%s\n</PICTURE_ZOOM>" % (head, seen))
    with _LOCK:
        bad = [v for v in _ZOOM_FAIL.values() if v[1] == key and time.monotonic() - v[0] < FAIL_KEEP]
    for _, _, head, reason in bad:
        note.append("A closer look (%s) failed: %s. Don't ask for it again now." % (head, reason))
    if look or zooms:
        note.append("Never guess beyond this: say what you can't tell.]")
    else:
        note.append("Never guess what it shows: say what you can't tell.]")
    return "\n".join(note)
