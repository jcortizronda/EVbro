/* EVbro — Maintenance: the brand's official plan (EBRO's, or the one of an Omoda, Jaecoo or Chery Tiggo model: next service,
 * full plan and logging of steps).
 * The server computes everything (services/maintenance_official.py); here it is only drawn and the actions requested.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

/** «15.000 km / 12 meses (año 1)» in the account's language, from the step's figures (the server's label is Spanish: QA audit M6). */
function planLabel(c) {
  if (!c) return '';
  const km = c.km_label || (c.km ? fmtNum(c.km, 0) : '');
  return c.months ? t('{p0} km / {p1} meses (año {p2})', { p0: km, p1: c.months, p2: Math.round(c.months / 12) }) : (c.label || '');
}

const fmtKm = (n) => fmtNum(Math.round(n), 0);
// dates through fmtDate() of core/helpers.js: one format in every screen (widgets audit B2)

function renderOfficialPlan(plan) {
  renderBaseline(plan);
  const next = plan.official.next;
  const card = document.getElementById('maintNextCard');
  const stepsCard = document.getElementById('maintSteps');

  if (plan.official.finished || !next) {
    card.dataset.status = 'ok';
    document.getElementById('maintNextPill').textContent = 'Plan completado';
    document.getElementById('maintNextTitle').textContent = 'Has hecho todas las revisiones de la pauta oficial';
    document.getElementById('maintNextLabor').textContent = '';
    card.querySelector('.maint-meters').hidden = true;
    card.querySelector('.maint-ops').hidden = true;
    const last = plan.official.matrix.columns[plan.official.matrix.columns.length - 1] || { km: 90000, months: 72 };
    card.querySelector('.maint-next-rule').textContent = t('A partir de {p0} km o {p1} meses consulta el plan de tu concesionario o pasa al plan personalizado.', {p0: fmtKm(last.km), p1: last.months});
    document.getElementById('btnRegisterRevision').hidden = true;
    document.getElementById('maintNextNotes').hidden = true;
  } else {
    card.querySelector('.maint-meters').hidden = false;
    card.querySelector('.maint-ops').hidden = false;
    card.querySelector('.maint-next-rule').textContent = 'Vence lo que antes llegue: los kilómetros o la fecha.';
    document.getElementById('btnRegisterRevision').hidden = false;
    card.dataset.status = next.status;
    document.getElementById('maintNextPill').textContent = { ok: 'Próxima revisión', warning: 'Toca pronto', due: 'Vencida' }[next.status];
    document.getElementById('maintNextTitle').textContent = t('Revisión de {p0}', {p0: planLabel(next)});
    // only EBRO gives a labour time: the other brands' manuals do not, and the line stays empty (never «0 h»)
    document.getElementById('maintNextLabor').textContent = next.labor_hours == null ? '' : t('{p0} h de mano de obra', {p0: localNum(next.labor_hours)});

    // Kilometres
    const kmOver = next.remaining_km <= 0;
    document.getElementById('maintMeterKmText').textContent = kmOver
      ? t('Pasada por {p0} km', {p0: fmtKm(Math.abs(next.remaining_km))}) : t('Faltan {p0} km', {p0: fmtKm(next.remaining_km)});
    // when the km would run out at the car's own pace of the last 90 days: an estimate (calculations audit A18)
    if (!kmOver && next.expected_date_by_km) {
      document.getElementById('maintMeterKmText').textContent += ' · ' + t('hacia {p0}', {p0: fmtDate(next.expected_date_by_km)});
      card.querySelector('.maint-next-rule').textContent += ' ' + (next.first_limit === 'km'
        ? t('A tu ritmo (≈ {p0} km al día) llegarán antes los kilómetros.', {p0: fmtNum(next.km_per_day, 0)})
        : t('A tu ritmo (≈ {p0} km al día) llegará antes la fecha.', {p0: fmtNum(next.km_per_day, 0)}));
    }
    // Counted from the last service when there is one (15.000 km after it), not at the step's fixed mileage
    document.getElementById('maintMeterKmSub').textContent = next.since_last
      ? t('A los {p0} km, {p1} km después de la anterior (llevas {p2})', {p0: fmtKm(next.due_km), p1: fmtKm(next.interval_km), p2: fmtKm(plan.vehicle.odometer)})
      : t('A los {p0} km (llevas {p1})', {p0: fmtKm(next.due_km ?? next.km), p1: fmtKm(plan.vehicle.odometer)});
    setMeter('maintMeterKmBar', next.progress_km_pct, kmOver ? 'due' : (next.remaining_km <= 1500 ? 'warning' : 'ok'));

    // Date (only if there is a delivery date)
    const dateBox = document.getElementById('maintMeterDateBox');
    if (next.due_date === null) {
      dateBox.hidden = true;
    } else {
      dateBox.hidden = false;
      const dOver = next.remaining_days <= 0;
      document.getElementById('maintMeterDateText').textContent = dOver
        ? t('Pasada por {p0} días', {p0: Math.abs(next.remaining_days)}) : t('Faltan {p0} días', {p0: next.remaining_days});
      document.getElementById('maintMeterDateSub').textContent = next.since_last
        ? t('Vence el {p0} ({p1} meses después de la anterior)', {p0: fmtDate(next.due_date), p1: next.interval_months})
        : t('Vence el {p0} ({p1} meses)', {p0: fmtDate(next.due_date), p1: next.months});
      setMeter('maintMeterDateBar', next.progress_time_pct, dOver ? 'due' : (next.remaining_days <= 30 ? 'warning' : 'ok'));
    }

    const notes = document.getElementById('maintNextNotes');
    notes.hidden = !next.extra_notes.length;
    notes.textContent = next.extra_notes.join(' · ');
    document.getElementById('checklistReplaceList').innerHTML = opsList(next.replace_items, 'R', 'Nada que reemplazar en esta revisión.');
    document.getElementById('checklistInspectList').innerHTML = opsList(next.inspect_items, 'I', 'Nada que inspeccionar en esta revisión.');
  }

  // Steps: done / next / pending
  stepsCard.innerHTML = plan.official.matrix.columns.map(c => {
    const done = plan.official.history.find(h => h.step_km === c.km);
    const state = c.is_done ? 'done' : (c.is_next ? 'next' : 'todo');
    const label = { done: done ? t('Hecha el {p0}', { p0: serverDate(done.date).toLocaleDateString(I18n.locale) }) : t('Hecha'), next: t('Siguiente'), todo: t('Pendiente') }[state];
    return `<div class="maint-step ${state}"><strong>${c.km_label} km</strong><span>${escapeHtml(t('{p0} meses', { p0: c.months }))}</span><small>${label}</small></div>`;
  }).join('');
  renderPlanMatrix(plan);
}

