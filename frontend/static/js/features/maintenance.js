/* EVbro — Maintenance: plan switch (official / custom), custom tasks and history.
 * The official view (next service, full plan, log a step) is in maintenance-official.js.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let maintenancePlan = null;          // last response of GET /maintenance/plan
const MAINT_STATUS = { ok: 'Al día', warning: 'Próximo', due: 'Vencido' };

async function loadMaintenance() {
  if (!currentVin) return;
  const isNewest = takeTurn('maintenance-plan');     // after a save it loads again: an older answer arriving last must not paint
  try {
    const vin = currentVin;
    const data = await apiJson('GET', `/api/vehicles/${vin}/maintenance/plan`);
    if (vin !== currentVin || !isNewest()) return;   // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    maintenancePlan = data;
    if (maintenancePlan.vehicle && maintenancePlan.vehicle.odometer) {
      latestOdometer = maintenancePlan.vehicle.odometer;
      latestModel = maintenancePlan.vehicle.model;
    }
    renderMaintenance();
    if (window.MaintAdvice) MaintAdvice.load();          // EVbro's recommendations, in their own card
  } catch (err) {
    if (!isNewest()) return;
    const grid = document.getElementById('maintenanceGrid');
    if (grid) grid.innerHTML = `<div class="u-color-var-accent-red_grid-column-1-1_text-align-center">${t('No se pudo cargar el mantenimiento ({p0}).', {p0: escapeHtml(readableError(err))})}</div>`;
    // The official view is the one shown first: its «PRÓXIMA REVISIÓN · Cargando…» stayed for ever and «Registrar como realizada»
    // stayed active with no plan behind it (QA audit M2).
    const title = document.getElementById('maintNextTitle');
    if (title) title.innerHTML = readFailedHtml('No se pudo leer el plan de mantenimiento.');
    const register = document.getElementById('btnRegisterRevision');
    if (register) register.hidden = true;
  }
}

function renderMaintenance() {
  const plan = maintenancePlan;
  if (!plan) return;
  const available = plan.official_available !== false;      // a car without a brand plan (another brand or model) only has its own tasks
  const brand = (plan.official && plan.official.brand) || 'Ebro';
  const official = available && plan.mode === 'official';
  const sw = document.getElementById('maintModeSwitch');
  if (sw) sw.hidden = !available;
  const intro = document.getElementById('maintIntro');
  if (intro) intro.textContent = available ? t('Plan de mantenimiento oficial de {p0} o personalizado.', {p0: brand}) : 'Plan de mantenimiento personalizado. La ITV se calcula igual para todas las marcas.';
  const officialName = document.getElementById('maintModeOfficialName');
  if (officialName) officialName.textContent = t('Oficial de {p0}', {p0: brand});
  for (const [id, on] of [['maintModeOfficial', official], ['maintModeCustom', !official]]) {
    const b = document.getElementById(id);
    if (b) { b.setAttribute('aria-pressed', String(on)); b.classList.toggle('is-active', on); }      // buttons that stay pressed (A6)
  }
  document.getElementById('maintOfficialView').hidden = !official;
  document.getElementById('maintCustomView').hidden = official;
  renderItv(plan.itv);
  if (official) renderOfficialPlan(plan); else renderCustomPlan(plan);
}

async function setMaintenanceMode(mode) {
  if (!currentVin || (maintenancePlan && maintenancePlan.mode === mode)) return;
  try {
    maintenancePlan = await apiJson('PUT', `/api/vehicles/${currentVin}/maintenance/plan`, { mode });
    renderMaintenance();
    showToast(mode === 'official' ? t('Plan oficial de {p0} activado', {p0: (maintenancePlan.official && maintenancePlan.official.brand) || 'Ebro'}) : 'Plan personalizado activado', 'success');
  } catch (e) {
    showToast(t('No se pudo cambiar el plan: {p0}', {p0: e.message || e}), 'error');
  }
}

// ───────────────────────── Custom plan: own tasks ─────────────────────────
function remainingText(item) {
  const parts = [];
  if (item.remaining_km !== null && item.remaining_km !== undefined) {
    parts.push(item.remaining_km <= 0
      ? `<strong class="maint-over">${t('venció hace {p0} km', {p0: fmtNum(Math.abs(item.remaining_km), 0)})}</strong>`
      : `<strong>${fmtNum(item.remaining_km, 0)} km</strong>`);
  }
  if (item.remaining_days !== null && item.remaining_days !== undefined) {
    parts.push(item.remaining_days <= 0
      ? `<strong class="maint-over">${Math.abs(item.remaining_days) === 1 ? t('venció hace 1 día') : t('venció hace {p0} días', {p0: Math.abs(item.remaining_days)})}</strong>`
      : `<strong>${item.remaining_days === 1 ? t('1 día') : t('{p0} días', {p0: item.remaining_days})}</strong>`);
  }
  return parts.length ? parts.join(' · ') : 'Sin plazo';
}

function renderCustomPlan(plan) {
  const grid = document.getElementById('maintenanceGrid');
  const items = plan.custom.items;
  if (!items.length) {
    grid.innerHTML = '<div class="maint-empty">Todavía no tienes tareas. Añade una con «Nueva tarea» o elige una de las sugeridas.</div>';
  } else {
    grid.innerHTML = items.map(item => {
      const interval = [
        item.interval_km ? t('cada {p0} km', {p0: fmtNum(item.interval_km, 0)}) : null,
        item.interval_months ? t('cada {p0} meses', {p0: item.interval_months}) : null,
      ].filter(Boolean).join(` ${t('o')} `) || 'Sin intervalo';
      return `
        <div class="maintenance-card">
          <div class="maint-header">
            <div class="maint-title-group"><h3>${escapeHtml(item.name)}</h3><span class="maint-category-badge">${escapeHtml(item.category)}</span></div>
            <span class="maint-status-pill ${item.status}">${MAINT_STATUS[item.status] || item.status}</span>
          </div>
          <div class="maint-progress-wrap">
            <div class="maint-progress-labels"><span>Falta (lo que antes llegue)</span><span>${remainingText(item)}</span></div>
            <div class="maint-progress-track"><div class="maint-progress-fill ${item.status}" data-css="width: ${item.progress_pct}%"></div></div>
          </div>
          <div class="maint-card-meta">
            <div>${t('Intervalo:')} <strong>${interval}</strong></div>
            <div>${t('Último servicio: {p0}', {p0: `${item.last_service_odometer ? fmtNum(item.last_service_odometer, 0) + ' km' : '--'}${item.last_service_date ? ' · ' + serverDate(item.last_service_date).toLocaleDateString(I18n.locale) : ''}`})}</div>
            ${item.notes ? `<div class="maint-card-notes">${escapeHtml(item.notes)}</div>` : ''}
          </div>
          <div class="maint-footer">
            <button type="button" class="btn-primary" data-on-click="openCompleteMaintModal(${item.id}, ${escapeHtml(JSON.stringify(String(item.name ?? '')))})">Hecho</button>
            <div class="maint-actions">
              <button type="button" class="nav-btn" title="Editar" aria-label="Editar" data-on-click="showEditMaintenanceModal(${item.id})">${icon('edit', 16)}</button>
              <button type="button" class="nav-btn" title="Borrar" aria-label="Borrar" data-on-click="deleteMaintItem(${item.id})">${icon('trash', 16)}</button>
            </div>
          </div>
        </div>`;
    }).join('');
    applyDataStyles(grid);
  }
  const box = document.getElementById('maintSuggestBox');
  const sug = plan.custom.suggestions;
  box.hidden = !sug.length;
  document.getElementById('maintSuggestions').innerHTML = sug.map(s =>
    `<button type="button" class="maint-chip" data-on-click="addSuggestedTask('${s.key}')">${escapeHtml(s.name)}</button>`).join('');
}

function addSuggestedTask(key) {
  const s = (maintenancePlan?.custom.suggestions || []).find(x => x.key === key);
  if (!s) return;
  showAddMaintenanceModal();
  document.getElementById('itemMaintName').value = s.name;
  document.getElementById('itemMaintCat').value = s.category;
  document.getElementById('itemMaintKm').value = s.interval_km ?? '';
  document.getElementById('itemMaintMonths').value = s.interval_months ?? '';
}

/** One line per intervention listing the parts that were fitted ("Michelin 235/55 R19 DOT 1224"). */
function partsUsedHtml(parts) {
  if (!parts || !parts.length) return '';
  const label = (p) => [p.brand, p.name && p.name !== p.category ? p.name : null, p.reference ? t('ref. marca {p0}', {p0: p.reference}) : null, p.oem_reference ? t('ref. fab. {p0}', {p0: p.oem_reference}) : null, p.spec, p.attrs?.dot ? `DOT ${p.attrs.dot}` : null].filter(Boolean).join(' ');
  return `<span class="maint-parts">${t('Piezas:')} ${parts.map((p) => escapeHtml(label(p) || (partCat(p.category)?.label ?? p.category))).join(' · ')}</span>`;
}

