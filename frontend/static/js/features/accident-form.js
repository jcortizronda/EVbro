/* EVbro — Accident statement («parte amistoso»): the pieces both pages use (services/accident_reports.py).
 *   * the app's wizard (features/accident-report.js), for the car's driver (side A), and
 *   * the other driver's public page (`/p/<token>`, templates/accident.html), which calls `AccidentForm.publicPage()`.
 * The form follows the European accident statement (boxes 1–15). Everything here builds HTML with Spanish texts between tags (core/i18n.js
 * translates them as they are added, on both pages) and wires its own listeners: the public page has no core/actions.js.
 * (Classic script: it only sets `window.AccidentForm`.)
 */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // Box 12, in the order and with the numbers of the paper form
  const CIRCUMSTANCES = [
    'Estaba estacionado/parado',
    'Salía de un estacionamiento/abriendo puerta',
    'Iba a estacionar',
    'Salía de un aparcamiento, de un lugar privado, de un camino de tierra',
    'Entraba a un aparcamiento, a un lugar privado, a un camino de tierra',
    'Entraba a una plaza de sentido giratorio',
    'Circulaba por una plaza de sentido giratorio',
    'Colisionó en la parte de atrás al otro vehículo que circulaba en el mismo sentido y en el mismo carril',
    'Circulaba en el mismo sentido y en carril diferente',
    'Cambiaba de carril',
    'Adelantaba',
    'Giraba a la derecha',
    'Giraba a la izquierda',
    'Daba marcha atrás',
    'Invadía la parte reservada a la circulación en sentido inverso',
    'Venía de la derecha (en un cruce)',
    'No respetó la señal de preferencia o semáforo en rojo',
  ];

  // Boxes 6 to 9 of each side: [key, label, type]
  const SECTIONS = [
    ['policyholder', 6, 'Asegurado / tomador del seguro', [
      ['surname', 'Apellidos'], ['name', 'Nombre'], ['address', 'Dirección'], ['postcode', 'Código postal'], ['country', 'País'],
      ['phone_email', 'Teléfono o e-mail', 'text', 'tel']]],
    ['vehicle', 7, 'Vehículo', [
      ['make_model', 'Marca y modelo'], ['plate', 'Matrícula'], ['plate_country', 'País de matrícula'],
      ['trailer_plate', 'Matrícula del remolque'], ['trailer_country', 'País de matrícula del remolque']]],
    ['insurer', 8, 'Compañía de seguros', [
      ['name', 'Compañía'], ['policy_number', 'Nº de póliza'], ['green_card', 'Nº de Carta Verde'],
      ['valid_from', 'Carta Verde válida desde', 'date'], ['valid_to', 'Carta Verde válida hasta', 'date'],
      ['agency', 'Agencia, oficina o corredor'], ['agency_address', 'Dirección de la agencia'], ['agency_country', 'País de la agencia'],
      ['agency_phone_email', 'Teléfono o e-mail de la agencia'], ['own_damage_covered', '¿Cubre la póliza los daños propios?', 'bool']]],
    ['driver', 9, 'Conductor', [
      ['surname', 'Apellidos'], ['name', 'Nombre'], ['birth_date', 'Fecha de nacimiento', 'date'], ['address', 'Dirección'],
      ['country', 'País'], ['phone_email', 'Teléfono o e-mail', 'text', 'tel'], ['licence_number', 'Nº del permiso de conducir'],
      ['licence_category', 'Categoría (A, B…)'], ['licence_valid_until', 'Permiso válido hasta', 'date']]],
  ];

  const get = (obj, path) => path.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj);
  function set(obj, path, value) {
    const keys = path.split('.');
    let o = obj;
    for (const k of keys.slice(0, -1)) { if (o[k] == null || typeof o[k] !== 'object') o[k] = {}; o = o[k]; }
    o[keys[keys.length - 1]] = value;
  }
  const clone = (x) => JSON.parse(JSON.stringify(x || {}));

  // ───────────────────────── fields ─────────────────────────
  function field(path, label, type, value, extra) {
    const id = 'acc_' + path.replace(/\./g, '_');
    if (type === 'bool') {
      const v = value === true ? 'yes' : value === false ? 'no' : '';
      return `<label class="acc-field" for="${id}"><span>${esc(label)}</span>`
        + `<select id="${id}" class="acc-input" data-path="${path}" data-type="bool">`
        + `<option value=""${v === '' ? ' selected' : ''}>—</option><option value="no"${v === 'no' ? ' selected' : ''}>No</option>`
        + `<option value="yes"${v === 'yes' ? ' selected' : ''}>Sí</option></select></label>`;
    }
    if (type === 'area') {
      return `<label class="acc-field acc-wide" for="${id}"><span>${esc(label)}</span>`
        + `<textarea id="${id}" class="acc-input" rows="3" data-path="${path}" maxlength="${extra || 400}">${esc(value || '')}</textarea></label>`;
    }
    const mode = extra === 'tel' ? ' inputmode="tel"' : '';
    return `<label class="acc-field" for="${id}"><span>${esc(label)}</span>`
      + `<input id="${id}" class="acc-input" type="${type || 'text'}" data-path="${path}" value="${esc(value || '')}"${mode} autocomplete="off"></label>`;
  }

  function sideHtml(side, data, opts) {
    const only = (opts && opts.sections) || null;
    return SECTIONS.filter(([key]) => !only || only.includes(key)).map(([key, n, title, items]) => `<fieldset class="acc-block">`
      + `<legend><span class="acc-num">${n}</span>${esc(title)}</legend><div class="acc-grid">`
      + items.map(([k, label, type, extra]) => field(`${side}.${key}.${k}`, label, type, get(data, `${side}.${key}.${k}`), extra)).join('')
      + `</div></fieldset>`).join('');
  }

  function accidentHtml(data) {
    const a = 'accident';
    return `<fieldset class="acc-block"><legend><span class="acc-num">1</span>Fecha y hora</legend><div class="acc-grid">`
      + field(`${a}.date`, 'Fecha del accidente', 'date', get(data, `${a}.date`)) + field(`${a}.time`, 'Hora', 'time', get(data, `${a}.time`))
      + `</div></fieldset><fieldset class="acc-block"><legend><span class="acc-num">2</span>Lugar</legend><div class="acc-grid">`
      + field(`${a}.place`, 'Lugar (calle, carretera, km…)', 'text', get(data, `${a}.place`)) + field(`${a}.country`, 'País', 'text', get(data, `${a}.country`))
      + `</div></fieldset><fieldset class="acc-block"><legend><span class="acc-num">3</span>Heridos</legend><div class="acc-grid">`
      + field(`${a}.injuries`, '¿Hay heridos, aunque sean leves?', 'bool', get(data, `${a}.injuries`))
      + `</div></fieldset><fieldset class="acc-block"><legend><span class="acc-num">4</span>Daños materiales</legend><div class="acc-grid">`
      + field(`${a}.other_vehicles_damaged`, '¿Daños a otros vehículos, además de A y B?', 'bool', get(data, `${a}.other_vehicles_damaged`))
      + field(`${a}.other_objects_damaged`, '¿Daños a objetos que no son vehículos?', 'bool', get(data, `${a}.other_objects_damaged`))
      + `</div></fieldset><fieldset class="acc-block"><legend><span class="acc-num">5</span>Testigos</legend><div class="acc-grid">`
      + field(`${a}.witnesses`, 'Nombre, dirección y teléfono de los testigos', 'area', get(data, `${a}.witnesses`), 400)
      + `</div></fieldset>`;
  }

  function damageHtml(side, data) {
    return `<div class="acc-grid">` + field(`${side}.damage`, 'Daños visibles en este vehículo', 'area', get(data, `${side}.damage`), 400)
      + field(`${side}.remarks`, 'Observaciones', 'area', get(data, `${side}.remarks`), 600) + `</div>`;
  }

  /** Copies what the fields under `root` hold into `data` (a copy is returned). */
  function read(root, data) {
    const out = clone(data);
    root.querySelectorAll('[data-path]').forEach((el) => {
      let value = el.value;
      if (el.dataset.type === 'bool') value = value === 'yes' ? true : value === 'no' ? false : null;
      else value = value.trim() || null;
      set(out, el.dataset.path, value);
    });
    root.querySelectorAll('[data-circ]').forEach((box) => {
      const side = box.dataset.circ;
      if (!out[side]) out[side] = {};
      if (!Array.isArray(out[side]._circ)) out[side]._circ = [];
      if (box.checked) out[side]._circ.push(Number(box.value));
    });
    for (const side of ['a', 'b']) {
      if (out[side] && Array.isArray(out[side]._circ)) { out[side].circumstances = out[side]._circ; delete out[side]._circ; }
    }
    return out;
  }

  // ───────────────────────── box 12: circumstances ─────────────────────────
  function circumstancesHtml(data, sides, editable) {
    const has = (side, n) => ((get(data, `${side}.circumstances`) || []).includes(n));
    const box = (side, n) => {
      const on = sides.includes(side);
      if (!on) return '<span class="acc-circ-box"></span>';
      const dis = editable[side] ? '' : ' disabled';
      return `<span class="acc-circ-box"><input type="checkbox" data-circ="${side}" value="${n}"${has(side, n) ? ' checked' : ''}${dis} aria-label="${esc(side.toUpperCase())} ${n}"></span>`;
    };
    const head = `<div class="acc-circ-head"><span class="acc-circ-side acc-a">A</span><span>Marca lo que hacía cada vehículo</span><span class="acc-circ-side acc-b">B</span></div>`;
    const rows = CIRCUMSTANCES.map((text, i) => `<label class="acc-circ-row">${box('a', i + 1)}<span class="acc-circ-n">${i + 1}</span>`
      + `<span class="acc-circ-text">${esc(text)}</span>${box('b', i + 1)}</label>`).join('');
    return `<div class="acc-circ">${head}${rows}</div><p class="acc-circ-count" data-circ-count></p>`;
  }

  function wireCircumstances(root) {
    const count = root.querySelector('[data-circ-count]');
    const update = () => {
      if (!count) return;
      const n = (side) => root.querySelectorAll(`[data-circ="${side}"]:checked`).length;
      const parts = [];
      if (root.querySelector('[data-circ="a"]')) parts.push(t('A: {n} casillas marcadas', { n: n('a') }));
      if (root.querySelector('[data-circ="b"]')) parts.push(t('B: {n} casillas marcadas', { n: n('b') }));
      count.textContent = parts.join(' · ');
    };
    root.addEventListener('change', (e) => { if (e.target.matches('[data-circ]')) update(); });
    update();
  }

  // ───────────────────────── box 10: point of initial impact ─────────────────────────
  const CAR_SVG = '<svg viewBox="0 0 100 200" class="acc-car" aria-hidden="true">'
    + '<rect x="18" y="8" width="64" height="184" rx="26" fill="none" stroke="currentColor" stroke-width="3"/>'
    + '<path d="M26 58 Q50 44 74 58 L70 80 Q50 72 30 80 Z" fill="none" stroke="currentColor" stroke-width="2.5"/>'
    + '<path d="M30 150 Q50 158 70 150 L74 168 Q50 178 26 168 Z" fill="none" stroke="currentColor" stroke-width="2.5"/>'
    + '<rect x="10" y="40" width="8" height="26" rx="3" fill="currentColor"/><rect x="82" y="40" width="8" height="26" rx="3" fill="currentColor"/>'
    + '<rect x="10" y="134" width="8" height="26" rx="3" fill="currentColor"/><rect x="82" y="134" width="8" height="26" rx="3" fill="currentColor"/>'
    + '<g class="acc-impact" hidden><circle r="9" fill="#e5484d" opacity="0.25"/><circle r="4.5" fill="#e5484d"/></g></svg>';

  /** A car seen from above (front at the top): touching it sets where the first impact was. Returns {value()}. */
  function impactPicker(host, point, editable) {
    host.innerHTML = `<div class="acc-impact-box">${CAR_SVG}<span class="acc-impact-front">Delante</span></div>`
      + (editable ? '<p class="acc-hint">Toca el dibujo donde fue el primer golpe.</p>' : '');
    const svg = host.querySelector('svg');
    const mark = host.querySelector('.acc-impact');
    let value = point && typeof point.x === 'number' ? { x: point.x, y: point.y } : null;
    const draw = () => {
      if (!value) { mark.setAttribute('hidden', ''); return; }
      mark.removeAttribute('hidden');
      mark.setAttribute('transform', `translate(${(value.x * 100).toFixed(1)} ${(value.y * 200).toFixed(1)})`);
    };
    if (editable) {
      svg.addEventListener('pointerdown', (e) => {
        const r = svg.getBoundingClientRect();
        value = { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
        draw();
      });
    }
    draw();
    return { value: () => value };
  }

  // ───────────────────────── drawing: signature and sketch ─────────────────────────
  /** A canvas to draw on with a finger. Strokes are kept normalised (0..1) so they redraw at any size. */
  function pad(canvas, opts) {
    const o = Object.assign({ strokes: [], width: 2.6, grid: false }, opts || {});
    let strokes = clone(o.strokes || []);
    if (!Array.isArray(strokes)) strokes = [];
    let current = null;
    const ctx = canvas.getContext('2d');
    const ink = () => getComputedStyle(canvas).color || '#111';

    function size() {
      const r = canvas.getBoundingClientRect();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.max(1, Math.round(r.width * dpr));
      canvas.height = Math.max(1, Math.round(r.height * dpr));
      redraw();
    }
    function redraw() {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (o.grid) {
        ctx.strokeStyle = 'rgba(127,127,127,0.18)';
        ctx.lineWidth = 1;
        const step = canvas.width / 16;
        for (let x = step; x < canvas.width; x += step) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, canvas.height); ctx.stroke(); }
        for (let y = step; y < canvas.height; y += step) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(canvas.width, y); ctx.stroke(); }
      }
      ctx.strokeStyle = ink();
      ctx.lineWidth = o.width * Math.min(2, window.devicePixelRatio || 1);
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      for (const s of strokes) drawStroke(s);
    }
    function drawStroke(s) {
      if (!s.length) return;
      ctx.beginPath();
      ctx.moveTo(s[0][0] * canvas.width, s[0][1] * canvas.height);
      if (s.length === 1) ctx.lineTo(s[0][0] * canvas.width + 0.5, s[0][1] * canvas.height + 0.5);
      for (const p of s.slice(1)) ctx.lineTo(p[0] * canvas.width, p[1] * canvas.height);
      ctx.stroke();
    }
    function at(e) {
      const r = canvas.getBoundingClientRect();
      return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))];
    }
    canvas.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      canvas.setPointerCapture && canvas.setPointerCapture(e.pointerId);
      current = [at(e)];
      strokes.push(current);
      redraw();
    });
    canvas.addEventListener('pointermove', (e) => {
      if (!current) return;
      e.preventDefault();
      const p = at(e);
      const last = current[current.length - 1];
      if (Math.abs(p[0] - last[0]) + Math.abs(p[1] - last[1]) < 0.002) return;
      current.push(p);
      if (current.length > 600) { current = [p]; strokes.push(current); }
      redraw();
    });
    const end = () => { current = null; if (typeof o.onChange === 'function') o.onChange(); };
    canvas.addEventListener('pointerup', end);
    canvas.addEventListener('pointercancel', end);
    if ('ResizeObserver' in window) new ResizeObserver(size).observe(canvas);
    size();
    const round = (s) => s.map((p) => [Math.round(p[0] * 10000) / 10000, Math.round(p[1] * 10000) / 10000]);
    return {
      clear() { strokes = []; redraw(); if (typeof o.onChange === 'function') o.onChange(); },
      undo() { strokes.pop(); redraw(); if (typeof o.onChange === 'function') o.onChange(); },
      empty: () => strokes.length === 0,
      strokes: () => strokes.map(round),
      png() {
        // the ink in black on a transparent background, whatever the theme (it goes on white paper)
        const out = document.createElement('canvas');
        out.width = canvas.width; out.height = canvas.height;
        const c = out.getContext('2d');
        c.strokeStyle = '#111'; c.lineWidth = o.width * 2; c.lineCap = 'round'; c.lineJoin = 'round';
        for (const s of strokes) {
          if (!s.length) continue;
          c.beginPath(); c.moveTo(s[0][0] * out.width, s[0][1] * out.height);
          for (const p of s.slice(1)) c.lineTo(p[0] * out.width, p[1] * out.height);
          c.stroke();
        }
        return out.toDataURL('image/png');
      },
      redraw,
    };
  }

  // ───────────────────────── review before signing ─────────────────────────
  const yesNo = (v) => (v === true ? 'Sí' : v === false ? 'No' : '—');
  // an ISO day (2026-12-04) as the reader writes dates; anything else as it is
  const day = (v) => {
    if (!v || !/^\d{4}-\d{2}-\d{2}$/.test(v)) return v;
    const d = new Date(v + 'T00:00:00');
    return isNaN(d) ? v : d.toLocaleDateString(document.documentElement.lang || undefined);
  };
  function dl(rows) {
    const shown = rows.filter(([, v]) => v !== null && v !== undefined && v !== '');
    if (!shown.length) return '<p class="acc-muted">Sin datos.</p>';
    return '<dl class="acc-dl">' + shown.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('') + '</dl>';
  }
  function sideSummary(data, side) {
    const s = (data && data[side]) || {};
    const rows = [];
    for (const [key, , , items] of SECTIONS) {
      for (const [k, label, type] of items) {
        const v = get(s, `${key}.${k}`);
        rows.push([label, type === 'bool' ? (v == null ? null : yesNo(v)) : type === 'date' ? day(v) : v]);
      }
    }
    rows.push(['Daños visibles en este vehículo', s.damage], ['Observaciones', s.remarks]);
    const circ = (s.circumstances || []).map((n) => `<li><span class="acc-num">${Number(n)}</span>${esc(CIRCUMSTANCES[n - 1] || '')}</li>`).join('');
    return dl(rows) + `<h5 class="acc-sub">Circunstancias (12)</h5>`
      + (circ ? `<ul class="acc-circ-list">${circ}</ul>` : '<p class="acc-muted">Ninguna marcada.</p>');
  }

  /** The whole statement, to read before signing. `sketchId`: a canvas id where the sketch is drawn afterwards (drawSketch). */
  function summaryHtml(data, sketchId) {
    const acc = (data && data.accident) || {};
    return `<section class="acc-sum"><h4>El accidente</h4>`
      + dl([['Fecha del accidente', day(acc.date)], ['Hora', acc.time], ['Lugar', acc.place], ['País', acc.country],
        ['¿Hay heridos, aunque sean leves?', acc.injuries == null ? null : yesNo(acc.injuries)],
        ['¿Daños a otros vehículos, además de A y B?', acc.other_vehicles_damaged == null ? null : yesNo(acc.other_vehicles_damaged)],
        ['¿Daños a objetos que no son vehículos?', acc.other_objects_damaged == null ? null : yesNo(acc.other_objects_damaged)],
        ['Testigos', acc.witnesses]])
      + `</section><section class="acc-sum acc-sum-a"><h4>Vehículo A</h4>${sideSummary(data, 'a')}</section>`
      + `<section class="acc-sum acc-sum-b"><h4>Vehículo B</h4>${sideSummary(data, 'b')}</section>`
      + (sketchId ? `<section class="acc-sum"><h4>Croquis (13)</h4><canvas id="${esc(sketchId)}" class="acc-sketch acc-sketch-ro"></canvas></section>` : '');
  }

  function drawSketch(canvas, strokes) {
    if (!canvas) return;
    pad(canvas, { strokes: strokes || [], grid: true }).redraw();      // .acc-sketch-ro: not drawable (CSS)
  }

  // ───────────────────────── the other driver's page (/p/<token>) ─────────────────────────
  function publicPage(root) {
    const token = location.pathname.split('/')[2] || '';
    const base = `/p/${encodeURIComponent(token)}`;
    const STEPS = [['data', 'Tus datos (vehículo B)'], ['circ', 'Qué hacía tu vehículo'], ['impact', 'Golpe y daños']];
    let state = null;
    let step = 0;
    let model = {};
    let impact = null;
    let signature = null;
    let timer = null;
    let busy = false;

    async function call(method, path, body) {
      const res = await fetch(base + path, { method, headers: body ? { 'Content-Type': 'application/json' } : undefined,
        body: body ? JSON.stringify(body) : undefined, credentials: 'omit' });
      const data = await res.json().catch(() => ({}));
      return { ok: res.ok, status: res.status, data };
    }

    function gone() {
      clearInterval(timer);
      root.innerHTML = '<div class="acc-panel"><h2>Este enlace ya no sirve</h2>'
        + '<p>Este enlace no existe o ya ha terminado. Si el otro conductor ha seguido el parte desde su móvil, no tienes que hacer nada más.</p></div>';
    }

    function collect() {
      const body = root.querySelector('[data-step-body]');
      if (!body) return;
      model = read(body, model);
      if (impact) set(model, 'b.impact', impact.value());
    }

    async function save(ready) {
      collect();
      const r = await call('PUT', '/side', { side: model.b || {}, ready: !!ready });
      if (r.status === 404) { gone(); return false; }
      if (!r.ok) { flash(r.data.detail || t('No se pudo guardar.')); return false; }
      return true;
    }

    function flash(text) {
      const box = root.querySelector('[data-msg]');
      if (box) { box.textContent = text; box.hidden = false; }
    }

    function renderFill() {
      const [key, title] = STEPS[step];
      let body = '';
      if (key === 'data') body = sideHtml('b', model);
      if (key === 'circ') body = circumstancesHtml(model, ['b'], { b: true });
      if (key === 'impact') {
        body = '<fieldset class="acc-block"><legend><span class="acc-num">10</span>Punto del primer golpe</legend><div data-impact></div></fieldset>'
          + '<fieldset class="acc-block"><legend><span class="acc-num">11</span>Daños y observaciones</legend>' + damageHtml('b', model) + '</fieldset>';
      }
      root.innerHTML = `<div class="acc-panel"><p class="acc-step">${esc(t('Paso {n} de {total}', { n: step + 1, total: STEPS.length }))}</p>`
        + `<h2>${esc(title)}</h2><div data-step-body>${body}</div><p class="acc-msg" data-msg hidden></p>`
        + '<div class="acc-nav">' + (step > 0 ? '<button type="button" class="acc-btn" data-act="back">Atrás</button>' : '<span></span>')
        + (step < STEPS.length - 1 ? '<button type="button" class="acc-btn acc-btn-primary" data-act="next">Siguiente</button>'
          : '<button type="button" class="acc-btn acc-btn-primary" data-act="ready">He terminado</button>') + '</div></div>';
      impact = null;
      if (key === 'circ') wireCircumstances(root);
      if (key === 'impact') impact = impactPicker(root.querySelector('[data-impact]'), get(model, 'b.impact'), true);
      window.scrollTo(0, 0);
    }

    function renderWait() {
      root.innerHTML = '<div class="acc-panel"><h2>Ya está tu parte</h2>'
        + '<p>Ahora el otro conductor termina el resto (el croquis, las fotos…) y lo pasa a firmar. Esta página se pondrá sola en la firma: no la cierres.</p><p class="acc-wait"><span class="acc-spinner"></span>Esperando…</p>'
        + '<div class="acc-nav"><button type="button" class="acc-btn" data-act="edit">Cambiar mis datos</button><span></span></div></div>';
    }

    function renderSign() {
      root.innerHTML = '<div class="acc-panel"><h2>Revisa y firma</h2>'
        + '<p>Lee el parte entero. Al firmar, confirmas que lo que dice es lo que ha pasado (no que admitas la culpa).</p>' + summaryHtml(state.data, 'accSketchView')
        + '<fieldset class="acc-block"><legend><span class="acc-num">15</span>Tu firma (conductor B)</legend>'
        + '<canvas class="acc-sign" data-sign></canvas><div class="acc-pad-actions"><button type="button" class="acc-btn acc-btn-sm" data-act="clear">Borrar</button></div>'
        + '</fieldset><p class="acc-msg" data-msg hidden></p>'
        + '<div class="acc-nav"><span></span><button type="button" class="acc-btn acc-btn-primary" data-act="sign">Firmar</button></div></div>';
      drawSketch(document.getElementById('accSketchView'), get(state.data, 'sketch.strokes'));
      signature = pad(root.querySelector('[data-sign]'), { width: 2.4 });
    }

    function renderSigned() {
      root.innerHTML = '<div class="acc-panel"><h2>Has firmado</h2><p>Falta la firma del otro conductor. Cuando firme, aquí podrás descargar el PDF.</p>'
        + '<p class="acc-wait"><span class="acc-spinner"></span>Esperando…</p></div>';
    }

    function renderDone() {
      clearInterval(timer);
      root.innerHTML = '<div class="acc-panel"><h2>Parte firmado por los dos</h2>'
        + '<p>Descarga el PDF y guárdalo: es tu copia del parte. El enlace deja de funcionar dentro de unos días.</p>'
        + `<a class="acc-btn acc-btn-primary acc-btn-block" href="${base}/pdf" download>Descargar el PDF</a></div>`;
    }

    function render() {
      const s = state.stage;
      if (s === 'fill') renderFill();
      else if (s === 'wait') renderWait();
      else if (s === 'sign') renderSign();
      else if (s === 'signed') renderSigned();
      else if (s === 'done') renderDone();
    }

    async function refresh(force) {
      const r = await call('GET', '/state');
      if (r.status === 404) { gone(); return; }
      if (!r.ok) return;
      const changed = !state || state.stage !== r.data.stage || (r.data.stage === 'sign' && state.hash !== r.data.hash);
      state = r.data;
      if (!changed && !force) return;
      if (state.stage === 'fill' && (force || !model.b)) model = { b: clone(state.data.b) };
      render();
    }

    root.addEventListener('click', async (e) => {
      const btn = e.target.closest('[data-act]');
      if (!btn || busy) return;
      const act = btn.dataset.act;
      busy = true;
      try {
        if (act === 'next') { if (await save(false)) { step += 1; renderFill(); } }
        if (act === 'back') { collect(); step -= 1; renderFill(); }
        if (act === 'ready') { if (await save(true)) { await refresh(true); } }
        if (act === 'edit') {
          const r = await call('PUT', '/side', { side: (state.data && state.data.b) || {}, ready: false });
          if (r.status === 404) gone();
          else { step = 0; await refresh(true); }
        }
        if (act === 'clear' && signature) signature.clear();
        if (act === 'sign') {
          if (!signature || signature.empty()) { flash(t('Firma en el recuadro antes de seguir.')); return; }
          const r = await call('POST', '/sign', { png: signature.png(), hash: state.hash });
          if (r.status === 404) { gone(); return; }
          if (!r.ok) { flash(r.data.detail || t('No se pudo guardar la firma.')); await refresh(true); return; }
          await refresh(true);
        }
      } catch (err) {
        flash(t('Sin conexión: inténtalo otra vez en un momento.'));
      } finally {
        busy = false;
      }
    });

    refresh(true);
    // while the page is open, it follows the statement (the driver passes it to signing, the other signature arrives…)
    timer = setInterval(() => { if (!busy && state && state.stage !== 'fill') refresh(false); }, 4000);
  }

  window.AccidentForm = {
    CIRCUMSTANCES, SECTIONS, sideHtml, accidentHtml, damageHtml, circumstancesHtml, wireCircumstances, impactPicker, pad, read,
    summaryHtml, drawSketch, publicPage, esc, get, set, clone,
  };
})();
