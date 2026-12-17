/* EVbro — Costs (Más → Costes): the balance of everything the car costs. Read only.
 * Adds up purchase, charges, refuels, maintenance, expenses and the loan's interest and fees (api/routes_costs.py computes the totals; here they are only drawn).
 * To add something: expenses in Gastos, refuels in Repostajes, charges in Energía, interventions in Mantenimiento.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let costsPicker = null;
const costsPickerOf = () => costsPicker || (costsPicker = PeriodPicker.create('costsPeriod', { storageKey: 'evbro_period_costs', presets: ['all', 'year', 'last_year', '12m', 'month'], onChange: loadCosts }));
let costsData = null;

const moneyShort = (n) => `${fmtNum(Math.round(n || 0), 0)} €`;
const monthLabel = (ym) => { const [y, m] = ym.split('-'); return new Date(+y, +m - 1, 1).toLocaleDateString(I18n.locale, { month: 'short' }).replace('.', ''); };

async function loadCosts() {
  if (!currentVin || !byId('tabCosts')) return;
  const isNewest = takeTurn('costs');                // another period (or a save elsewhere) loads again: only the newest answer paints
  try {
    const vin = currentVin;
    const data = await apiJson('GET', `/api/vehicles/${vin}/costs?${costsPickerOf().query()}`);
    if (vin !== currentVin || !isNewest()) return;   // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    costsData = data;
    renderCosts();
  } catch (e) {
    if (!isNewest()) return;
    console.warn('Could not load the costs:', e);
    showToast(t('No se pudieron cargar los costes: {p0}', { p0: readableError(e) }), 'error');
  }
}

function renderCosts() {
  const d = costsData;
  if (!d) return;
  const tot = d.totals;   // not `t`: that name is the translation function
  const label = costsPickerOf().isEverything() ? 'Total desde la compra' : t('Total · {p0}', {p0: costsPickerOf().label().toLowerCase()});
  byId('costsHeroLabel').textContent = label;
  byId('costsTotal').textContent = fmtMoney(tot.all);
  byId('costsHeroSub').textContent = tot.purchase ? t('Compra {p0} + uso {p1}', {p0: moneyShort(tot.purchase), p1: moneyShort(tot.running)})
    : carIsElectric() ? 'Cargas, mantenimiento y gastos' : 'Cargas, repostajes, mantenimiento y gastos';
  byId('costsRunning').textContent = fmtMoney(tot.running);
  byId('costsPer100').textContent = d.per_100km !== null ? fmtMoney(d.per_100km) : '--';
  byId('costsKm').textContent = d.km ? `${fmtNum(d.km, 0)} km` : '--';

  const v = d.vehicle;
  byId('costsPurchase').textContent = tot.purchase ? fmtMoney(tot.purchase) : '--';
  byId('costsPurchaseSub').textContent = v.purchase_price ? (v.purchase_date ? t('Entrega: {p0}', {p0: serverDate(v.purchase_date).toLocaleDateString(I18n.locale)}) : '')
    : 'Indícala en la ficha del coche';
  byId('costsCharges').textContent = fmtMoney(tot.charges);
  byId('costsChargesSub').textContent = t('{p0} kWh a la batería', {p0: localNum(d.energy.kwh)});
  byId('costsLossNote').hidden = !(tot.charges > 0 && !v.charge_loss_pct);     // their tariff was applied to the battery's kWh only
  byId('costsRefuels').textContent = fmtMoney(tot.refuels);
  byId('costsRefuelsSub').textContent = `${localNum(d.energy.liters)} L`;
  byId('costsMaint').textContent = fmtMoney(tot.maintenance);
  byId('costsMaintSub').textContent = 'Revisiones, ITV y arreglos';
  byId('costsExpenses').textContent = fmtMoney(tot.expenses);
  byId('costsExpensesSub').textContent = 'Seguro, impuestos, garaje y más';

  const pend = byId('costsPending');
  const parts = [];
  if (d.pending.charges) parts.push(d.pending.charges === 1 ? t('1 carga') : t('{p0} cargas', { p0: d.pending.charges }));
  if (d.pending.refuels) parts.push(d.pending.refuels === 1 ? t('1 repostaje') : t('{p0} repostajes', { p0: d.pending.refuels }));
  pend.hidden = !parts.length;
  if (parts.length) pend.innerHTML = `<strong>${t('{p0} sin precio.', {p0: parts.join(` ${t('y')} `)})}</strong> No cuentan en los totales hasta que los valores (las cargas en Carga, «Editar coste»; los repostajes en Repostajes).`;

  renderCostLoan(d.financing, tot.financing);
  renderCostBars(d.monthly);
  renderCostCategories(d.by_cost || d.by_category, tot.running);   // «Coste por categoría»: all the running cost, not only «Gastos»
  // `d.recent` (the last movements) is no longer drawn here: they are in Cronología, where the page links to
}

/** The car's loan as of today (services/financing.py): how much capital is repaid, the whole loan in one bar (capital and interest,
 *  paid and pending, and what a repayment saved), «Pagado» / «Pendiente», the saving, and the rest in «Ver detalle». The period only
 *  changes «Contado en …»: interest and fees that fell due inside it. Without a loan, nothing: a loan is added from the car sheet.
 *  Every change goes through the loan's window (features/loan.js), the same one as the sheet's. */
