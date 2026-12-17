/* EVbro — The two charts of one charge (Carga → «Detalle de la carga»): the charge minute by minute (battery %, power kW and range km
 * against time) and the charging curve (power kW against battery %), drawn on canvas. Moved out of charge-sessions.js, which builds
 * the rest of the detail and calls them (structure audit M8, 28-11-2026); only moved, nothing changed.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// The charts write with the page's own font (reset.css): the app no longer loads Outfit from Google Fonts.
const CHART_FONT = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif';

// ───────────────────────── the charts and the person's text size ─────────────────────────
// A canvas writes in pixels, so its text did not grow with the text size chosen in the browser, as the rest of the page does (rem;
// accessibility audit item 41b). Each drawing now reads the scale of the root font once (`textScale()`, core/helpers.js: 1 at the
// usual size) and multiplies its text and the room it leaves for it. At the usual size not a pixel moves.

/** The `font` of a chart text: `px` is its size at the usual text size. */
function chartFont(px, scale, weight = '', family = CHART_FONT) {
  return `${weight ? `${weight} ` : ''}${Math.round(px * scale * 10) / 10}px ${family}`;
}

/** `text` in as many lines as `maxWidth` needs, cut between words (a word longer than the line, between letters). */
function chartLines(ctx, text, maxWidth) {
  const lines = [];
  let line = '';
  for (const word of String(text).split(/\s+/).filter(Boolean)) {
    const longer = line ? `${line} ${word}` : word;
    if (ctx.measureText(longer).width <= maxWidth) { line = longer; continue; }
    if (line) lines.push(line);
    line = word;
    while (line.length > 1 && ctx.measureText(line).width > maxWidth) {
      let cut = line.length - 1;
      while (cut > 1 && ctx.measureText(line.slice(0, cut)).width > maxWidth) cut--;
      lines.push(line.slice(0, cut));
      line = line.slice(cut);
    }
  }
  if (line) lines.push(line);
  return lines.length ? lines : [''];
}

/** A sentence instead of a chart («No hay lecturas…»), centred in the canvas; the context's `font` is already set. */
function drawChartMessage(ctx, text, width, height, lineHeight) {
  const lines = chartLines(ctx, text, width - 16);
  ctx.textAlign = 'center';
  lines.forEach((line, i) => ctx.fillText(line, width / 2, height / 2 - ((lines.length - 1) * lineHeight) / 2 + i * lineHeight));
}

/** How many gaps between axis labels fit without one label touching the next: `wanted` or fewer. */
function chartTickCount(wanted, labelWidth, plotW) {
  let count = wanted;
  while (count > 1 && labelWidth + 6 > plotW / count) count--;
  return count;
}

/** The points of the power line: without the trailing ones at 0 kW. The reading that saw the charge end is kept as a point (it
 *  gives the end time and the final %), but the car no longer charges then, so its 0 kW is not part of the charging power. */
function chargingPowerPoints(points) {
  let end = points.length;
  while (end > 0 && !((points[end - 1].power_kw || 0) > 0.1)) end--;
  return end > 0 ? points.slice(0, end) : points;
}

// ───────────────────────── shared canvas set-up ─────────────────────────
// The two charge charts and the statistics (features/stats.js, loaded after this file) each wrote their own sizing for the device
// pixel ratio, grid colours and value guides (performance audit A8). One copy now, drawing exactly what each one drew.

/** Sizes `canvas` for the device pixel ratio and returns its 2D context in CSS pixels, cleared. `height`: a fixed height (also set
 *  on the canvas) or null for the container's own (`fallbackHeight` when it has none). `round`: the statistics round the backing
 *  store; the charge charts always cut it (what assigning a fraction does), and they keep doing so, so not a pixel moves. */
function setupChartCanvas(canvas, height, { fallbackWidth = 0, fallbackHeight = 0, round = false } = {}) {
  const dpr = window.devicePixelRatio || 1;
  const box = canvas.parentElement;
  const width = box.clientWidth || fallbackWidth;
  const fixed = height !== null && height !== undefined;
  const h = fixed ? height : (box.clientHeight || fallbackHeight);
  const px = round ? Math.round : Math.floor;
  canvas.width = px(width * dpr);
  canvas.height = px(h * dpr);
  if (fixed) canvas.style.height = `${h}px`;
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, h);
  return { ctx, width, height: h };
}