/** The history of done services, as the trips and charges are shown: one row per service (date and task, cost and km) that unfolds
 *  its details, invoice and actions (widgets audit A5c: the table turned into cards took ≈ 420 px per service on a phone). */
async function loadMaintenanceLogs() {
  if (!currentVin) return;
  const list = document.getElementById('maintLogsList');
  const vin = currentVin;
  const open = historyReloadStart(list, vin, '<p class="hist-empty">Cargando historial…</p>');
  const isNewest = takeTurn('maintenance-logs');     // a save reloads it: only the newest load paints

  try {
    const logs = await apiJson('GET', `/api/vehicles/${vin}/maintenance/logs`);
    if (vin !== currentVin || !isNewest()) return;   // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)

    if (!logs || logs.length === 0) {
      list.removeAttribute('aria-busy');
      list.innerHTML = '<p class="hist-empty">No hay intervenciones registradas en el historial.</p>';
      return;
    }

    list.innerHTML = '';
    // Text that goes inside an inline `data-on-click="f(…)"`: first a JS string literal, then escaped for the HTML attribute.
    const jsArg = (v) => escapeHtml(JSON.stringify(String(v ?? '')));
    logs.forEach(l => {
      const dt = serverDate(l.service_date).toLocaleDateString(I18n.locale, { day: 'numeric', month: 'short', year: 'numeric' });
      const km = l.odometer ? `${localNum(Math.round(l.odometer))} km` : '';
      const actions = [];
      if (l.has_invoice) {
        const isPdf = (l.invoice_content_type || '').includes('pdf') || (l.invoice_original_name || '').toLowerCase().endsWith('.pdf');
        const rawName = l.invoice_original_name || 'Factura';
        actions.push(`<button type="button" class="btn-secondary btn-sm" data-on-click="openInvoiceViewer(${l.id}, ${jsArg(rawName)}, ${jsArg(l.invoice_content_type || '')}, ${jsArg(l.item_name)})">${icon(isPdf ? 'file' : 'image', 15)} ${escapeHtml(t('Ver factura'))}</button>`);
        actions.push(`<button type="button" class="btn-secondary btn-sm is-danger needs-edit" data-on-click="deleteMaintenanceInvoice(${l.id})">${escapeHtml(t('Quitar factura'))}</button>`);
      } else {
        actions.push(`<button type="button" class="btn-secondary btn-sm needs-edit" data-on-click="triggerAttachInvoice(${l.id})">${escapeHtml(t('Adjuntar factura'))}</button>`);
      }
      actions.push(`<button type="button" class="btn-secondary btn-sm is-danger needs-edit" data-on-click="deleteMaintenanceLog(${l.id})">${icon('trash', 15)} ${escapeHtml(t('Borrar'))}</button>`);
      const detail = historyFacts([
        [t('Categoría'), l.category], [t('Kilómetros'), km], [t('Taller'), l.workshop], [t('Notas'), l.notes],
        [t('Factura'), l.has_invoice ? (l.invoice_original_name || t('Adjunta')) : ''],
      ]) + partsUsedHtml(l.parts_used) + `<div class="hist-actions">${actions.join('')}</div>`;
      list.appendChild(historyRow({
        when: escapeHtml(dt),
        big: l.cost ? fmtMoney(l.cost) : '',
        place: escapeHtml(l.item_name) + (l.has_invoice ? ` <span class="maint-log-clip" title="${escapeHtml(t('Con factura'))}">${icon('file', 13)}</span>` : ''),
        small: escapeHtml(km),
      }, detail, l.id));
    });
    historyReloadEnd(list, open);
  } catch (e) {
    if (!isNewest()) return;
    list.removeAttribute('aria-busy');
    list.innerHTML = `<p class="hist-empty u-color-var-accent-red">${escapeHtml(t('No se pudo cargar el historial: {p0}', { p0: readableError(e) }))}</p>`;
  }
}

