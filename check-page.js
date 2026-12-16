// fuv-gemini page check: node check-page.js CONFIG.json
// CONFIG: {"root": dir served as the site, "pages": [{"path": "/beta/x/", "widths": [390,1280],
//          "actions": [{"upload": ["#file", "/abs/file.dxf"]}, {"click_center": "canvas"}, {"wait": 500}],
//          "probe": "return {ok: true};", "timeout_s": 20}]}   timeout_s: page load and probe, 5..90 (default 20 / 10)
// "look": true measures the picture of any page; big canvases are measured anyway; false turns it off.
// Serves ONLY `root` on 127.0.0.1 (random port), blocks every other request (no network), and prints
// JSON facts per page+width: errors, sideways scroll, clipped text, line counts of small controls,
// hard-to-read text, visible controls. The harness compares them with the same check on the baseline.
const http = require('http'), fs = require('fs'), path = require('path');
const { chromium } = require('playwright');
const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const ROOT = fs.realpathSync(path.resolve(cfg.root));
const TYPES = { '.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.mjs': 'text/javascript',
  '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg',
  '.webp': 'image/webp', '.woff2': 'font/woff2', '.woff': 'font/woff', '.otf': 'font/otf', '.ttf': 'font/ttf',
  '.ico': 'image/x-icon', '.gif': 'image/gif', '.wasm': 'application/wasm', '.webmanifest': 'application/manifest+json' };

const server = http.createServer((req, res) => {
  let p;
  try { p = decodeURIComponent(new URL(req.url, 'http://x').pathname); } catch (e) { res.writeHead(400); return res.end(); }
  let f = path.resolve(ROOT, '.' + p);
  try { if (fs.statSync(f).isDirectory()) f = path.join(f, 'index.html'); } catch (e) {}
  // containment on the REAL path: a symlink inside root must not serve files outside it
  let real; try { real = fs.realpathSync(f); } catch (e) { res.writeHead(404); return res.end(); }
  if (real !== ROOT && !real.startsWith(ROOT + path.sep)) { res.writeHead(403); return res.end(); }
  f = real;
  fs.readFile(f, (err, data) => {
    if (err) { res.writeHead(404); return res.end(); }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(f).toLowerCase()] || 'application/octet-stream' });
    res.end(data);
  });
});