function setMeter(id, pct, status) {
  const el = document.getElementById(id);
  if (!el) return;
  el.style.width = `${Math.max(2, Math.min(100, pct ?? 0))}%`;
  el.className = `maint-bar-fill ${status}`;
}

function opsList(items, badge, empty) {
  if (!items.length) return `<div class="maint-ops-empty">${empty}</div>`;
  return items.map(i => `
    <div class="check-item-row">
      <div class="check-item-info"><span class="check-item-name">${escapeHtml(i.name)}</span><span class="check-item-spec">${escapeHtml(i.spec)}</span></div>
      <span class="${badge === 'R' ? 'badge-r' : 'badge-i'}">${badge}</span>
    </div>`).join('');
}

// ───────────────────────── Delivery date (set in the car sheet) ─────────────────────────
/** A notice only while the car sheet has no delivery date; with one, the date is the car sheet's business and nothing shows here. */
function renderBaseline(plan) {
  document.getElementById('maintBaselineCard').hidden = !!plan.baseline.configured;
}

// ───────────────────────── Brand's full table ─────────────────────────
function renderPlanMatrix(plan) {
  const table = document.getElementById('ebroMatrixTable');
  if (!table || !plan) return;
  const { columns: cols, rows, has_labor: hasLabor } = plan.official.matrix;
  const summary = document.getElementById('maintMatrixSummary');
  if (summary && cols.length) summary.textContent = t('Ver la tabla completa de la marca ({p0} a {p1} km)', {p0: fmtKm(cols[0].km), p1: fmtKm(cols[cols.length - 1].km)});
  const laborLegend = document.getElementById('maintMatrixLaborLegend');
  if (laborLegend) laborLegend.hidden = !hasLabor;
  const cls = (c) => (c.is_next ? 'col-active' : (c.is_done ? 'col-done' : ''));
  // headers say what they head and the table says what it is (accessibility audit M6c): scope on every <th>, the operation of each
  // row as its row header, and a caption for screen readers
  let html = `<caption class="visually-hidden">${escapeHtml(t('Plan completo'))}</caption>`;
  html += '<thead><tr><th scope="col" class="u-text-align-left">Meses</th>' + cols.map(c => `<th scope="col" class="${cls(c)}">${c.months}</th>`).join('') + '</tr>';
  html += '<tr><th scope="col" class="u-text-align-left">x 1000 km</th>' + cols.map(c => `<th scope="col" class="${cls(c)}">${c.km / 1000}</th>`).join('') + '</tr></thead><tbody>';
  // the labour row only when the brand gives a labour time (EBRO); the other plans have none
  if (hasLabor) html += '<tr class="matrix-labor-row"><th scope="row" class="col-op-name">Mano de obra (tu modelo)</th>' + cols.map(c => `<td class="${cls(c)}">${String(c.labor_hours).replace(".", ",")} h</td>`).join('') + '</tr>';
  rows.forEach(r => {
    html += `<tr><th scope="row" class="col-op-name">${escapeHtml(r.name)}</th>` + cols.map(c => {
      const op = r.operations[c.km] || '-';
      const cell = op === 'R' ? '<span class="badge-r">R</span>' : (op === 'I' ? '<span class="badge-i">I</span>' : '-');
      return `<td class="${cls(c)}">${cell}</td>`;
    }).join('') + '</tr>';
  });

  table.innerHTML = html + '</tbody>';
}

