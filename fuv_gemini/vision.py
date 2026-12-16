"""Encode a shrunk RGB image into a compact text prompt for Gemini's code execution vision path.

Standard library only. Public API:
  - grid_size(W, H) -> (w, h)
  - shrink(path) -> (rgb, w, h) or None
  - encode(rgb, w, h) -> str
  - prompt(rgb, w, h) -> str
"""
import base64, math, os, re, shutil, struct, subprocess, sys, tempfile, zlib

ALPHA = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
TARGET_PIXELS = 5760  # 96x60 for 16:10; tuned via calls.log
MAX_COLORS = 28
MAX_PIXELS = 40_000_000
SHRINK_TIMEOUT = 40

_WIN_SHRINK_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$img = [System.Drawing.Image]::FromFile($env:FUV_VISION_FILE)
try {
  $W = [int]$img.Width; $H = [int]$img.Height
  if ($W -le 0 -or $H -le 0 -or ([double]$W * [double]$H) -gt 40000000) { exit 2 }
  if ($W * $H -le 5760) { $w = $W; $h = $H } else {
    $scale = [Math]::Sqrt(5760.0 / ($W * $H))
    $w = [Math]::Max(16, [Math]::Min($W, [int][Math]::Round($W * $scale)))
    $h = [Math]::Max(16, [Math]::Min($H, [int][Math]::Round($H * $scale)))
    $cap = [int](5760 * 1.15)
    while ($w * $h -gt $cap -and ($w -gt 16 -or $h -gt 16)) {
      if ($w -ge $h -and $w -gt 16) { $w-- } elseif ($h -gt 16) { $h-- } else { break }
    }
  }
  $dst = New-Object System.Drawing.Bitmap($w, $h, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
  try {
    $g = [System.Drawing.Graphics]::FromImage($dst)
    try {
      $g.Clear([System.Drawing.Color]::White)
      $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
      $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
      $g.DrawImage($img, 0, 0, $w, $h)
    } finally { $g.Dispose() }
    $rect = New-Object System.Drawing.Rectangle(0, 0, $w, $h)
    $bd = $dst.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
    try {
      $stride = [int]$bd.Stride
      $bytes = New-Object byte[] ($stride * $h)
      [System.Runtime.InteropServices.Marshal]::Copy($bd.Scan0, $bytes, 0, $bytes.Length)
    } finally { $dst.UnlockBits($bd) }
  } finally { $dst.Dispose() }
  [System.IO.File]::WriteAllBytes($env:FUV_VISION_OUT, $bytes)
  Write-Output "$w $h $stride"
} finally { $img.Dispose() }
"""


def grid_size(W, H):
    """Return (w, h) to shrink a W x H image to, preserving aspect ratio."""
    W = max(1, int(W))
    H = max(1, int(H))
    if W * H <= TARGET_PIXELS:
        return W, H
    scale = math.sqrt(TARGET_PIXELS / (W * H))
    w = max(16, min(W, int(round(W * scale))))
    h = max(16, min(H, int(round(H * scale))))
    while w * h > int(TARGET_PIXELS * 1.15) and (w > 16 or h > 16):
        if w >= h and w > 16:
            w -= 1
        elif h > 16:
            h -= 1
        else:
            break
    return w, h


def _run(cmd, env=None):
    full_env = dict(os.environ, **env) if env else None
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=SHRINK_TIMEOUT,
            env=full_env,
            creationflags=0x08000000 if sys.platform == 'win32' else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _shrink_windows(path):
    fd, out_path = tempfile.mkstemp(prefix='fuv-vision-', suffix='.raw')
    os.close(fd)
    try:
        cmd = [
            'powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand',
            base64.b64encode(_WIN_SHRINK_PS.encode('utf-16-le')).decode(),
        ]
        r = _run(cmd, {'FUV_VISION_FILE': path, 'FUV_VISION_OUT': out_path})
        if r is None or r.returncode != 0:
            return None
        parts = r.stdout.decode('utf-8', 'replace').strip().split()
        if len(parts) != 3:
            return None
        w, h, stride = int(parts[0]), int(parts[1]), int(parts[2])
        if w <= 0 or h <= 0 or stride < w * 3:
            return None
        with open(out_path, 'rb') as f:
            raw = f.read()
        if len(raw) < stride * h:
            return None
        rgb = bytearray(w * h * 3)
        for y in range(h):
            src = y * stride
            dst = y * w * 3
            row = raw[src:src + w * 3]
            rgb[dst:dst + w * 3:3] = row[2::3]
            rgb[dst + 1:dst + w * 3:3] = row[1::3]
            rgb[dst + 2:dst + w * 3:3] = row[0::3]
        return bytes(rgb), w, h
    finally:
        try:
            os.remove(out_path)
        except OSError:
            pass


def _parse_bmp(data, expected_w, expected_h):
    if len(data) < 26 or data[:2] != b'BM':
        return None
    offset = struct.unpack_from('<I', data, 10)[0]
    dib_size = struct.unpack_from('<I', data, 14)[0]
    if dib_size >= 40 and len(data) >= 54:
        bw, bh, _planes, bpp, comp = struct.unpack_from('<iiHHI', data, 18)
    elif dib_size == 12 and len(data) >= 26:
        bw, bh, _planes, bpp = struct.unpack_from('<HHHH', data, 18)
        comp = 0
    else:
        return None
    top_down = bh < 0
    bh = abs(bh)
    if bw != expected_w or bh != expected_h or bpp not in (24, 32) or comp not in (0, 3):
        return None
    row_bytes = ((bw * bpp + 31) // 32) * 4
    if len(data) < offset + row_bytes * bh:
        return None
    step = bpp // 8
    rgb = bytearray(bw * bh * 3)
    for y in range(bh):
        src_y = y if top_down else (bh - 1 - y)
        src = offset + src_y * row_bytes
        dst = y * bw * 3
        if bpp == 24:
            row = data[src:src + bw * 3]
            rgb[dst:dst + bw * 3:3] = row[2::3]
            rgb[dst + 1:dst + bw * 3:3] = row[1::3]
            rgb[dst + 2:dst + bw * 3:3] = row[0::3]
        else:
            for x in range(bw):
                p = src + x * 4
                b, g, r, a = data[p], data[p + 1], data[p + 2], data[p + 3]
                d = dst + x * 3
                if comp == 0 or a == 255:
                    rgb[d], rgb[d + 1], rgb[d + 2] = r, g, b
                else:
                    rgb[d] = (r * a + 255 * (255 - a) + 127) // 255
                    rgb[d + 1] = (g * a + 255 * (255 - a) + 127) // 255
                    rgb[d + 2] = (b * a + 255 * (255 - a) + 127) // 255
    return bytes(rgb), bw, bh


def _shrink_macos(path):
    if not shutil.which('sips'):
        return None
    r = _run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', path])
    if r is None or r.returncode != 0:
        return None
    txt = r.stdout.decode('utf-8', 'replace')
    mw = re.search(r'pixelWidth:\s*(\d+)', txt)
    mh = re.search(r'pixelHeight:\s*(\d+)', txt)
    if not mw or not mh:
        return None
    W, H = int(mw.group(1)), int(mh.group(1))
    if W <= 0 or H <= 0 or W * H > MAX_PIXELS:
        return None
    w, h = grid_size(W, H)
    fd, bmp_path = tempfile.mkstemp(prefix='fuv-vision-', suffix='.bmp')
    os.close(fd)
    try:
        r2 = _run(['sips', '-z', str(h), str(w), '-s', 'format', 'bmp', path, '--out', bmp_path])
        if r2 is None or r2.returncode != 0:
            return None
        with open(bmp_path, 'rb') as f:
            return _parse_bmp(f.read(), w, h)
    finally:
        try:
            os.remove(bmp_path)
        except OSError:
            pass


def _shrink_linux(path):
    if shutil.which('ffmpeg') and shutil.which('ffprobe'):
        r = _run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                  '-show_entries', 'stream=width,height', '-of', 'csv=p=0:s=x', path])
        if r is not None and r.returncode == 0:
            m = re.match(r'^(\d+)x(\d+)$', r.stdout.decode('utf-8', 'replace').strip())
            if m:
                W, H = int(m.group(1)), int(m.group(2))
                if 0 < W and 0 < H and W * H <= MAX_PIXELS:
                    w, h = grid_size(W, H)
                    r2 = _run(['ffmpeg', '-v', 'error', '-noautorotate', '-i', path,
                               '-vf', f'scale={w}:{h}:flags=area', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
                    if r2 is not None and r2.returncode == 0 and len(r2.stdout) >= w * h * 3:
                        return r2.stdout[:w * h * 3], w, h
    magick = shutil.which('magick')
    convert = shutil.which('convert')
    identify = shutil.which('identify')
    if magick or (convert and identify):
        id_cmd = [magick, 'identify', '-format', '%w %h', path] if magick else [identify, '-format', '%w %h', path]
        r = _run(id_cmd)
        if r is not None and r.returncode == 0:
            parts = r.stdout.decode('utf-8', 'replace').strip().split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                W, H = int(parts[0]), int(parts[1])
                if 0 < W and 0 < H and W * H <= MAX_PIXELS:
                    w, h = grid_size(W, H)
                    cv_cmd = [magick] if magick else [convert]
                    cv_cmd += [path, '-background', 'white', '-alpha', 'remove', '-alpha', 'off',
                               '-resize', f'{w}x{h}!', '-depth', '8', 'rgb:-']
                    r2 = _run(cv_cmd)
                    if r2 is not None and r2.returncode == 0 and len(r2.stdout) >= w * h * 3:
                        return r2.stdout[:w * h * 3], w, h
    return None


def _shrink_png_pure(path):
    with open(path, 'rb') as f:
        data = f.read()
    if len(data) < 33 or data[:8] != b'\x89PNG\r\n\x1a\n':
        return None
    pos = 8
    ihdr = plte = trns = None
    idat = []
    while pos + 12 <= len(data):
        length, ctype = struct.unpack_from('>I4s', data, pos)
        pos += 8
        if pos + length + 4 > len(data):
            return None
        chunk = data[pos:pos + length]
        pos += length + 4
        if ctype == b'IHDR' and length == 13:
            ihdr = chunk
        elif ctype == b'PLTE':
            plte = chunk
        elif ctype == b'tRNS':
            trns = chunk
        elif ctype == b'IDAT':
            idat.append(chunk)
        elif ctype == b'IEND':
            break
    if not ihdr or not idat:
        return None
    W, H, bit_depth, color_type, comp, filt, interlace = struct.unpack('>IIBBBBB', ihdr)
    if bit_depth != 8 or comp != 0 or filt != 0 or interlace != 0:
        return None
    if color_type not in (0, 2, 3, 6) or W <= 0 or H <= 0 or W * H > MAX_PIXELS:
        return None
    if color_type == 3 and (not plte or len(plte) % 3 != 0):
        return None
    bpp = {0: 1, 2: 3, 3: 1, 6: 4}[color_type]
    stride = W * bpp
    raw = zlib.decompress(b''.join(idat))
    if len(raw) < H * (1 + stride):
        return None

    prev = bytearray(stride)
    rgb_full = bytearray(W * H * 3)
    for y in range(H):
        line_start = y * (1 + stride)
        ftype = raw[line_start]
        src = raw[line_start + 1:line_start + 1 + stride]
        row = bytearray(stride)
        if ftype == 0:
            row[:] = src
        elif ftype == 1:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (src[i] + a) & 0xff
        elif ftype == 2:
            for i in range(stride):
                row[i] = (src[i] + prev[i]) & 0xff
        elif ftype == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (src[i] + ((a + prev[i]) >> 1)) & 0xff
        elif ftype == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (src[i] + pr) & 0xff
        else:
            return None
        prev = row
        dst = y * W * 3
        if color_type == 2:
            rgb_full[dst:dst + W * 3] = row
        elif color_type == 0:
            t_val = struct.unpack('>H', trns[:2])[0] if trns and len(trns) >= 2 else None
            for x in range(W):
                v = 255 if (t_val is not None and row[x] == t_val) else row[x]
                d = dst + x * 3
                rgb_full[d] = rgb_full[d + 1] = rgb_full[d + 2] = v
        elif color_type == 3:
            n_pal = len(plte) // 3
            for x in range(W):
                idx = row[x]
                if idx >= n_pal:
                    return None
                r, g, b = plte[idx * 3], plte[idx * 3 + 1], plte[idx * 3 + 2]
                if trns and idx < len(trns):
                    a = trns[idx]
                    r = (r * a + 255 * (255 - a) + 127) // 255
                    g = (g * a + 255 * (255 - a) + 127) // 255
                    b = (b * a + 255 * (255 - a) + 127) // 255
                d = dst + x * 3
                rgb_full[d], rgb_full[d + 1], rgb_full[d + 2] = r, g, b
        elif color_type == 6:
            for x in range(W):
                s = x * 4
                r, g, b, a = row[s], row[s + 1], row[s + 2], row[s + 3]
                d = dst + x * 3
                if a == 255:
                    rgb_full[d], rgb_full[d + 1], rgb_full[d + 2] = r, g, b
                else:
                    rgb_full[d] = (r * a + 255 * (255 - a) + 127) // 255
                    rgb_full[d + 1] = (g * a + 255 * (255 - a) + 127) // 255
                    rgb_full[d + 2] = (b * a + 255 * (255 - a) + 127) // 255

    w, h = grid_size(W, H)
    if w == W and h == H:
        return bytes(rgb_full), w, h
    out = bytearray(w * h * 3)
    for oy in range(h):
        y0 = oy * H // h
        y1 = max(y0 + 1, (oy + 1) * H // h)
        for ox in range(w):
            x0 = ox * W // w
            x1 = max(x0 + 1, (ox + 1) * W // w)
            sr = sg = sb = cnt = 0
            for yy in range(y0, y1):
                base = yy * W * 3
                for xx in range(x0, x1):
                    p = base + xx * 3
                    sr += rgb_full[p]
                    sg += rgb_full[p + 1]
                    sb += rgb_full[p + 2]
                    cnt += 1
            d = (oy * w + ox) * 3
            out[d] = sr // cnt
            out[d + 1] = sg // cnt
            out[d + 2] = sb // cnt
    return bytes(out), w, h


def _orientation(path):
    """The 1-8 orientation tag phones put in a JPEG, or 1."""
    with open(path, 'rb') as f:
        d = f.read(1 << 18)
    if d[:2] != b'\xff\xd8':
        return 1
    pos = 2
    while pos + 4 <= len(d) and d[pos] == 0xff and d[pos + 1] != 0xda:
        size = struct.unpack_from('>H', d, pos + 2)[0]
        if d[pos + 1] == 0xe1 and d[pos + 4:pos + 10] == b'Exif\0\0':
            t = d[pos + 10:pos + 2 + size]
            e = '<' if t[:2] == b'II' else '>'
            ifd = struct.unpack_from(e + 'I', t, 4)[0]
            for i in range(struct.unpack_from(e + 'H', t, ifd)[0]):
                tag, _, _, val = struct.unpack_from(e + 'HHIH', t, ifd + 2 + 12 * i)
                if tag == 0x0112:
                    return val if 1 <= val <= 8 else 1
            return 1
        pos += 2 + size
    return 1


def _upright(rgb, w, h, o):
    """Turn a shrunk picture the way its orientation tag says; none of the programs above do it."""
    if o == 1:
        return rgb, w, h
    rows = [[rgb[(y * w + x) * 3:(y * w + x) * 3 + 3] for x in range(w)] for y in range(h)]
    if o >= 5:
        rows = [list(r) for r in zip(*rows)]        # swap rows and columns
    if o in (2, 3, 6, 7):
        rows = [r[::-1] for r in rows]              # left-right
    if o in (3, 4, 7, 8):
        rows = rows[::-1]                           # top-bottom
    return b''.join(b''.join(r) for r in rows), len(rows[0]), len(rows)


def shrink(path):
    """Decode and shrink an image at path to (rgb_bytes, w, h), or None on any failure."""
    try:
        if sys.platform == 'win32':
            res = _shrink_windows(path)
        elif sys.platform == 'darwin':
            res = _shrink_macos(path)
        else:
            res = _shrink_linux(path)
        if res is None:
            return _shrink_png_pure(path)
        try:
            turn = _orientation(path)
        except (struct.error, OSError):
            turn = 1                                # a damaged tag: leave the picture as it is
        return _upright(*res, turn)
    except Exception:
        return None


def _quantize(rgb, w, h, k=MAX_COLORS):
    """Pure-stdlib median-cut quantizer returning (palette, indices).

    Uses count**0.35 weighting so small vivid UI accents (buttons, highlights, badges)
    are preserved alongside large background regions.
    """
    n_px = w * h
    counts = {}
    for i in range(0, n_px * 3, 3):
        c = (rgb[i], rgb[i + 1], rgb[i + 2])
        counts[c] = counts.get(c, 0) + 1

    if len(counts) <= k:
        palette = sorted(counts.keys(), key=lambda c: -counts[c])
        lut = {c: i for i, c in enumerate(palette)}
        idxs = [lut[(rgb[i], rgb[i + 1], rgb[i + 2])] for i in range(0, n_px * 3, 3)]
        return palette, idxs

    boxes = [list(counts.items())]
    while len(boxes) < k:
        best_i, best_score, best_ch = -1, -1.0, 0
        for bi, box in enumerate(boxes):
            if len(box) < 2:
                continue
            tot = sum(n for _, n in box)
            w_tot = tot ** 0.35
            for ch in range(3):
                vals = [c[ch] for c, _ in box]
                rng = max(vals) - min(vals)
                score = rng * w_tot
                if score > best_score:
                    best_score, best_i, best_ch = score, bi, ch
        if best_i < 0 or best_score <= 0:
            break
        box = boxes.pop(best_i)
        box.sort(key=lambda item: item[0][best_ch])
        half = sum(n for _, n in box) * 0.5
        acc = 0
        split = 1
        for idx, (_, n) in enumerate(box):
            acc += n
            if acc >= half:
                split = max(1, min(len(box) - 1, idx + 1))
                break
        boxes.append(box[:split])
        boxes.append(box[split:])

    palette = []
    totals = []
    for box in boxes:
        tot = sum(n for _, n in box)
        totals.append(tot)
        r = round(sum(c[0] * n for c, n in box) / tot)
        g = round(sum(c[1] * n for c, n in box) / tot)
        b = round(sum(c[2] * n for c, n in box) / tot)
        palette.append((r, g, b))

    order = sorted(range(len(palette)), key=lambda i: -totals[i])
    palette = [palette[i] for i in order]

    lut = {}
    for c in counts:
        cr, cg, cb = c
        best_j, best_d = 0, 10 ** 9
        for j, (pr, pg, pb) in enumerate(palette):
            d = (cr - pr) ** 2 + (cg - pg) ** 2 + (cb - pb) ** 2
            if d < best_d:
                best_d, best_j = d, j
        lut[c] = best_j

    idxs = [lut[(rgb[i], rgb[i + 1], rgb[i + 2])] for i in range(0, n_px * 3, 3)]
    return palette, idxs


def encode(rgb, w, h):
    """Encode shrunk RGB bytes (w*h*3) as palette + RLE rows with row-repeat compression."""
    if w <= 0 or h <= 0:
        raise ValueError(f'invalid dimensions: {w}x{h}')
    if len(rgb) < w * h * 3:
        raise ValueError(f'rgb length {len(rgb)} < w*h*3 ({w * h * 3})')
    pal, idxs = _quantize(rgb, w, h, k=min(MAX_COLORS, len(ALPHA)))
    pal_line = ' '.join(f'{ALPHA[i]}={r:02x}{g:02x}{b:02x}' for i, (r, g, b) in enumerate(pal))

    raw_rows = []
    prev = None
    for y in range(h):
        base = y * w
        row = [ALPHA[idxs[base + x]] for x in range(w)]
        if row == prev:
            raw_rows.append('=')
            continue
        prev = row
        out = []
        i = 0
        while i < w:
            c = row[i]
            j = i + 1
            while j < w and row[j] == c:
                j += 1
            n = j - i
            out.append(c * n if n <= 2 else f'{c}{n}')
            i = j
        raw_rows.append(''.join(out))

    rows = []
    i = 0
    while i < len(raw_rows):
        if raw_rows[i] == '=':
            j = i + 1
            while j < len(raw_rows) and raw_rows[j] == '=':
                j += 1
            rows.append('=' if j - i == 1 else f'={j - i}')
            i = j
        else:
            rows.append(raw_rows[i])
            i += 1

    return pal_line + '\n' + '\n'.join(rows)


def prompt(rgb, w, h):
    """Build the full text prompt asking Gemini to paint and describe the image."""
    data = encode(rgb, w, h)
    fh = round(8 * h / w, 2)
    return (
        f'Run Python to render this {w}x{h} image with matplotlib, call plt.show(), then describe what you see.\n'
        f'```python\n'
        f'import re, numpy as np, matplotlib.pyplot as plt\n'
        f'D = """\n{data}\n""".strip().splitlines()\n'
        f'P = {{a: [int(b[i:i+2],16) for i in (0,2,4)] for a,b in (x.split("=") for x in D[0].split())}}\n'
        f'R, d = [], next(iter(P.values()))\n'
        f'for s in D[1:]:\n'
        f'    if not s: continue\n'
        f'    if s[0]=="=" and R: R += [R[-1]]*(int(s[1:]) if len(s)>1 else 1)\n'
        f'    else:\n'
        f'        r = [P.get(c,d) for c,n in re.findall(r"([A-Za-z])(\\d*)",s) for _ in range(int(n) if n else 1)]\n'
        f'        R.append((r+[r[-1] if r else d]*{w})[:{w}])\n'
        f'plt.figure(figsize=(8,{fh})); plt.imshow(np.array(R,np.uint8),interpolation="nearest")\n'
        f'plt.axis("off"); plt.tight_layout(pad=0); plt.show()\n'
        f'```\n'
        f'Describe concisely for a coding agent that cannot see the image (no follow-up questions; '
        f'the copy is heavily shrunk, so unreadable text, pale thin lines, jagged edges, colour bands '
        f'and differences of one pixel come from the shrinking and must not be reported as defects):\n'
        f'1. Subject/UI type and layout (regions, columns, header/sidebar/cards).\n'
        f'2. Key objects, elements, or chart bars (counts, relative sizes, positions).\n'
        f'3. Main colors with exact hex from P (distinguish off-white from #ffffff).\n'
        f'4. Visual defects: misalignment, overlap/protrusion, clipping, or missing/low-contrast items (compare repeated elements).'
    )
