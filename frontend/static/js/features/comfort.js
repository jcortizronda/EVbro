/* EVbro — buttons with real state (ON/OFF): Confort tab (climate, windows, steering wheel, seats) and the
 * alarm switch on the home tab. (Charging and scheduled charging are handled by charge.js.)
 *
 * The state comes from the car's telemetry (`latestTelemetryData`), NOT from local flags: each button used to
 * toggle its own variable that started empty, so the first tap was always «turn on», it flipped even when the
 * command failed and it did not reflect what the car was doing.
 *
 * After an accepted order the expected state («ON…») is shown until the car confirms it (MQTT push or the
 * next reading) or a minute passes. The Chery gateway only says «accepted»: the car takes 3 to 15 s to
 * carry it out.
 */
(function () {
  'use strict';

  const OPTIMISTIC_TTL_MS = 60000;      // how long the expected state is kept if the car does not confirm it
  const REFRESH_AFTER_MS = 12000;       // an extra reading, when the car should already have carried out the order

  // `rawKeys`: car fields that report this function. If none has arrived, the state is «unknown».
  const SEAT_NAMES = [
    { id: 'driver', cmd: 'conductor', label: 'Conductor' },
    { id: 'passenger', cmd: 'pasajero', label: 'Copiloto' },
    { id: 'rear_left', cmd: 'tras_izq', label: 'Trasero izq.' },
    { id: 'rear_right', cmd: 'tras_der', label: 'Trasero der.' },
  ];
  const SEAT_RAW = {
    heat: { driver: 'dSeatHeatingState', passenger: 'pSeatHeatingState', rear_left: 'lSeatHeatingState2', rear_right: 'rSeatHeatingState2' },
    vent: { driver: 'dSeatVentilateState', passenger: 'pSeatVentilateState', rear_left: 'lSeatVentilateState2', rear_right: 'rSeatVentilateState2' },
  };

  // Demister and steering wheel icons: the window drawing (curved windscreen / rectangular rear window) with three
  // rising heat waves, and a heated steering wheel. They are the usual dashboard pictograms.
  const SVG = (inner) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
  const HEAT_WAVES = (y) => [8.5, 12, 15.5].map((x) => `<path d="M${x} ${y} q1.1 -1.2 0 -2.4 t0 -2.4"/>`).join('');
  const ICONS = {
    windshield: SVG(`<path d="M2.5 19 L5.8 6.2 Q12 3.2 18.2 6.2 L21.5 19 Z"/>${HEAT_WAVES(16)}`),
    // the heated glass: the same windscreen with the heating wires across it, instead of the rising air
    heated: SVG('<path d="M2.5 19 L5.8 6.2 Q12 3.2 18.2 6.2 L21.5 19 Z"/><path d="M6.4 10.5 H17.6 M5.6 13.5 H18.4 M4.9 16.3 H19.1"/>'),
    // air purifier: a leaf
    leaf: SVG('<path d="M5 19 C5 9 11 4 20 4 C20 13 15 19 5 19 Z"/><path d="M5 19 L13.5 10.5"/>'),
    rear: SVG(`<rect x="2.5" y="5" width="19" height="14" rx="3"/>${HEAT_WAVES(16)}`),
    // heat (flame) and ventilation (snowflake): simple pictograms, not relying on the device's emoji font
    flame: SVG('<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>'),
    snow: SVG('<line x1="2" y1="12" x2="22" y2="12"/><line x1="12" y1="2" x2="12" y2="22"/><path d="m20 16-4-4 4-4"/><path d="m4 8 4 4-4 4"/><path d="m16 4-4 4-4-4"/><path d="m8 20 4-4 4 4"/>'),
    wheel: SVG('<circle cx="12" cy="14.5" r="7"/><circle cx="12" cy="14.5" r="1.9"/><path d="M5.2 13.3 L10.1 14 M18.8 13.3 L13.9 14 M12 16.4 V21.5"/><path d="M9 6 q1 -1.1 0 -2.2 t0 -2.2"/><path d="M15 6 q1 -1.1 0 -2.2 t0 -2.2"/>'),
  };

  /** The temperature the climate order carries: the purifier and the demisting travel in it, and without this they would move
   *  the climate to the catalogue's default. */
  const climateParams = () => ({ temperature: currentTargetTemp.toFixed(1) });

  function quickHeatState() {
    const t = (typeof latestTelemetryData !== 'undefined' && latestTelemetryData) || null;
    const raw = t && (t.raw_data || t.raw);
    if (!raw || !['frontHVACState', 'dSeatHeatingState', 'steerWheelHeating'].every((k) => k in raw)) return { on: null, level: null };
    return { on: t.climate_on === true && ((t.seat_heating || {}).driver || 0) > 0 && t.steer_wheel_heat === true, level: null };
  }

  const CONTROLS = [
    { id: 'ac', group: 'ac', label: 'Clima', rawKeys: ['frontHVACState'], read: (t) => t.climate_on,
      on: () => ['clima_on', t('Encender clima a {p0} °C', {p0: historyNum(currentTargetTemp, 1)}), { temperature: currentTargetTemp.toFixed(1) }],
      off: () => ['clima_off', 'Apagar clima', null] },
    // Demisting (air blown at the glass: part of the climate order, which it turns on) and the heated glass are two things the
    // car reports apart: `fWinHeatingState` and `frontWindshieldHeat`. They were one button, «Parabrisas», until 2026-11-21.
    { id: 'defog', group: 'defrost', icon: ICONS.windshield, label: 'Desempañar', hint: 'Aire al parabrisas',
      rawKeys: ['fWinHeatingState'], read: (t) => t.front_defrost,
      on: () => ['desempanar_on', 'Desempañar parabrisas', climateParams()], off: () => ['desempanar_off', 'Apagar desempañado del parabrisas', climateParams()] },
    { id: 'windshield', group: 'defrost', icon: ICONS.heated, label: 'Parabrisas térmico', hint: 'Cristal calefactado',
      rawKeys: ['frontWindshieldHeat'], read: (t) => t.front_windshield_heat,
      on: () => ['defrost_parabrisas', 'Encender parabrisas térmico', null], off: () => ['defrost_parabrisas_off', 'Apagar parabrisas térmico', null] },
    { id: 'rear', group: 'defrost', icon: ICONS.rear, label: 'Luneta trasera', hint: 'Desempañar trasera',
      rawKeys: ['rWinHeatingState'], read: (t) => t.rear_windshield_heat,
      on: () => ['defrost_luneta', 'Desempañar luneta trasera', null], off: () => ['defrost_luneta_off', 'Apagar desempañado de la luneta', null] },
    { id: 'wheel', group: 'defrost', icon: ICONS.wheel, label: 'Volante', hint: 'Calefactado',
      rawKeys: ['steerWheelHeating'], read: (t) => t.steer_wheel_heat,
      on: () => ['volante_caliente', 'Encender volante calefactado', null], off: () => ['volante_caliente_off', 'Apagar volante calefactado', null] },
    // The purifier also travels in the climate order: turning it on turns the climate on, turning it off leaves the climate on
    { id: 'purifier', group: 'defrost', icon: ICONS.leaf, label: 'Purificador', hint: 'Aire del habitáculo',
      rawKeys: ['airPurification'], read: (t) => t.air_purification,
      on: () => ['purificador_on', 'Encender purificador de aire', climateParams()], off: () => ['purificador_off', 'Apagar purificador de aire', climateParams()] },
    // Quick heating: ONE order for the climate at 30 °C, the four seats, the steering wheel and the heated glass. The car has no
    // field for it, so it counts as on while the car reports the climate, the driver's seat and the steering wheel on.
    { id: 'quickheat', group: 'defrost', macro: true, icon: ICONS.flame, label: 'Calefacción rápida', hint: 'Clima a 30 °C, asientos, volante y parabrisas',
      source: quickHeatState,
      on: () => ['calefaccion_rapida', 'Encender calefacción rápida', null], off: () => ['calefaccion_rapida_off', 'Apagar calefacción rápida', null] },
  ];
  for (const seat of SEAT_NAMES) {
    for (const [kind, cmdWord, field, verb] of [['heat', 'caliente', 'seat_heating', 'Calefacción'], ['vent', 'ventilacion', 'seat_ventilation', 'Ventilación']]) {
      CONTROLS.push({
        id: `seat_${seat.id}_${kind}`, group: 'seats', seat: seat.id, kind,
        label: kind === 'heat' ? 'Calor' : 'Ventilación', icon: kind === 'heat' ? ICONS.flame : ICONS.snow,
        rawKeys: [SEAT_RAW[kind][seat.id]], read: (t) => (t[field] || {})[seat.id],
        on: () => [`asiento_${seat.cmd}_${cmdWord}`, kind === 'heat' ? t('Calefacción del asiento: {p0}', {p0: t(seat.label)})
          : t('Ventilación del asiento: {p0}', {p0: t(seat.label)}), null],
        off: () => [`asiento_${seat.cmd}_${cmdWord}_off`, kind === 'heat' ? t('Apagar la calefacción del asiento: {p0}', {p0: t(seat.label)})
          : t('Apagar la ventilación del asiento: {p0}', {p0: t(seat.label)}), null],
      });
    }
  }
  // Switches on the home tab and in Energía. `titles` changes the button title by state.
  let alarmState = { on: null, ts: 0 };   // the alarm is not part of the telemetry: the car is asked
  CONTROLS.push(
    { id: 'alarm', group: 'home', label: 'Alarma', source: () => ({ on: alarmState.on, level: null }),
      on: () => ['alarma_on', 'Activar alarma antirrobo', null], off: () => ['alarma_off', 'Desactivar alarma antirrobo', null] },
  );
  const BY_ID = Object.fromEntries(CONTROLS.map((c) => [c.id, c]));
  // order → (control, resulting state): to set the expected state when the car accepts an order
  const BY_COMMAND = {};
  for (const c of CONTROLS) {
    BY_COMMAND[c.on()[0]] = { id: c.id, on: true };
    BY_COMMAND[c.off()[0]] = { id: c.id, on: false };
  }

  const optimistic = {};      // id → { on, ts }: what we expect after an accepted order
  const pending = new Set();  // ids with an order in flight

  // ───────────────────────── state ─────────────────────────
  /** State according to the car: {on: true|false|null, level: 0-3|null}. null = the car has not reported yet. */
  function readCar(control) {
    if (control.source) return control.source();
    const t = (typeof latestTelemetryData !== 'undefined' && latestTelemetryData) || null;
    if (!t) return { on: null, level: null };
    const raw = t.raw_data || t.raw || {};
    if (!control.rawKeys.some((k) => k in raw)) return { on: null, level: null };
    const v = control.read(t);
    if (v === null || v === undefined) return { on: null, level: null };   // the key arrived but the value could not be parsed
    if (typeof v === 'number') return { on: v > 0, level: v };
    return { on: v === true, level: null };
  }

  /** State to show: the car's, or the expected one if we just sent an order and it has not confirmed yet. */
  function effective(control) {
    const car = readCar(control);
    const o = optimistic[control.id];
    if (o) {
      if (Date.now() - o.ts > OPTIMISTIC_TTL_MS || car.on === o.on) delete optimistic[control.id];   // expired or confirmed
      else return { ...car, on: o.on, waiting: true };
    }
    return car;
  }

  /** The cloud refused this control's command on this car (A00084, remembered by the server): it says so instead of «—». */
  function rejected(control) {
    return typeof carRejects === 'function' && !!control.on && carRejects(control.on()[0]);
  }

  /** The car's cloud says this car does not have this control's function (`unsupported_commands`): the control is not shown. */
  function lacking(control) {
    return typeof carLacks === 'function' && !!control.on && carLacks(control.on()[0]);
  }

  function stateText(control, st) {
    if (pending.has(control.id)) return '…';
    if (st.on === null) return rejected(control) ? t('No permitido') : '--';
    if (!st.on) return 'OFF';
    return st.level ? t('ON · {p0}', {p0: st.level}) : 'ON';      // the rear seats report a level (1-3)
  }
  function stateKey(control, st) {
    if (pending.has(control.id)) return 'pending';
    if (st.on === null) return rejected(control) ? 'rejected' : 'unknown';
    return st.on ? (st.waiting ? 'on-waiting' : 'on') : (st.waiting ? 'off-waiting' : 'off');
  }

  // ───────────────────────── rendering ─────────────────────────
  function tileHtml(control, compact) {
    const text = compact
      ? `<span class="comfort-icon" aria-hidden="true">${control.icon}</span><span class="comfort-text"><strong>${control.label}</strong></span>`
      : `<span class="comfort-icon" aria-hidden="true">${control.icon}</span><span class="comfort-text"><strong>${control.label}</strong><small>${control.hint}</small></span>`;
    return `<button type="button" class="comfort-tile${compact ? ' compact' : ''}" data-comfort-id="${control.id}" aria-pressed="false" data-on-click="toggleComfort('${control.id}')">`
      + `${text}<span class="comfort-state" data-state="unknown">--</span></button>`;
  }

  function build() {
    const defrost = document.getElementById('comfortDefrost');
    const seats = document.getElementById('comfortSeats');
    if (defrost && !defrost.children.length) {
      defrost.innerHTML = CONTROLS.filter((c) => c.group === 'defrost').map((c) => tileHtml(c, false)).join('');
    }
    if (seats && !seats.children.length) {
      seats.innerHTML = SEAT_NAMES.map((s) => `<div class="seat-card"><div class="seat-title">${s.label}</div>`
        + CONTROLS.filter((c) => c.seat === s.id).map((c) => tileHtml(c, true)).join('') + '</div>').join('');
    }
  }

  function paint(el, control) {
    const st = effective(control);
    const key = stateKey(control, st);
    el.setAttribute('aria-pressed', st.on === true ? 'true' : 'false');
    el.classList.toggle('is-on', st.on === true);
    el.classList.toggle('active', st.on === true);              // style of the round climate button
    el.disabled = pending.has(control.id);
    const refused = rejected(control);
    el.classList.toggle('is-rejected', refused);                // the car said no to this command: dimmed, still visible
    if (refused) { el.title = t('Ebro no permite esta función en este coche. Toca para volver a probar.'); el.dataset.rejected = '1'; }
    else if (el.dataset.rejected) { el.title = ''; delete el.dataset.rejected; }
    const badge = el.querySelector('.comfort-state');          // the round climate button has no text
    if (badge) {
      badge.dataset.state = key;
      badge.textContent = stateText(control, st);
      badge.title = key.endsWith('waiting') ? 'Esperando a que el coche lo confirme' : '';
    }
    el.dataset.state = key;
    if (control.titles) {                                         // e.g. «Iniciar carga» ↔ «Detener carga»
      const title = el.querySelector('.card-title');
      if (title && st.on !== null) title.textContent = st.on ? control.titles.on : control.titles.off;
    }
  }

  function renderComfort() {
    build();
    document.querySelectorAll('[data-comfort-id]').forEach((el) => {
      const c = BY_ID[el.dataset.comfortId];
      if (!c) return;
      paint(el, c);
      if (el.classList.contains('comfort-tile')) el.hidden = lacking(c);   // what this car does not have, as its cloud says
    });
    // a seat, or a whole section, with nothing left to show goes too
    document.querySelectorAll('#comfortSeats .seat-card').forEach((card) => { card.hidden = !card.querySelector('.comfort-tile:not([hidden])'); });
    for (const id of ['comfortDefrost', 'comfortSeats']) {
      const box = document.getElementById(id);
      const panel = box && box.closest('.native-climate-panel');
      if (panel && box.children.length) panel.hidden = !box.querySelector('.comfort-tile:not([hidden])');
    }
    const ac = BY_ID.ac;
    const power = document.getElementById('btnClimatePowerToggle');
    if (power) paint(power, ac);                                  // the round button: active + aria-pressed
    const climatePanel = power && power.closest('.native-climate-panel');
    if (climatePanel) climatePanel.hidden = lacking(ac);          // a car whose cloud denies the climate order
    const badge = document.getElementById('climateStateBadge');
    if (badge) { const st = effective(ac); badge.dataset.state = stateKey(ac, st); badge.textContent = stateText(ac, st); }
    const head = document.getElementById('climateStatusBadge');
    if (head) {
      const known = CONTROLS.filter((c) => (c.group === 'defrost' || c.group === 'seats') && !c.macro && effective(c).on === true).length + (effective(ac).on ? 1 : 0);
      head.textContent = effective(ac).on === null ? 'Sin datos' : (known ? (known === 1 ? t('1 activa') : t('{p0} activas', {p0: known})) : 'Todo apagado');
    }
  }

  // ───────────────────────── actions ─────────────────────────
  async function toggleComfort(id) {
    const control = BY_ID[id];
    if (!control || pending.has(id)) return;
    if (typeof currentVin === 'undefined' || !currentVin) { showToast('Elige un coche primero.', 'warning'); return; }
    const desired = effective(control).on !== true;               // unknown counts as off: the first tap turns it on
    pending.add(id); renderComfort();
    const [key, name, params] = (desired ? control.on : control.off)();
    try { await executeCommandDirect(key, name, params); } finally { pending.delete(id); }
    renderComfort();                                              // if the car accepted the order, the event below already set the expected state
  }

  // Any accepted order (also one that goes through the PIN dialog) sets the state we expect to see.
  window.addEventListener('evbro:command-accepted', (event) => {
    const hit = BY_COMMAND[event.detail && event.detail.key];
    if (!hit) return;
    optimistic[hit.id] = { on: hit.on, ts: Date.now() };
    scheduleRefresh();
    if (hit.id === 'alarm') setTimeout(refreshAlarm, 6000);
    renderComfort();
  });

  const ALARM_REFRESH_MS = 5 * 60 * 1000;
  let alarmAskedAt = 0;                   // the last time it was asked, answered or not: a refused question is not repeated every 10 s

  /** Asks the car whether the alarm is armed (read only, no PIN). */
  async function refreshAlarm() {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    alarmAskedAt = Date.now();
    try {
      const res = await fetch(`/api/vehicles/${currentVin}/alarm`);
      if (!res.ok) return;
      const data = await res.json();
      alarmState = { on: data.enabled === null ? null : !!data.enabled, ts: Date.now() };
    } catch (e) { /* no network: leave it as it was */ }
    renderComfort();
  }

  let refreshTimer = null;
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(async () => {
      try { await fetch(`/api/vehicles/${currentVin}/poll`, { method: 'POST' }); } catch (e) { /* the normal reading will correct it */ }
      renderComfort();
    }, REFRESH_AFTER_MS);
  }

  /** Temperature preset: the same climate command with another temperature. Turns the climate control on. */
  async function comfortPreset(celsius) {
    currentTargetTemp = celsius;
    syncClimateUI();
    const id = 'ac';
    if (pending.has(id)) return;
    pending.add(id); renderComfort();
    try { await executeCommandDirect('clima_on', t('Encender clima a {p0} °C', {p0: historyNum(celsius, 1)}), { temperature: celsius.toFixed(1) }); }
    finally { pending.delete(id); }
    renderComfort();
  }

  /** On releasing the slider: if the climate control is already on, the new temperature is applied; otherwise it is only selected. */
  function onClimateSliderChange(val) {
    currentTargetTemp = Math.round(parseFloat(val));        // whole degrees: the car takes no halves
    syncClimateUI();
    if (effective(BY_ID.ac).on === true) comfortPreset(currentTargetTemp);
  }

  // Called from outside the closure (core/telemetry.js on each reading, core/commands.js on a refused order): inside it, the
  // `typeof renderComfort` checks there were always false and the tab caught up only with its 5 s timer (structure audit M7)
  window.renderComfort = renderComfort;

  document.addEventListener('DOMContentLoaded', () => {
    renderComfort();
    setInterval(renderComfort, 5000);       // expire the expected state even if no telemetry arrives
    // The alarm is asked of the cloud apart from the readings (two requests each time): when the app opens and then, while the
    // home tab is selected AND the page is on screen, every ALARM_REFRESH_MS. It used to ask every minute without looking at
    // whether anybody was watching: a browser tab forgotten on Inicio asked 1,440 times a day (22-11-2026).
    setTimeout(refreshAlarm, 3000);
    const alarmDue = () => {
      const home = document.getElementById('tabOverview');
      if (!document.hidden && home && home.classList.contains('active') && Date.now() - alarmAskedAt > ALARM_REFRESH_MS) refreshAlarm();
    };
    setInterval(alarmDue, 10000);
    document.addEventListener('visibilitychange', alarmDue);      // back on screen with an old answer: ask now
  });

  Object.assign(window, { renderComfort, toggleComfort, comfortPreset, onClimateSliderChange, refreshAlarm,
    toggleClimatePower: () => toggleComfort('ac') });
})();