/** The faint grid and the muted labels of a chart, for the current theme (and whether it is the light one). */
function chartThemeColors() {
  const isLight = document.documentElement.getAttribute('data-theme') === 'light';
  return {
    grid: themeColor('--line'),          // the theme's line token, as the stats charts (widgets audit M8)
    text: getComputedStyle(document.documentElement).getPropertyValue('--text-muted').trim() || (isLight ? '#64748b' : '#94a3b8'),
    light: isLight,
  };
}

/** Horizontal guides across the plot, each with its value at the left: `guides` = [[fraction of the height from the bottom, label]]. */
function drawChartGuides(ctx, colors, padding, plotW, plotH, guides, scale = 1) {
  ctx.lineWidth = 1;
  ctx.strokeStyle = colors.grid;
  ctx.fillStyle = colors.text;
  ctx.font = chartFont(11, scale);
  ctx.textAlign = 'right';
  for (const [frac, label] of guides) {
    const y = padding.top + plotH * (1 - frac);
    ctx.beginPath();
    ctx.moveTo(padding.left, y);
    ctx.lineTo(padding.left + plotW, y);
    ctx.stroke();
    ctx.fillText(label, padding.left - 8, y + 4 * scale);
  }
}

// Time chart renderer (SOC %, power kW, range km vs time)
/** What a screen reader hears instead of the picture (accessibility audit A5): an image with a one-line summary, as the stats charts. */
function describeChargeChart(canvas, summary) {
  canvas.setAttribute('role', 'img');
  canvas.setAttribute('aria-label', summary);
}