function openCompleteMaintModal(itemId, itemName) {
  document.getElementById('completeMaintItemId').value = itemId;
  document.getElementById('completeMaintTitle').innerText = t('Registrar: {p0}', {p0: itemName});
  document.getElementById('completeMaintOdo').value = '';
  document.getElementById('completeMaintCost').value = '';
  document.getElementById('completeMaintWorkshop').value = '';
  document.getElementById('completeMaintNotes').value = '';
  const invInput = document.getElementById('completeMaintInvoice');
  if (invInput) invInput.value = '';
  mountPartsPicker('completeMaintPartsBox');
  document.getElementById('completeMaintModal').classList.add('open');
}

function closeCompleteMaintModal() {
  document.getElementById('completeMaintModal').classList.remove('open');
}

async function submitCompleteMaint() {
  const itemId = document.getElementById('completeMaintItemId').value;
  if (!itemId) return;

  const odo = parseFloat(document.getElementById('completeMaintOdo').value);
  const cost = parseFloat(document.getElementById('completeMaintCost').value) || 0.0;
  const workshop = document.getElementById('completeMaintWorkshop').value.trim();
  const notes = document.getElementById('completeMaintNotes').value.trim();
  const fileInput = document.getElementById('completeMaintInvoice');
  const selectedInvoiceFile = fileInput && fileInput.files && fileInput.files[0];

  try {
    const data = await apiJson('POST', `/api/maintenance/${itemId}/complete`, {
      odometer: isNaN(odo) ? null : odo,
      cost: cost,
      workshop: workshop,
      notes: notes,
      ...collectParts('completeMaintPartsBox'),
    });
    if (selectedInvoiceFile && data.log_id) {
      try {
        await uploadMaintenanceInvoiceFile(data.log_id, selectedInvoiceFile);
      } catch (invErr) {
        showToast(t('Intervención guardada, pero la factura no se pudo adjuntar: {p0}', {p0: invErr.message}), 'warning', 7000);
      }
    }
    if (fileInput) fileInput.value = '';
    closeCompleteMaintModal();
    loadMaintenance();
    loadMaintenanceLogs();
  } catch (e) {
    // an answer with an error status (e.status) or no answer at all
    showToast(e.status ? 'No se pudo guardar la intervención.' : 'Sin conexión.', 'error');
  }
}