// runs in the page: collect facts
function facts() {
  const key = el => {
    let k = el.tagName.toLowerCase();
    if (el.id) k += '#' + el.id;
    const cls = [...el.classList].slice(0, 3);
    if (cls.length) k += '.' + cls.join('.');
    const t = (el.innerText || el.value || '').trim().replace(/\s+/g, ' ').slice(0, 30);
    return t ? k + ' "' + t + '"' : k;
  };
  const vis = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05;
  };
  const rgba = c => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null;
    const v = m[1].split(/[ ,/]+/).filter(Boolean).map(Number); return [v[0], v[1], v[2], v.length > 3 ? v[3] : 1]; };
  const lum = ([r, g, b]) => { const f = x => { x /= 255; return x <= .03928 ? x / 12.92 : Math.pow((x + .055) / 1.055, 2.4); };
    return .2126 * f(r) + .7152 * f(g) + .0722 * f(b); };
  // effective background: blend ancestor background-colors until opaque; null if an image/gradient is in the way
  const bgOf = el => {
    let layers = [];
    for (let e = el; e; e = e.parentElement) {
      const s = getComputedStyle(e);
      const c = rgba(s.backgroundColor);
      if (s.backgroundImage && s.backgroundImage !== 'none') {
        if (/url\(/.test(s.backgroundImage)) return null;  // a picture: can't know the colour under the text
        // gradient: use the average of its colour stops as one layer (approximate)
        const stops = (s.backgroundImage.match(/rgba?\([^)]+\)/g) || []).map(rgba).filter(Boolean);
        if (stops.length) {
          const avg = [0, 1, 2, 3].map(i => stops.reduce((t, v) => t + v[i], 0) / stops.length);
          if (avg[3] > 0) layers.push(avg);
          if (avg[3] >= 0.99) break;
        }
      }
      if (c && c[3] > 0) { layers.push(c); if (c[3] >= 0.99) break; }
    }
    let out = [255, 255, 255];  // nothing opaque found: assume the page canvas; skip if unsure
    if (!layers.length || layers[layers.length - 1][3] < 0.99) {
      // nothing opaque up to <html>: the browser canvas shows, white unless the page asks for dark
      if (/dark/.test(getComputedStyle(document.documentElement).colorScheme)) return null;
    }
    for (let i = layers.length - 1; i >= 0; i--) { const [r, g, b, a] = layers[i];
      out = [r * a + out[0] * (1 - a), g * a + out[1] * (1 - a), b * a + out[2] * (1 - a)]; }
    return out;
  };
  const doc = document.documentElement;
  const res = { overflow: doc.scrollWidth > doc.clientWidth + 1 ? doc.scrollWidth : 0,
    clipped: [], lines: {}, low: [], visible: [] };
  const all = [...document.querySelectorAll('body *')].filter(el => !el.closest('.tb, #tb, [data-topbar]'));
  for (const el of all) {
    if (!vis(el)) continue;
    const own = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    const s = getComputedStyle(el);
    if (el.matches('button, a, input, select, textarea, label, canvas, [role=button], summary')) res.visible.push(key(el));
    if (!own) continue;
    if ((s.overflowX !== 'visible' || s.textOverflow === 'ellipsis') && el.scrollWidth > el.clientWidth + 1)
      res.clipped.push(key(el) + ` (shows ${el.clientWidth} of ${el.scrollWidth}px)`);
    if (el.matches('button, .btn, [class*=badge], [class*=chip], [class*=state], [class*=pill], label, th, summary')) {
      const lh = parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.25;
      res.lines[key(el)] = Math.max(1, Math.round((el.getBoundingClientRect().height - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom)) / lh));
    }
    const c = rgba(s.color); if (!c) continue;
    if (c[3] < 0.58) { res.low.push(key(el) + ` (text alpha ${c[3]})`); continue; }
    const bg = bgOf(el); if (!bg) continue;
    const fg = [c[0] * c[3] + bg[0] * (1 - c[3]), c[1] * c[3] + bg[1] * (1 - c[3]), c[2] * c[3] + bg[2] * (1 - c[3])];
    const L1 = lum(fg), L2 = lum(bg), ratio = (Math.max(L1, L2) + .05) / (Math.min(L1, L2) + .05);
    if (ratio < 3) res.low.push(key(el) + ` (contrast ${ratio.toFixed(2)}:1, ${s.color} on rgb(${bg.map(Math.round)}))`);
  }
  res.clipped = res.clipped.slice(0, 40); res.low = res.low.slice(0, 60); res.visible = res.visible.slice(0, 300);
  return res;
}