// ───────────────────────── Log an official service ─────────────────────────
function showRegisterOfficialRevisionModal() {
  const plan = maintenancePlan;
  if (!plan) return;
  const pending = plan.official.matrix.columns.filter(c => !c.is_done);
  if (!pending.length) { showToast('Ya están registradas todas las revisiones del plan.', 'info'); return; }
  const sel = document.getElementById('regRevInterval');
  sel.innerHTML = pending.map(c => `<option value="${c.km}">${escapeHtml(planLabel(c))}</option>`).join('');
  sel.value = plan.official.next ? plan.official.next.km : pending[0].km;
  onRevisionIntervalSelectChange(sel.value);
  document.getElementById('regRevOdo').value = plan.vehicle.odometer ? plan.vehicle.odometer.toFixed(1) : '';
  document.getElementById('regRevDate').value = new Date().toISOString().split('T')[0];
  document.getElementById('regRevCost').value = '';
  document.getElementById('regRevWorkshop').value = officialWorkshop(plan);
  document.getElementById('regRevNotes').value = '';
  const inv = document.getElementById('regRevInvoice');
  if (inv) inv.value = '';
  mountPartsPicker('regRevPartsBox');
  document.getElementById('registerOfficialRevisionModal').classList.add('open');
}

function closeRegisterOfficialRevisionModal() {
  document.getElementById('registerOfficialRevisionModal').classList.remove('open');
}

/** «Taller Oficial Ebro», «Taller Oficial Jaecoo»…: the default workshop of a service, with the brand of the car's plan. */
function officialWorkshop(plan) {
  return 'Taller Oficial ' + ((plan && plan.official && plan.official.brand) || 'Ebro');   // i18n-ok: a name stored as typed
}

function onRevisionIntervalSelectChange(kmVal) {
  const km = parseInt(kmVal, 10);
  const notes = document.getElementById('regRevNotes');
  if (!notes) return;
  const plan = maintenancePlan;
  if (plan && plan.official && plan.official.plan_id && plan.official.plan_id !== 'ebro') {
    // another brand's plan: what that step replaces, from its own table
    const replaced = plan.official.matrix.rows.filter(r => r.operations[km] === 'R').map(r => t(r.name));
    notes.placeholder = replaced.length ? t('Se reemplaza: {p0}.', {p0: replaced.join(', ')}) : '';
    return;
  }
  const hints = {
    15000: 'Aceite 0W-20 y filtro de aceite sustituidos.',
    30000: 'Incluye líquido de frenos y filtro de habitáculo.',
    45000: 'Incluye bujías de encendido y filtro de aire del motor.',
    60000: 'Incluye anticongelante y aceite de transmisión DCT/HCT con su filtro.',
    75000: 'Aceite y filtro de aceite sustituidos.',
    90000: 'Incluye frenos, filtros de habitáculo y de aire y bujías.',
  };
  notes.placeholder = hints[km] || '';
}

async function submitOfficialRevision() {
  if (!currentVin) return;
  const stepKm = parseInt(document.getElementById('regRevInterval').value, 10);
  const odo = parseFloat(document.getElementById('regRevOdo').value);
  const serviceDate = document.getElementById('regRevDate').value;
  const invoice = document.getElementById('regRevInvoice')?.files?.[0];
  try {
    const data = await apiJson('POST', `/api/vehicles/${currentVin}/maintenance/official/complete`, {
      step_km: stepKm,
      odometer: isNaN(odo) ? null : odo,
      cost: parseFloat(document.getElementById('regRevCost').value) || 0.0,
      workshop: document.getElementById('regRevWorkshop').value.trim() || officialWorkshop(maintenancePlan),
      notes: document.getElementById('regRevNotes').value.trim(),
      service_date: serviceDate ? serverDate(serviceDate).toISOString() : null,
      ...collectParts('regRevPartsBox'),
    });
    if (invoice && data.log_id) {
      try { await uploadMaintenanceInvoiceFile(data.log_id, invoice); }
      catch (invErr) { showToast(t('Revisión guardada, pero no se pudo adjuntar la factura: {p0}', {p0: invErr.message}), 'warning', 6000); }
    }
    closeRegisterOfficialRevisionModal();
    showToast('Revisión registrada: el plan pasa a la siguiente', 'success');
    loadMaintenance();
    loadMaintenanceLogs();
  } catch (e) {
    showToast(t('No se pudo registrar: {p0}', {p0: e.message || e}), 'error');
  }
}
