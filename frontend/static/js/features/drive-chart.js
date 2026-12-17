/* EVbro — How a trip went, under its route (Viajes → «Ver trazado»): the battery, the fuel and the speed against time, each in
 * its own strip with its own scale, one above the other on the same hours, and under them when the petrol engine was running (a
 * thin on/off strip, also shaded faintly behind the others so its effect on the battery and the fuel shows). A line follows the point the slider is on, and a finger
 * on the chart moves the slider (features/drives.js owns the slider and the map; this file only draws).
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// Each strip is one measure. They are not drawn together: a % and a km/h on one plot need two scales, and two scales on one plot
// let the eye compare heights that mean nothing. Each strip says its name beside a stroke of its colour: the colours are the
// theme's own for these things elsewhere, and nothing here is told apart by colour alone.
const DRIVE_CHART_STRIPS = [
  { key: 'battery', label: 'Batería', unit: '%', token: '--accent-green', minSpan: 10, cap: 100 },
  { key: 'fuel', label: 'Depósito', unit: '%', token: '--accent-amber', minSpan: 4, cap: 100 },
  { key: 'speed', label: 'Velocidad', unit: 'km/h', token: null, fromZero: true, step: 20, minSpan: 40 },
  // on or off, not a quantity: a thin strip, filled while the engine ran. Each point's state holds until the next point (the car
  // reports it in each reading); between two points with no state nothing is drawn
  { key: 'engine', label: 'Motor de gasolina', token: '--fuel', onoff: true },
];
const DRIVE_CHART_PLOT_H = 52;        // the height of one strip's plot, in CSS pixels (it does not grow with the text size)
const DRIVE_CHART_ONOFF_H = 12;       // the height of an on/off strip

let driveChart = null;                // what is drawn now: { points, times, strips, geometry…, still (the picture without the line) }

/** The lowest and highest value a strip's scale shows: whole numbers around the data, never a flat line pressed on an edge. */
function driveChartRange(strip, values) {
  const present = values.filter((v) => v !== null);
  let lo = Math.floor(Math.min(...present));
  let hi = Math.ceil(Math.max(...present));
  if (strip.fromZero) {
    lo = 0;
    hi = Math.max(strip.minSpan, Math.ceil(hi / strip.step) * strip.step);
    return [lo, hi];
  }
  const short = strip.minSpan - (hi - lo);
  if (short > 0) { lo -= Math.floor(short / 2); hi += Math.ceil(short / 2); }
  if (lo < 0) { hi -= lo; lo = 0; }
  if (strip.cap !== undefined && hi > strip.cap) { lo = Math.max(0, lo - (hi - strip.cap)); hi = strip.cap; }
  return [lo, hi];
}

/** The strips this trip has data for: a measure needs two points; a tank that reads 0 all the way is a car without one. */
function driveChartStrips(points) {
  const strips = [];
  for (const strip of DRIVE_CHART_STRIPS) {
    if (strip.onoff) {
      const states = points.map((p) => (typeof p[strip.key] === 'boolean' ? p[strip.key] : null));
      if (states.filter((v) => v !== null).length >= 2) strips.push({ ...strip, values: states, plotH: DRIVE_CHART_ONOFF_H });
      continue;
    }
    const values = points.map((p) => (typeof p[strip.key] === 'number' && Number.isFinite(p[strip.key]) ? p[strip.key] : null));
    const present = values.filter((v) => v !== null);
    if (present.length < 2) continue;
    if (strip.key === 'fuel' && Math.max(...present) <= 0) continue;
    const [lo, hi] = driveChartRange(strip, values);
    strips.push({ ...strip, values, lo, hi, plotH: DRIVE_CHART_PLOT_H, first: present[0], last: present[present.length - 1], max: Math.max(...present) });
  }
  return strips;
}

/** A value with its unit, as the rest of the page writes it («62 %», «112 km/h»); an on/off strip says «Encendido» or «Apagado». */
function driveChartValue(strip, value) {
  if (strip.onoff) return value ? t('Encendido') : t('Apagado');
  return `${Math.round(value)} ${strip.unit}`;
}

/** The spans of time (index of the first point, index of the next one) during which an on/off strip was on. */
function driveChartOnSpans(values) {
  const spans = [];
  for (let i = 0; i < values.length - 1; i++) {
    if (values[i] !== true) continue;
    const last = spans[spans.length - 1];
    if (last && last[1] === i) last[1] = i + 1; else spans.push([i, i + 1]);
  }
  return spans;
}

