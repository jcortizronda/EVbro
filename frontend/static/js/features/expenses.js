/* EVbro — Expenses (Más → Gastos): what is paid that is not maintenance, charging or fuel: insurance, taxes, garage, tolls, fines…
 * Refuels have their own section (features/refuels.js); the overall balance is in Costes (read only).
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let expensesData = [];
let expenseCategories = [];
let expensesPicker = null;
const expensesPickerOf = () => expensesPicker || (expensesPicker = PeriodPicker.create('exPeriod', { storageKey: 'evbro_period_expenses', presets: ['all', 'year', 'last_year', 'month'], onChange: loadExpenses }));
let expensesCat = 'all';

const exDay = (iso) => serverDate(iso).toLocaleDateString(I18n.locale);
const EXPENSE_NAME_HINTS = {
  insurance: ['Seguro anual', 'Seguro trimestral'], tax: ['Impuesto de circulación (IVTM)'], parking: ['Garaje mensual', 'Parking'],
  tolls: ['Peaje'], fines: ['Multa'], wash: ['Lavado'], accessories: ['Alfombrillas', 'Cable de carga'], other: [],
};

async function loadExpenses() {
  if (!currentVin || !byId('tabExpenses')) return;
  const isNewest = takeTurn('expenses');             // a save or another period loads again: only the newest answer paints
  try {
    const vin = currentVin;
    const [e, c] = await Promise.all([
      apiJson('GET', `/api/vehicles/${vin}/expenses?${expensesPickerOf().query()}`),
      expenseCategories.length ? Promise.resolve(expenseCategories) : apiJson('GET', '/api/expense-categories'),
    ]);
    if (vin !== currentVin || !isNewest()) return;   // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    expensesData = e; expenseCategories = c;
    renderExpenses();
  } catch (err) {
    if (!isNewest()) return;
    console.warn('Could not load the expenses:', err);
    showToast(t('No se pudieron cargar los gastos: {p0}', { p0: readableError(err) }), 'error');      // it looked empty (QA M2)
  }
}

function setExpenseCat(c) { expensesCat = c; renderExpenses(); }

/** Due dates: the insurance renewal from the car sheet and the latest expense of each item with a «next time» (same rule as the server). */
function pendingDue() {
  const out = [];
  const veh = currentVehicle();
  if (veh?.insurance_renewal_date) out.push({ label: 'Renovación del seguro', due: veh.insurance_renewal_date, id: null });
  const latest = {};
  for (const e of expensesData) {
    if (!e.next_due_date) continue;
    const k = `${e.category}:${e.title.trim().toLowerCase()}`;
    if (!latest[k] || e.date > latest[k].date) latest[k] = e;
  }
  for (const e of Object.values(latest)) {
    if (e.category === 'insurance' && veh?.insurance_renewal_date) continue;
    out.push({ label: e.title, due: e.next_due_date, id: e.id });
  }
  return out.sort((a, b) => a.due.localeCompare(b.due));
}

function renderExpenses() {
  // due dates
  const due = pendingDue();
  byId('exDueCard').hidden = !due.length;
  const today = new Date(); today.setHours(0, 0, 0, 0);
  byId('exDueList').innerHTML = due.map((d) => {
    const days = Math.round((new Date(d.due.slice(0, 10)) - today) / 86400000);
    const tone = days < 0 ? 'overdue' : days <= 7 ? 'urgent' : days <= 30 ? 'soon' : 'ok';
    const txt = days < 0 ? t('Venció hace {p0} días', {p0: -days}) : days === 0 ? 'Vence hoy' : t('Faltan {p0} días', {p0: days});
    const tag = d.id ? 'button' : 'div';
    return `<${tag} type="button" class="ex-due-row" data-tone="${tone}" ${d.id ? `onclick="openExpenseModal(${d.id})"` : ''}>
      <div class="ex-row-main"><strong>${escapeHtml(d.label)}</strong><small>${exDay(d.due)}</small></div><span class="ex-due-chip">${txt}</span></${tag}>`;
  }).join('');

  // filters: the server applies the period (shared picker); here only the categories
  byId('exChips').innerHTML = [{ key: 'all', label: 'Todas' }, ...expenseCategories].map((c) =>
    `<button type="button" class="ex-chip ${expensesCat === c.key ? 'is-active' : ''}" aria-pressed="${expensesCat === c.key}" data-on-click="setExpenseCat('${c.key}')">${escapeHtml(c.label)}</button>`).join('');

  const rows = expensesData.filter((e) => expensesCat === 'all' || e.category === expensesCat);
  byId('exTotal').textContent = fmtMoney(rows.reduce((a, e) => a + e.amount, 0));
  byId('exList').innerHTML = rows.length ? rows.map((e) => `
    <button type="button" class="costs-row costs-row-btn" data-on-click="openExpenseModal(${e.id})">
      <div class="costs-row-main"><strong>${escapeHtml(e.title)}</strong><small>${exDay(e.date)} · ${escapeHtml(e.category_label)}${e.next_due_date ? ` · ${t('próxima {p0}', { p0: exDay(e.next_due_date) })}` : ''}</small></div>
      <span class="costs-row-amount">${fmtMoney(e.amount)}</span>
    </button>`).join('') : '<div class="costs-empty">No hay gastos con este filtro. Añade el primero con «Añadir gasto».</div>';

}