function showAddMaintenanceModal() {
  document.getElementById('itemMaintTitle').innerText = 'Nueva tarea';
  document.getElementById('itemMaintId').value = '';
  document.getElementById('itemMaintName').value = '';
  document.getElementById('itemMaintCat').value = 'General';
  document.getElementById('itemMaintKm').value = '15000';
  document.getElementById('itemMaintMonths').value = '12';
  document.getElementById('itemMaintLastOdo').value = '';
  document.getElementById('itemMaintLastDate').value = '';
  document.getElementById('itemMaintNotes').value = '';
  document.getElementById('itemMaintModal').classList.add('open');
}

function showEditMaintenanceModal(itemId) {
  const item = (maintenancePlan?.custom.items || []).find(i => i.id === itemId);
  if (!item) return;
  showAddMaintenanceModal();
  document.getElementById('itemMaintTitle').innerText = 'Editar tarea';
  document.getElementById('itemMaintId').value = item.id;
  document.getElementById('itemMaintName').value = item.name;
  document.getElementById('itemMaintCat').value = item.category;
  document.getElementById('itemMaintKm').value = item.interval_km ?? '';
  document.getElementById('itemMaintMonths').value = item.interval_months ?? '';
  document.getElementById('itemMaintNotes').value = item.notes || '';
}

function closeItemMaintModal() {
  document.getElementById('itemMaintModal').classList.remove('open');
}

