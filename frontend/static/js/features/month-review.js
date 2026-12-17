/* EVbro — «Tu mes» (Estadísticas; a notice on Inicio in the first week of the next month): the car's month in cards with charts
 * (a calendar of the km of each day, electric against petrol, the spending and the saving, the consumption against the month
 * before, when it charged, the record and the weeks) and a picture to share, chosen part by part in features/review-share.js.
 * The figures come from GET /api/vehicles/{vin}/month-review (services/month_review.py): only figures, never a place.
 * Chart colours are the chart tokens (tokens.css, --chart-*): electric, petrol and «no data»; the accent only draws one-series
 * charts (the calendar, the weeks). (Classic script: shares the global scope; see the load order in templates/index.html.) */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const locale = () => (window.I18n && I18n.locale) || document.documentElement.lang || undefined;
  const num = (v, d = 0) => (typeof fmtNum === 'function' ? fmtNum(v, d, '0') : String(v));
  const money = (v) => (typeof fmtMoney === 'function' ? fmtMoney(v) : `${v} €`);
  const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
  const monthName = (y, m) => new Date(y, m - 1, 15).toLocaleDateString(locale(), { month: 'long' });
  const monthYear = (y, m) => cap(new Date(y, m - 1, 15).toLocaleDateString(locale(), { month: 'long', year: 'numeric' }));
  const dayName = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString(locale(), { day: 'numeric', month: 'long' });
  const many = (n, one, other) => (Math.round(Number(n)) === 1 ? one : other);
  const has = (v) => v !== null && v !== undefined;
  const SEEN_KEY = (y, m) => `evbro_month_seen_${y}-${m}`;
  const BANNER_DAYS = 7;
  let data = null;
  let vin = null;
  let banner = null;               // { year, month } of the notice on Inicio
  let checked = '';

  async function fetchMonth(carVin, y, m) {
    const q = y && m ? `?year=${Number(y)}&month=${Number(m)}` : '';
    const res = await fetch(`/api/vehicles/${carVin}/month-review${q}`);
    if (!res.ok) throw new Error(String(res.status));
    return res.json();
  }

  // ───────────────────────── charts (inline SVG, coloured by CSS classes) ─────────────────────────
  function calendar(d) {
    // Monday first; each day's strength grows with its km (square root, so a long trip does not flatten the rest)
    const first = (new Date(d.year, d.month - 1, 1).getDay() + 6) % 7;
    const max = Math.max(1, ...d.per_day.map((x) => x.km));
    const cell = 40, gap = 6, rows = Math.ceil((first + d.days_in_month) / 7);
    const heads = [0, 1, 2, 3, 4, 5, 6].map((i) => new Date(2026, 10, 2 + i).toLocaleDateString(locale(), { weekday: 'narrow' }));
    let s = `<svg class="mr-chart" viewBox="0 0 ${7 * (cell + gap) - gap} ${rows * (cell + gap) + 18}" role="img" aria-label="${esc(t('Kilómetros de cada día'))}">`;
    heads.forEach((h, i) => { s += `<text class="mr-axis" x="${i * (cell + gap) + cell / 2}" y="11" text-anchor="middle">${esc(h)}</text>`; });
    d.per_day.forEach((x, i) => {
      const p = first + i, cx = (p % 7) * (cell + gap), cy = Math.floor(p / 7) * (cell + gap) + 18;
      const strength = x.km >= 1 ? 0.25 + 0.75 * Math.sqrt(x.km / max) : 0;
      const top = d.top_day && d.top_day.day === x.day;
      s += `<rect class="${x.km >= 1 ? 'mr-cal-on' : 'mr-cal-off'}${top ? ' mr-cal-top' : ''}" x="${cx}" y="${cy}" width="${cell}" height="${cell}" rx="9"`
        + (x.km >= 1 ? ` fill-opacity="${strength.toFixed(2)}"` : '') + `><title>${esc(t('Día {p0}: {p1} km', { p0: x.day, p1: num(x.km) }))}</title></rect>`;
      s += `<text class="${strength > 0.6 ? 'mr-cal-num-strong' : 'mr-cal-num'}" x="${cx + cell / 2}" y="${cy + cell / 2 + 5}" text-anchor="middle">${x.day}</text>`;
    });
    return `${s}</svg>`;
  }

  function dailyBars(d, electric) {
    const W = 346, H = 110, n = d.per_day.length, step = W / n, bw = Math.max(3, step - 3);
    const max = Math.max(1, ...d.per_day.map((x) => x.km));
    let s = `<svg class="mr-chart" viewBox="0 0 ${W} ${H + 18}" role="img" aria-label="${esc(t('Kilómetros de cada día'))}">`;
    d.per_day.forEach((x, i) => {
      const bx = i * step;
      if (x.km < 1) { s += `<rect class="mr-empty" x="${bx}" y="${H - 2}" width="${bw}" height="2" rx="1"/>`; return; }
      const ev = electric ? x.km : Math.min(x.ev_km, x.km);
      const fuel = electric ? 0 : Math.max(0, Math.min(x.known_km, x.km) - ev);
      const unknown = Math.max(0, x.km - ev - fuel);
      let top = H;
      [[ev, 'mr-ev'], [fuel, 'mr-fuel'], [unknown, 'mr-unknown']].forEach(([v, cls]) => {
        if (v <= 0) return;
        const h = v / max * H, gap = top < H ? 2 : 0;
        s += `<rect class="${cls}" x="${bx}" y="${(top - h).toFixed(1)}" width="${bw}" height="${Math.max(1, h - gap).toFixed(1)}" rx="1.5"/>`;
        top -= h;
      });
      s += `<rect class="mr-hit" x="${bx}" y="0" width="${step}" height="${H}"><title>${esc(t('Día {p0}: {p1} km', { p0: x.day, p1: num(x.km) }))}</title></rect>`;
    });
    [1, 8, 15, 22, 29].filter((day) => day <= n).forEach((day) => {
      s += `<text class="mr-axis" x="${((day - 1) * step + bw / 2).toFixed(1)}" y="${H + 15}" text-anchor="middle">${day}</text>`;
    });
    return `${s}</svg>`;
  }

  function donut(pct) {
    const r = 70, w = 20, C = 2 * Math.PI * r, ev = Math.max(0, Math.min(1, pct / 100)), gap = ev > 0 && ev < 1 ? 5 : 0;
    return `<svg class="mr-donut" viewBox="0 0 180 180" role="img" aria-label="${esc(t('{p0} % en eléctrico', { p0: num(pct) }))}">`
      + (ev < 1 ? `<circle class="mr-ring-fuel" cx="90" cy="90" r="${r}" stroke-width="${w}" stroke-dasharray="${Math.max(0, C * (1 - ev) - gap)} ${C}" transform="rotate(${-90 + 360 * ev} 90 90)"/>` : '')
      + (ev > 0 ? `<circle class="mr-ring-ev" cx="90" cy="90" r="${r}" stroke-width="${w}" stroke-dasharray="${Math.max(0, C * ev - gap)} ${C}" transform="rotate(-90 90 90)"/>` : '')
      + `<text class="mr-donut-big" x="90" y="96" text-anchor="middle">${esc(num(pct))} %</text>`
      + `<text class="mr-donut-small" x="90" y="120" text-anchor="middle">${esc(t('eléctrico'))}</text></svg>`;
  }

  // Widths go in SVG attributes: the page's Content-Security-Policy refuses inline `style` in markup
  function splitBar(a, b) {
    const total = a + b, W = 346, gap = 4;
    if (total <= 0) return '';
    const wa = a > 0 && b > 0 ? Math.max(6, (W - gap) * a / total) : (a > 0 ? W : 0);
    return `<svg class="mr-chart" viewBox="0 0 ${W} 24" role="img" aria-label="${esc(t('Electricidad {p0} · gasolina {p1}', { p0: money(a), p1: money(b) }))}">`
      + (a > 0 ? `<rect class="mr-ev" x="0" y="0" width="${wa.toFixed(1)}" height="24" rx="8"/>` : '')
      + (b > 0 ? `<rect class="mr-fuel" x="${a > 0 ? (wa + gap).toFixed(1) : 0}" y="0" width="${(a > 0 ? W - wa - gap : W).toFixed(1)}" height="24" rx="8"/>` : '')
      + '</svg>';
  }

  function track(value, max, cls) {
    return `<svg class="mr-cmp-track" viewBox="0 0 100 14" preserveAspectRatio="none" aria-hidden="true">`
      + `<rect class="${cls}" x="0" y="0" width="${Math.max(3, value / max * 100).toFixed(1)}" height="14" rx="4"/></svg>`;
  }

  function compare(label, now, prev, unit, prevName) {
    if (!has(now)) return '';
    const max = Math.max(now, prev || 0) || 1;
    let s = `<div class="mr-h">${esc(label)}</div><div class="mr-cmp"><span>${esc(t('Este mes'))}</span>`
      + `${track(now, max, 'mr-acc')}<b>${esc(num(now, 1))} ${esc(unit)}</b>`;
    if (has(prev)) {
      s += `<span>${esc(prevName)}</span>${track(prev, max, 'mr-unknown')}<b class="mr-muted">${esc(num(prev, 1))}</b>`;
    }
    s += '</div>';
    if (has(prev) && Math.abs(now - prev) >= 0.05) {
      const better = now < prev;
      s += `<span class="mr-delta ${better ? 'is-good' : 'is-bad'}">${better ? '▼' : '▲'} ${esc(better
        ? t('{p0} {p1} menos', { p0: num(Math.abs(now - prev), 1), p1: unit }) : t('{p0} {p1} más', { p0: num(Math.abs(now - prev), 1), p1: unit }))}</span>`;
    }
    return s;
  }

  function hoursChart(hours) {
    const W = 346, H = 64, step = W / 24, bw = step - 3, max = Math.max(1, ...hours);
    let s = `<svg class="mr-chart" viewBox="0 0 ${W} ${H + 18}" role="img" aria-label="${esc(t('Hora a la que empezó cada carga'))}">`;
    hours.forEach((v, i) => {
      const h = v ? v / max * H : 2;
      s += `<rect class="${v ? 'mr-ev' : 'mr-empty'}" x="${(i * step).toFixed(1)}" y="${(H - h).toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="1.5">`
        + (v ? `<title>${esc(t('{p0} h: {p1}', { p0: i, p1: many(v, t('1 carga'), t('{p0} cargas', { p0: v })) }))}</title>` : '') + '</rect>';
    });
    [0, 6, 12, 18].forEach((h) => { s += `<text class="mr-axis" x="${(h * step + bw / 2).toFixed(1)}" y="${H + 15}" text-anchor="middle">${h} h</text>`; });
    return `${s}</svg>`;
  }

  function weeksChart(weeks) {
    const W = 346, H = 110, n = weeks.length, step = W / n, bw = Math.min(62, step - 14), max = Math.max(1, ...weeks.map((w) => w.km));
    const best = Math.max(...weeks.map((w) => w.km));
    let s = `<svg class="mr-chart" viewBox="0 -18 ${W} ${H + 40}" role="img" aria-label="${esc(t('Kilómetros de cada semana'))}">`;
    weeks.forEach((w, i) => {
      const x = i * step + (step - bw) / 2, h = w.km ? Math.max(4, w.km / max * H) : 2;
      s += `<rect class="${w.km && w.km === best ? 'mr-acc' : 'mr-week'}" x="${x.toFixed(1)}" y="${(H - h).toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="7"/>`;
      if (w.km) s += `<text class="mr-bar-val" x="${(x + bw / 2).toFixed(1)}" y="${(H - h - 6).toFixed(1)}" text-anchor="middle">${esc(num(w.km))}</text>`;
      s += `<text class="mr-axis" x="${(x + bw / 2).toFixed(1)}" y="${H + 16}" text-anchor="middle">${w.from}–${w.to}</text>`;
    });
    return `${s}</svg>`;
  }

  // «Tu año» draws with the same pieces (features/year-review.js, which loads first and calls them when it opens)
  window.ReviewCharts = { donut, splitBar };

  // ───────────────────────── the cards ─────────────────────────
  function card(kick, body, tone) {
    return `<section class="year-slide mr-slide${tone ? ` mr-tone-${tone}` : ''}"><div class="mr-kick">${esc(kick)}</div>${body}</section>`;
  }

  function slides(d) {
    const electric = carIsElectric();
    const out = [];
    const prevName = d.previous ? cap(monthName(d.previous.year, d.previous.month)) : '';
    const head = `<div class="mr-big">${esc(cap(monthName(d.year, d.month)))}</div>`;
    if (d.empty) {
      out.push(card(t('Tu mes con {p0}', { p0: d.car }), `${head}<p>${esc(electric ? t('Este mes no hay viajes ni cargas.') : t('Este mes no hay viajes, cargas ni repostajes.'))}</p>`));
      return out;
    }
    out.push(card(t('Tu mes con {p0}', { p0: d.car }), `${head}
      <div class="mr-row"><b>${esc(num(d.km))} km</b><span>${esc(many(d.drives, t('1 viaje'), t('{p0} viajes', { p0: num(d.drives) })))}`
      + ` · ${esc(t('{p0} h al volante', { p0: num(d.hours) }))}</span></div>`
      + (d.since ? `<p class="mr-small">${esc(t('Desde el {p0}, cuando EVbro empezó a contar.', { p0: dayName(d.since) }))}</p>` : '')
      + `<div class="mr-h">${esc(t('Cada día que lo moviste'))}</div>${calendar(d)}`
      + (d.top_day ? `<p class="mr-small">${esc(t('Con borde, el día de más kilómetros: el {p0}, con {p1} km.', { p0: d.top_day.day, p1: num(d.top_day.km) }))}</p>` : '')));

    if (!electric && has(d.ev_pct)) {
      const pp = d.previous && has(d.previous.ev_pct) ? d.ev_pct - d.previous.ev_pct : null;
      out.push(card(t('Eléctrico o gasolina'), `<div class="mr-donut-row">${donut(d.ev_pct)}<div>`
        + `<div class="mr-mid">${esc(num(d.ev_km))} <small>km</small></div><p>${esc(t('sin gastar gasolina'))}</p>`
        + (pp !== null && Math.abs(pp) >= 1 ? `<span class="mr-delta ${pp > 0 ? 'is-good' : 'is-bad'}">${pp > 0 ? '▲' : '▼'} ${esc(pp > 0
          ? t('{p0} puntos más que en {p1}', { p0: num(Math.abs(pp)), p1: monthName(d.previous.year, d.previous.month) })
          : t('{p0} puntos menos que en {p1}', { p0: num(Math.abs(pp)), p1: monthName(d.previous.year, d.previous.month) }))}</span>` : '')
        + `</div></div><div class="mr-h">${esc(t('Kilómetros de cada día'))}</div>${dailyBars(d, false)}`
        + `<div class="mr-legend"><span><i class="mr-ev"></i>${esc(t('Eléctrico'))}</span><span><i class="mr-fuel"></i>${esc(t('Gasolina'))}</span>`
        + (d.per_day.some((x) => x.km - x.known_km >= 1) ? `<span><i class="mr-unknown"></i>${esc(t('Sin ese dato'))}</span>` : '') + '</div>', 'ev'));
    } else {
      out.push(card(t('Kilómetros de cada día'), `${dailyBars(d, true)}<p>${esc(many(d.days_driven,
        t('1 día con el coche en marcha'), t('{p0} días con el coche en marcha', { p0: num(d.days_driven) })))}</p>`, 'ev'));
    }

    if (d.energy_cost > 0 || d.saving) {
      const el = d.charges.cost || 0, fuel = electric ? 0 : (d.refuels.cost || 0);
      out.push(card(t('Lo que te ha costado'), `<div class="mr-big">${esc(money(d.energy_cost))}</div>`
        + (has(d.cost_per_100km) ? `<p>${esc(t('{p0} cada 100 km', { p0: money(d.cost_per_100km) }))}</p>` : '')
        + (!electric && el > 0 && fuel > 0 ? `<div class="mr-h">${esc(t('Electricidad y gasolina'))}</div>${splitBar(el, fuel)}`
          + `<div class="mr-legend"><span><i class="mr-ev"></i>${esc(t('Electricidad {p0}', { p0: money(el) }))}</span>`
          + `<span><i class="mr-fuel"></i>${esc(t('Gasolina {p0}', { p0: money(fuel) }))}</span></div>` : '')
        + (d.saving ? `<div class="mr-saving"><div class="mr-saving-big">≈ ${esc(num(d.saving.eur))} €</div>`
          + `<p>${esc(t('ahorrados frente a hacer esos {p0} km eléctricos con gasolina', { p0: num(d.ev_km) }))}</p></div>` : ''), 'fuel'));
    }

    const prev = d.previous || {};
    const consumption = compare(t('En eléctrico'), d.kwh_per_100km, prev.kwh_per_100km, 'kWh/100 km', prevName)
      + (electric ? '' : compare(t('En híbrido'), d.l_per_100km_hev, prev.l_per_100km_hev, 'l/100 km', prevName));
    if (consumption || d.charges.count) {
      out.push(card(t('Consumo y cargas'), consumption
        + (d.charges.count ? `<div class="mr-h">${esc(t('Cuándo empezaste a cargar'))}</div>${hoursChart(d.charges.hours)}`
          + `<p class="mr-small">${esc(many(d.charges.count, t('1 carga'), t('{p0} cargas', { p0: num(d.charges.count) })))}`
          + ` · ${esc(num(d.charges.kwh))} kWh</p>` : '')));
    }

    if (d.longest) {
      out.push(card(t('El récord del mes'), `<div class="mr-big">${esc(num(d.longest.km))} <small>km</small></div>`
        + `<div class="year-label">${esc(t('el viaje más largo'))}</div><p>${esc(t('Fue el {p0}.', { p0: dayName(d.longest.date) }))}</p>`
        + `<div class="mr-h">${esc(t('Tus semanas'))}</div>${weeksChart(d.weeks)}`, 'violet'));
    }
    return out;
  }

  function render() {
    const deck = byId('monthDeck');
    const cards = slides(data);
    deck.innerHTML = cards.join('');
    deck.scrollLeft = 0;
    byId('monthDots').innerHTML = cards.map((_, i) => `<i class="${i === 0 ? 'is-on' : ''}"></i>`).join('');
    byId('monthModalTitle').textContent = monthYear(data.year, data.month);
    const list = data.months || [];
    const at = list.findIndex((m) => m.year === data.year && m.month === data.month);
    byId('monthPrevBtn').disabled = at < 0 || at >= list.length - 1;
    byId('monthNextBtn').disabled = at <= 0;
    byId('monthShareBtn').disabled = !!data.empty;
  }

  function onScroll() {
    const deck = byId('monthDeck');
    const i = Math.round(deck.scrollLeft / Math.max(1, deck.clientWidth));
    byId('monthDots').querySelectorAll('i').forEach((dot, n) => dot.classList.toggle('is-on', n === i));
  }

  async function open(y, m) {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    vin = currentVin;
    byId('monthDeck').innerHTML = `<section class="year-slide"><p>${esc(t('Calculando…'))}</p></section>`;
    byId('monthReviewModal').classList.add('open');
    try {
      const d = await fetchMonth(vin, y, m);
      if (vin !== currentVin) return;
      data = d;
      render();
    } catch (e) {
      byId('monthDeck').innerHTML = `<section class="year-slide"><p>${esc(t('No se pudo leer el resumen del mes.'))}</p></section>`;
    }
  }

  /* +1 goes back one month, -1 forward (the list is newest first) */
  function step(by) {
    if (!data) return;
    const list = data.months || [];
    const at = list.findIndex((x) => x.year === data.year && x.month === data.month);
    const next = list[at + by];
    if (next) open(next.year, next.month);
  }

  function close() { byId('monthReviewModal').classList.remove('open'); }

  // ───────────────────────── the picture ─────────────────────────
  function parts(d) {
    const electric = carIsElectric();
    return [
      d.saving && !electric ? { key: 'saving', label: t('Lo ahorrado'), on: true } : null,
      has(d.kwh_per_100km) || has(d.l_per_100km_hev) ? { key: 'consumption', label: t('Consumo'), on: true } : null,
      { key: 'days', label: t('Kilómetros de cada día'), on: true },
      d.longest ? { key: 'longest', label: t('Viaje más largo'), on: true } : null,
      d.energy_cost > 0 ? { key: 'cost', label: t('Lo que has gastado'), on: false } : null,
    ].filter(Boolean);
  }

  function picture(d, chosen) {
    const P = window.ReviewPicture;
    const { c, g, W, H } = P.page();
    const electric = carIsElectric();
    const ring = !electric && has(d.ev_pct);
    g.fillStyle = P.accent(); g.fillRect(80, 90, 110, 12);
    g.fillStyle = P.INK; g.font = P.font(ring ? 104 : 120, 800); g.fillText(cap(monthName(d.year, d.month)), 80, 225);
    g.fillStyle = P.SOFT; g.font = P.font(44, 600); g.fillText(t('Tu mes con {p0}', { p0: d.car }).slice(0, 34), 80, 290);
    g.fillStyle = P.INK; g.font = P.font(96, 800); g.fillText(`${num(d.km)} km`, 80, 430);
    g.fillStyle = P.MUTED; g.font = P.font(36, 600); g.fillText(many(d.drives, t('1 viaje'), t('{p0} viajes', { p0: num(d.drives) })), 80, 482);
    if (ring) P.ring(g, 850, 390, 125, d.ev_pct, t('eléctrico'));
    let y = 560;
    if (chosen.days) {
      g.fillStyle = P.MUTED; g.font = P.font(32, 600); g.fillText(t('Kilómetros de cada día'), 80, y);
      const values = d.per_day.map((x) => (electric ? x.km
        : [Math.min(x.ev_km, x.km), Math.max(0, Math.min(x.known_km, x.km) - Math.min(x.ev_km, x.km)), Math.max(0, x.km - Math.min(x.known_km, x.km))]));
      P.bars(g, 80, y + 300, 920, 260, values, P.EV);
      y += 380;
    }
    const cells = [];
    if (chosen.saving && d.saving) cells.push([`≈ ${num(d.saving.eur)} €`, t('ahorrados'), P.EV]);
    if (chosen.consumption) {
      if (has(d.kwh_per_100km)) cells.push([num(d.kwh_per_100km, 1), 'kWh/100 km']);
      if (!electric && has(d.l_per_100km_hev)) cells.push([num(d.l_per_100km_hev, 1), t('l/100 km en híbrido')]);
    }
    if (chosen.longest && d.longest) cells.push([`${num(d.longest.km)} km`, t('viaje más largo')]);
    if (chosen.cost && d.energy_cost > 0) cells.push([money(d.energy_cost), t('de gasto')]);
    P.figures(g, 80, y + 50, cells.slice(0, 6));
    P.signature(g, W, H);
    return c;
  }

  function share() {
    if (!data || data.empty) return;
    const d = data;
    ReviewShare.open({ scope: 'month', title: t('Tu mes: {p0}', { p0: monthYear(d.year, d.month) }), fileName: `evbro-${d.year}-${String(d.month).padStart(2, '0')}.png`,
      parts: parts(d), draw: (chosen) => picture(d, chosen) });
  }

  // ───────────────────────── the notice on Inicio (first week of the month) ─────────────────────────
  function seen(y, m) { try { return localStorage.getItem(SEEN_KEY(y, m)) === '1'; } catch (e) { return false; } }

  async function checkBanner(now = new Date()) {
    const el = byId('monthReviewBanner');
    if (!el) return;
    const y = now.getMonth() === 0 ? now.getFullYear() - 1 : now.getFullYear();
    const m = now.getMonth() === 0 ? 12 : now.getMonth();
    const off = typeof featureOff === 'function' && featureOff('stats');
    if (now.getDate() > BANNER_DAYS || off || seen(y, m) || typeof currentVin === 'undefined' || !currentVin) { el.hidden = true; checked = ''; return; }
    const key = `${currentVin}|${y}-${m}`;
    if (checked === key) return;
    checked = key;
    el.hidden = true;
    try {
      const d = await fetchMonth(currentVin, y, m);
      if (`${currentVin}|${y}-${m}` !== key || d.empty) return;
      banner = { year: y, month: m };
      byId('monthReviewBannerText').textContent = t('Ya tienes tu resumen de {p0}.', { p0: monthName(y, m) });
      el.hidden = false;
    } catch (e) { /* no notice */ }
  }

  function dismiss() {
    if (banner) { try { localStorage.setItem(SEEN_KEY(banner.year, banner.month), '1'); } catch (e) { /* not kept: it shows again */ } }
    byId('monthReviewBanner').hidden = true;
  }

  function openFromBanner() { const b = banner; dismiss(); if (b) open(b.year, b.month); }

  document.addEventListener('DOMContentLoaded', () => { byId('monthDeck')?.addEventListener('scroll', onScroll, { passive: true }); });

  window.MonthReview = { open: () => open(null, null), openFromBanner, close, step, share, dismiss, checkBanner };
})();
