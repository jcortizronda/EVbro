/* EVbro — «Tu año» (Estadísticas, and a notice on Inicio in December and January): the car's year in a few cards to swipe, and
 * the whole of it as a picture, shown first and chosen part by part (features/review-share.js) before it is saved or shared. The figures come from GET /api/vehicles/{vin}/year-review (services/year_review.py):
 * only figures, never a place, so the picture can go anywhere. */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const locale = () => (window.I18n && I18n.locale) || document.documentElement.lang || undefined;
  const num = (v, d = 0) => (typeof fmtNum === 'function' ? fmtNum(v, d, '0') : String(v));
  const money = (v) => (typeof fmtMoney === 'function' ? fmtMoney(v) : `${v} €`);
  const monthName = (m) => new Date(2026, m - 1, 15).toLocaleDateString(locale(), { month: 'long' });
  const dayName = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString(locale(), { day: 'numeric', month: 'long' });
  const SEEN_KEY = (year) => `evbro_year_seen_${year}`;
  // «1 carga», «3 cargas»: each figure has its one and its many (a whole number, as it is shown)
  const many = (n, one, other) => (Math.round(Number(n)) === 1 ? one : other);
  const has = (v) => v !== null && v !== undefined;
  const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);
  const hours = (h) => (h > 0 && h < 0.5 ? t('menos de una hora al volante')
    : many(h, t('1 hora al volante'), t('{p0} horas al volante', { p0: num(h) })));
  let data = null;
  let vin = null;
  let bannerYear = null;
  let checked = '';

  async function fetchYear(carVin, year) {
    const res = await fetch(`/api/vehicles/${carVin}/year-review${year ? `?year=${Number(year)}` : ''}`);
    if (!res.ok) throw new Error(String(res.status));
    return res.json();
  }

  // ───────────────────────── the cards (the same pieces as «Tu mes»: features/month-review.js, month-review.css) ─────────────────────────
  function card(kick, body, tone) {
    return `<section class="year-slide mr-slide${tone ? ` mr-tone-${tone}` : ''}"><div class="mr-kick">${esc(kick)}</div>${body}</section>`;
  }

  /** The twelve months as bars: `parts(m)` gives each bar's pieces as [value, class]; the month with most is labelled. */
  function monthBars(months, parts, label, unit) {
    const W = 346, H = 120, step = W / 12, bw = step - 6;
    const totals = months.map((m) => parts(m).reduce((a, [v]) => a + Math.max(0, v), 0));
    const max = Math.max(1, ...totals), best = totals.indexOf(Math.max(...totals));
    let s = `<svg class="mr-chart" viewBox="0 -20 ${W} ${H + 40}" role="img" aria-label="${esc(label)}">`;
    months.forEach((m, i) => {
      const x = i * step + 3;
      let top = H;
      if (totals[i] <= 0) { s += `<rect class="mr-empty" x="${x.toFixed(1)}" y="${H - 2}" width="${bw.toFixed(1)}" height="2" rx="1"/>`; }
      parts(m).forEach(([v, cls]) => {
        if (v <= 0) return;
        const h = v / max * H, gap = top < H ? 2 : 0;
        s += `<rect class="${cls}" x="${x.toFixed(1)}" y="${(top - h).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, h - gap).toFixed(1)}" rx="2.5"/>`;
        top -= h;
      });
      if (totals[i] > 0) {
        s += `<rect class="mr-hit" x="${(i * step).toFixed(1)}" y="0" width="${step.toFixed(1)}" height="${H}"><title>${esc(`${cap(monthName(m.month))}: ${num(totals[i])} ${unit}`)}</title></rect>`;
      }
      if (i === best && totals[i] > 0) s += `<text class="mr-bar-val" x="${(x + bw / 2).toFixed(1)}" y="${(top - 6).toFixed(1)}" text-anchor="middle">${esc(num(totals[i]))}</text>`;
      s += `<text class="mr-axis" x="${(x + bw / 2).toFixed(1)}" y="${H + 15}" text-anchor="middle">${esc(monthName(m.month).slice(0, 1).toUpperCase())}</text>`;
    });
    return `${s}</svg>`;
  }

  function slides(d) {
    const out = [];
    const C = window.ReviewCharts || {};
    const months = d.months || [];
    const since = d.since ? t('Desde el {p0}, cuando EVbro empezó a contar.', { p0: dayName(d.since) }) : t('El año entero, en unas cifras.');
    // An electric car has no petrol to tell about: no share of electric km, no refuels (core/vehicles.js, carIsElectric)
    const electric = carIsElectric();
    if (d.empty) {
      out.push(card(t('Tu año con {p0}', { p0: d.car }), `<div class="mr-big yr-year">${esc(String(d.year))}</div>`
        + `<p>${esc(electric ? t('Aún no hay viajes ni cargas este año.') : t('Aún no hay viajes, cargas ni repostajes este año.'))}</p>`));
      return out;
    }
    out.push(card(t('Tu año con {p0}', { p0: d.car }), `<div class="mr-big yr-year">${esc(String(d.year))}</div><p>${esc(since)}</p>`
      + `<div class="yr-tiles">${[
        [`${num(d.km)}`, t('kilómetros')],
        [num(d.drives), d.drives === 1 ? t('viaje') : t('viajes')],
        d.charges.count ? [num(d.charges.count), d.charges.count === 1 ? t('carga') : t('cargas')] : null,
        !electric && d.refuels.count ? [num(d.refuels.count), d.refuels.count === 1 ? t('repostaje') : t('repostajes')]
          : (d.days ? [num(d.days), d.days === 1 ? t('día al volante') : t('días al volante')] : null),
      ].filter(Boolean).map(([v, l]) => `<div class="yr-tile"><b>${esc(v)}</b><span>${esc(l)}</span></div>`).join('')}</div>`));

    const unknown = months.some((m) => (m.km || 0) - (m.known_km || 0) >= 1);
    out.push(card(t('Kilómetros'), `<div class="mr-big">${esc(num(d.km))}</div><div class="year-label">${esc(t('kilómetros'))}</div>`
      + `<p>${esc(many(d.drives, t('1 viaje'), t('{p0} viajes', { p0: num(d.drives) })))} · ${esc(hours(d.hours))}`
      + (d.days ? ` · ${esc(many(d.days, t('1 día con el coche en marcha'), t('{p0} días con el coche en marcha', { p0: num(d.days) })))}` : '') + '</p>'
      + (electric ? monthBars(months, (m) => [[m.km || 0, 'mr-ev']], t('Kilómetros de cada mes'), 'km')
        : monthBars(months, (m) => { const ev = Math.min(m.ev_km || 0, m.km || 0), fuel = Math.max(0, Math.min(m.known_km || 0, m.km || 0) - ev);
          return [[ev, 'mr-ev'], [fuel, 'mr-fuel'], [Math.max(0, (m.km || 0) - ev - fuel), 'mr-unknown']]; }, t('Kilómetros de cada mes'), 'km')
          + `<div class="mr-legend"><span><i class="mr-ev"></i>${esc(t('Eléctrico'))}</span><span><i class="mr-fuel"></i>${esc(t('Gasolina'))}</span>`
          + (unknown ? `<span><i class="mr-unknown"></i>${esc(t('Sin ese dato'))}</span>` : '') + '</div>')));

    if (!electric && has(d.ev_pct) && C.donut) {
      out.push(card(t('Eléctrico o gasolina'), `<div class="mr-donut-row">${C.donut(d.ev_pct)}<div>`
        + `<div class="mr-mid">${esc(num(d.ev_km))} <small>km</small></div><p>${esc(t('sin gastar gasolina'))}</p></div></div>`
        + (d.kwh_per_100km ? `<div class="mr-h">${esc(t('En eléctrico'))}</div><div class="mr-mid">${d.kwh_per_100km_approx ? '≈ ' : ''}${esc(num(d.kwh_per_100km, 1))} <small>kWh/100 km</small></div>` : '')
        + (d.l_per_100km_hev ? `<div class="mr-h">${esc(t('En híbrido'))}</div><div class="mr-mid">${d.l_per_100km_hev_approx ? '≈ ' : ''}${esc(num(d.l_per_100km_hev, 1))} <small>l/100 km</small></div>` : ''), 'ev'));
    } else if (electric && d.kwh_per_100km) {
      out.push(card(t('Consumo'), `<div class="mr-big">${d.kwh_per_100km_approx ? '≈ ' : ''}${esc(num(d.kwh_per_100km, 1))}</div>`
        + `<div class="year-label">${esc(t('kWh/100 km de media'))}</div>`, 'ev'));
    }

    if (d.charges.count) {
      out.push(card(t('Cargas'), `<div class="mr-big">${esc(num(d.charges.count))}</div><div class="year-label">${esc(d.charges.count === 1 ? t('carga') : t('cargas'))}</div>`
        + `<p>${esc(t('{p0} kWh a la batería', { p0: num(d.charges.kwh) }))}${d.charges.cost ? ` · ${esc(t('{p0} en electricidad', { p0: money(d.charges.cost) }))}` : ''}</p>`
        + `<div class="mr-h">${esc(t('kWh de cada mes'))}</div>${monthBars(months, (m) => [[m.kwh || 0, 'mr-ev']], t('kWh de cada mes'), 'kWh')}`, 'ev'));
    }
    if (d.refuels.count && !electric) {
      out.push(card(t('Gasolina'), `<div class="mr-big">${esc(num(d.refuels.liters))} <small>l</small></div><div class="year-label">${esc(t('de gasolina'))}</div>`
        + `<p>${esc(many(d.refuels.count, t('1 repostaje'), t('{p0} repostajes', { p0: num(d.refuels.count) })))}${d.refuels.cost ? ` · ${esc(t('{p0} en gasolina', { p0: money(d.refuels.cost) }))}` : ''}</p>`
        + `<div class="mr-h">${esc(t('Litros de cada mes'))}</div>${monthBars(months, (m) => [[m.liters || 0, 'mr-fuel']], t('Litros de cada mes'), 'l')}`, 'fuel'));
    }
    const el = d.charges.cost || 0, fuel = electric ? 0 : (d.refuels.cost || 0);
    if (el + fuel > 0) {
      out.push(card(t('Lo que te ha costado'), `<div class="mr-big">${esc(money(el + fuel))}</div><div class="year-label">${esc(t('en energía'))}</div>`
        + (el > 0 && fuel > 0 && C.splitBar ? `<div class="mr-h">${esc(t('Electricidad y gasolina'))}</div>${C.splitBar(el, fuel)}`
          + `<div class="mr-legend"><span><i class="mr-ev"></i>${esc(t('Electricidad {p0}', { p0: money(el) }))}</span>`
          + `<span><i class="mr-fuel"></i>${esc(t('Gasolina {p0}', { p0: money(fuel) }))}</span></div>` : '')
        + `<div class="mr-h">${esc(t('Gasto de cada mes'))}</div>${monthBars(months, (m) => [[m.cost || 0, 'mr-acc']], t('Gasto de cada mes'), '€')}`, 'fuel'));
    }
    if (d.longest || d.top_month) {
      out.push(card(t('Los récords del año'), (d.longest ? `<div class="mr-big">${esc(num(d.longest.km))} <small>km</small></div>`
        + `<div class="year-label">${esc(t('el viaje más largo'))}</div><p>${esc(t('El {p0}', { p0: dayName(d.longest.date) }))}</p>` : '')
        + (d.top_month ? `<div class="mr-h">${esc(t('El mes que más condujiste'))}</div><div class="mr-mid">${esc(cap(monthName(d.top_month.month)))}</div>`
          + `<p>${esc(t('{p0} km', { p0: num(d.top_month.km) }))}</p>` : ''), 'violet'));
    }
    return out;
  }

  function render() {
    const deck = byId('yearDeck');
    const cards = slides(data);
    deck.innerHTML = cards.join('');
    deck.scrollLeft = 0;
    byId('yearDots').innerHTML = cards.map((_, i) => `<i class="${i === 0 ? 'is-on' : ''}"></i>`).join('');
    byId('yearModalTitle').textContent = t('Tu {p0}', { p0: data.year });
    byId('yearChips').innerHTML = (data.years || []).length > 1 ? data.years.map((y) => `<button type="button" class="year-chip${y === data.year ? ' is-on' : ''}" `
      + `aria-pressed="${y === data.year}" data-on-click="YearReview.pick(${Number(y)})">${Number(y)}</button>`).join('') : '';
    byId('yearShareBtn').disabled = !!data.empty;
  }

  function onScroll() {
    const deck = byId('yearDeck');
    const i = Math.round(deck.scrollLeft / Math.max(1, deck.clientWidth));
    byId('yearDots').querySelectorAll('i').forEach((dot, n) => dot.classList.toggle('is-on', n === i));
  }

  async function open(year) {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    vin = currentVin;
    byId('yearDeck').innerHTML = `<section class="year-slide"><p>${esc(t('Calculando…'))}</p></section>`;
    byId('yearReviewModal').classList.add('open');
    try {
      const d = await fetchYear(vin, year);
      if (vin !== currentVin) return;
      data = d;
      render();
    } catch (e) {
      byId('yearDeck').innerHTML = `<section class="year-slide"><p>${esc(t('No se pudo leer el resumen del año.'))}</p></section>`;
    }
  }

  function close() { byId('yearReviewModal').classList.remove('open'); }
  function pick(year) { open(year); }

  // ───────────────────────── the picture (shown first, part by part: features/review-share.js) ─────────────────────────
  function parts(d) {
    const electric = carIsElectric();
    return [
      d.ev_pct !== null && d.ev_pct !== undefined && !electric ? { key: 'ev', label: t('En eléctrico'), on: true } : null,
      { key: 'months', label: t('Kilómetros de cada mes'), on: true },
      d.charges.count ? { key: 'charges', label: t('Cargas'), on: true } : null,
      d.refuels.count && !electric ? { key: 'petrol', label: t('Gasolina'), on: true } : null,
      d.longest ? { key: 'longest', label: t('Viaje más largo'), on: true } : null,
      (d.charges.cost || d.refuels.cost) ? { key: 'cost', label: t('Lo que has gastado'), on: false } : null,
    ].filter(Boolean);
  }

  function picture(d, chosen) {
    const P = window.ReviewPicture;
    const { c, g, W, H } = P.page();
    const electric = carIsElectric();
    const ring = chosen.ev && !electric && d.ev_pct !== null && d.ev_pct !== undefined;
    g.fillStyle = P.accent(); g.fillRect(80, 90, 110, 12);
    g.fillStyle = P.INK; g.font = P.font(140, 800); g.fillText(String(d.year), 80, 250);
    g.fillStyle = P.SOFT; g.font = P.font(44, 600); g.fillText(t('Tu año con {p0}', { p0: d.car }).slice(0, 34), 80, 315);
    if (d.since) { g.font = P.font(32, 500); g.fillStyle = P.MUTED; g.fillText(t('Desde el {p0}', { p0: dayName(d.since) }), 80, 362); }
    g.fillStyle = P.INK; g.font = P.font(96, 800); g.fillText(`${num(d.km)} km`, 80, 480);
    g.fillStyle = P.MUTED; g.font = P.font(36, 600); g.fillText(many(d.drives, t('1 viaje'), t('{p0} viajes', { p0: num(d.drives) })), 80, 532);
    if (ring) P.ring(g, 850, 400, 125, d.ev_pct, t('eléctrico'));
    let y = 610;
    if (chosen.months) {
      g.fillStyle = P.MUTED; g.font = P.font(32, 600); g.fillText(t('Kilómetros de cada mes'), 80, y);
      P.bars(g, 80, y + 280, 920, 240, d.months.map((m) => m.km || 0), P.accent());
      g.fillStyle = P.MUTED; g.font = P.font(24, 600); g.textAlign = 'center';
      d.months.forEach((m, i) => g.fillText(monthName(m.month).slice(0, 1).toUpperCase(), 80 + (i + 0.5) * (920 / 12), y + 320));
      g.textAlign = 'left';
      y += 380;
    }
    const cells = [];
    if (chosen.charges && d.charges.count) cells.push([`${num(d.charges.kwh)} kWh`, many(d.charges.count, t('1 carga'), t('{p0} cargas', { p0: num(d.charges.count) }))]);
    if (chosen.petrol && d.refuels.count && !electric) cells.push([`${num(d.refuels.liters)} l`, t('de gasolina')]);
    if (chosen.longest && d.longest) cells.push([`${num(d.longest.km)} km`, t('viaje más largo')]);
    if (chosen.cost && (d.charges.cost || d.refuels.cost)) cells.push([money((d.charges.cost || 0) + (electric ? 0 : (d.refuels.cost || 0))), t('de gasto')]);
    P.figures(g, 80, y + 50, cells.slice(0, 6));
    P.signature(g, W, H);
    return c;
  }

  function share() {
    if (!data || data.empty) return;
    const d = data;
    ReviewShare.open({ scope: 'year', title: t('Tu {p0}', { p0: d.year }), fileName: `evbro-${d.year}.png`, parts: parts(d),
      draw: (chosen) => picture(d, chosen) });
  }

  // ───────────────────────── the notice on Inicio (December and January) ─────────────────────────
  function seen(year) { try { return localStorage.getItem(SEEN_KEY(year)) === '1'; } catch (e) { return false; } }

  async function checkBanner(now = new Date()) {
    const banner = byId('yearReviewBanner');
    if (!banner) return;
    const month = now.getMonth();
    const year = month === 11 ? now.getFullYear() : (month === 0 ? now.getFullYear() - 1 : null);
    const off = typeof featureOff === 'function' && featureOff('stats');
    if (year === null || off || seen(year) || typeof currentVin === 'undefined' || !currentVin) { banner.hidden = true; checked = ''; return; }
    const key = `${currentVin}|${year}`;
    if (checked === key) return;
    checked = key;
    banner.hidden = true;
    try {
      const d = await fetchYear(currentVin, year);
      if (`${currentVin}|${year}` !== key || d.empty) return;
      bannerYear = year;
      byId('yearReviewBannerText').textContent = t('Ya tienes tu resumen de {p0}.', { p0: year });
      banner.hidden = false;
    } catch (e) { /* no notice */ }
  }

  function dismiss() {
    if (bannerYear !== null) { try { localStorage.setItem(SEEN_KEY(bannerYear), '1'); } catch (e) { /* not kept: it shows again */ } }
    byId('yearReviewBanner').hidden = true;
  }

  function openFromBanner() { const y = bannerYear; dismiss(); open(y); }

  document.addEventListener('DOMContentLoaded', () => { byId('yearDeck')?.addEventListener('scroll', onScroll, { passive: true }); });

  window.YearReview = { open: () => open(null), openFromBanner, close, pick, share, dismiss, checkBanner };
})();
