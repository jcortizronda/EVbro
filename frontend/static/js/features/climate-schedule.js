/* EVbro — Scheduled comfort (Confort): at a set time on the chosen days, EVbro switches on what the schedule says: the climate at
 * the given temperature, the steering wheel, the heat or ventilation of each seat, or «calentar todo». The server sends it with the
 * saved PIN (like the charge manager), one order after another: the car wakes up (services/climate_schedule.py).
 * What may go together is the server's rule too (check_actions): «calentar todo» goes alone, and a seat takes heat or ventilation.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  const DAY_LONG = [t('lunes'), t('martes'), t('miércoles'), t('jueves'), t('viernes'), t('sábado'), t('domingo')];
  // Initials of Monday to Sunday: Spanish writes X for Wednesday; other languages take the initial of the translated name (widgets
  // audit M14: L M X J V S D stayed in Spanish). Not one-letter dictionary keys: the page would turn every lone «M» or «S» too.
  const DAY_NAMES = document.documentElement.lang === 'es' || !document.documentElement.lang
    ? ['L', 'M', 'X', 'J', 'V', 'S', 'D'] : DAY_LONG.map((d) => d.charAt(0).toUpperCase());
  let schedules = [];
  let formDays = [0, 1, 2, 3, 4];

  // What a schedule may switch on, in the order the server sends it (climate_schedule.ACTIONS)
  const QUICK_HEAT = 'calefaccion_rapida';
  const SEATS = [['conductor', 'Conductor'], ['pasajero', 'Copiloto'], ['tras_izq', 'Trasero izq.'], ['tras_der', 'Trasero der.']];
  const ORDER = ['clima_on', QUICK_HEAT, 'volante_caliente', ...SEATS.map(([c]) => `asiento_${c}_caliente`),
    ...SEATS.map(([c]) => `asiento_${c}_ventilacion`)];
  let formActions = new Set(['clima_on']);

  function seatOf(key) {
    const m = /^asiento_(.+)_(caliente|ventilacion)$/.exec(key);
    return m ? { seat: SEATS.find(([c]) => c === m[1]), kind: m[2] } : null;
  }

  // The name of one order, short: «Volante», «Calor: Copiloto»
  function actionName(key, temperature) {
    if (key === 'clima_on') return temperature != null ? t('Clima {p0} °C', { p0: Number(temperature).toLocaleString(I18n.locale) }) : t('Clima');
    if (key === QUICK_HEAT) return t('Calentar todo');
    if (key === 'volante_caliente') return t('Volante');
    const s = seatOf(key);
    if (!s || !s.seat) return key;
    return s.kind === 'caliente' ? t('Calor: {p0}', { p0: t(s.seat[1]) }) : t('Ventilación: {p0}', { p0: t(s.seat[1]) });
  }

  // Not allowed with what is already chosen: «calentar todo» with anything else, the other kind of a chosen seat
  function blocked(key, chosen) {
    if (chosen.has(key)) return false;
    if (key === QUICK_HEAT) return chosen.size > 0;
    if (chosen.has(QUICK_HEAT)) return true;
    const s = seatOf(key);
    return !!s && chosen.has(`asiento_${s.seat[0]}_${s.kind === 'caliente' ? 'ventilacion' : 'caliente'}`);
  }

  // The cloud refused this order on this car once (A00084, core/vehicles.js): it may still be scheduled, since a refusal is not
  // always a missing part (the S900's rear window, 08-11-2026), and an accepted send clears it
  const refused = (key) => typeof carRejects === 'function' && carRejects(key);
  // The car's cloud says this car does not have it (core/vehicles.js `carLacks`): not offered
  const lacks = (key) => typeof carLacks === 'function' && carLacks(key);

  function optionLine(key, title, sub) {
    if (lacks(key)) return '';
    const note = refused(key) ? t('Ebro la rechazó en este coche') : '';
    const small = [sub, note].filter(Boolean).join(' · ');
    return `<label class="csched-opt ${blocked(key, formActions) ? 'is-off' : ''}">${optionBox(key)}<span>${sub || note ? `<strong>${title}</strong>` : title}
      ${small ? `<small class="${note ? 'csched-refused' : ''}">${small}</small>` : ''}</span></label>`;
  }

  function optionBox(key, label) {
    const off = blocked(key, formActions);
    return `<input type="checkbox" value="${key}" ${formActions.has(key) ? 'checked' : ''} ${off ? 'disabled' : ''}
      data-on-change="ClimateSchedule.pick(this.value,this.checked)"${label ? ` aria-label="${escapeHtml(label)}"` : ''}>`;
  }

  function renderPick() {
    const box = byId('climateScheduleOptions');
    if (!box) return;
    for (const key of [...formActions]) if (lacks(key)) formActions.delete(key);   // chosen for another car
    const quickOff = blocked(QUICK_HEAT, formActions);
    const seatsRefused = ORDER.filter((k) => seatOf(k) && refused(k) && !lacks(k)).map((k) => actionName(k));
    const seatRows = SEATS.filter(([c]) => !lacks(`asiento_${c}_caliente`) || !lacks(`asiento_${c}_ventilacion`));
    const seatBox = (key) => (lacks(key) ? '<span></span>' : `<label class="csched-seat-box">${optionBox(key, actionName(key))}</label>`);
    box.innerHTML = `
      ${optionLine(QUICK_HEAT, t('Calentar todo'), t('Calefacción rápida: clima a 30 °C, asientos, volante y parabrisas') + (quickOff ? ' · ' + t('va sola') : ''))}
      ${optionLine('clima_on', t('Clima'))}
      ${optionLine('volante_caliente', t('Volante'))}
      ${seatRows.length ? `<div class="csched-seats" role="group" aria-label="${escapeHtml(t('Asientos'))}">
        <span class="csched-seats-head">${t('Asientos')}</span><span class="csched-seats-head">${t('Calor')}</span><span class="csched-seats-head">${t('Ventilación')}</span>
        ${seatRows.map(([c, label]) => `<span>${t(label)}</span>
          ${seatBox(`asiento_${c}_caliente`)}
          ${seatBox(`asiento_${c}_ventilacion`)}`).join('')}
      </div>` : ''}
      ${seatsRefused.length ? `<small class="csched-refused csched-refused-seats">${t('Ebro rechazó en este coche: {p0}. Se pueden programar igual.', { p0: seatsRefused.join(', ') })}</small>` : ''}`;
    const chosen = ORDER.filter((k) => formActions.has(k));
    const text = byId('climateSchedulePickText');
    if (text) text.textContent = chosen.length ? chosen.map((k) => actionName(k)).join(', ') : t('Nada elegido');
    const temp = byId('climateScheduleTempField');
    if (temp) temp.hidden = !formActions.has('clima_on');            // the temperature only means something for the climate
  }

  function pick(key, on) {
    if (!ORDER.includes(key)) return;
    if (on && !blocked(key, formActions)) formActions.add(key); else formActions.delete(key);
    renderPick();
  }

  function daysText(days) {
    const d = [...days].sort();
    if (d.length === 7) return t('todos los días');
    if (d.join() === '0,1,2,3,4') return t('de lunes a viernes');
    if (d.join() === '5,6') return t('fines de semana');
    return d.map((i) => DAY_LONG[i]).join(', ');
  }

  async function load() {
    if (typeof currentVin === 'undefined' || !currentVin || !byId('climateSchedulePanel')) return;
    try {
      schedules = await apiJson('GET', `/api/vehicles/${currentVin}/climate-schedules`);
      render();
      renderPick();                                  // the refusals noted belong to the car shown
    } catch (e) {
      console.warn('Could not load the climate schedule:', e);
    }
  }

  function render() {
    const list = byId('climateScheduleList');
    if (!list) return;
    // Only worth saying when it is missing: without a saved PIN the server cannot send the order
    const pinHint = byId('climateSchedulePinHint');
    if (pinHint) pinHint.hidden = !(typeof currentAccountInfo !== 'undefined' && currentAccountInfo && currentAccountInfo.has_pin === false);
    if (!schedules.length) {
      list.innerHTML = '<p class="comfort-hint">Sin programaciones.</p>';
      return;
    }
    list.innerHTML = schedules.map((s) => `
      <div class="csched-row ${s.enabled ? '' : 'is-off'}">
        <div class="csched-main">
          <strong>${escapeHtml(s.time_local)} · ${escapeHtml((s.actions || ['clima_on']).map((k) => actionName(k, k === 'clima_on' ? s.temperature : null)).join(' + '))}</strong>
          <small>${escapeHtml(daysText(s.days))}${s.label ? ' · ' + escapeHtml(s.label) : ''}</small>
          ${s.last_result ? `<small class="csched-last">${t('Última vez ({p0}): {p1}', { p0: escapeHtml(s.last_run_on || ''), p1: escapeHtml(s.last_result) })}</small>` : ''}
        </div>
        <label class="csched-switch" title="${s.enabled ? 'Activado' : 'Desactivado'}">
          <span class="ios-switch"><input type="checkbox" ${s.enabled ? 'checked' : ''} data-on-change="ClimateSchedule.toggle(${s.id}, this.checked)"><span class="ios-slider"></span></span>
          <span>${s.enabled ? 'Activado' : 'Desactivado'}</span>
        </label>
        <button type="button" class="btn-secondary btn-sm is-danger" data-on-click="ClimateSchedule.remove(${s.id})" aria-label="Borrar programación">Borrar</button>
      </div>`).join('');
  }

  function renderDays() {
    const box = byId('climateScheduleDays');
    if (!box) return;
    box.innerHTML = DAY_NAMES.map((n, i) => `<button type="button" class="csched-day ${formDays.includes(i) ? 'is-on' : ''}" aria-pressed="${formDays.includes(i)}" data-on-click="ClimateSchedule.toggleDay(${i})" title="${DAY_LONG[i]}" aria-label="${DAY_LONG[i]}">${n}</button>`).join('');
  }

  function toggleDay(i) {
    formDays = formDays.includes(i) ? formDays.filter((d) => d !== i) : [...formDays, i];
    renderDays();
  }

  // Another schedule of the car at the same time, on a day this one shares: the orders will go one after another
  function sameTime(time, days) {
    return schedules.filter((s) => s.enabled && s.time_local === time && s.days.some((d) => days.includes(d)));
  }

  async function add() {
    const time = byId('climateScheduleTime').value;
    const temperature = parseFloat(byId('climateScheduleTemp').value);
    const actions = ORDER.filter((k) => formActions.has(k));
    if (!time) { showToast('Indica la hora.', 'warning'); return; }
    if (!actions.length) { showToast('Elige qué encender.', 'warning'); return; }
    if (!formDays.length) { showToast('Elige al menos un día.', 'warning'); return; }
    const others = sameTime(time, formDays);
    if (others.length) {
      const quick = actions.includes(QUICK_HEAT) || others.some((s) => (s.actions || []).includes(QUICK_HEAT));
      const message = quick
        ? t('Ya hay otra programación a las {p0}. «Calentar todo» ya enciende el clima, los asientos y el volante: la otra sobra. ¿Programar igualmente?', { p0: time })
        : t('Ya hay otra programación a las {p0}: se enviarán una detrás de otra. ¿Programar igualmente?', { p0: time });
      if (!await confirmDialog(message, { confirmText: 'Programar' })) return;
    }
    try {
      await apiJson('POST', `/api/vehicles/${currentVin}/climate-schedules`,
        { time_local: time, days: formDays, temperature, actions, label: byId('climateScheduleLabel').value.trim() || null });
      showToast(t('Programado: {p0}, {p1}.', {p0: time, p1: daysText(formDays)}), 'success');
      byId('climateScheduleLabel').value = '';
      const pickBox = byId('climateSchedulePick');
      if (pickBox) pickBox.open = false;
      load();
    } catch (e) {
      showToast(t('No se pudo programar: {p0}', {p0: e.message || e}), 'error', 6000);
    }
  }

  async function toggle(id, enabled) {
    try { await apiJson('PUT', `/api/climate-schedules/${id}`, { enabled }); } catch (e) { showToast('No se pudo cambiar la programación.', 'error'); }
    load();
  }

  async function remove(id) {
    if (!await confirmDialog('¿Borrar esta programación?', { confirmText: 'Borrar', danger: true })) return;
    try {
      await apiJson('DELETE', `/api/climate-schedules/${id}`);
      showToast('Programación borrada', 'success');
    } catch (e) { showToast(readableError(e), 'error'); }
    load();
  }

  function updateTempLabel() {
    const t = byId('climateScheduleTemp');
    if (t && byId('climateScheduleTempOut')) byId('climateScheduleTempOut').textContent = `${Number(t.value).toLocaleString(I18n.locale)} °C`;
  }

  document.addEventListener('DOMContentLoaded', () => {
    renderDays();
    renderPick();
    updateTempLabel();
    // the dropdown closes when the click lands outside it, as a native list would
    document.addEventListener('click', (ev) => {
      const pickBox = byId('climateSchedulePick');
      if (pickBox && pickBox.open && !pickBox.contains(ev.target)) pickBox.open = false;
    });
  });

  window.ClimateSchedule = { load, add, toggle, remove, toggleDay, updateTempLabel, pick };
})();

registerTab('climate', () => { // what its tab loads when shown (core/navigation.js)
  if (typeof syncClimateUI === 'function') syncClimateUI();
  if (window.ClimateSchedule) ClimateSchedule.load();
  if (window.Departure) Departure.load();
});
