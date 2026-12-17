/* EVbro — «Avisarme» (services/car_timers.py, api/routes_timers.py). Inicio says since when the car is parked («Aparcado sobre las
 * 14:30», under the map) and Carga since when it charges («Cargando desde las 13:10», under the battery); from either, a notice some
 * time after that moment: for this account alone, through its usual channels. It goes on its own when the car moves or the charge
 * ends. The times come from the history (the end of the last trip, the start of the open charge), never from the cloud. */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const lang = () => document.documentElement.lang || undefined;
  const hm = (d) => d.toLocaleTimeString(lang(), { hour: '2-digit', minute: '2-digit' });
  const PRESETS = { parked: [30, 60, 90, 120, 180, 240], charging: [30, 45, 60, 90, 120, 180] };
  const LEAD_MS = 60 * 1000;                                   // the server refuses a time less than a minute ahead
  const MAX_MINUTES = 24 * 60;                                 // and one more than a day after the moment it counts from
  const ICON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
    + 'stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2M9 2h6"/></svg>';

  let state = null;            // the last answer: {vin, parked_since, charging_since, timers}
  let lastFetch = 0;
  let lastCarState = null;
  let wake = null;             // a refresh just after the next timer rings, so its chip goes
  let editing = null;          // {kind, anchor: Date}
  let busy = false;

  function span(minutes) {
    const h = Math.floor(minutes / 60), m = minutes % 60;
    if (h && m) return t('{p0} h {p1} min', { p0: h, p1: m });
    return h ? t('{p0} h', { p0: h }) : t('{p0} min', { p0: m });
  }

  /** «sobre las 14:30» today; «desde ayer, sobre las 18:40»; «desde el 12 dic., sobre las 18:40». */
  function since(kind, d) {
    const today = new Date(), day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    const days = Math.round((day(today) - day(d)) / 86400000);
    if (kind === 'charging') {
      if (days <= 0) return t('Cargando desde las {p0}', { p0: hm(d) });
      if (days === 1) return t('Cargando desde ayer a las {p0}', { p0: hm(d) });
      return t('Cargando desde el {p0} a las {p1}', { p0: d.toLocaleDateString(lang(), { day: 'numeric', month: 'short' }), p1: hm(d) });
    }
    if (days <= 0) return t('Aparcado sobre las {p0}', { p0: hm(d) });
    if (days === 1) return t('Aparcado desde ayer, sobre las {p0}', { p0: hm(d) });
    return t('Aparcado desde el {p0}, sobre las {p1}', { p0: d.toLocaleDateString(lang(), { day: 'numeric', month: 'short' }), p1: hm(d) });
  }

  function line(kind) {
    const iso = state && state[kind === 'parked' ? 'parked_since' : 'charging_since'];
    if (!iso) return '';
    const timer = (state.timers || []).find((x) => x.kind === kind);
    const late = Date.now() + LEAD_MS > new Date(iso).getTime() + MAX_MINUTES * 60000;     // nothing left to set: the server allows 24 h
    const action = late && !timer ? '' : timer
      ? `<span class="ct-chip">${ICON}<span>${esc(t('Te aviso a las {p0}', { p0: hm(new Date(timer.due_at)) }))}</span></span>`
        + `<button type="button" class="icon-btn ct-x" aria-label="${esc(t('Quitar el aviso'))}" data-on-click="CarTimers.cancel(${Number(timer.id)})">`
        + '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>'
      : `<button type="button" class="ct-btn" data-on-click="CarTimers.open('${kind}')">${ICON}<span>${esc(t('Avisarme'))}</span></button>`;
    return `<span class="ct-since">${esc(since(kind, new Date(iso)))}</span><span class="ct-action">${action}</span>`;
  }

  function render() {
    for (const [id, kind] of [['homeTimerLine', 'parked'], ['chargeTimerLine', 'charging']]) {
      const box = byId(id);
      if (!box) continue;
      const html = state && state.vin === currentVin ? line(kind) : '';
      box.innerHTML = html;
      box.hidden = !html;
    }
    clearTimeout(wake);
    const next = (state && state.timers || []).map((x) => new Date(x.due_at).getTime()).sort()[0];
    if (next) wake = setTimeout(() => refresh(true), Math.max(5000, next - Date.now() + 15000));
  }

  async function call(method, path, body) {
    const vin = currentVin;
    const res = await fetch(`/api/vehicles/${vin}/timers${path || ''}`, {
      method, headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
    const data = await res.json().catch(() => ({}));
    // an answer about the car chosen before, arriving after a switch, must not replace the new car's
    if (res.ok && vin === currentVin) { state = { ...data, vin }; render(); }
    return { ok: res.ok, data };
  }

  async function refresh(force) {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    if (!force && Date.now() - lastFetch < 120000) return;
    lastFetch = Date.now();
    if (state && state.vin !== currentVin) { state = null; render(); }
    try { await call('GET'); } catch (e) { /* offline: the next reading tries again */ }
  }

  /** On every reading: asked again when the car's state changes (it parks, it drives off, a charge starts or ends), else every 2 min. */
  function onReading(data) {
    const now = data && data.state;
    const changed = now !== lastCarState;
    lastCarState = now;
    refresh(changed);
  }

  function options() {
    const box = byId('carTimerOptions');
    const soonest = Date.now() + LEAD_MS;
    const checked = box.querySelector('input:checked');
    const keep = checked ? Number(checked.value) : null;
    box.innerHTML = PRESETS[editing.kind].map((m) => {
      const at = new Date(editing.anchor.getTime() + m * 60000), gone = at.getTime() < soonest;
      return `<label class="ct-option${gone ? ' is-gone' : ''}"><input type="radio" name="carTimerMinutes" value="${m}"${gone ? ' disabled' : ''}${keep === m ? ' checked' : ''}>`
        + `<span class="ct-option-main">${esc(span(m))}</span><small>${esc(gone ? t('ya ha pasado') : t('a las {p0}', { p0: hm(at) }))}</small></label>`;
    }).join('');
    box.querySelectorAll('input').forEach((i) => i.addEventListener('change', () => { byId('carTimerAt').value = ''; }));
  }

  function open(kind) {
    const iso = state && state[kind === 'parked' ? 'parked_since' : 'charging_since'];
    if (!iso) return;
    editing = { kind, anchor: new Date(iso) };
    byId('carTimerIntro').textContent = kind === 'parked'
      ? t('Cuenta desde que lo aparcaste, sobre las {p0}.', { p0: hm(editing.anchor) })
      : t('Cuenta desde que empezó la carga, a las {p0}.', { p0: hm(editing.anchor) });
    byId('carTimerAt').value = '';
    byId('carTimerOptions').innerHTML = '';
    options();
    const first = byId('carTimerOptions').querySelector('input:not(:disabled)');
    if (first) first.checked = true;
    byId('carTimerModal').classList.add('open');
  }

  function close() { byId('carTimerModal').classList.remove('open'); editing = null; }

  /** A time written by hand wins over the chosen length. */
  function pickTime() {
    if (!byId('carTimerAt').value) return;
    byId('carTimerOptions').querySelectorAll('input').forEach((i) => { i.checked = false; });
  }

  async function save() {
    if (busy || !editing) return;
    const at = byId('carTimerAt').value;
    const chosen = byId('carTimerOptions').querySelector('input:checked');
    if (!at && !chosen) { showToast('Elige cuándo avisarte.', 'warning', 4000); return; }
    busy = true;
    byId('carTimerSave').disabled = true;
    try {
      const r = await call('POST', '', at ? { kind: editing.kind, at } : { kind: editing.kind, minutes: Number(chosen.value) });
      if (!r.ok) { showToast(r.data.detail || 'No se pudo poner el aviso.', 'error', 6000); return; }
      const timer = (state.timers || []).find((x) => x.kind === editing.kind);
      close();
      if (timer) showToast(t('Te avisaremos a las {p0}.', { p0: hm(new Date(timer.due_at)) }), 'success', 4000);
    } catch (e) {
      showToast('Sin conexión.', 'error', 4000);
    } finally {
      busy = false;
      byId('carTimerSave').disabled = false;
    }
  }

  async function cancel(id) {
    try {
      const r = await call('DELETE', `/${Number(id)}`);
      if (!r.ok) { showToast(r.data.detail || 'No se pudo quitar el aviso.', 'error', 5000); return; }
      showToast('Aviso quitado.', 'success', 3000);
    } catch (e) {
      showToast('Sin conexión.', 'error', 4000);
    }
  }

  window.CarTimers = { refresh, onReading, open, close, save, cancel, pickTime };
})();