/** Creates a custom task or, if the form carries an id, saves the changes to an existing one. */
async function saveMaintItem() {
  if (!currentVin) return;
  const name = document.getElementById('itemMaintName').value.trim();
  if (!name) return fieldError('itemMaintName', 'Escribe un nombre para la tarea.');      // under the field (accessibility audit A3b)
  const id = document.getElementById('itemMaintId').value;
  const num = (x) => parseNum(byId(x).value);
  const km = num('itemMaintKm');
  const months = num('itemMaintMonths');
  if (km === null && months === null) return fieldError('itemMaintKm', 'Indica un intervalo en kilómetros, en meses o en ambos.');
  const base = {
    name, category: document.getElementById('itemMaintCat').value,
    interval_km: km, interval_months: months === null ? null : Math.round(months),
    notes: document.getElementById('itemMaintNotes').value.trim(),
  };
  const lastDate = document.getElementById('itemMaintLastDate').value;
  try {
    if (id) await apiJson('PUT', `/api/maintenance/${id}`, base);
    else await apiJson('POST', `/api/vehicles/${currentVin}/maintenance`, { ...base, last_service_odometer: num('itemMaintLastOdo'),
                                                                          last_service_date: lastDate ? serverDate(lastDate).toISOString() : null });
    closeItemMaintModal();
    showToast(id ? 'Tarea actualizada' : 'Tarea añadida', 'success');
    loadMaintenance();
  } catch (e) {
    showToast(t('No se pudo guardar la tarea: {p0}', {p0: e.message || e}), 'error');
  }
}

// Any entry of the history, official steps included (one recorded by mistake could not be undone)
async function deleteMaintenanceLog(logId) {
  if (!await confirmDialog('¿Borrar este registro? Se borra también su factura. Una revisión oficial vuelve a quedar pendiente.', { confirmText: 'Borrar', danger: true })) return;
  try {
    await apiJson('DELETE', `/api/maintenance/logs/${logId}`);
    showToast('Registro borrado.', 'success');
    loadMaintenance();
    loadMaintenanceLogs();
  } catch (e) {
    showToast(t('No se pudo borrar: {p0}', {p0: e.message || e}), 'error');
  }
}

async function deleteMaintItem(itemId) {
  if (!await confirmDialog('¿Borrar esta tarea? Lo ya registrado se conserva.', { confirmText: 'Borrar', danger: true })) return;
  try {
    await apiJson('DELETE', `/api/maintenance/${itemId}`);
    loadMaintenance();
  } catch (e) {
    showToast(t('No se pudo borrar: {p0}', {p0: e.message || e}), 'error');
  }
}


// ───────────────────────── ITV (counted from the registration date) ─────────────────────────
function renderItv(itv) {
  const card = document.getElementById('maintItvCard');
  if (!card || !itv) return;
  card.dataset.status = itv.status;
  const pill = { ok: 'Al día', warning: 'Toca pronto', due: 'Vencida', unknown: 'Sin fecha' }[itv.status];
  document.getElementById('maintItvPill').textContent = pill;
  const day = (iso) => serverDate(iso).toLocaleDateString(I18n.locale, { day: '2-digit', month: 'long', year: 'numeric' });
  const title = document.getElementById('maintItvTitle');
  const sub = document.getElementById('maintItvSub');
  if (itv.status === 'unknown') {
    title.textContent = t('ITV: falta la fecha de matriculación');
    sub.innerHTML = escapeHtml(t('La ITV cuenta desde la matriculación.')) + ' <button type="button" class="maint-link" data-on-click="openVehicleSettings()">Indícala en la ficha del coche</button>.';
  } else {
    title.textContent = t('Próxima ITV: {p0}', {p0: day(itv.next_due_date)});
    const left = itv.remaining_days;
    const span = left === 0 ? t('Vence hoy.') : left === -1 ? t('Venció hace 1 día.') : left < 0 ? t('Venció hace {p0} días.', {p0: -left})
      : left === 1 ? t('Falta 1 día.') : t('Faltan {p0} días.', {p0: left});
    sub.textContent = `${span} ` + ({
      valid_until: t('Según la pegatina de tu última ITV.'),
      calculated: t('Calculada desde tu última ITV ({p0}).', {p0: day(itv.last_date)}),
      registration: t('Calculada desde la matriculación ({p0}).', {p0: day(itv.registration_date)}),
    }[itv.basis] || '');
  }
  document.getElementById('maintItvRule').textContent = `${itv.rule} ${t('Es una estimación: manda la fecha de tu pegatina.')}`;
}

function showItvModal() {
  document.getElementById('itvDate').value = new Date().toISOString().split('T')[0];
  for (const id of ['itvValidUntil', 'itvCost', 'itvKm', 'itvWorkshop', 'itvInvoice']) document.getElementById(id).value = '';
  document.getElementById('maintItvModal').classList.add('open');
}
function closeItvModal() { document.getElementById('maintItvModal').classList.remove('open'); }