function renderCostLoan(loan, counted) {
  const card = byId('costsLoanCard');
  const owner = !window.Loan || Loan.isOwner();
  card.hidden = !loan;
  byId('costsLegendLoan').hidden = !loan;
  if (!loan) return;
  const day = (iso) => (iso ? fmtDate(`${iso}T12:00:00`) : '--');      // a calendar day: noon keeps it whatever the zone
  const over = !!loan.cancelled_on || loan.finished;
  const last = loan.balloon_date || loan.last_payment;
  byId('costsLoanSub').textContent = loan.cancelled_on ? t('Cancelado el {p0}', {p0: day(loan.cancelled_on)})
    : loan.finished ? t('Pagado del todo')
    : loan.not_started ? t('{p0} al mes · primera cuota el {p1}', {p0: fmtMoney(loan.payment), p1: day(loan.first_payment)})
    : t('{p0} al mes · {p1} de {p2} cuotas · última el {p3}', {p0: fmtMoney(loan.payment), p1: loan.payments_made, p2: loan.payments_total, p3: day(last)});

  // the figures of the bar: what of the capital and of the interest is paid, what is pending, and the interest saved
  const capitalPaid = Math.max(0, loan.amount - loan.pending_capital);
  const interestPending = Math.max(0, loan.interest_total - loan.interest_paid);
  const saved = Math.max(0, loan.interest_saved || 0);
  byId('costsLoanPct').textContent = t('{p0} % pagado', {p0: Math.round(loan.amount ? capitalPaid / loan.amount * 100 : 0)});
  byId('costsLoanPctSub').textContent = t('{p0} de {p1} de capital', {p0: fmtMoney(capitalPaid), p1: fmtMoney(loan.amount)});
  byId('costsLoanTotal').textContent = t('El préstamo: {p0} + {p1} de intereses', {p0: fmtMoney(loan.amount), p1: fmtMoney(loan.interest_total)});
  const whole = loan.amount + loan.interest_total + saved;
  const parts = [['loan-cap', capitalPaid], ['loan-int', loan.interest_paid], ['loan-cap-pend', loan.pending_capital], ['loan-int-pend', interestPending], ['loan-saved', saved]];
  const bar = byId('costsLoanBar');
  bar.innerHTML = parts.filter(([, value]) => value > 0)
    .map(([cls, value]) => `<i class="${cls}" data-css="width:${whole ? (value / whole) * 100 : 0}%"></i>`).join('');
  applyDataStyles(bar);
  bar.setAttribute('aria-label', [t('Capital pagado: {p0}', {p0: fmtMoney(capitalPaid)}), t('intereses pagados: {p0}', {p0: fmtMoney(loan.interest_paid)}),
    t('capital pendiente: {p0}', {p0: fmtMoney(loan.pending_capital)}), t('intereses pendientes: {p0}', {p0: fmtMoney(interestPending)})]
    .concat(saved > 0 ? [t('intereses ahorrados: {p0}', {p0: fmtMoney(saved)})] : []).join(', '));
  byId('costsLoanLegendSaved').hidden = !(saved > 0);

  byId('costsLoanPaid').textContent = fmtMoney(loan.paid_to_date);
  byId('costsLoanPaidSub').textContent = t('{p0} de intereses', {p0: fmtMoney(loan.interest_paid)});
  byId('costsLoanPending').textContent = fmtMoney(loan.pending_capital);
  byId('costsLoanPendingSub').textContent = loan.balloon && !over
    ? t('+ {p0} de intereses (con la cuota final)', {p0: fmtMoney(interestPending)}) : t('+ {p0} de intereses', {p0: fmtMoney(interestPending)});

  byId('costsLoanSaved').hidden = !(saved > 0);
  if (saved > 0) {
    byId('costsLoanSavedValue').textContent = t('{p0} ahorrados', {p0: fmtMoney(saved)});
    byId('costsLoanSavedSub').textContent = loan.payments_saved > 0
      ? t('en intereses gracias a la amortización · {p0} cuotas menos que el contrato', {p0: loan.payments_saved})
      : t('en intereses gracias a la amortización');
  }

  // «Ver detalle»: a <details> of the page, so it stays as the person left it while the page lives
  const rows = [];
  if (loan.tin_pct !== null && loan.tin_pct !== undefined) rows.push([loan.tin_from_payment ? t('TIN (según la cuota)') : t('TIN'), `${fmtNum(loan.tin_pct, 2)} %`]);
  if (loan.apr_pct !== null) rows.push([t('TAE aproximada'), `${fmtNum(loan.apr_pct, 2)} %`]);
  rows.push([t('Coste de la financiación'), fmtMoney(loan.cost_total)]);
  rows.push([costsPickerOf().isEverything() ? t('Contado en el gasto de uso') : t('Contado en este periodo'), fmtMoney(counted)]);
  rows.push([t('Intereses totales'), fmtMoney(loan.interest_total)]);
  if (loan.balloon && !loan.cancelled_on) rows.push([t('Cuota final'), `${fmtMoney(loan.balloon)} · ${day(loan.balloon_date)}`]);
  byId('costsLoanRows').innerHTML = rows.map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`).join('');
  const events = loan.events || [];
  byId('costsLoanEventsTitle').hidden = !events.length;
  byId('costsLoanEvents').hidden = !events.length;
  if (window.Loan) Loan.renderEvents(byId('costsLoanEvents'), events, false);     // changed only in the loan's window («Editar»)
  byId('costsLoanActions').hidden = !owner;
  byId('costsLoanRepay').hidden = over;
}

function renderCostCategories(cats, total) {
  const box = byId('costsByCat');
  if (!cats || !cats.length) { box.innerHTML = '<div class="costs-empty">Sin costes en este periodo.</div>'; return; }
  box.innerHTML = cats.map((c) => `
    <div class="costs-cat">
      <div class="costs-cat-head"><span>${escapeHtml(c.label)}</span><strong>${fmtMoney(c.amount)}</strong></div>
      <div class="costs-cat-track"><i data-css="width:${total ? Math.max(3, (c.amount / total) * 100) : 0}%"></i></div>
    </div>`).join('');
  applyDataStyles(box);
}

/** The stacked segments of a month, top first (the stack is a column that fills from the bottom). The top-most segment with a height
 *  gets `is-top`, its own rounded top: the stack's rounding is only seen by the tallest column. */
function costBarSegments(m, h) {
  const parts = [['c-loan', m.financing || 0], ['c-exp', m.expenses], ['c-maint', m.maintenance], ['c-refuels', m.refuels], ['c-charges', m.charges]];
  const top = parts.findIndex(([, value]) => value > 0);
  return parts.map(([cls, value], i) => `<i class="${cls}${i === top ? ' is-top' : ''}" data-css="height:${h(value)}"></i>`).join('');
}

function renderCostBars(months) {
  const box = byId('costsBars');
  if (!months.length) { box.innerHTML = '<div class="costs-empty">Sin gastos registrados en este periodo.</div>'; renderCostBarsData([]); return; }
  const sum = (m) => m.charges + m.refuels + m.maintenance + m.expenses + (m.financing || 0);
  const max = Math.max(...months.map(sum), 1);
  box.innerHTML = months.map((m) => {
    const h = (v) => `${(v / max) * 100}%`;
    return `<div class="costs-bar" title="${monthLabel(m.month)} ${m.month.slice(0, 4)}: ${fmtMoney(sum(m))}">
      <span class="costs-bar-total">${moneyShort(sum(m))}</span>
      <div class="costs-bar-stack">
        ${costBarSegments(m, h)}
      </div>
      <span class="costs-bar-label">${monthLabel(m.month)}</span></div>`;
  }).join('');
  applyDataStyles(box);
  renderCostBarsData(months);
}

/** «Ver los datos» under «Coste por mes»: each month's figures as a table, like the charts of Estadísticas (features/stats.js
 *  dataTable): for a screen reader, and for whoever wants the exact number on a phone. The fold keeps its open state. Repostajes
 *  only with a car that has a tank; Financiación only when a month has some. */
function renderCostBarsData(months) {
  const box = byId('costsBarsData');
  if (!box) return;
  box.hidden = !months.length;
  if (!months.length) { box.replaceChildren(); return; }
  const petrol = !(typeof carIsElectric === 'function' && carIsElectric());
  const loan = months.some((m) => m.financing);
  const cols = [[t('Cargas'), (m) => m.charges], ...(petrol ? [[t('Repostajes'), (m) => m.refuels]] : []),
    [t('Mantenimiento'), (m) => m.maintenance], [t('Gastos'), (m) => m.expenses], ...(loan ? [[t('Financiación'), (m) => m.financing || 0]] : [])];
  const total = (m) => m.charges + m.refuels + m.maintenance + m.expenses + (m.financing || 0);
  const th = (x) => `<th scope="col">${escapeHtml(x)}</th>`;
  const rows = months.map((m) => `<tr><th scope="row">${escapeHtml(`${monthLabel(m.month)} ${m.month.slice(0, 4)}`)}</th>${
    cols.map(([, f]) => `<td>${escapeHtml(fmtMoney(f(m)))}</td>`).join('')}<td>${escapeHtml(fmtMoney(total(m)))}</td></tr>`).join('');
  box.innerHTML = `<summary>${escapeHtml(t('Ver los datos'))}</summary><div class="st-data-scroll"><table>
    <thead><tr>${th(t('Mes'))}${cols.map(([name]) => th(name)).join('')}${th(t('Total'))}</tr></thead><tbody>${rows}</tbody></table></div>`;
}

registerTab('costs', () => loadCosts()); // what its tab loads when shown (core/navigation.js)