// ───────────────────────── Expenses ─────────────────────────
function fillNameHints(cat) {
  byId('exNameList').innerHTML = (EXPENSE_NAME_HINTS[cat] || []).map((n) => `<option value="${escapeHtml(n)}"></option>`).join('');
}

async function openExpenseModal(id) {
  // opened before the list had loaded: the category picker came out empty and saving failed (QA audit B7)
  if (!expenseCategories.length) {
    try { expenseCategories = await apiJson('GET', '/api/expense-categories'); } catch (err) {
      showToast(t('No se pudieron cargar las categorías: {p0}', { p0: readableError(err) }), 'error'); return;
    }
  }
  const e = id ? expensesData.find((x) => x.id === id) : null;
  byId('exId').value = e ? e.id : '';
  byId('expenseTitle').textContent = e ? 'Editar gasto' : 'Añadir gasto';
  byId('exCategory').innerHTML = expenseCategories.map((c) => `<option value="${c.key}">${escapeHtml(c.label)}</option>`).join('');
  byId('exCategory').value = e ? e.category : 'tax';
  byId('exDate').value = (e ? e.date : new Date().toISOString()).slice(0, 10);
  byId('exName').value = e ? e.title : '';
  byId('exAmount').value = e ? e.amount : '';
  byId('exDue').value = e && e.next_due_date ? e.next_due_date.slice(0, 10) : '';
  byId('exNotes').value = e ? e.notes || '' : '';
  byId('exDelete').hidden = !e;
  fillNameHints(byId('exCategory').value);
  byId('expenseModal').classList.add('open');
}
function closeExpenseModal() { byId('expenseModal').classList.remove('open'); }

async function saveExpense() {
  const id = byId('exId').value;
  const amount = parseNum(byId('exAmount').value);
  const title = byId('exName').value.trim();
  if (!title) return fieldError('exName', 'Indica el concepto.');      // under the field (accessibility audit A3b)
  if (amount === null || amount < 0) return fieldError('exAmount', 'Indica el importe.');
  const date = byId('exDate').value;
  const due = byId('exDue').value;
  if (due && date && due <= date) { showToast('La próxima fecha debe ser posterior a la del gasto.', 'warning', 5000); return; }
  // A free one can be real (a renewal at no cost), but more often a slip: asked, not refused (QA audit, rough edges)
  if (amount === 0 && !await confirmDialog(t('El importe es {p0}. ¿Guardar el gasto así?', { p0: fmtMoney(0) }), { title: t('Gasto sin importe'), confirmText: 'Guardar' })) return;
  const body = { category: byId('exCategory').value, title, amount, notes: byId('exNotes').value.trim() || null,
    date: date ? `${date}T12:00:00` : undefined, next_due_date: due ? `${due}T12:00:00` : null };
  try {
    await apiJson(id ? 'PUT' : 'POST', id ? `/api/expenses/${id}` : `/api/vehicles/${currentVin}/expenses`, body);
    closeExpenseModal();
    showToast('Gasto guardado', 'success');
    loadExpenses();
  } catch (e) {
    showToast(t('No se pudo guardar: {p0}', {p0: e.message || e}), 'error', 6000);
  }
}

async function deleteExpense() {
  const id = byId('exId').value;
  if (!id || !await confirmDialog('¿Borrar este gasto?', { confirmText: 'Borrar', danger: true })) return;
  try {
    await apiJson('DELETE', `/api/expenses/${id}`);
    closeExpenseModal();
    loadExpenses();
  } catch (e) {
    showToast(t('No se pudo borrar: {p0}', {p0: e.message || e}), 'error');
  }
}

document.addEventListener('DOMContentLoaded', () => {
  byId('exCategory')?.addEventListener('change', (e) => fillNameHints(e.target.value));
});

registerTab('expenses', () => loadExpenses()); // what its tab loads when shown (core/navigation.js)
