/* EVbro — charge control (Energía tab): battery target, stop/start and scheduled charging.
 *
 * Ebro does not let you start or stop charging directly: everything goes through the car's SCHEDULE, and the
 * server (`services/charge_manager.py`) takes care of the details (pause window, renewing it, time in UTC).
 * Here only the real state is shown and the actions are requested.
 */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const REFRESH_MS = 30000;
  let plan = null;
  let planVin = null;        // the car `plan` belongs to (another car is chosen: its target is not this one)
  let chosen = null;         // the target being chosen on the slider, before the server has stored it
  let ensuring = false;
  let lastLoad = 0;
  let busy = false;
  let prefilled = false;
  let followUps = [];
  let readyPreview = null;   // what «batería a una hora» would send (GET charge/ready), for the summary line
  let readyAsk = 0;          // the latest preview asked: an older answer arriving late is dropped
  let readyPctEdited = false; // the form's battery was changed and not yet sent with «Programar»/«Cambiar programación»
  const CHOICES = Array.from({ length: 11 }, (_, i) => 50 + i * 5);   // 50, 55 … 100

  const fmtDuration = (min) => {
    if (min == null) return '--';
    const h = Math.floor(min / 60), m = min % 60;
    return m ? `${h} h ${m} min` : `${h} h`;
  };
  const hhmmToMin = (v) => { const [h, m] = String(v || '').split(':').map(Number); return Number.isFinite(h) ? h * 60 + m : null; };
  const durationBetween = (a, b) => ((b - a) % 1440 + 1440) % 1440;
  // 6 kW, 1,6 kW, 1,55 kW: only the decimals the figure has
  const kw = (v) => { const n = Number(v); const d = Math.abs(n - Math.round(n)) < 1e-9 ? 0 : (Math.abs(n * 10 - Math.round(n * 10)) < 1e-9 ? 1 : 2); return typeof fmtNum === 'function' ? fmtNum(n, d) : String(n); };
  const readyOn = (p) => !!(p && p.ready && p.ready.active);

  // ───────────────────────── state description ─────────────────────────
  function describe(p) {
    const target = p.effective_target_pct ?? p.target_pct;
    const limit = target < 100 ? ` ${t('Se pausará al llegar al {p0} %.', {p0: target})}` : '';
    const sched = p.schedule || {};
    if (p.status === 'scheduled' && readyOn(p)) {
      return { tone: 'info', title: 'Carga programada',
        detail: t('Batería al {p0} % a las {p1}: empieza a cargar a las {p2} y, si le hace falta, sigue hasta las {p3}.', {p0: p.ready.pct, p1: p.ready.by, p2: sched.start, p3: sched.end}) };
    }
    switch (p.status) {
      case 'charging':
        return { tone: 'ok', title: 'Cargando', detail: t('El coche está cargando.{p0}', {p0: limit}) };
      case 'charging_scheduled':
        return { tone: 'ok', title: 'Cargando (programada)', detail: t('Dentro de la ventana {p0} → {p1}.{p2}', {p0: sched.start, p1: sched.end, p2: limit}) };
      case 'scheduled':
        return { tone: 'info', title: 'Carga programada', detail: t('Cargará de {p0} a {p1} ({p2}).{p3}', {p0: sched.start, p1: sched.end, p2: fmtDuration(sched.duration_min), p3: limit}) };
      case 'hold_user': {
        const refresh = p.hold_refresh_in_min != null ? ` ${t('EVbro renueva la pausa solo (próxima en unas {p0} h).', {p0: Math.max(1, Math.round(p.hold_refresh_in_min / 60))})}` : '';
        const back = sched.enabled ? ` ${t('Al iniciar se recupera tu programación ({p0} → {p1}).', {p0: sched.start, p1: sched.end})}` : ' Al iniciar, el coche carga en cuanto esté enchufado.';
        return { tone: 'warn', title: 'Carga en pausa',
          detail: t('No cargará hasta que toques «Iniciar carga» o programes una carga.{p0}{p1}', {p0: back, p1: refresh}) };
      }
      case 'hold_target':
        return { tone: 'warn', title: t('Pausa: objetivo {p0} % alcanzado', {p0: target}),
          detail: t('Se reanuda sola al enchufar con la batería en {p0} % o menos, o al subir el objetivo.', {p0: target - 5}) };
      default:
        return { tone: 'neutral', title: 'Carga libre', detail: t('El coche carga en cuanto se enchufa.{p0}', {p0: limit}) };
    }
  }

  // ───────────────────────── rendering ─────────────────────────
  function render() {
    if (!plan) return;
    const d = describe(plan);
    const line = byId('chargeStatusLine');
    if (line) { line.textContent = d.title; line.dataset.tone = d.tone; }
    if (byId('chargeStatusTitle')) byId('chargeStatusTitle').textContent = d.title;
    announceChange('charge-plan', plan.status, d.title);
    if (byId('chargeStatusDetail')) byId('chargeStatusDetail').textContent = d.detail;

    if (!dragging) { chosen = null; setSlider(plan.target_pct); }
    syncReadyPct(plan.target_pct);

    const paused = plan.status === 'hold_user' || plan.status === 'hold_target';
    byId('btnChargeStop')?.setAttribute('aria-pressed', paused ? 'true' : 'false');
    byId('btnChargeStart')?.setAttribute('aria-pressed', paused ? 'false' : 'true');
    byId('btnChargeStop')?.classList.toggle('is-current', paused);
    byId('btnChargeStart')?.classList.toggle('is-current', !paused);

    const warn = byId('chargeWarning');
    if (warn) {
      let msg = plan.last_error ? t('El último cambio no llegó al coche: {p0}', {p0: plan.last_error}) : '';
      // A target below 100 % is enforced by EVbro itself sending the pause: that needs the PIN saved in the account (09-11-2026:
      // a car charged past its target because there was none, and the only trace was a line in the audit log)
      const noPin = typeof currentAccountInfo !== 'undefined' && currentAccountInfo && currentAccountInfo.has_pin === false;
      if (!msg && plan.target_pct < 100 && noPin) msg = t('Para pausar la carga al llegar al objetivo hace falta el PIN guardado en Ajustes → Cuenta.');
      warn.textContent = msg; warn.hidden = !msg;
    }

    renderSchedule();
    summarize();
    syncFastCharging();
  }

  /** Fast charging (the CCS2 gun in) takes no schedule, and stopping and starting are schedules: the two buttons are greyed out
   *  and a line says why. Only a reading that says so counts: «no data» is not «fast charging». */
  function syncFastCharging(data) {
    const reading = data || (typeof latestTelemetryData !== 'undefined' ? latestTelemetryData : null);
    const fast = !!reading && reading.fast_charging === true;
    ['btnChargeStart', 'btnChargeStop'].forEach((id) => {
      const b = byId(id);
      if (!b) return;
      if (fast) b.disabled = true;
      else if (b.classList.contains('is-fast-off') && !busy) b.disabled = false;
      b.classList.toggle('is-fast-off', fast);
    });
    const note = byId('chargeFastNote');
    if (note) note.hidden = !fast;
  }

  /** Schedule state, clearly visible: ACTIVA / EN PAUSA / ACTIVA EN EL COCHE / SIN PROGRAMAR. */
  function renderSchedule() {
    const box = byId('scheduleStatus');
    if (!box) return;
    const sched = plan.schedule;
    const car = plan.car_schedule;
    const win = (w) => `${w.start} → ${w.end}`;
    let state, badge, main, sub;
    if (plan.car_pending) {
      state = 'pending'; badge = 'Aplicando…'; main = 'Enviado al coche';
      sub = 'Ebro lo aceptó; esperando a que el coche lo confirme (puede tardar unos segundos).';
      pendingRetry();
    } else if (plan.status === 'scheduled' || plan.status === 'charging_scheduled') {
      state = 'on'; badge = 'Activa';
      main = win(sched || car || {});
      sub = (readyOn(plan)
        ? t('Batería al {p0} % a las {p1}; la última hora es de margen · se recalcula al enchufar', {p0: plan.ready.pct, p1: plan.ready.by})
        : t('{p0} · todos los días', {p0: fmtDuration((sched || car || {}).duration_min)})) + (plan.status === 'charging_scheduled' ? ` · ${t('cargando ahora')}` : '');
    } else if (plan.status === 'hold_user' || plan.status === 'hold_target') {
      state = 'paused'; badge = 'En pausa';
      main = sched && sched.enabled ? win(sched) : 'Sin programación propia';
      sub = (plan.status === 'hold_target'
        ? 'EVbro pausó la carga al llegar al objetivo. '
        : 'La carga está parada. ') + (sched && sched.enabled ? 'Tu programación queda en espera y se recupera al iniciar la carga.' : 'Al iniciar, el coche carga en cuanto esté enchufado.');
    } else if (car && car.enabled) {
      state = 'external'; badge = 'Activa en el coche';
      main = win(car);
      sub = t('{p0} · creada fuera de EVbro', {p0: fmtDuration(car.duration_min)});
    } else if (car === null && lastLoad) {
      state = 'unknown'; badge = 'Sin lectura'; main = '--'; sub = 'No se pudo leer la programación del coche.';
    } else if (car === undefined) {
      state = 'unknown'; badge = 'Comprobando…'; main = '--'; sub = 'Leyendo la programación del coche…';
    } else {
      state = 'off'; badge = 'Sin programar'; main = 'Sin programación';
      sub = 'El coche carga en cuanto se enchufa.';
    }
    box.dataset.state = state;
    byId('scheduleBadge').textContent = badge;
    byId('scheduleMain').textContent = main;
    byId('scheduleSub').textContent = sub;

    // With an active schedule, offer to change or remove it; without one, only to create it
    const active = state === 'on' || state === 'external' || (state === 'paused' && sched && sched.enabled);
    const clear = byId('btnScheduleClear');
    if (clear) clear.hidden = !active;
    const apply = byId('btnScheduleApply');
    if (apply) apply.textContent = active ? 'Cambiar programación' : 'Programar';
    // The first time, the form shows the current schedule (not the sample one)
    const shown = (state === 'on' || state === 'paused') && sched && sched.enabled ? sched : (state === 'external' ? car : null);
    if (!prefilled && !byId('scheduleForm').contains(document.activeElement)) {
      // the figures of «batería a una hora» come back even when another kind of schedule replaced it (a power typed is kept; an
      // automatic one leaves the field empty, which is what keeps it automatic)
      const r = plan.ready;
      if (r) {
        if (r.by && byId('readyBy')) byId('readyBy').value = r.by;
        if (byId('readyPower')) byId('readyPower').value = r.power_kw && r.power_auto === false ? String(r.power_kw) : '';
      }
      if (readyOn(plan) && state !== 'external') {
        prefilled = true;
        const radio = document.querySelector('input[name="schedMode"][value="ready"]');
        if (radio) { radio.checked = true; onModeChange(); }
      } else if (shown) {
        prefilled = true;
        if (byId('schedStart')) byId('schedStart').value = shown.start;
        if (byId('schedEnd')) byId('schedEnd').value = shown.end;
        summarize();
      }
    }
  }

  function summarize() {
    const out = byId('scheduleSummary');
    if (!out) return;
    const mode = document.querySelector('input[name="schedMode"]:checked')?.value;
    if (mode === 'ready') { out.textContent = readySummary(); return; }
    const start = hhmmToMin(byId('schedStart')?.value);
    let dur = null;
    if (mode === 'end') { const end = hhmmToMin(byId('schedEnd')?.value); dur = start == null || end == null ? null : durationBetween(start, end); }
    else dur = (Number(byId('schedHours')?.value) || 0) * 60 + (Number(byId('schedMinutes')?.value) || 0);
    if (start == null || !dur) { out.textContent = 'Indica la hora de inicio y el final.'; return; }
    const end = (start + dur) % 1440;
    const f = (m) => `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
    out.textContent = dur < 60
      ? 'El coche exige al menos 1 hora de carga programada.'
      : t('Cargará de {p0} a {p1} ({p2}), todos los días.', {p0: f(start), p1: f(end), p2: fmtDuration(dur)});
  }

  // ───────────────────────── «batería a una hora» ─────────────────────────
  const READY_PROBLEMS = {
    soc_unknown: 'Aún no se sabe la batería del coche: espera a la próxima lectura.',
    power_missing: 'No hay cargas guardadas aquí: escribe la potencia a la que carga el coche.',
    power_invalid: 'La potencia debe estar entre 0,5 y 22 kW.',
    ready_too_long: 'Con esa potencia no da tiempo: harían falta más de 24 horas de carga.',
  };

  function readySummary() {
    const p = readyPreview;
    if (!p) return t('Calculando…');
    if (p.problem) return t(READY_PROBLEMS[p.problem] || 'No se pudo calcular.');
    if (p.reached) return t('Ya está al {p0} %: si carga, EVbro la pausará al llegar al {p1} %.', {p0: Math.round(p.soc), p1: p.pct});
    return t('Del {p0} % al {p1} %: {p2} de carga. Empieza a las {p3} para tenerla a las {p4} y, si le hace falta, sigue hasta las {p5}. Todos los días; se recalcula al enchufar.',
      {p0: Math.round(p.soc), p1: p.pct, p2: fmtDuration(p.duration_min), p3: p.start, p4: p.ready_by, p5: p.until});
  }

  function readyHint() {
    const out = byId('readyHint');
    if (!out) return;
    const h = readyPreview && readyPreview.hint;
    const field = byId('readyPower');
    const typed = !!String(field?.value || '').trim();
    if (field) field.placeholder = h ? t('Automática: {p0} kW', {p0: kw(h.power_kw)}) : t('Automática');
    if (!readyPreview) { out.textContent = ''; return; }
    if (!h) { out.textContent = t('No hay cargas guardadas aquí: escribe la potencia a la que carga el coche.'); return; }
    if (typed) {
      out.textContent = h.place
        ? t('Potencia fija. La más lenta de tus últimas cargas en {p0} fue a {p1} kW; deja el campo vacío para usarla.', {p0: h.place, p1: kw(h.power_kw)})
        : t('Potencia fija. La más lenta de tus últimas cargas cerca de aquí fue a {p0} kW; deja el campo vacío para usarla.', {p0: kw(h.power_kw)});
      return;
    }
    out.textContent = h.place
      ? t('Automática: {p0} kW, la más lenta de tus últimas cargas en {p1}. Se pone al día cada vez que enchufas; escribe otra para fijarla.', {p0: kw(h.power_kw), p1: h.place})
      : t('Automática: {p0} kW, la más lenta de tus últimas cargas cerca de aquí. Se pone al día cada vez que enchufas; escribe otra para fijarla.', {p0: kw(h.power_kw)});
  }

  /** Asks the server what would be sent (it reads its database and the car's last reading, never the cloud). An empty power
   *  field is the automatic power: the slowest of the car's last charges where it is. */
  async function previewReady() {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    const by = byId('readyBy')?.value, pct = byId('readyPct')?.value;
    const typed = parseFloat(String(byId('readyPower')?.value || '').replace(',', '.'));
    if (!by || !pct) return;
    const ask = ++readyAsk;
    const q = new URLSearchParams({ by, pct });
    if (Number.isFinite(typed) && typed > 0) q.set('power', String(typed));
    try {
      const r = await api('GET', `ready?${q}`);
      if (ask !== readyAsk) return;
      readyPreview = r.ok ? r.data : { problem: 'error' };
    } catch (e) { if (ask === readyAsk) readyPreview = { problem: 'error' }; }
    readyHint();
    summarize();
  }
  let readyTimer = null;
  function previewSoon() { clearTimeout(readyTimer); readyTimer = setTimeout(previewReady, 350); }

  // ───────────────────────── confirmation that the car applied it ─────────────────────────
  // The cloud accepts the order before the car runs it: read again at 12 and 30 s and, while there are
  // differences («Aplicando…»), every 8 s (6 times at most).
  function scheduleFollowUps() {
    followUps.forEach(clearTimeout);
    followUps = [12000, 30000].map((ms) => setTimeout(() => load(true), ms));
  }
  let pendingTries = 0, pendingTimer = null;
  function pendingRetry() {
    if (pendingTimer || pendingTries >= 6) return;
    pendingTries += 1;
    pendingTimer = setTimeout(() => { pendingTimer = null; load(true); }, 8000);
  }

  // ───────────────────────── target: sliding circle over the bar ─────────────────────────
  let dragging = false;
  const slider = () => byId('energyTargetSlider');

  function setSlider(pct) {
    const el = slider();
    if (!el) return;
    const unlimited = pct >= 100;
    el.querySelector('.energy-thumb').style.left = `${pct}%`;
    el.dataset.unlimited = String(unlimited);
    el.setAttribute('aria-valuenow', String(pct));
    el.setAttribute('aria-valuetext', `${pct} %`);
    // without the «automation» area the bar is only a bar: not a keyboard stop nor a slider for a screen reader (accessibility §4.2)
    const off = typeof featureOff === 'function' && featureOff('automation');
    if (off) { el.setAttribute('aria-disabled', 'true'); el.setAttribute('tabindex', '-1'); }
    else if (!el.classList.contains('is-busy')) { el.removeAttribute('aria-disabled'); el.setAttribute('tabindex', '0'); }
    byId('energyTargetLabel').textContent = t('Objetivo: {p0} %', {p0: pct});
    // the time to the target depends on the target, not on a new reading: redrawn at once with the car's last reading
    if (pct !== setSlider.last && typeof latestTelemetryData !== 'undefined' && latestTelemetryData) {
      setSlider.last = pct;
      repaintTargetTimes();
    }
  }

  /** Everything that shows the time to the battery target, redrawn with the car's last reading: the line under the slider, the
   *  hose of Inicio's figure and the charge line. */
  function repaintTargetTimes() {
    if (typeof latestTelemetryData === 'undefined' || !latestTelemetryData) return;
    if (typeof renderChargeRemaining === 'function') renderChargeRemaining();
    if (typeof renderCarFigure === 'function') renderCarFigure(latestTelemetryData);          // the hose's time on Inicio
    const remain = byId('chargeRemainTime');
    const min = typeof chargeEndMin === 'function' ? chargeEndMin(latestTelemetryData) : 0;
    if (remain && min > 0) remain.innerText = `${chargeDuration(min)} · ${chargeClock(min)}`;
  }

  function pctFromEvent(ev) {
    const rect = slider().querySelector('.energy-progress-track').getBoundingClientRect();
    const raw = ((ev.clientX - rect.left) / rect.width) * 100;
    return CHOICES.reduce((best, c) => (Math.abs(c - raw) < Math.abs(best - raw) ? c : best), CHOICES[0]);
  }

  function initSlider() {
    const el = slider();
    if (!el) return;
    el.querySelector('.energy-ticks').innerHTML = CHOICES.map((c) => `<i data-css="left:${c}%"></i>`).join('');
    applyDataStyles(el.querySelector('.energy-ticks'));
    let value = 100;
    const commit = () => {
      readyPctEdited = false;                  // the slider is stored at once: the form shows its figure again
      syncReadyPct(value);
      if (plan && value !== plan.target_pct) setTarget(value); else if (!plan && value !== 100) setTarget(value);
    };
    el.addEventListener('pointerdown', (ev) => {
      if (el.classList.contains('is-busy')) return;
      dragging = true; el.classList.add('is-dragging'); el.setPointerCapture(ev.pointerId);
      value = pctFromEvent(ev); chosen = value; setSlider(value);
    });
    el.addEventListener('pointermove', (ev) => { if (dragging) { value = pctFromEvent(ev); chosen = value; setSlider(value); } });
    const end = (ev) => {
      if (!dragging) return;
      dragging = false; el.classList.remove('is-dragging');
      if (ev.type === 'pointercancel') { chosen = null; setSlider(plan ? plan.target_pct : 100); return; }
      commit();
    };
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', end);
    el.addEventListener('keydown', (ev) => {
      const cur = Number(el.getAttribute('aria-valuenow')) || 100;
      const i = CHOICES.indexOf(cur);
      let next = null;
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowUp') next = CHOICES[Math.min(CHOICES.length - 1, i + 1)];
      else if (ev.key === 'ArrowLeft' || ev.key === 'ArrowDown') next = CHOICES[Math.max(0, i - 1)];
      else if (ev.key === 'Home') next = CHOICES[0];
      else if (ev.key === 'End') next = 100;
      if (next === null) return;
      ev.preventDefault(); value = next; chosen = next; setSlider(next);
      clearTimeout(initSlider.t); initSlider.t = setTimeout(commit, 500);   // several arrow presses in a row = a single order
    });
    setSlider(100);
  }

  // ───────────────────────── network ─────────────────────────
  async function api(method, path, body) {
    const res = await fetch(`/api/vehicles/${currentVin}/charge/${path}`, {
      method, headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data };
  }

  async function load(live = true) {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    try {
      const vin = currentVin;
      const res = await fetch(`/api/vehicles/${vin}/charge/plan${live ? '?live=1' : ''}`);
      // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026): it was kept as the plan of the car on screen, target included
      if (vin !== currentVin) return;
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (vin !== currentVin) return;
      if (planVin !== vin) {                   // another car: its own figures and its own preview
        readyPreview = null; prefilled = false; readyPctEdited = false;
        if (document.querySelector('input[name="schedMode"]:checked')?.value === 'ready') setTimeout(previewReady, 0);
      }
      plan = data;
      planVin = vin;
      lastLoad = Date.now();
      if (!plan.car_pending) pendingTries = 0;
      render();
    } catch (e) { loadFailed(); }      // keep the last value, but never «Cargando estado…» for ever
  }

  /** A failed read of the plan (QA audit M2): before any plan, the state line says so with «Reintentar»; with one already shown,
   *  the car's schedule that never arrived reads «Sin lectura» instead of «Leyendo la programación del coche…». */
  function loadFailed() {
    if (!plan) {
      const line = byId('chargeStatusLine');
      if (line && typeof readFailedHtml === 'function') { line.innerHTML = readFailedHtml('No se pudo leer el estado de la carga.'); line.dataset.tone = 'warn'; }
      const box = byId('scheduleStatus');
      if (box) {
        box.dataset.state = 'unknown';
        byId('scheduleBadge').textContent = t('Sin lectura');
        byId('scheduleMain').textContent = '--';
        byId('scheduleSub').textContent = t('No se pudo leer la programación del coche.');
      }
      return;
    }
    if (plan.car_schedule === undefined) { plan.car_schedule = null; lastLoad = lastLoad || Date.now(); render(); }
  }

  function fail(data) {
    const detail = data.detail || 'No se pudo aplicar el cambio.';
    // the tab is «Cuenta» (texts audit 4.1.5), and a hint glued to the detail was never translated
    const hint = data.reason === 'pin' ? t('Guarda el PIN en Ajustes → Cuenta.') : (data.reason === 'reauth' ? t('Vuelve a conectar la cuenta del coche en Ajustes → Cuenta.') : '');
    showToast(`${esc(detail)}${hint ? ' ' + hint : ''}`, 'error', 7000);
  }

  // The orders of the car's cloud that a change of the charge sends: the car's answer to one of them ends the notice
  const CHARGE_ORDERS = ['carga_prog_on', 'carga_prog_off'];

  // `localLabel`: text for orders EVbro only stores and watches (the target): do not say «enviado al coche»
  // unless the response shows the car was actually contacted (the last action time changed). An order that goes to the car
  // is told like every other one (core/commands.js: «enviando…», «enviado, esperando al coche», and how the car answered).
  async function act(label, method, path, body, localLabel) {
    if (busy) return;
    busy = true;
    const toast = localLabel ? showToast(`${label}…`, 'loading', 20000) : orderSending(label);
    document.querySelectorAll('#chargeControl button, #chargeSchedulePanel button').forEach((b) => { b.disabled = true; });
    byId('energyTargetSlider')?.classList.add('is-busy');
    byId('energyTargetSlider')?.setAttribute('aria-disabled', 'true');      // said, not only drawn, while the change is sent (accessibility audit §4.2)
    try {
      const r = await api(method, path, body);
      if (r.ok && path === 'ready') readyPctEdited = false;   // sent: the form's battery is now the stored one
      if (r.ok) {
        const touchedCar = !localLabel || r.data.last_action_at !== (plan && plan.last_action_at);
        plan = r.data; lastLoad = Date.now();
        if (touchedCar) orderAccepted(CHARGE_ORDERS, label, toast);
        else { toast.remove(); showToast(`${localLabel}`, 'success', 4000); }
        render();
        if (touchedCar) { load(true); scheduleFollowUps(); }
      }
      else { toast.remove(); fail(r.data); load(false); }
    } catch (e) {
      toast.remove(); showToast('Sin conexión.', 'error', 4000);
    } finally {
      busy = false;
      document.querySelectorAll('#chargeControl button, #chargeSchedulePanel button').forEach((b) => { b.disabled = false; });
      byId('energyTargetSlider')?.classList.remove('is-busy');
      byId('energyTargetSlider')?.removeAttribute('aria-disabled');
      syncFastCharging();                       // the buttons stay greyed out while fast charging
    }
  }

  // ───────────────────────── actions ─────────────────────────
  /** The battery of «Batería a una hora» and the target are one figure (owner, 10-12-2026): the form's percentage follows the
   *  slider. Choosing it in the form sends nothing (owner, 15-12-2026: changing it sent the schedule to the car at once): only
   *  the preview changes, and «Programar»/«Cambiar programación» stores it as the target too (`set_ready`). Left alone while
   *  the person is choosing it, and while a figure chosen there is waiting to be sent. */
  function syncReadyPct(pct) {
    const select = byId('readyPct');
    if (!select || readyPctEdited || document.activeElement === select || pct == null) return;
    if (select.value !== String(pct)) { select.value = String(pct); if (!byId('readyRows')?.hidden) previewSoon(); }
  }
  function onReadyPct() {
    readyPctEdited = !plan || Number(byId('readyPct').value) !== plan.target_pct;
    previewSoon();
  }

  function setTarget(value) {
    const pct = Number(value);
    // The car has no «battery target»: it is stored in EVbro, which pauses charging when it is reached
    act(t('Objetivo {p0} %', {p0: pct}), 'PUT', 'target', { target_pct: pct },
        pct >= 100 ? 'Objetivo 100 %: sin límite' : t('Objetivo {p0} % guardado en EVbro (pausará la carga al llegar)', {p0: pct}));
  }
  function start() { act('Iniciar carga', 'POST', 'start'); }
  async function stop() {
    if (!await confirmDialog('¿Parar la carga? No cargará hasta que toques «Iniciar carga» o la programes.', { confirmText: 'Parar' })) return;
    act('Parar carga', 'POST', 'stop');
  }
  function clearSchedule() { act('Quitar la programación', 'DELETE', 'schedule'); }

  function submitSchedule(event) {
    event.preventDefault();
    const start = byId('schedStart').value;
    const mode = document.querySelector('input[name="schedMode"]:checked')?.value;
    if (mode === 'ready') {
      const text = String(byId('readyPower').value || '').trim();
      const power = text ? parseFloat(text.replace(',', '.')) : null;   // empty: automatic
      if (!byId('readyBy').value) { showToast('Indica la hora de salida.', 'warning'); return; }
      if (power !== null && (!Number.isFinite(power) || power < 0.5 || power > 22)) { showToast(READY_PROBLEMS.power_invalid, 'warning'); return; }
      if (power === null && readyPreview && !readyPreview.hint) { showToast(READY_PROBLEMS.power_missing, 'warning'); return; }
      act('Programar carga', 'PUT', 'ready', { ready_by: byId('readyBy').value, pct: Number(byId('readyPct').value), power_kw: power });
      return;
    }
    const body = { start };
    if (mode === 'end') body.end = byId('schedEnd').value;
    else body.duration_min = (Number(byId('schedHours').value) || 0) * 60 + (Number(byId('schedMinutes').value) || 0);
    if (!start || (mode === 'end' && !body.end)) { showToast('Indica la hora de inicio y el final.', 'warning'); return; }
    act('Programar carga', 'PUT', 'schedule', body);
  }

  function onModeChange() {
    const mode = document.querySelector('input[name="schedMode"]:checked')?.value;
    byId('schedStartRow').hidden = mode === 'ready';
    byId('schedEndRow').hidden = mode !== 'end';
    byId('schedDurRow').hidden = mode !== 'duration';
    byId('readyRows').hidden = mode !== 'ready';
    if (mode === 'ready') previewReady();
    summarize();
  }

  document.addEventListener('DOMContentLoaded', () => {
    initSlider();
    byId('scheduleForm')?.addEventListener('submit', submitSchedule);
    byId('scheduleForm')?.addEventListener('input', (ev) => {
      if (ev.target && ev.target.closest && ev.target.closest('#readyRows')) previewSoon();
      else summarize();
    });
    byId('readyPct')?.addEventListener('change', onReadyPct);
    document.querySelectorAll('input[name="schedMode"]').forEach((r) => r.addEventListener('change', onModeChange));
    onModeChange();
    // Refreshed while the Energía tab is visible (the «live» read queries the car: no more than every 30 s). With the app in the
    // background (`document.hidden`) nobody sees it: it used to keep asking the cloud (3 times in 95 s, performance audit 27-11-2026)
    setInterval(() => {
      const visible = !document.hidden && byId('tabCharges')?.classList.contains('active');
      if (visible && Date.now() - lastLoad > REFRESH_MS) load(true);
    }, 3000);
  });

  /** The stored plan of the car on screen, without asking the car (no `live`) and without painting the Carga page: only so the
   *  target is known on Inicio when the app opens there (the hose's time to the target used 100 % until Carga had been opened). */
  async function ensureTarget() {
    if (ensuring || (plan && planVin === currentVin) || typeof currentVin === 'undefined' || !currentVin) return;
    ensuring = true;
    const vin = currentVin;
    try {
      const res = await fetch(`/api/vehicles/${vin}/charge/plan`);
      if (!res.ok || vin !== currentVin) return;
      plan = await res.json();
      planVin = vin;
      chosen = null;
      setSlider.last = undefined;            // redrawn even when the number is the one shown before (another car)
      if (!dragging) setSlider(plan.target_pct);
      // the hose on Inicio waited for this target: without the slider on screen (its widget taken out of Energía), or while it is
      // being dragged, setSlider() draws nothing, so the times are redrawn here (interface review of 01-12-2026)
      if (setSlider.last !== plan.target_pct) repaintTargetTimes();
    } catch (e) { /* the next reading asks again */ } finally { ensuring = false; }
  }

  window.ChargeControl = { load, ensureTarget, setTarget, start, stop, clearSchedule, syncFastCharging,
    /** The battery target (50–100): the one being chosen on the slider, else the one stored in EVbro for the car on screen; null
     *  while not known. The time to reach it is estimated from it (core/telemetry.js). */
    get target() { return chosen !== null ? chosen : (plan && planVin === currentVin ? (plan.effective_target_pct ?? plan.target_pct) : null); } };
})();
