/* EVbro — Statistics (Más → Estadísticas): charts of the car's history from GET /api/vehicles/{vin}/stats.
 * Bars and lines are drawn on canvas with the theme's accent colour; nothing external. Everything drawn is computed by the server
 * (services/stats.py); here it is only drawn and labelled. A car without data shows «Sin datos» on each card.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  'use strict';

  let picker = null;
  const pickerOf = () => picker || (picker = PeriodPicker.create('statsPeriod', { storageKey: 'evbro_period_stats', presets: ['12m', 'year', 'last_year', 'all'], defaultPeriod: '12m', onChange: load }));
  let lastData = null;
  // Short month names in the interface's language («ene 26», «Jan 26», «jan 26»); the dot some locales add is dropped
  let monthNames = null;
  const monthName = (m) => {
    if (!monthNames) {
      const fmt = new Intl.DateTimeFormat(I18n.locale, { month: 'short', timeZone: 'UTC' });
      monthNames = Array.from({ length: 12 }, (_, i) => fmt.format(new Date(Date.UTC(2020, i, 15))).replace(/\.$/, ''));
    }
    return monthNames[m - 1];
  };
  const monthLabel = (key) => { const [y, m] = key.split('-'); return `${monthName(Number(m))} ${y.slice(2)}`; };

  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  /** Prepares a canvas for the device pixel ratio and returns its 2D context with CSS-pixel coordinates. */
  function setup(canvas, height) {
    return setupChartCanvas(canvas, height, { fallbackWidth: 320, round: true });     // shared with the charge charts (charge-charts.js)
  }

  /** Every `step`-th label so that none overlaps the next one: `slotW` is the room each point gets along the axis. */
  function labelStep(ctx, labels, slotW) {
    const widest = Math.max(0, ...labels.map((l) => ctx.measureText(l).width)) + 8;
    return Math.max(1, Math.ceil(widest / Math.max(1, slotW)));
  }

  // The charts follow the person's text size (accessibility audit item 41b; `chartFont`, `chartLines` and the reasons, in
  // charge-charts.js): every drawing reads `textScale()` once and multiplies its text, the room around the plot and the rows.
  const FAMILY = 'system-ui, sans-serif';
  const font = (px, scale, weight = '') => chartFont(px, scale, weight, FAMILY);

  /** `x` moved so that a text of this width, centred there, stays inside the canvas (the first and the last label of an axis). */
  const inside = (x, textWidth, width) => Math.min(Math.max(x, textWidth / 2), Math.max(textWidth / 2, width - textWidth / 2));

  /** Writes the labels of an axis, `marks` = [{text, x, align}] from left to right, starting by the last one (always shown) and leaving
   *  out the one that would touch the label already written at its right (with a large text the last label, kept inside the
   *  canvas, reached the one before it). */
  function axisLabels(ctx, marks, y) {
    let free = Infinity;                                // where the label written at the right begins
    for (let i = marks.length - 1; i >= 0; i--) {
      const { text, x, align } = marks[i], w = ctx.measureText(text).width;
      const left = align === 'left' ? x : align === 'right' ? x - w : x - w / 2;
      if (left + w + 6 > free) continue;
      ctx.textAlign = align; ctx.fillText(text, x, y);
      free = left;
    }
  }

  /** Cuts `text` with «…» so that it fits in `maxW` pixels (measured, not counted in characters). */
  function fit(ctx, text, maxW) {
    if (ctx.measureText(text).width <= maxW) return text;
    let cut = text;
    while (cut.length > 1 && ctx.measureText(`${cut}…`).width > maxW) cut = cut.slice(0, -1);
    return `${cut.trimEnd()}…`;
  }

  /** What a screen reader hears instead of the picture (accessibility audit of 27-11-2026, A5): the card's title and the figures. */
  function describe(canvas, summary) {
    const title = canvas.closest('.st-card')?.querySelector('.card-title')?.textContent.trim() || '';
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', summary ? `${title}: ${summary}` : title);
  }

  /** A round step for about `parts` gridlines over `span`: 1, 2, 2.5 or 5 times a power of ten, so the axis reads 0, 50, 100, 150
   *  instead of 0, 48, 97, 145 (widgets audit A2). Its decimals go with it. */
  function niceStep(span, parts = 3) {
    const raw = Math.max(span, 1e-9) / parts;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const n = raw / mag;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * mag;
  }
  const stepDecimals = (step) => { const t = String(+step.toPrecision(6)); return t.includes('.') ? Math.min(3, t.split('.')[1].length) : 0; };

  /** The chart's own box beside the canvas (`details.st-data` under it, `.st-legend` over it), created once and reused. */
  function companion(canvas, tag, cls, before) {
    let box = canvas.parentElement.querySelector(`${tag}.${cls}[data-for="${canvas.id}"]`);
    if (!box) {
      box = document.createElement(tag);
      box.className = cls;
      box.dataset.for = canvas.id;
      canvas.insertAdjacentElement(before ? 'beforebegin' : 'afterend', box);
    }
    return box;
  }

  /** «Ver los datos»: the same figures as a table under the chart, for a screen reader and for whoever wants the exact number on a
   *  phone, where there is no pointer to hover (accessibility audit of 27-11-2026, A5). `rows` = arrays of cells, the first one the row's
   *  name. The fold keeps its open state when the period changes. */
  function dataTable(canvas, head, rows) {
    const box = companion(canvas, 'details', 'st-data', false);
    box.hidden = !rows.length;
    if (!rows.length) return;
    const cell = (c, i) => (i ? `<td>${escapeHtml(String(c))}</td>` : `<th scope="row">${escapeHtml(String(c))}</th>`);
    box.innerHTML = `<summary>${escapeHtml(t('Ver los datos'))}</summary><div class="st-data-scroll"><table>
      <thead><tr>${head.map((h) => `<th scope="col">${escapeHtml(h)}</th>`).join('')}</tr></thead>
      <tbody>${rows.map((r) => `<tr>${r.map(cell).join('')}</tr>`).join('')}</tbody></table></div>`;
  }

  /** A legend with a swatch and a name for charts of several series: the colour is not the only way to tell them apart (A5). */
  function legend(canvas, series) {
    const box = companion(canvas, 'div', 'st-legend', true);
    box.hidden = series.length < 2;
    box.replaceChildren(...series.map((s) => {
      const item = document.createElement('span');
      const swatch = document.createElement('i');
      swatch.style.background = s.color;                   // CSSOM, allowed by the page's style-src 'self'
      item.append(swatch, s.name);
      return item;
    }));
  }

  // A chart without data is a short line, not a 200 px empty box
  function empty(canvas, text = t('Sin datos todavía')) {
    describe(canvas, text);
    dataTable(canvas, [], []);
    // as many lines as the sentence needs at this text size: measured before the canvas is sized (sizing it clears its font)
    const scale = textScale(), lineH = 17 * scale;
    const meter = canvas.getContext('2d');
    meter.font = font(13, scale, '600');
    const lines = chartLines(meter, text, (canvas.parentElement.clientWidth || 320) - 16).length;
    const { ctx, width, height } = setup(canvas, Math.round(44 * scale + (lines - 1) * lineH));
    ctx.fillStyle = css('--text-muted'); ctx.font = font(13, scale, '600');
    drawChartMessage(ctx, text, width, height, lineH);
  }

  /** Vertical bars (one or two series) with month labels; `series` = [{values, color}], values aligned with `labels`.
   *  `stacked`: the series pile up in one bar per month (parts of a whole, like electric and petrol km).
   *  `dual`: two series of different units (kWh and litres), each with its own scale: the first on the left axis, the second on the
   *  right one, and `unit` = [left, right]. One scale for both made the litres look like kWh (widgets audit M8). */
  function bars(canvas, labels, series, unit, height = 180, stacked = false, dual = false) {
    const named = series.filter((s) => s.values.some((v) => v));        // a series with nothing in the period is not listed
    // dual: each name says its unit, unless it already does («kWh cargados»)
    const withUnit = (s) => { const u = unit[series.indexOf(s)]; return s.name.includes(u) ? s.name : s.name + ' (' + u + ')'; };   // plain text (legend, table cells escaped)
    legend(canvas, dual ? named.map((s) => ({ ...s, name: withUnit(s) })) : named);
    if (!labels.length) { empty(canvas); return; }
    const scale = textScale();
    const totals = labels.map((_, i) => series.reduce((sum, s) => sum + (s.values[i] || 0), 0));
    const peakOf = (list) => Math.max(1e-9, ...list.flatMap((s) => s.values.map((v) => v || 0)));
    const peak = stacked ? Math.max(1e-9, ...totals) : peakOf(dual ? series.slice(0, 1) : series);
    const tickStep = niceStep(peak), max = Math.ceil(peak / tickStep - 1e-9) * tickStep, marks = Math.round(max / tickStep);
    // the right axis has the same number of gridlines, with a round step of its own that covers its series
    const stepR = dual ? niceStep(peakOf(series.slice(1)), marks) : 0, maxR = stepR * marks;
    const rightAxis = dual && series[1].values.some((v) => v);      // no litres in the period: no right axis full of zeros
    // room around the plot for the text at this size (the plot keeps its height): the widest figure of each axis, the unit over it
    // and the months under it. Measured before the canvas is sized, which clears its font.
    const meter = canvas.getContext('2d');
    meter.font = font(11, scale);
    const widest = (step) => Math.max(...Array.from({ length: marks + 1 }, (_, i) => meter.measureText(fmtNum(step * i, stepDecimals(step))).width));
    const pad = { l: Math.max(36, Math.ceil(widest(tickStep)) + 6), r: dual ? Math.max(36, rightAxis ? Math.ceil(widest(stepR)) + 6 : 0) : 8,
      t: Math.round(14 * scale), b: Math.round(26 * scale) };
    height += pad.t + pad.b - 40;
    const { ctx, width } = setup(canvas, height);
    const plotW = width - pad.l - pad.r, plotH = height - pad.t - pad.b;
    const scaleOf = (k) => (dual && k === 1 ? maxR : max);
    const slots = stacked ? 1 : series.length;
    const groupW = plotW / labels.length, barW = Math.max(3, (groupW * 0.7) / slots);
    ctx.font = font(11, scale); ctx.fillStyle = css('--text-muted'); ctx.strokeStyle = css('--line'); ctx.lineWidth = 1;
    for (let i = 0; i <= marks; i++) {
      const y = pad.t + plotH - (plotH * i) / marks;
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(width - pad.r, y); ctx.stroke();
      ctx.textAlign = 'right'; ctx.fillText(fmtNum(tickStep * i, stepDecimals(tickStep)), pad.l - 4, y + 4 * scale);
      if (rightAxis) { ctx.textAlign = 'left'; ctx.fillText(fmtNum(stepR * i, stepDecimals(stepR)), width - pad.r + 4, y + 4 * scale); }
    }
    const step = labelStep(ctx, labels, groupW);
    const months = [];
    labels.forEach((label, i) => {
      let base = 0;                                   // stacked: height already used in this bar
      series.forEach((s, k) => {
        const v = s.values[i] || 0;
        const h = (v / scaleOf(k)) * plotH;
        const x = pad.l + i * groupW + (groupW - barW * slots) / 2 + (stacked ? 0 : k * barW);
        const y = pad.t + plotH - h - (stacked ? (base / max) * plotH : 0);
        if (stacked) base += v;
        if (h <= 0) return;
        ctx.fillStyle = s.color;
        ctx.beginPath(); ctx.roundRect(x, y, barW - 1, h, stacked ? 2 : 3); ctx.fill();
      });
      // counted from the last month, which is always shown
      if ((labels.length - 1 - i) % step === 0) months.push({ text: label, x: inside(pad.l + i * groupW + groupW / 2, ctx.measureText(label).width, width), align: 'center' });
    });
    ctx.fillStyle = css('--text-muted');
    axisLabels(ctx, months, height - 8 * scale);
    if (dual) {
      ctx.textAlign = 'left'; ctx.fillText(unit[0], pad.l, 10 * scale);
      if (rightAxis) { ctx.textAlign = 'right'; ctx.fillText(unit[1], width - 2, 10 * scale); }
    } else if (unit) { ctx.textAlign = 'left'; ctx.fillText(unit, pad.l, 10 * scale); }
    const summary = (values, u, top) => {
      const best = values.indexOf(Math.max(...values));
      return t('de {p0} a {p1}; máximo {p2} {p3} en {p4}; total {p5} {p3}', {
        p0: labels[0], p1: labels[labels.length - 1], p2: fmtNum(values[best], top >= 100 ? 0 : 1), p3: u || '', p4: labels[best],
        p5: fmtNum(values.reduce((a, b) => a + b, 0), top >= 100 ? 0 : 1) });
    };
    if (dual) {
      // each series in its own unit: adding kWh and litres would mean nothing
      // (an aria-label, set as an attribute: plain text)
      describe(canvas, named.map((s) => s.name + ': ' + summary(s.values.map((v) => v || 0), unit[series.indexOf(s)], scaleOf(series.indexOf(s)))).join('. '));
      dataTable(canvas, [t('Mes'), ...named.map(withUnit)],
        labels.map((label, i) => [label, ...named.map((s) => fmtNum(s.values[i] || 0, scaleOf(series.indexOf(s)) >= 100 ? 0 : 1))]));
      return;
    }
    describe(canvas, summary(totals, unit, max));
    const d = max >= 100 ? 0 : 1;
    const sum = stacked && named.length > 1;
    dataTable(canvas, [t('Mes'), ...named.map((s) => s.name), ...(sum ? [t('Total')] : [])],
      labels.map((label, i) => [label, ...named.map((s) => fmtNum(s.values[i] || 0, d)), ...(sum ? [fmtNum(totals[i], d)] : [])]));
  }

  /** A line with points, for a trend (capacity, cost per km). `points` = [{label, value}]. */
  /** «Ahora: 35,6 kWh útiles, el 103 % de los 34,5 kWh de la ficha (5 cargas)»: the latest charges against the sheet. */
  function capacityNow(c) {
    const box = byId('stCapacityNow');
    if (!box) return;
    box.hidden = !(c && c.measured_kwh);
    if (box.hidden) return;
    let text = t('Ahora: {p0} kWh útiles medidos', { p0: fmtNum(c.measured_kwh, 1) });
    if (c.pct_of_nominal) text += t(', el {p0} % de los {p1} kWh de la ficha', { p0: fmtNum(c.pct_of_nominal, 0), p1: fmtNum(c.nominal_kwh, 1) });
    // «now» is the charges of the last 90 days (calculations audit A8), not the last five whatever their age
    text += ' ' + (c.charges === 1 ? t('(1 carga de sus últimos 90 días).') : t('({p0} cargas de sus últimos 90 días).', { p0: c.charges }));
    // Against its own first months: what the trend is about (calculations audit A8); the sheet stays as a reference
    const first = c.vs_first_months;
    if (first && first.pct) text += ' ' + t('Frente a sus primeros meses (desde {p0}, {p1} kWh): el {p2} %.', { p0: new Date(first.since + 'T12:00:00').toLocaleDateString(I18n.locale, { month: 'short', year: 'numeric' }), p1: fmtNum(first.first_kwh, 1), p2: fmtNum(first.pct, 0) });
    box.textContent = text;
    if (c.sheet_suspect) {
      const warn = document.createElement('span');
      warn.className = 'st-capacity-warn';
      warn.textContent = t('La capacidad de la ficha no cuadra con la medida: revísala en Coches → Datos → Energía y combustible; de ella salen los kWh de viajes y cargas.');
      box.append(warn);
    }
  }

  function line(canvas, points, unit, color, height = 170, decimals = 1) {
    const valid = points.filter((p) => p.value !== null && p.value !== undefined);
    if (valid.length < 2) { empty(canvas, valid.length ? t('Hace falta más de un punto') : t('Sin datos todavía')); return; }
    const scale = textScale();
    const values = valid.map((p) => p.value);
    let min = Math.min(...values), max = Math.max(...values);
    if (max === min) { max += 1; min -= 1; }
    const span = max - min; min -= span * 0.1; max += span * 0.1;
    const tickStep = niceStep(max - min);
    const ticks = [];
    for (let v = Math.ceil(min / tickStep - 1e-9) * tickStep; v <= max + 1e-9; v += tickStep) ticks.push(v);
    // room around the plot for the text at this size (the plot keeps its height); measured before the canvas is sized
    const meter = canvas.getContext('2d');
    meter.font = font(11, scale);
    const pad = { l: Math.max(40, Math.ceil(Math.max(0, ...ticks.map((v) => meter.measureText(fmtNum(v, stepDecimals(tickStep))).width))) + 6), r: 10,
      t: Math.round(14 * scale), b: Math.round(26 * scale) };
    height += pad.t + pad.b - 40;
    const { ctx, width } = setup(canvas, height);
    const plotW = width - pad.l - pad.r, plotH = height - pad.t - pad.b;
    const x = (i) => pad.l + (plotW * i) / (valid.length - 1);
    const y = (v) => pad.t + plotH - ((v - min) / (max - min)) * plotH;
    ctx.font = font(11, scale); ctx.strokeStyle = css('--line'); ctx.lineWidth = 1; ctx.fillStyle = css('--text-muted');
    for (const v of ticks) {
      const yy = y(v);
      ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(width - pad.r, yy); ctx.stroke();
      ctx.textAlign = 'right'; ctx.fillText(fmtNum(v, stepDecimals(tickStep)), pad.l - 4, yy + 4 * scale);
    }
    ctx.strokeStyle = color; ctx.lineWidth = 2.2; ctx.lineJoin = 'round';
    ctx.beginPath(); valid.forEach((p, i) => (i ? ctx.lineTo(x(i), y(p.value)) : ctx.moveTo(x(i), y(p.value)))); ctx.stroke();
    ctx.fillStyle = color;
    valid.forEach((p, i) => { ctx.beginPath(); ctx.arc(x(i), y(p.value), 3.2, 0, Math.PI * 2); ctx.fill(); });
    ctx.fillStyle = css('--text-muted'); ctx.textAlign = 'center';
    const step = labelStep(ctx, valid.map((p) => p.label), valid.length > 1 ? plotW / (valid.length - 1) : plotW);
    // the ends stay inside the canvas
    axisLabels(ctx, valid.map((p, i) => ({ text: p.label, x: x(i), align: i === 0 ? 'left' : i === valid.length - 1 ? 'right' : 'center' }))
      .filter((_, i) => (valid.length - 1 - i) % step === 0), height - 8 * scale);
    if (unit) { ctx.textAlign = 'left'; ctx.fillText(unit, pad.l, 10 * scale); }
    describe(canvas, t('de {p0} a {p1}; primero {p2}, último {p3} {p4}', {
      p0: valid[0].label, p1: valid[valid.length - 1].label, p2: fmtNum(values[0], decimals), p3: fmtNum(values[values.length - 1], decimals), p4: unit || '' }));
    dataTable(canvas, [t('Mes'), unit || ''], valid.map((p) => [p.label, fmtNum(p.value, decimals)]));
  }

  /** Horizontal bars with a text label per row (buckets, places). `rows` = [{label, value, extra}]. */
  function hbars(canvas, rows, unit, color, decimals = 1, labelHead = '') {
    if (!rows.length) { empty(canvas); return; }
    const extras = rows.some((r) => r.extra);
    dataTable(canvas, [labelHead, unit, ...(extras ? [t('Detalle')] : [])],
      rows.map((r) => [r.label, fmtNum(r.value, decimals), ...(extras ? [r.extra || ''] : [])]));
    const scale = textScale(), rowH = Math.round(26 * scale), boxW = canvas.parentElement.clientWidth || 320;
    // With large text (core/theme-boot.js, from 140 %) a name does not fit beside its bar: it goes over it, whole, on as many
    // lines as it needs. Measured before the canvas is sized, which clears its font.
    const over = document.documentElement.getAttribute('data-text') === 'large';
    const meter = canvas.getContext('2d');
    meter.font = font(12, scale);
    const lineH = Math.round(16 * scale);
    const names = rows.map((r) => (over ? chartLines(meter, r.label, boxW) : []));
    const tops = [];                                   // where each row starts
    let height = 6;
    rows.forEach((_, i) => { tops.push(height); height += rowH + names[i].length * lineH; });
    height += 6;
    const { ctx, width } = setup(canvas, height);
    const labelW = over ? 0 : Math.min(150 * scale, width * 0.38);
    const max = Math.max(1, ...rows.map((r) => r.value || 0));
    ctx.font = font(12, scale);
    // the value text goes after the bar: measure the longest one so it never runs off the canvas (the extra is dropped when tight)
    const narrow = width < 480 * scale;
    const texts = rows.map((r) => `${fmtNum(r.value, decimals)} ${unit}${r.extra && !narrow ? ` · ${r.extra}` : ''}`);
    const textW = Math.max(...texts.map((t) => ctx.measureText(t).width)) + 10;
    describe(canvas, rows.slice(0, 5).map((r) => `${r.label} ${fmtNum(r.value, decimals)} ${unit}`).join('; '));
    rows.forEach((r, i) => {
      let yy = tops[i];
      ctx.fillStyle = css('--text-primary'); ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      if (over) names[i].forEach((line) => { ctx.fillText(line, 0, yy + lineH / 2); yy += lineH; });
      else ctx.fillText(fit(ctx, r.label, labelW - 8), 0, yy + rowH / 2);
      const w = ((r.value || 0) / max) * Math.max(20, width - labelW - textW);
      ctx.fillStyle = color; ctx.beginPath(); ctx.roundRect(labelW, yy + 6 * scale, Math.max(2, w), rowH - 12 * scale, 4); ctx.fill();
      ctx.fillStyle = css('--text-secondary'); ctx.textAlign = 'left';
      ctx.fillText(texts[i], labelW + Math.max(2, w) + 6, yy + rowH / 2);
    });
  }

  function render(d) {
    lastData = d;
    // Chart colours are tokens with one meaning each (tokens.css, --chart-*; widgets audit M8): electric, petrol, workshop, other
    // expenses and «no data». The accent is a colour the user picks, so it only draws one-series cost charts: a green or amber accent
    // read as electric or petrol. Red is kept for errors and overdue items.
    const ev = css('--chart-ev'), fuel = css('--chart-fuel'), cost = css('--chart-cost');
    const months = d.monthly.map((m) => m.month);
    const labels = months.map(monthLabel);
    // An electric car has no petrol: one series of km, the kWh alone and no petrol in the spending (core/vehicles.js, carIsElectric)
    const electric = carIsElectric();
    if (electric) {
      bars(byId('stKm'), labels, [{ name: t('Kilómetros'), values: d.monthly.map((m) => m.km), color: ev }], 'km', 180);
      bars(byId('stEnergy'), labels, [{ name: t('kWh cargados'), values: d.monthly.map((m) => m.kwh_charged), color: ev }], 'kWh', 180);
    } else {
      // Km split by the car's EV odometer: electric and petrol; trips without it (older readings) as «no data»
      const known = d.monthly.map((m) => (m.ev_km || 0) + (m.fuel_km || 0));
      bars(byId('stKm'), labels, [{ name: t('En eléctrico'), values: d.monthly.map((m) => m.ev_km), color: ev },
        { name: t('Con gasolina'), values: d.monthly.map((m) => m.fuel_km), color: fuel },
        { name: t('Sin ese dato'), values: d.monthly.map((m, i) => Math.max(0, (m.km || 0) - known[i])), color: css('--chart-neutral') }], 'km', 180, true);
      // kWh and litres, each on its own axis (left and right)
      bars(byId('stEnergy'), labels, [{ name: t('kWh cargados'), values: d.monthly.map((m) => m.kwh_charged), color: ev },
        { name: t('Litros'), values: d.monthly.map((m) => m.liters), color: fuel }], ['kWh', 'L'], 180, false, true);
    }
    // Same colours as «Coste por mes» in Costes: charges, fuel, workshop and other expenses
    bars(byId('stCost'), labels, [{ name: t('Cargas'), values: d.monthly.map((m) => m.cost_charges), color: ev },
      ...(electric ? [] : [{ name: t('Gasolina'), values: d.monthly.map((m) => m.cost_fuel), color: fuel }]),
      { name: t('Taller'), values: d.monthly.map((m) => m.cost_maintenance), color: css('--chart-maint') },
      { name: t('Otros gastos'), values: d.monthly.map((m) => m.cost_other), color: css('--chart-other') }], '€', 180, true);
    line(byId('stCostKm'), d.monthly.map((m) => ({ label: monthLabel(m.month), value: m.cost_per_km })), '€/km', cost, 170, 3);
    line(byId('stEff'), d.monthly.map((m) => ({ label: monthLabel(m.month), value: m.kwh_per_100km })), 'kWh/100 km', ev);
    line(byId('stCapacity'), d.battery_health.map((b) => ({ label: monthLabel(b.month), value: b.capacity_kwh })), t('kWh útiles medidos'), ev);
    capacityNow(d.battery_capacity);
    hbars(byId('stSpeed'), d.consumption_by_speed.map((b) => ({ label: b.label, value: b.kwh_per_100km, extra: b.drives === 1 ? t('1 viaje') : t('{p0} viajes', { p0: b.drives }) })), 'kWh/100 km', ev, 1, t('Velocidad'));
    hbars(byId('stPlaces'), d.charges_by_place.map((p) => ({ label: p.address, value: p.kwh, extra: `${p.count === 1 ? t('1 carga') : t('{p0} cargas', { p0: p.count })}${p.cost ? ` · ${fmtMoney(p.cost)}` : ''}` })), 'kWh', ev, 1, t('Lugar'));
    // battery lost while parked: amber, the colour of «worth a look» in the rest of the app
    line(byId('stDrain'), d.idle_drain.map((m) => ({ label: monthLabel(m.month), value: m.pct_per_day })), t('% al día aparcado'), css('--accent-amber'), 150, 2);
    const tot = d.totals || {};
    // `petrol`: a figure about petrol, or about electric against petrol km; none of them on an electric car
    const petrol = (row) => (electric ? null : row);
    byId('stTotals').innerHTML = [
      ['Km', fmtNum(tot.km, 0)], ['kWh a la batería', fmtNum(tot.kwh_charged)], petrol(['Litros', fmtNum(tot.liters)]), ['Gasto total', fmtMoney(tot.cost_total)],
      ['€/km', tot.cost_per_km === null || tot.cost_per_km === undefined ? '--' : fmtNum(tot.cost_per_km, 3)],
      petrol(['En eléctrico', tot.ev_pct === null || tot.ev_pct === undefined ? '--' : `${fmtNum(tot.ev_pct, 0)} %`]),
      // «≈»: fewer than 10 battery / tank points behind the figure (services/fuel_consumption.py)
      ['Consumo EV', figure(tot.kwh_per_100km, tot.kwh_per_100km_approx, 'kWh/100 km')],
      petrol(['Consumo HEV', figure(tot.l_per_100km_hev, tot.l_per_100km_hev_approx, 'l/100 km')]),
      petrol(['Consumo Combustible Combinado', figure(tot.l_per_100km_combined, tot.l_per_100km_combined_approx, 'l/100 km')]),
      // its electric twin: grid kWh charged over every km, from the day EVbro followed the car (services/fuel_consumption.grid_figure)
      ['Consumo Eléctrico Combinado', figure(tot.kwh_per_100km_combined, tot.kwh_per_100km_combined_approx, 'kWh/100 km')],
      ['Energía por 100 km', tot.energy_cost_per_100km === null || tot.energy_cost_per_100km === undefined ? '--' : fmtMoney(tot.energy_cost_per_100km)],
      // The car's own «last 50 km» average was here until 05-12-2026: it counts every km of those 50, with the engine or not, so it
      // is not the Consumo EV beside it, and it reads low (analysis of 05-12-2026; docs/stats.md). It stays in Sensores.
      ['Viajes', String(tot.drives || 0)], ['Cargas', String(tot.charges || 0)],
    ].filter(Boolean).map(([k, v]) => `<div><small>${k}</small><strong>${v}</strong></div>`).join('');
    byId('stHint').textContent = (electric
      ? [t('Consumo EV: kWh de la batería entre los km de los viajes. Con «≈», la cifra es aproximada: sale de pocos puntos de batería.'),
        t('Eléctrico combinado: kWh cargados de la red entre todos los km, desde que EVbro sigue el coche; si no ve alguna carga, sale más bajo. Energía por 100 km: la electricidad de esos km a lo que te costó.')]
      : [t('Consumo EV: con el motor parado. HEV: en modo híbrido, con el motor en marcha y la batería apoyando (km totales menos los del cuentakilómetros EV). Combustible combinado: litros entre todos los km. Con «≈», la cifra es aproximada: sale de pocos puntos de batería o de depósito.'), t('Eléctrico combinado: kWh cargados de la red entre todos los km, desde que EVbro sigue el coche; si no ve alguna carga, sale más bajo. Energía por 100 km: la gasolina y la electricidad de esos km a lo que te costaron.')])
      .concat(d.notes || '').filter(Boolean).join(' ');
    lifetimeEv();
  }

  /** A period's consumption for the totals: «--» when there is none, «≈ » before an estimate. */
  function figure(value, approx, unit) {
    if (value === null || value === undefined) return '--';
    return `${approx ? '≈ ' : ''}${fmtNum(value, 1)} ${unit}`;
  }

  /** «Desde nuevo: 6.645 de 10.977 km en eléctrico (61 %)»: the car's two odometers, the whole life of the car. */
  function lifetimeEv() {
    const box = byId('stLifetimeEv');
    if (!box) return;
    const data = typeof latestTelemetryData !== 'undefined' ? latestTelemetryData : null;
    const ev = data && data.vin === currentVin ? Number(data.ev_odometer_km) : 0;
    const total = data && data.vin === currentVin ? Number(data.odometer_km) : 0;
    box.hidden = !(ev > 0 && total >= ev) || carIsElectric();      // every km of an electric car is electric
    if (box.hidden) return;
    box.textContent = t('Desde nuevo: {p0} de {p1} km en eléctrico ({p2} %), según el cuentakilómetros EV del coche.',
      { p0: fmtNum(ev, 0), p1: fmtNum(total, 0), p2: fmtNum((ev / total) * 100, 0) });
  }

  async function load() {
    if (typeof currentVin === 'undefined' || !currentVin || !byId('tabStats')) return;
    try {
      const vin = currentVin;
      const data = await apiJson('GET', `/api/vehicles/${vin}/stats?${pickerOf().query()}`);
      if (vin !== currentVin) return;                // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
      render(data);
    } catch (e) {
      showToast('No se pudieron cargar las estadísticas.', 'error');
    }
  }

  function setPeriod(p) {
    pickerOf().set({ period: p });                                     // the picker calls load()
  }

  // Only when the width changes, once per frame: on Android Chrome `resize` fires each time the address bar hides (performance A8)
  let lastWidth = 0, resizeQueued = false;
  window.addEventListener('resize', () => {
    if (resizeQueued || !lastData || !byId('tabStats').classList.contains('active') || window.innerWidth === lastWidth) return;
    resizeQueued = true;
    requestAnimationFrame(() => { resizeQueued = false; lastWidth = window.innerWidth; render(lastData); });
  });
  document.addEventListener('evbro:accent', () => { if (lastData) render(lastData); });
  document.addEventListener('evbro:theme', () => { if (lastData) render(lastData); });
  window.Stats = { load, setPeriod };
})();

registerTab('stats', () => { if (window.Stats) Stats.load(); }); // what its tab loads when shown (core/navigation.js)