// What the page LOOKS like, as numbers, for a model that can't see images. Runs in a blank page, on two
// screenshots taken a second apart. Facts only: none of these ever fails a check.
async function measure([one, two]) {
  const load = async src => { const i = new Image(); i.src = src; await i.decode();
    const c = document.createElement('canvas'); c.width = i.width; c.height = i.height;
    const x = c.getContext('2d', { willReadFrequently: true }); x.drawImage(i, 0, 0);
    return { w: i.width, h: i.height, d: x.getImageData(0, 0, i.width, i.height).data }; };
  const A = await load(one), B = await load(two), { w, h, d } = A;
  const lum = i => .299 * d[i] + .587 * d[i + 1] + .114 * d[i + 2];
  // edges: distance over which each strong light/dark change happens (10% to 90% of the change)
  const widths = [];
  const scan = (n, at) => { let s = 0;
    const L = Array.from({ length: n }, (_, k) => lum(at(k)));
    while (s < n - 1) {
      const dir = Math.sign(L[s + 1] - L[s]); if (!dir) { s++; continue; }
      let e = s + 1, flat = 0;
      while (e < n - 1) { const q = (L[e + 1] - L[e]) * dir; if (q < -1 || (q <= 0 && ++flat > 3)) break; if (q > 0) flat = 0; e++; }
      const total = Math.abs(L[e] - L[s]);
      if (total > 50) { let a = s, b = e;
        while (Math.abs(L[a] - L[s]) < total * .1) a++;
        while (Math.abs(L[e] - L[b]) < total * .1) b--;
        widths.push(Math.max(1, b - a + 1)); }
      s = e;
    } };
  for (let y = 4; y < h; y += 8) scan(w, k => (y * w + k) * 4);
  for (let x = 4; x < w; x += 8) scan(h, k => (k * w + x) * 4);
  widths.sort((a, b) => a - b);
  const pct = q => widths.length ? widths[Math.floor((widths.length - 1) * q)] : null;
  // colours: the main ones, merged when close
  const bins = new Map(); let n = 0;
  for (let i = 0; i < d.length; i += 4 * 7) { n++;
    const k = (d[i] >> 4) << 8 | (d[i + 1] >> 4) << 4 | d[i + 2] >> 4, b = bins.get(k) || [0, 0, 0, 0];
    b[0]++; b[1] += d[i]; b[2] += d[i + 1]; b[3] += d[i + 2]; bins.set(k, b); }
  const cols = [];
  for (const b of [...bins.values()].sort((a, b) => b[0] - a[0])) {
    const c = [b[1] / b[0], b[2] / b[0], b[3] / b[0]];
    const near = cols.find(o => Math.hypot(o.c[0] - c[0], o.c[1] - c[1], o.c[2] - c[2]) < 48);
    if (near) near.n += b[0]; else if (cols.length < 6) cols.push({ c, n: b[0] });
  }
  cols.sort((a, b) => b.n - a.n); const main = cols.filter(o => o.n / n >= .01).slice(0, 6);
  // map + empty tiles: an empty tile has no visible variation
  const gx = w < 600 ? 12 : 24, gy = Math.max(4, Math.min(20, Math.round(gx * h / w / 2)));
  const map = []; let empty = 0, rim = 0, rimEmpty = 0;
  for (let r = 0; r < gy; r++) { let row = '';
    for (let q = 0; q < gx; q++) { const votes = main.map(() => 0); let lo = 255, hi = 0;
      for (let y = Math.floor(r * h / gy); y < Math.floor((r + 1) * h / gy); y += 3)
        for (let x = Math.floor(q * w / gx); x < Math.floor((q + 1) * w / gx); x += 3) {
          const i = (y * w + x) * 4, l = lum(i); lo = Math.min(lo, l); hi = Math.max(hi, l);
          let best = 0, bd = 1e9; main.forEach((o, m) => { const z = Math.hypot(o.c[0] - d[i], o.c[1] - d[i + 1], o.c[2] - d[i + 2]); if (z < bd) { bd = z; best = m; } });
          votes[best]++; }
      const flat = hi - lo < 14, edge = r === 0 || q === 0 || r === gy - 1 || q === gx - 1;
      if (flat) empty++; if (edge) { rim++; if (flat) rimEmpty++; }
      row += String.fromCharCode((flat ? 97 : 65) + votes.indexOf(Math.max(...votes))); }
    map.push(row); }
  let moved = 0, m = 0;
  if (A.w === B.w && A.h === B.h) for (let i = 0; i < d.length; i += 4 * 7) { m++;
    if (Math.max(Math.abs(d[i] - B.d[i]), Math.abs(d[i + 1] - B.d[i + 1]), Math.abs(d[i + 2] - B.d[i + 2])) > 16) moved++; }
  const hex = c => '#' + c.map(v => Math.round(v).toString(16).padStart(2, '0')).join('');
  return { w, h, edges: widths.length, edge_px: pct(.5), edge_px_soft: pct(.9),
    empty: Math.round(100 * empty / (gx * gy)), rim_empty: Math.round(100 * rimEmpty / rim),
    colours: main.map((o, k) => [String.fromCharCode(65 + k), hex(o.c), Math.round(100 * o.n / n)]),
    map, moved: m ? Math.round(1000 * moved / m) / 10 : null };
}

async function look(ctx, page, force) {
  // the biggest canvas if it is a real part of the page, else (only when asked) the whole window
  const box = await page.evaluate(() => { let best = null;
    for (const c of document.querySelectorAll('canvas')) { const r = c.getBoundingClientRect();
      const x = Math.max(0, r.left), y = Math.max(0, r.top), width = Math.min(innerWidth, r.right) - x, height = Math.min(innerHeight, r.bottom) - y;
      if (width > 40 && height > 40 && width * height > innerWidth * innerHeight * .2 && (!best || width * height > best.width * best.height)) best = { x, y, width, height }; }
    return best; });
  if (!box && !force) return null;
  const shot = async () => 'data:image/png;base64,' + (await page.screenshot({ ...(box ? { clip: box } : {}), scale: 'css', timeout: 15000 })).toString('base64');
  await page.waitForTimeout(1500); const one = await shot();
  await page.waitForTimeout(1000); const two = await shot();
  const blank = await ctx.newPage();
  try { return { of: box ? 'canvas' : 'window', ...await blank.evaluate(measure, [one, two]) }; } finally { await blank.close(); }
}