function renderChargeTemporalChart(points, meta) {
  const canvas = document.getElementById('chargeDetailsCanvas');
  if (!canvas) return;

  const { ctx, width, height } = setupChartCanvas(canvas, null, { fallbackHeight: 280 });
  const { grid: gridColor, text: textColor, light: isLight } = chartThemeColors();
  const scale = textScale();                       // the person's text size, read once per drawing

  // No points: nothing of the charge shown before stays either (the legend kept its lowest and highest figures; QA of 30-11-2026)
  if (!points || points.length === 0) {
    [['legSocMin', '--%'], ['legSocMax', '--%'], ['legPowerMin', '-- kW'], ['legPowerMax', '-- kW'], ['legRangeMin', '-- km'], ['legRangeMax', '-- km']]
      .forEach(([id, blank]) => { const el = document.getElementById(id); if (el) el.innerText = blank; });
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = textColor;
    ctx.font = chartFont(13, scale, '500');
    drawChartMessage(ctx, t('No hay lecturas guardadas de esta carga'), width, height, 17 * scale);
    describeChargeChart(canvas, t('No hay lecturas guardadas de esta carga'));
    return;
  }

  // Times
  const times = points.map(p => serverDate(p.ts).getTime());
  // each point's instant, worked out once: the strokes and the pointer used to parse every date again (performance audit A8)
  const timeOfPoint = new Map(points.map((p, i) => [p, times[i]]));
  const timeOf = (p) => (timeOfPoint.has(p) ? timeOfPoint.get(p) : serverDate(p.ts).getTime());
  let minT = Math.min(...times);
  let maxT = Math.max(...times);
  if (maxT === minT) maxT += 15 * 60 * 1000;

  // Room for the labels at this text size: the widest value at the left, half an hour label past the last tick, a line of hours below
  const hourLabel = (ms) => serverDate(ms).toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit' });
  ctx.font = chartFont(11, scale);
  const hourWidth = Math.max(ctx.measureText(hourLabel(minT)).width, ctx.measureText(hourLabel(maxT)).width);
  const padding = { top: 20, right: Math.max(25, Math.ceil(hourWidth / 2) + 2), bottom: Math.round(35 * scale),
    left: Math.max(45, Math.ceil(ctx.measureText('100%').width) + 10) };
  const plotW = width - padding.left - padding.right;
  const plotH = height - padding.top - padding.bottom;

  // Value ranges
  const socs = points.map(p => p.battery_pct);
  const minSoc = Math.min(...socs);
  const maxSoc = Math.max(...socs);

  const powerPts = chargingPowerPoints(points);
  const powers = powerPts.map(p => p.power_kw || 0);
  const minPow = Math.min(...powers);
  const maxPow = Math.max(...powers, meta ? meta.max_charge_power_kw || 0 : 10);
  const powScale = Math.max(15, maxPow * 1.1);

  const ranges = points.map(p => p.range_km || 0).filter(r => r > 0);
  const minRng = ranges.length ? Math.min(...ranges) : (minSoc * 0.8);
  const maxRng = ranges.length ? Math.max(...ranges) : (maxSoc * 0.8);
  const rngScale = Math.max(20, (maxRng - minRng) * 1.15);

  // Update the min/max legend
  const setEl = (id, val) => { const el = document.getElementById(id); if (el) el.innerText = val; };
  setEl('legSocMin', `${Math.round(minSoc)}%`);
  setEl('legSocMax', `${Math.round(maxSoc)}%`);
  setEl('legPowerMin', `${historyNum(minPow, 1)} kW`);
  setEl('legPowerMax', `${historyNum(maxPow, 1)} kW`);
  setEl('legRangeMin', `${Math.round(minRng)} km`);
  setEl('legRangeMax', `${Math.round(maxRng)} km`);
  describeChargeChart(canvas, t('Carga minuto a minuto: batería del {p0} % al {p1} %, potencia hasta {p2} kW.',
    { p0: Math.round(minSoc), p1: Math.round(maxSoc), p2: historyNum(maxPow, 1) }));

  function drawBaseChart(cursorX = null) {
    ctx.clearRect(0, 0, width, height);

    // Horizontal guide lines (0%, 25%, 50%, 75%, 100%)
    drawChartGuides(ctx, { grid: gridColor, text: textColor }, padding, plotW, plotH, [0, 25, 50, 75, 100].map((pct) => [pct / 100, `${pct}%`]), scale);

    // X axis: time labels (4 to 5 ticks; fewer when the labels, at the person's text size, would touch)
    ctx.textAlign = 'center';
    const tickCount = chartTickCount(Math.min(5, Math.max(2, Math.floor(plotW / 85))), hourWidth, plotW);
    for (let i = 0; i <= tickCount; i++) {
      const x = padding.left + plotW * (i / tickCount);
      ctx.fillText(hourLabel(minT + (maxT - minT) * (i / tickCount)), x, height - 12 * scale);
    }

    const getX = (t) => padding.left + plotW * ((t - minT) / (maxT - minT));
    const getY_SOC = (soc) => padding.top + plotH * (1 - (soc / 100.0));
    const getY_Power = (kw) => padding.top + plotH * (1 - (kw / powScale));
    const getY_Range = (km) => padding.top + plotH * (1 - ((km - minRng) / rngScale));

    // 1. Series: power kW (yellow / gold with area)
    if (powers.some(p => p > 0)) {
      ctx.save();
      const gradPow = ctx.createLinearGradient(0, padding.top, 0, padding.top + plotH);
      gradPow.addColorStop(0, themeColor('--accent-amber', 0.25));
      gradPow.addColorStop(1, themeColor('--accent-amber', 0));

      ctx.beginPath();
      ctx.moveTo(getX(times[0]), padding.top + plotH);
      powerPts.forEach(p => {
        const x = getX(timeOf(p));
        const y = getY_Power(p.power_kw || 0);
        ctx.lineTo(x, y);
      });
      ctx.lineTo(getX(timeOf(powerPts[powerPts.length - 1])), padding.top + plotH);
      ctx.closePath();
      ctx.fillStyle = gradPow;
      ctx.fill();

      // Line
      ctx.beginPath();
      powerPts.forEach((p, idx) => {
        const x = getX(timeOf(p));
        const y = getY_Power(p.power_kw || 0);
        if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.lineWidth = 2.2;
      ctx.strokeStyle = themeColor('--accent-amber');
      ctx.stroke();
      ctx.restore();
    }

    // 2. Series: range km (violet: a third colour that is not the accent; widgets audit M8)
    if (ranges.length > 0) {
      ctx.save();
      ctx.beginPath();
      points.forEach((p, idx) => {
        const x = getX(timeOf(p));
        const rng = p.range_km !== null && p.range_km !== undefined ? p.range_km : minRng;
        const y = getY_Range(rng);
        if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.lineWidth = 1.8;
      ctx.strokeStyle = themeColor('--accent-violet');
      ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();
    }

    // 3. Series: battery % (green with area)
    ctx.save();
    const gradSoc = ctx.createLinearGradient(0, padding.top, 0, padding.top + plotH);
    gradSoc.addColorStop(0, themeColor('--accent-green', 0.28));
    gradSoc.addColorStop(1, themeColor('--accent-green', 0.02));

    ctx.beginPath();
    ctx.moveTo(getX(times[0]), padding.top + plotH);
    points.forEach(p => {
      const x = getX(timeOf(p));
      const y = getY_SOC(p.battery_pct);
      ctx.lineTo(x, y);
    });
    ctx.lineTo(getX(times[times.length - 1]), padding.top + plotH);
    ctx.closePath();
    ctx.fillStyle = gradSoc;
    ctx.fill();

    // SOC line
    ctx.beginPath();
    points.forEach((p, idx) => {
      const x = getX(timeOf(p));
      const y = getY_SOC(p.battery_pct);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.lineWidth = 2.6;
    ctx.strokeStyle = themeColor('--accent-green');
    ctx.shadowColor = themeColor('--accent-green', 0.5);
    ctx.shadowBlur = 6;
    ctx.stroke();
    ctx.restore();

    // Interactive cursor line
    if (cursorX !== null && cursorX >= padding.left && cursorX <= padding.left + plotW) {
      ctx.save();
      ctx.lineWidth = 1;
      ctx.strokeStyle = isLight ? 'rgba(0, 0, 0, 0.35)' : 'rgba(255, 255, 255, 0.4)';
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(cursorX, padding.top);
      ctx.lineTo(cursorX, padding.top + plotH);
      ctx.stroke();
      ctx.restore();
    }
  }

  drawBaseChart();

  // Tooltip interaction
  const tooltip = document.getElementById('chargeChartTooltip');
  
  // Pointer events: the finger runs along the curve as the mouse does (it only answered the mouse; widgets audit M8)
  canvas.onpointerdown = canvas.onpointermove = (e) => {
    const rect = canvas.getBoundingClientRect();
    const mouseX = e.clientX - rect.left;
    const mouseY = e.clientY - rect.top;

    if (mouseX < padding.left || mouseX > padding.left + plotW) {
      if (tooltip) tooltip.style.display = 'none';
      drawBaseChart();
      return;
    }

    const mouseT = minT + ((mouseX - padding.left) / plotW) * (maxT - minT);

    let closestPt = points[0];
    let minDiff = Math.abs(times[0] - mouseT);

    points.forEach(p => {
      const diff = Math.abs(timeOf(p) - mouseT);
      if (diff < minDiff) {
        minDiff = diff;
        closestPt = p;
      }
    });

    const ptT = serverDate(closestPt.ts).getTime();
    const ptX = padding.left + plotW * ((ptT - minT) / (maxT - minT));

    drawBaseChart(ptX);

    // Draw the highlighted points
    const ptSocY = padding.top + plotH * (1 - (closestPt.battery_pct / 100.0));
    ctx.beginPath();
    ctx.arc(ptX, ptSocY, 5, 0, Math.PI * 2);
    ctx.fillStyle = themeColor('--accent-green');
    ctx.strokeStyle = '#fff';
    ctx.lineWidth = 2;
    ctx.fill();
    ctx.stroke();

    if (closestPt.power_kw) {
      const ptPowY = padding.top + plotH * (1 - (closestPt.power_kw / powScale));
      ctx.beginPath();
      ctx.arc(ptX, ptPowY, 4, 0, Math.PI * 2);
      ctx.fillStyle = themeColor('--accent-amber');
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 1.5;
      ctx.fill();
      ctx.stroke();
    }

    // Position the tooltip
    if (tooltip) {
      const d = serverDate(closestPt.ts);
      const timeStr = d.toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      tooltip.innerHTML = `
        <div class="u-font-weight-700_margin-bottom-3px_border-bottom-1px-solid-rgba-255-255-255-0p1_padding-bottom-2px">${timeStr}</div>
        <div class="tip-line"><span class="legend-dot dot-soc"></span>${t('Batería')}: <b>${Math.round(closestPt.battery_pct)} %</b></div>
        ${powerPts.includes(closestPt) ? `<div class="tip-line"><span class="legend-dot dot-power"></span>${t('Potencia')}: <b>${historyNum(closestPt.power_kw, 1)} kW</b></div>` : ''}
        ${closestPt.range_km ? `<div class="tip-line"><span class="legend-dot dot-range"></span>${t('Autonomía')}: <b>${Math.round(closestPt.range_km)} km</b></div>` : ''}
        ${closestPt.voltage ? `<div class="tip-line tip-extra">${t('Tensión')}: <b>${Math.round(closestPt.voltage)} V</b></div>` : ''}
        ${closestPt.current ? `<div class="tip-line tip-extra">${t('Corriente')}: <b>${Math.round(closestPt.current)} A</b></div>` : ''}
      `;
      tooltip.style.display = 'block';
      let tipLeft = ptX + 15;
      if (tipLeft + 160 > width) tipLeft = ptX - 165;
      tooltip.style.left = `${tipLeft}px`;
      tooltip.style.top = `${Math.min(height - 110, Math.max(10, mouseY - 25))}px`;
    }
  };

  // A finger lifted also «leaves» the canvas: its reading stays on screen until the next touch; the mouse closes it on leaving
  canvas.onpointerleave = (e) => { if (e.pointerType === 'mouse') canvas.onpointercancel(); };
  canvas.onpointercancel = () => {
    if (tooltip) tooltip.style.display = 'none';
    drawBaseChart();
  };
}

// Charging curve renderer (power kW vs battery %)
function renderChargingCurveChart(points) {
  const canvas = document.getElementById('chargeCurveCanvas');
  if (!canvas) return;

  const { ctx, width, height } = setupChartCanvas(canvas, null, { fallbackHeight: 200 });
  const { grid: gridColor, text: textColor, light: isLight } = chartThemeColors();
  const scale = textScale();                       // the person's text size, read once per drawing

  if (!points || points.length === 0) {
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = textColor;
    ctx.font = chartFont(13, scale, '500');
    drawChartMessage(ctx, t('Sin datos de curva de potencia para esta sesión'), width, height, 17 * scale);
    describeChargeChart(canvas, t('Sin datos de curva de potencia para esta sesión'));
    return;
  }

  // Filter and sort points by SOC (the closing reading at 0 kW is not part of the curve)
  const curvePts = chargingPowerPoints(points)
    .filter(p => p.battery_pct !== null && p.battery_pct !== undefined)
    .sort((a, b) => a.battery_pct - b.battery_pct);

  const minSoc = Math.max(0, Math.floor(Math.min(...curvePts.map(p => p.battery_pct)) / 10) * 10);
  const maxSoc = Math.min(100, Math.ceil(Math.max(...curvePts.map(p => p.battery_pct)) / 10) * 10);
  const socSpan = Math.max(10, maxSoc - minSoc);

  const maxKw = Math.max(15, Math.ceil(Math.max(...curvePts.map(p => p.power_kw || 0)) * 1.15));

  // Room for the labels at this text size: the widest power at the left, half a «100%» past the last tick, a line of % below
  ctx.font = chartFont(11, scale);
  const socWidth = ctx.measureText('100%').width;
  const padding = { top: 15, right: Math.max(25, Math.ceil(socWidth / 2) + 2), bottom: Math.round(30 * scale),
    left: Math.max(45, Math.ceil(ctx.measureText(`${maxKw} kW`).width) + 10) };
  const plotW = width - padding.left - padding.right;
  const plotH = height - padding.top - padding.bottom;
  const peak = curvePts.reduce((best, p) => ((p.power_kw || 0) > (best.power_kw || 0) ? p : best), curvePts[0] || {});
  describeChargeChart(canvas, t('Curva de carga: potencia máxima {p0} kW con la batería al {p1} %; del {p2} % al {p3} %.',
    { p0: historyNum(peak.power_kw || 0, 1), p1: Math.round(peak.battery_pct || 0), p2: minSoc, p3: maxSoc }));

  function drawCurveChart(hoverIdx = null) {
    ctx.clearRect(0, 0, width, height);

    // Y axis: power guides kW (0, 25%, 50%, 75%, 100%)
    drawChartGuides(ctx, { grid: gridColor, text: textColor }, padding, plotW, plotH, [0, 1, 2, 3, 4].map((i) => [i / 4, `${Math.round(maxKw * (i / 4))} kW`]), scale);

    // X axis: battery % (fewer marks when the labels, at the person's text size, would touch)
    ctx.textAlign = 'center';
    const socSteps = chartTickCount(Math.min(6, Math.max(3, Math.floor(socSpan / 10))), socWidth, plotW);
    for (let i = 0; i <= socSteps; i++) {
      const s = minSoc + Math.round((socSpan * (i / socSteps)));
      const x = padding.left + plotW * ((s - minSoc) / socSpan);
      ctx.fillText(`${s}%`, x, height - 10 * scale);
    }

    const getX = (soc) => padding.left + plotW * ((soc - minSoc) / socSpan);
    const getY = (kw) => padding.top + plotH * (1 - ((kw || 0) / maxKw));

    // Draw the curve area (electric cyan)
    ctx.save();
    const grad = ctx.createLinearGradient(0, padding.top, 0, padding.top + plotH);
    grad.addColorStop(0, themeAccent(0.25));
    grad.addColorStop(1, themeAccent(0.01));

    ctx.beginPath();
    ctx.moveTo(getX(curvePts[0].battery_pct), padding.top + plotH);
    curvePts.forEach(p => {
      ctx.lineTo(getX(p.battery_pct), getY(p.power_kw));
    });
    ctx.lineTo(getX(curvePts[curvePts.length - 1].battery_pct), padding.top + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Curve line
    ctx.beginPath();
    curvePts.forEach((p, idx) => {
      const x = getX(p.battery_pct);
      const y = getY(p.power_kw);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.lineWidth = 2.4;
    ctx.strokeStyle = themeAccent();
    ctx.shadowColor = themeAccent(isLight ? 0.5 : 0.6);
    ctx.shadowBlur = 6;
    ctx.stroke();
    ctx.restore();

    // Points
    curvePts.forEach((p, idx) => {
      const x = getX(p.battery_pct);
      const y = getY(p.power_kw);
      const isHover = (idx === hoverIdx);
      ctx.beginPath();
      ctx.arc(x, y, isHover ? 6 : 3.5, 0, Math.PI * 2);
      ctx.fillStyle = isHover ? '#fff' : themeAccent();
      ctx.strokeStyle = isLight ? themeAccent() : '#ffffff';
      ctx.lineWidth = isHover ? 2.5 : 1.5;
      ctx.fill();
      ctx.stroke();
    });
  }

  drawCurveChart();

  const tooltip = document.getElementById('chargeCurveTooltip');
  // Pointer events: the finger runs along the curve as the mouse does (it only answered the mouse; widgets audit M8)
  canvas.onpointerdown = canvas.onpointermove = (e) => {
    const rect = canvas.getBoundingClientRect();
    const mouseX = e.clientX - rect.left;
    const mouseY = e.clientY - rect.top;

    if (mouseX < padding.left || mouseX > padding.left + plotW) {
      if (tooltip) tooltip.style.display = 'none';
      drawCurveChart();
      return;
    }

    const mouseSoc = minSoc + ((mouseX - padding.left) / plotW) * socSpan;

    let closestIdx = 0;
    let minDiff = Math.abs(curvePts[0].battery_pct - mouseSoc);
    curvePts.forEach((p, i) => {
      const diff = Math.abs(p.battery_pct - mouseSoc);
      if (diff < minDiff) {
        minDiff = diff;
        closestIdx = i;
      }
    });

    drawCurveChart(closestIdx);

    const pt = curvePts[closestIdx];
    const ptX = padding.left + plotW * ((pt.battery_pct - minSoc) / socSpan);

    if (tooltip) {
      tooltip.innerHTML = `
        <div class="u-font-weight-700_color-var-text-primary_margin-bottom-2px">${t('Batería: {p0} %', {p0: Math.round(pt.battery_pct)})}</div>
        <div class="tip-line">${t('Potencia')}: <b>${historyNum(pt.power_kw, 1)} kW</b></div>
      `;
      tooltip.style.display = 'block';
      let tipLeft = ptX + 15;
      if (tipLeft + 120 > width) tipLeft = ptX - 125;
      tooltip.style.left = `${tipLeft}px`;
      tooltip.style.top = `${Math.min(height - 60, Math.max(10, mouseY - 25))}px`;
    }
  };

  // A finger lifted also «leaves» the canvas: its reading stays on screen until the next touch; the mouse closes it on leaving
  canvas.onpointerleave = (e) => { if (e.pointerType === 'mouse') canvas.onpointercancel(); };
  canvas.onpointercancel = () => {
    if (tooltip) tooltip.style.display = 'none';
    drawCurveChart();
  };
}

function redrawChargeCharts() {
  if (currentChargeData) {
    renderChargeTemporalChart(currentChargeData.curve || [], currentChargeData.charge);
    renderChargingCurveChart(currentChargeData.curve || []);
  }
}

document.addEventListener('evbro:theme', redrawChargeCharts);
document.addEventListener('evbro:accent', redrawChargeCharts);
window.addEventListener('resize', () => {
  if (window._chargeResizeTimeout) clearTimeout(window._chargeResizeTimeout);
  window._chargeResizeTimeout = setTimeout(redrawChargeCharts, 150);
});
