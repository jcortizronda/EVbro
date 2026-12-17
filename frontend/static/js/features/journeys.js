/* EVbro — «Viajes largos» (Más → Viajes): a named span of days (a holiday, a road trip) that adds up every drive, charge,
 * refuel and expense recorded between its dates. The server does the sums (services/journeys.py); here the list, the form with a
 * live preview, and the detail sheet. (Classic script: shares the global scope; feedback.js and history-list.js load before it.)
 */
window.Journeys = (function () {
  'use strict';

  const dayText = (iso) => serverDate(iso).toLocaleDateString(I18n.locale, { day: 'numeric', month: 'short', year: 'numeric' });
  const toLocalInput = (date) => { const p = (n) => String(n).padStart(2, '0'); return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}T${p(date.getHours())}:${p(date.getMinutes())}`; };
  const show = (id) => byId(id).classList.add('open');
  const hide = (id) => byId(id).classList.remove('open');
  let items = [];
  let editing = null;
  let previewTimer = null;

  async function load() {
    if (!currentVin || !byId('jnList') || featureOff('history_full')) return;
    const vin = currentVin;
    let fresh = [];
    try {
      fresh = await apiJson('GET', `/api/vehicles/${vin}/journeys`);
    } catch (e) { console.warn('journeys:', e); }
    if (vin !== currentVin) return;                  // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    items = fresh;
    render();
  }

  function render() {
    const list = byId('jnList');
    if (!items.length) {
      list.innerHTML = '<div class="hist-empty">Marca el inicio y el final de unas vacaciones o una escapada y verás cuánto costó y consumió todo el viaje.</div>';
      return;
    }
    list.innerHTML = items.map((j) => {
      const s = j.summary;
      return `<button type="button" class="jn-row" data-on-click="Journeys.open(${j.id})">
        <div class="jn-row-main"><strong>${escapeHtml(j.name)}</strong>
          <small>${dayText(j.start_time)} – ${dayText(j.end_time)} · ${j.days} ${j.days === 1 ? t('día') : t('días')}</small></div>
        <div class="jn-row-side"><b>${fmtMoney(s.totals.cost)}</b><small>${t('{p0} km · {p1} trayectos', {p0: fmtNum(s.drives.km, 0), p1: s.drives.count})}</small></div>
      </button>`;
    }).join('');
  }

  // ───────────── form (new / edit) ─────────────
  function openForm(journey) {
    editing = journey || null;
    byId('jnFormTitle').textContent = journey ? 'Editar viaje largo' : 'Nuevo viaje largo';
    byId('jnName').value = journey ? journey.name : '';
    const now = new Date();
    const weekAgo = new Date(now.getTime() - 7 * 86400000);
    byId('jnStart').value = journey ? toLocalInput(serverDate(journey.start_time)) : toLocalInput(new Date(weekAgo.setHours(0, 0, 0, 0)));
    byId('jnEnd').value = journey ? toLocalInput(serverDate(journey.end_time)) : toLocalInput(new Date(now.setHours(23, 59, 0, 0)));
    byId('jnNotes').value = journey ? (journey.notes || '') : '';
    byId('jnPreview').innerHTML = '';
    byId('jnDelete').hidden = !journey;
    show('journeyModal');
    schedulePreview();
  }

  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(preview, 350);
  }

  // The inputs hold the viewer's local time and the server stores UTC: without the conversion a trip at 17:07 fell outside «from 17:00»
  const toServer = (value) => { const d = new Date(value); return value && !isNaN(d) ? d.toISOString() : ''; };

  function formBody() {
    return { name: byId('jnName').value.trim() || 'Viaje largo', start_time: toServer(byId('jnStart').value), end_time: toServer(byId('jnEnd').value), notes: byId('jnNotes').value.trim() || null };
  }

  async function preview() {
    const body = formBody();
    const box = byId('jnPreview');
    if (!body.start_time || !body.end_time) { box.innerHTML = ''; return; }
    try {
      const res = await fetch(`/api/vehicles/${currentVin}/journeys/preview`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { box.innerHTML = `<div class="jn-preview-bad">${escapeHtml(data.detail || 'Fechas no válidas.')}</div>`; return; }
      const s = data.summary;
      // one whole sentence per language, with the numbers in bold (it was glued from fragments: texts audit 4.2f)
      const b = (n) => `<b>${n}</b>`;
      // an electric car has no refuels to count (core/vehicles.js, carIsElectric)
      box.innerHTML = `<div class="jn-preview">${carIsElectric()
        ? t('{p0} viajes ({p1} km), {p2} cargas y {p3} gastos: {p4}.', {
          p0: b(s.drives.count), p1: fmtNum(s.drives.km, 0, '—'), p2: b(s.charges.count), p3: b(s.expenses.count), p4: b(fmtMoney(s.totals.cost)) })
        : t('{p0} viajes ({p1} km), {p2} cargas, {p3} repostajes y {p4} gastos: {p5}.', {
          p0: b(s.drives.count), p1: fmtNum(s.drives.km, 0, '—'), p2: b(s.charges.count), p3: b(s.refuels.count), p4: b(s.expenses.count),
          p5: b(fmtMoney(s.totals.cost)) })}</div>`;
    } catch (e) { box.innerHTML = ''; }
  }

  async function save() {
    const body = formBody();
    if (!body.start_time || !body.end_time) { showToast('Indica el inicio y el final.', 'warning'); return; }
    const url = editing ? `/api/vehicles/${currentVin}/journeys/${editing.id}` : `/api/vehicles/${currentVin}/journeys`;
    try {
      const data = await apiJson(editing ? 'PUT' : 'POST', url, body);
      hide('journeyModal');
      showToast(editing ? 'Viaje largo actualizado.' : 'Viaje largo guardado.', 'success');
      await load();
      open(data.id);
    } catch (e) {
      showToast(t('No se pudo guardar: {p0}', {p0: e.message || e}), 'error', 6000);
    }
  }

  async function remove() {
    if (!editing) return;
    const sure = await confirmDialog(t('¿Borrar el viaje «{p0}»? Sus trayectos, cargas y gastos no se borran.', {p0: editing.name}),
      { confirmText: 'Borrar', danger: true });
    if (!sure) return;
    try {
      await apiJson('DELETE', `/api/vehicles/${currentVin}/journeys/${editing.id}`);
      hide('journeyModal'); hide('journeyDetailModal');
      showToast('Viaje largo borrado.', 'success');
      await load();
    } catch (e) { showToast('No se pudo borrar.', 'error'); }
  }

  // ───────────── detail ─────────────
  async function open(id) {
    try {
      renderDetail(await apiJson('GET', `/api/vehicles/${currentVin}/journeys/${id}`));
      show('journeyDetailModal');
    } catch (e) { showToast('No se pudo abrir el viaje.', 'error'); }
  }

  function renderDetail(j) {
    const s = j.summary;
    const d = s.drives;
    byId('jnDetailTitle').textContent = j.name;
    byId('jnDetailDates').textContent = `${dayText(j.start_time)} – ${dayText(j.end_time)} · ${j.days} ${j.days === 1 ? t('día') : t('días')}${d.first_address ? ` · ${d.first_address} → ${d.last_address}` : ''}`;
    const kpi = (label, value, sub) => `<div class="jn-kpi"><small>${label}</small><strong>${value}</strong>${sub ? `<span>${sub}</span>` : ''}</div>`;
    const cat = (k) => (typeof expenseCategories !== 'undefined' && expenseCategories.find((c) => c.key === k)?.label) || k;
    const unpriced = (s.charges.unpriced || 0) + (s.refuels.unpriced || 0);
    const electric = carIsElectric();                 // no petrol card nor petrol figures for an electric car
    const per100 = (v, approx, unit) => (v != null ? `${approx ? '≈ ' : ''}${fmtNum(v, 1, '—')} ${unit}` : '—');
    byId('jnDetailBody').innerHTML = `
      <div class="jn-hero"><small>Coste total del viaje</small><strong>${fmtMoney(s.totals.cost)}</strong>
        <span>${s.totals.cost_per_km !== null ? `${t('{p0} € cada 100 km', {p0: fmtNum(s.totals.cost_per_km * 100, 2, '—')})} · ` : ''}${t('{p0} al día', {p0: fmtMoney(s.totals.cost_per_day)})}${unpriced ? ` · ${t('{p0} sin precio', {p0: unpriced})}` : ''}</span></div>
      <div class="jn-kpis">
        ${kpi('Kilómetros', `${fmtNum(d.km, 0, '—')} km`, `${d.count === 1 ? t('1 viaje') : t('{p0} viajes', {p0: d.count})} · ${t('{p0} h al volante', {p0: fmtNum(d.hours, 1, '—')})}`)}
        ${kpi('Cargas', fmtMoney(s.charges.cost), `${s.charges.count === 1 ? t('1 carga') : t('{p0} cargas', {p0: s.charges.count})} · ${fmtNum(s.charges.kwh, 1, '—')} kWh${s.charges.dc_count ? ` · ${s.charges.dc_count === 1 ? t('1 rápida') : t('{p0} rápidas', {p0: s.charges.dc_count})}` : ''}`)}
        ${electric ? '' : kpi('Gasolina', fmtMoney(s.refuels.cost), `${s.refuels.count === 1 ? t('1 repostaje') : t('{p0} repostajes', {p0: s.refuels.count})} · ${fmtNum(s.refuels.liters, 1, '—')} l`)}
        ${kpi('Gastos', fmtMoney(s.expenses.total), Object.keys(s.expenses.by_category).map((k) => `${cat(k)} ${fmtMoney(s.expenses.by_category[k])}`).join(' · ') || 'Peajes, parking, multas…')}
        ${electric ? kpi('Consumo', per100(d.kwh_per_100km, d.kwh_per_100km_approx, 'kWh'), t('por 100 km')) : kpi('Consumo', `${d.kwh_per_100km != null ? `${d.kwh_per_100km_approx ? '≈ ' : ''}${fmtNum(d.kwh_per_100km, 1, '—')} kWh` : '—'} · ${d.l_per_100km_hev != null ? `${d.l_per_100km_hev_approx ? '≈ ' : ''}${fmtNum(d.l_per_100km_hev, 1, '—')} l` : '—'} · ${d.l_per_100km_combined != null ? `${d.l_per_100km_combined_approx ? '≈ ' : ''}${fmtNum(d.l_per_100km_combined, 1, '—')} l` : '—'}`, t('por 100 km: EV · HEV · Combinado'))}
        ${kpi('Taller', fmtMoney(s.maintenance.cost), s.maintenance.count === 1 ? t('1 intervención') : t('{p0} intervenciones', {p0: s.maintenance.count}))}
      </div>
      ${s.per_day.length ? `<div class="jn-days">${s.per_day.map((p) => `<div class="jn-day"><small>${serverDate(p.day + 'T12:00:00').toLocaleDateString(I18n.locale, { weekday: 'short', day: 'numeric', month: 'short' })}</small>
        <div class="jn-day-bar"><i style="width:${Math.max(4, Math.round(p.km / Math.max(...s.per_day.map((q) => q.km || 0), 1) * 100))}%"></i></div><b>${fmtNum(p.km, 0)} km</b></div>`).join('')}</div>` : ''}
      ${j.notes ? `<p class="jn-notes">${escapeHtml(j.notes)}</p>` : ''}
      <details class="jn-items"><summary>${t('Lo que suma ({p0})', {p0: s.items.drives.length + s.items.charges.length + s.items.refuels.length + s.items.expenses.length})}</summary>
        ${s.items.drives.map((x) => `<button type="button" class="jn-item" data-on-click="openRouteModal(${x.id})"><span>${dayText(x.start_time)} · ${escapeHtml(x.from || '')} → ${escapeHtml(x.to || '')}</span><b>${fmtNum(x.km, 0, '—')} km</b></button>`).join('')}
        ${s.items.charges.map((x) => `<div class="jn-item"><span>${dayText(x.start_time)} · ${x.type === 'dc' ? t('Carga rápida') : t('Carga')} ${escapeHtml(x.address || '')}</span><b>${x.cost === null ? t('sin precio') : fmtMoney(x.cost)}</b></div>`).join('')}
        ${s.items.refuels.map((x) => `<div class="jn-item"><span>${dayText(x.timestamp)} · ${t('Repostaje')} ${escapeHtml(x.station || '')}</span><b>${x.cost === null ? t('sin precio') : fmtMoney(x.cost)}</b></div>`).join('')}
        ${s.items.expenses.map((x) => `<div class="jn-item"><span>${dayText(x.date)} · ${escapeHtml(x.title)}</span><b>${fmtMoney(x.amount)}</b></div>`).join('')}
      </details>`;
    byId('jnDetailEdit').onclick = () => { hide('journeyDetailModal'); openForm(j); };
  }

  return { load, openForm, schedulePreview, save, remove, open, close: hide };
})();