/** What a screen reader hears instead of the picture: where each measure started and ended. */
function driveChartSummary(strips, times) {
  const said = strips.map((s) => {
    if (s.onoff) {
      const minutes = Math.round(driveChartOnSpans(s.values).reduce((sum, [a, b]) => sum + (times[b] - times[a]), 0) / 60000);
      return minutes > 0 ? t('motor de gasolina encendido {p0} min', { p0: minutes }) : t('motor de gasolina apagado');
    }
    return s.key === 'speed'
      ? t('velocidad hasta {p0} km/h', { p0: Math.round(s.max) })
      : t('{p0} del {p1} % al {p2} %', { p0: t(s.label).toLowerCase(), p1: Math.round(s.first), p2: Math.round(s.last) });
  });
  return t('Evolución del viaje: {p0}.', { p0: said.join(', ') });
}

/** Draws the chart of a trip's points (those of the route's slider) or hides it when there is nothing to draw. */
function renderDriveChart(points) {
  const box = document.getElementById('routeChart');
  const canvas = document.getElementById('routeChartCanvas');
  if (!box || !canvas) return;
  driveChart = null;
  const times = (points || []).map((p) => serverDate(p.ts).getTime());
  const strips = points && points.length >= 3 && times[times.length - 1] > times[0] ? driveChartStrips(points) : [];
  box.hidden = !strips.length;
  if (!strips.length) return;

  const scale = textScale();                       // the person's text size, read once per drawing
  const headH = Math.round(20 * scale);            // the strip's name and its value at the line
  const gap = 10;
  const axisH = Math.round(20 * scale);            // the hours, under the last strip
  const total = strips.reduce((sum, s) => sum + headH + s.plotH, 0) + (strips.length - 1) * gap + axisH;
  const { ctx, width, height } = setupChartCanvas(canvas, total, { fallbackWidth: 320, round: true });
  const colors = chartThemeColors();
  const ink = getComputedStyle(document.documentElement).getPropertyValue('--text-primary').trim() || (colors.light ? '#111' : '#f5f5f7');
  const surface = getComputedStyle(canvas.closest('.modal-card') || document.body).backgroundColor || (colors.light ? '#fff' : '#1c1c1e');

  const hourLabel = (ms) => serverDate(ms).toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit' });
  ctx.font = chartFont(11, scale);
  const hourWidth = Math.max(ctx.measureText(hourLabel(times[0])).width, ctx.measureText(hourLabel(times[times.length - 1])).width);
  const widest = Math.max(0, ...strips.filter((s) => !s.onoff).map((s) => Math.max(ctx.measureText(String(s.lo)).width, ctx.measureText(String(s.hi)).width)));
  const left = Math.ceil(widest) + 10;
  const right = Math.max(8, Math.ceil(hourWidth / 2) + 2);
  const plotW = width - left - right;
  const minT = times[0];
  const maxT = times[times.length - 1];
  const xOf = (ms) => left + plotW * ((ms - minT) / (maxT - minT));
  let y = 0;
  strips.forEach((s) => {
    s.top = y + headH;
    y = s.top + s.plotH + gap;
    s.color = s.token ? themeColor(s.token) : themeAccent();
    s.fill = s.token ? themeColor(s.token, 0.14) : themeAccent(0.14);
    s.yOf = (v) => s.top + s.plotH * (1 - (v - s.lo) / (s.hi - s.lo));
  });
  const engine = strips.find((s) => s.onoff);
  const engineSpans = engine ? driveChartOnSpans(engine.values) : [];

  for (const s of strips) {
    // the strip's name, with a stroke of its colour (the name wears the text's ink, not the line's)
    ctx.strokeStyle = s.color;
    ctx.lineWidth = 2;
    ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(left + 1, s.top - headH / 2);
    ctx.lineTo(left + 15, s.top - headH / 2);
    ctx.stroke();
    ctx.fillStyle = colors.text;
    ctx.font = chartFont(12, scale, '600');
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(t(s.label), left + 21, s.top - headH / 2);

    if (s.onoff) {
      // a thin line where the engine was off, a full bar while it ran; each stretch of one state drawn in one piece (no seams)
      for (let i = 0; i < s.values.length - 1;) {
        const state = s.values[i];
        let j = i + 1;
        while (j < s.values.length - 1 && s.values[j] === state) j++;
        if (state !== null) {
          const x0 = xOf(times[i]), x1 = xOf(times[j]);
          ctx.fillStyle = state ? s.color : colors.grid;
          ctx.fillRect(x0, state ? s.top : s.top + s.plotH / 2 - 1, Math.max(1, x1 - x0), state ? s.plotH : 2);
        }
        i = j;
      }
      continue;
    }

    // while the petrol engine ran, a faint shade of its colour behind this measure
    if (engineSpans.length) {
      ctx.fillStyle = themeColor(engine.token, 0.1);
      for (const [a, b] of engineSpans) ctx.fillRect(xOf(times[a]), s.top, Math.max(1, xOf(times[b]) - xOf(times[a])), s.plotH);
    }

    // its scale: the highest and the lowest value, each on a hairline
    ctx.lineWidth = 1;
    ctx.strokeStyle = colors.grid;
    ctx.font = chartFont(11, scale);
    ctx.textAlign = 'right';
    for (const [value, y] of [[s.hi, s.top], [s.lo, s.top + s.plotH]]) {
      ctx.beginPath();
      ctx.moveTo(left, Math.round(y) + 0.5);
      ctx.lineTo(left + plotW, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.textBaseline = value === s.hi ? 'top' : 'bottom';
      ctx.fillText(String(value), left - 6, value === s.hi ? y - 1 : y + 1);
    }

    // the measure itself: a line through the points that have it (and, from zero, the area under it)
    const drawn = s.values.map((v, i) => (v === null ? null : [xOf(times[i]), s.yOf(v)])).filter(Boolean);
    if (s.fromZero) {
      ctx.beginPath();
      ctx.moveTo(drawn[0][0], s.top + s.plotH);
      drawn.forEach(([x, y]) => ctx.lineTo(x, y));
      ctx.lineTo(drawn[drawn.length - 1][0], s.top + s.plotH);
      ctx.closePath();
      ctx.fillStyle = s.fill;
      ctx.fill();
    }
    ctx.beginPath();
    drawn.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    ctx.strokeStyle = s.color;
    ctx.stroke();
  }

  // the hours, under the last strip
  ctx.fillStyle = colors.text;
  ctx.font = chartFont(11, scale);
  ctx.textAlign = 'center';
  ctx.textBaseline = 'bottom';
  const ticks = chartTickCount(Math.min(4, Math.max(1, Math.floor(plotW / 90))), hourWidth, plotW);
  for (let i = 0; i <= ticks; i++) ctx.fillText(hourLabel(minT + (maxT - minT) * (i / ticks)), left + plotW * (i / ticks), height - 1);

  // the picture so far is kept: moving the line only pastes it back and draws the line on top
  const still = document.createElement('canvas');
  still.width = canvas.width;
  still.height = canvas.height;
  still.getContext('2d').drawImage(canvas, 0, 0);
  driveChart = { points, times, strips, ctx, canvas, still, width, height, left, plotW, headH, scale, xOf, ink, surface, text: colors.text };
  describeChargeChart(canvas, driveChartSummary(strips, times));

  // A finger (or the mouse, pressed) on the chart moves the trip to the nearest point in time
  const seek = (e) => {
    if (!driveChart || (e.pointerType === 'mouse' && e.type === 'pointermove' && e.buttons === 0)) return;
    const x = e.clientX - canvas.getBoundingClientRect().left;
    const at = minT + Math.min(1, Math.max(0, (x - left) / plotW)) * (maxT - minT);
    let nearest = 0;
    for (let i = 1; i < times.length; i++) if (Math.abs(times[i] - at) < Math.abs(times[nearest] - at)) nearest = i;
    if (typeof stopRouteReplay === 'function') stopRouteReplay();
    seekRouteReplay(nearest);
  };
  canvas.onpointerdown = canvas.onpointermove = seek;
  markDriveChart(typeof routeReplay !== 'undefined' ? routeReplay.index : 0);
}

/** Moves the chart's line to point `index`: every strip gets a dot on its line and its value written beside its name. */
function markDriveChart(index) {
  const c = driveChart;
  if (!c || !c.points[index]) return;
  const { ctx } = c;
  ctx.save();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, c.canvas.width, c.canvas.height);
  ctx.drawImage(c.still, 0, 0);
  ctx.restore();
  const x = c.xOf(c.times[index]);
  const last = c.strips[c.strips.length - 1];
  ctx.strokeStyle = c.text;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(Math.round(x) + 0.5, c.strips[0].top);
  ctx.lineTo(Math.round(x) + 0.5, last.top + last.plotH);
  ctx.stroke();
  for (const s of c.strips) {
    const value = s.values[index];
    if (value === null) continue;
    if (s.onoff) {                                 // no dot on an on/off strip: only its state, beside its name
      ctx.fillStyle = c.ink;
      ctx.font = chartFont(12, c.scale, '700');
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      ctx.fillText(driveChartValue(s, value), c.left + c.plotW, s.top - c.headH / 2);
      continue;
    }
    ctx.beginPath();                               // a ring of the window's own colour keeps the dot apart from its line
    ctx.arc(x, s.yOf(value), 6, 0, Math.PI * 2);
    ctx.fillStyle = c.surface;
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, s.yOf(value), 4, 0, Math.PI * 2);
    ctx.fillStyle = s.color;
    ctx.fill();
    ctx.fillStyle = c.ink;
    ctx.font = chartFont(12, c.scale, '700');
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    ctx.fillText(driveChartValue(s, value), c.left + c.plotW, s.top - c.headH / 2);
  }
}

// The window's width changed (a phone turned, a browser window resized): the chart is drawn again for it
window.addEventListener('resize', () => {
  const modal = document.getElementById('routeMapModal');
  if (driveChart && modal && modal.classList.contains('open')) renderDriveChart(driveChart.points);
});
