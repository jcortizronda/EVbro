/* EVbro — The picture of «Tu mes» or «Tu año» before it leaves the phone: the window shows it as it will be sent, with a switch
 * for each part that can be left out (the spending starts off: people share what they saved more readily than what they spent).
 * Each part's choice is kept on the phone for the next time. Who calls it gives the parts and a function that draws the picture
 * with the chosen ones (features/month-review.js, features/year-review.js); this file only shows it, saves it and shares it.
 * (Classic script: shares the global scope; see the load order in templates/index.html.) */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const KEY = (scope, part) => `evbro_share_${scope}_${part}`;
  let current = null;              // { scope, title, fileName, parts, draw, chosen }

  function remembered(scope, part, fallback) {
    try {
      const v = localStorage.getItem(KEY(scope, part));
      return v === null ? fallback : v === '1';
    } catch (e) { return fallback; }
  }

  function keep(scope, part, on) {
    try { localStorage.setItem(KEY(scope, part), on ? '1' : '0'); } catch (e) { /* not kept: the default comes back */ }
  }

  function canvas() { return current.draw(current.chosen); }

  function preview() {
    byId('reviewSharePreview').src = canvas().toDataURL('image/png');
  }

  function renderOptions() {
    byId('reviewShareOptions').innerHTML = current.parts.map((p, i) => `<label class="rs-option" for="rsOpt${i}"><span>${esc(p.label)}</span>`
      + `<span class="ios-switch"><input type="checkbox" id="rsOpt${i}" data-part="${esc(p.key)}"${current.chosen[p.key] ? ' checked' : ''}>`
      + '<span class="ios-slider"></span></span></label>').join('');
    byId('reviewShareOptionsTitle').hidden = !current.parts.length;
  }

  /* parts: [{ key, label, on }] (on: what it starts with the first time) */
  function open({ scope, title, fileName, parts, draw }) {
    const chosen = {};
    parts.forEach((p) => { chosen[p.key] = remembered(scope, p.key, p.on !== false); });
    current = { scope, title, fileName, parts, draw, chosen };
    byId('reviewShareTitle').textContent = title;
    byId('reviewShareBtn').hidden = !(navigator.canShare && navigator.share);
    renderOptions();
    preview();
    byId('reviewShareModal').classList.add('open');
  }

  function close() { byId('reviewShareModal').classList.remove('open'); }

  function blob() { return new Promise((resolve) => canvas().toBlob(resolve, 'image/png')); }

  async function save() {
    if (!current) return;
    const b = await blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(b); a.download = current.fileName;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  }

  async function share() {
    if (!current) return;
    const file = new File([await blob()], current.fileName, { type: 'image/png' });
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      try { await navigator.share({ files: [file], title: current.title }); } catch (e) { /* closed by the user */ }
    } else {
      save();
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    byId('reviewShareOptions')?.addEventListener('change', (e) => {
      const box = e.target.closest('input[data-part]');
      if (!box || !current) return;
      current.chosen[box.dataset.part] = box.checked;
      keep(current.scope, box.dataset.part, box.checked);
      preview();
    });
  });

  // ───────────── drawing helpers shared by both pictures (1080 × 1350, always dark: it is seen outside the app) ─────────────
  const INK = '#ffffff', SOFT = '#c9cfdb', MUTED = '#9aa3b5', FAINT = '#2c2c2e';
  const EV = '#30d158', FUEL = '#ff9f0a', NEUTRAL = '#636366';
  const font = (size, weight = 700) => `${weight} ${size}px system-ui, sans-serif`;

  function page(W = 1080, H = 1350) {
    const c = document.createElement('canvas');
    c.width = W; c.height = H;
    const g = c.getContext('2d');
    // EVbro's colours, as the cards in the app (month-review.css): night navy, a blue glow at the top and a violet one at the foot
    g.fillStyle = '#0b1020'; g.fillRect(0, 0, W, H);
    [[0, 0, W * 1.05, 'rgba(31, 79, 224, 0.75)'], [W, H, W * 0.85, 'rgba(122, 61, 240, 0.5)']].forEach(([x, y, r, colour]) => {
      const glow = g.createRadialGradient(x, y, 0, x, y, r);
      glow.addColorStop(0, colour); glow.addColorStop(1, 'rgba(11, 16, 32, 0)');
      g.fillStyle = glow; g.fillRect(0, 0, W, H);
    });
    return { c, g, W, H };
  }

  /* The picture's one-series colour: EVbro's cyan, whatever accent the person chose for the app (it reads on the navy) */
  function accent() {
    return '#35d6f0';
  }

  /* A ring split in electric (green) and petrol (orange), the share written in the middle */
  function ring(g, cx, cy, r, pct, label) {
    const ev = Math.max(0, Math.min(1, pct / 100));
    g.save();
    g.lineWidth = r * 0.3; g.lineCap = 'round';
    if (ev < 1) { g.strokeStyle = FUEL; g.beginPath(); g.arc(cx, cy, r, -Math.PI / 2 + 2 * Math.PI * ev + 0.09, 1.5 * Math.PI - 0.09); g.stroke(); }
    if (ev > 0) { g.strokeStyle = EV; g.beginPath(); g.arc(cx, cy, r, -Math.PI / 2 + 0.04, -Math.PI / 2 + 2 * Math.PI * ev - (ev < 1 ? 0.04 : 0)); g.stroke(); }
    g.textAlign = 'center';
    g.fillStyle = INK; g.font = font(r * 0.48, 800); g.fillText(`${Math.round(pct)} %`, cx, cy + r * 0.12);
    g.fillStyle = MUTED; g.font = font(r * 0.22, 600); g.fillText(label, cx, cy + r * 0.45);
    g.restore();
  }

  /* Bars from the bottom line `y`: each value split in [electric, petrol, unknown] (or one colour) */
  function bars(g, x, y, w, h, values, colour) {
    const n = values.length, step = w / n, bw = Math.max(2, step * 0.72);
    const max = Math.max(1, ...values.map((v) => (Array.isArray(v) ? v.reduce((a, b) => a + b, 0) : v)));
    values.forEach((v, i) => {
      const parts = Array.isArray(v) ? v : [v];
      const total = parts.reduce((a, b) => a + b, 0);
      const bx = x + i * step + (step - bw) / 2;
      if (!total) { g.fillStyle = FAINT; g.fillRect(bx, y - 4, bw, 4); return; }
      let top = y;
      parts.forEach((p, k) => {
        if (!p) return;
        const ph = p / max * h;
        const gap = top !== y ? 3 : 0;              // a thin cut between two parts of one bar
        g.fillStyle = Array.isArray(v) ? [EV, FUEL, NEUTRAL][k] : colour;
        g.fillRect(bx, top - ph, bw, Math.max(1, ph - gap));
        top -= ph;
      });
    });
  }

  /* Figures in rows of three: [[big, label, colour?]] from the line `y`; returns where the next block may start */
  function figures(g, x, y, cells) {
    cells.forEach(([big, label, colour], i) => {
      const cx = x + (i % 3) * 320, cy = y + Math.floor(i / 3) * 150;
      g.fillStyle = colour || INK; g.font = font(big.length > 8 ? 52 : 64, 800); g.fillText(big, cx, cy);
      g.fillStyle = MUTED; g.font = font(30, 600); g.fillText(label, cx, cy + 44);
    });
    return y + Math.ceil(cells.length / 3) * 150;
  }

  function signature(g, W, H) {
    g.fillStyle = accent(); g.font = font(44, 800); g.textAlign = 'left'; g.fillText('EVbro', 80, H - 80);
    g.fillStyle = '#6e7687'; g.font = font(28, 600); g.textAlign = 'right'; g.fillText('evbro.app', W - 80, H - 80);
    g.textAlign = 'left';
  }

  window.ReviewShare = { open, close, save, share };
  window.ReviewPicture = { page, accent, ring, bars, figures, signature, font, INK, SOFT, MUTED, EV, FUEL, NEUTRAL };
})();