async function postWithInvoice(url, body, fileInputId, doneMessage) {
  const data = await apiJson('POST', url, body);
  const file = document.getElementById(fileInputId)?.files?.[0];
  if (file && data.log_id) {
    try { await uploadMaintenanceInvoiceFile(data.log_id, file); }
    catch (invErr) { showToast(t('Guardado, pero no se pudo adjuntar el justificante: {p0}', {p0: invErr.message}), 'warning', 6000); }
  }
  showToast(doneMessage, 'success');
  loadMaintenance();
  loadMaintenanceLogs();
  if (typeof loadCosts === 'function') loadCosts();
  return data;
}

async function submitItv() {
  const day = (id) => { const v = document.getElementById(id).value; return v ? `${v}T00:00:00` : null; };
  const km = parseFloat(document.getElementById('itvKm').value);
  try {
    await postWithInvoice(`/api/vehicles/${currentVin}/maintenance/itv/complete`, {
      service_date: day('itvDate'), valid_until: day('itvValidUntil'), odometer: isNaN(km) ? null : km,
      cost: parseFloat(document.getElementById('itvCost').value) || 0, workshop: document.getElementById('itvWorkshop').value.trim() || null,
    }, 'itvInvoice', 'ITV registrada');
    closeItvModal();
  } catch (e) {
    showToast(t('No se pudo registrar la ITV: {p0}', {p0: e.message || e}), 'error', 6000);
  }
}

// ───────────────────────── One-off interventions ─────────────────────────
// [what was done, part category it usually involves]
const EVENT_IDEAS = [['Pastillas de freno', 'brake_pads'], ['Discos de freno', 'brake_discs'], ['Reparación de rueda', null], ['Neumáticos nuevos', 'tyres'],
  ['Batería de 12 V', 'battery_12v'], ['Escobillas', 'wiper_blades'], ['Amortiguadores', null], ['Alineación', null]];

// the EVbro recommendation the intervention being typed answers, if it was started from one (features/maintenance-advice.js)
window.maintEventAdviceKey = null;

function showMaintEventModal() {
  window.maintEventAdviceKey = null;
  for (const id of ['evTitle', 'evKm', 'evCost', 'evWorkshop', 'evNotes', 'evInvoice']) document.getElementById(id).value = '';
  document.getElementById('evDate').value = new Date().toISOString().split('T')[0];
  document.getElementById('evCat').value = 'General';
  document.getElementById('evChips').innerHTML = EVENT_IDEAS.map(([t, c]) => `<button type="button" class="maint-chip" data-on-click="pickEventIdea('${t}', ${c ? `'${c}'` : 'null'})">${t}</button>`).join('');
  mountPartsPicker('evPartsBox');
  document.getElementById('maintEventModal').classList.add('open');
}
/** A suggested intervention fills the title and, if it involves a known part, offers a row for it (once). */
function pickEventIdea(title, category) {
  document.getElementById('evTitle').value = title;
  const rows = document.querySelector('#evPartsBox [data-rows]');
  if (category && rows && ![...rows.querySelectorAll('[data-f=category]')].some((s) => s.value === category)) addPickerRow('evPartsBox', category);
}
function closeMaintEventModal() { document.getElementById('maintEventModal').classList.remove('open'); }

async function submitMaintEvent() {
  const title = document.getElementById('evTitle').value.trim();
  if (title.length < 2) return fieldError('evTitle', 'Escribe qué se hizo.');      // under the field (accessibility audit A3b)
  const date = document.getElementById('evDate').value;
  const km = parseFloat(document.getElementById('evKm').value);
  try {
    await postWithInvoice(`/api/vehicles/${currentVin}/maintenance/events`, {
      title, category: document.getElementById('evCat').value, service_date: date ? `${date}T00:00:00` : null,
      odometer: isNaN(km) ? null : km, cost: parseFloat(document.getElementById('evCost').value) || 0,
      workshop: document.getElementById('evWorkshop').value.trim() || null, notes: document.getElementById('evNotes').value.trim() || null,
      ...collectParts('evPartsBox'), advice_key: window.maintEventAdviceKey || null,
    }, 'evInvoice', 'Intervención registrada');
    closeMaintEventModal();
    if (window.MaintAdvice) MaintAdvice.load();
  } catch (e) {
    showToast(t('No se pudo registrar: {p0}', {p0: e.message || e}), 'error', 6000);
  }
}

registerTab('maintenance', () => { // what its tab loads when shown (core/navigation.js)
  loadMaintenance();
  loadMaintenanceLogs();
});