(async () => {
  // a random port, but not one Chrome refuses to open (ERR_UNSAFE_PORT)
  const UNSAFE = new Set([1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080]);
  for (;;) {
    await new Promise(r => server.listen(0, '127.0.0.1', r));
    if (!UNSAFE.has(server.address().port)) break;
    await new Promise(r => server.close(r));
  }
  const base = 'http://127.0.0.1:' + server.address().port;
  // network off beyond ctx.route (which misses WebSocket and WebRTC): dead proxy, no DNS, no UDP
  const browser = await chromium.launch({ args: ['--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=<-loopback>;127.0.0.1',
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
    // software WebGL, so WebGL/WebGPU apps (CAD, 3D viewers) can start headless
    '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
  const out = [];
  for (const pg of cfg.pages) {
    for (const w of pg.widths || [390, 1280]) {
      const ctx = await browser.newContext({ viewport: { width: w, height: 860 } });
      await ctx.route('**/*', r => r.request().url().startsWith(base + '/') ? r.continue() : r.abort());
      const page = await ctx.newPage();
      const errors = [];
      page.on('pageerror', e => errors.push('js: ' + String(e.message || e).slice(0, 200)));
      page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text().slice(0, 200)); });
      page.on('requestfailed', q => { if (q.url().startsWith(base)) errors.push('load failed: ' + q.url().slice(base.length)); });
      page.on('response', q => { if (q.status() >= 400) errors.push('HTTP ' + q.status() + ': ' + q.url().slice(base.length)); });
      let f;
      try {
        const lim = Math.min(90, Math.max(5, Number(pg.timeout_s) || 0));
        await page.goto(base + pg.path, { waitUntil: 'load', timeout: (pg.timeout_s ? lim : 20) * 1000 });
        await page.waitForTimeout(600);
        for (const a of pg.actions || []) {
          if (a.upload) await page.setInputFiles(a.upload[0], a.upload[1]);
          if (a.click_center) { const bb = await (await page.$(a.click_center))?.boundingBox();
            if (bb) await page.mouse.click(bb.x + bb.width / 2, bb.y + bb.height / 2); }
          if (a.click) await page.click(a.click, { timeout: 3000 });
          await page.waitForTimeout(a.wait || 500);
        }
        f = await page.evaluate(facts);
        if (pg.look !== false) {   // before the probe: a probe may press Clear
          try { const l = await look(ctx, page, pg.look === true); if (l) f.look = l; }
          catch (e) { f.look = { error: String(e.message || e).slice(0, 150) }; }
        }
        if (pg.probe) {
          let tid;
          try {
            const ev = page.evaluate('(async () => {' + pg.probe + '\n})()');
            ev.catch(() => {});
            const r = await Promise.race([
              ev,
              new Promise((_, rej) => { const ps = pg.timeout_s ? lim : 10;
                tid = setTimeout(() => rej(new Error('probe timed out after ' + ps + 's')), ps * 1000); })
            ]);
            if (r && typeof r === 'object' && !Array.isArray(r) && typeof r.ok === 'boolean') {
              f.probe = { ok: r.ok, value: JSON.stringify(r).slice(0, 500) };
            } else {
              f.probe = { ok: false, error: ('probe must return {ok: boolean}, got ' + JSON.stringify(r)).slice(0, 200) };
            }
          } catch (e) {
            f.probe = { ok: false, error: String(e && e.message || e).slice(0, 200) };
          } finally { clearTimeout(tid); }
        }
      } catch (e) { f = { fatal: String(e.message || e).slice(0, 300) }; }
      out.push({ name: pg.name, path: pg.path, width: w, errors: [...new Set(errors)].slice(0, 20), ...f });
      await ctx.close();
    }
  }
  await browser.close(); server.close();
  process.stdout.write(JSON.stringify(out));
})().catch(e => { console.error(String(e)); process.exit(2); });
