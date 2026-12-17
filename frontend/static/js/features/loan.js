/* EVbro — The car's loan («Financiación»): its terms, its early repayments and its cancellation, in one window (modals/loan.html).
 * Opened from the car sheet («Compra», one line: vpLoanSummary) and from the «Financiación» card of Costes (features/costs.js).
 * The figures come from the server (services/financing.py); only the computed-payment hint of the form is worked out here, with the
 * same formula. Only the car's owner changes anything (security/access.py); any other account only reads.
 * Data: GET/PUT/DELETE /api/vehicles/{vin}/loan, POST /api/vehicles/{vin}/loan/events, DELETE /api/loan-events/{id}, and
 * POST /api/vehicles/{vin}/loan/events/preview for «¿Y si amortizo?» (what a repayment being typed would do; nothing is saved).
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  'use strict';

  let data = null;            // the last answer of the server about the car on screen
  let mode = 'overview';      // overview | terms | repay
  let repayKind = 'partial';
  let owed = null;            // what a cancellation on the form's day would pay: {capital, interest, days} (GET …/loan?at=)
  // «¿Y si amortizo?»: the request the form describes now (its JSON, '' when there is nothing to ask), the last answer and the
  // request it answered, or the server's reason when that repayment would be refused
  const whatIf = { key: '', timer: null, data: null, dataKey: '', issue: '' };

  const isOwner = () => ((currentVehicle() || {}).access_level || 'owner') === 'owner';
  const num = (id) => parseNum(byId(id).value);
  const day = (iso) => (iso ? fmtDate(`${iso}T12:00:00`) : '--');         // a calendar day: noon keeps it whatever the zone
  const todayIso = () => (data && data.today) || new Date().toISOString().slice(0, 10);

  async function fetchLoan(at) {
    const vin = currentVin;
    const answer = await apiJson('GET', `/api/vehicles/${vin}/loan${at ? `?at=${at}` : ''}`);
    if (vin !== currentVin) return null;                                    // another car is on screen by now
    data = answer;
    return answer;
  }

  /** One line about the loan: «481,23 € al mes · 21 de 36 cuotas», «Cancelado el …» or «Sin préstamo». */
  function summaryText(s) {
    if (!s) return t('Sin préstamo');
    if (s.cancelled_on) return t('Cancelado el {p0}', { p0: day(s.cancelled_on) });
    if (s.finished) return t('Préstamo pagado');
    if (s.not_started) return t('{p0} al mes · primera cuota el {p1}', { p0: fmtMoney(s.payment), p1: day(s.first_payment) });
    return t('{p0} al mes · {p1} de {p2} cuotas', { p0: fmtMoney(s.payment), p1: s.payments_made, p2: s.payments_total });
  }

  /** «20 mar»: a calendar day without its year. */
  function shortDay(iso) {
    return new Date(`${iso}T12:00:00`).toLocaleDateString(I18n.locale, { day: 'numeric', month: 'short' }).replace(/\./g, '');
  }

  /** «Intereses del 20 mar al 31 mar (11 días)»: from a signing before the first regular period to its start. */
  function firstPeriodLabel(first) {
    return t('Intereses del {p0} al {p1} ({p2} días)', { p0: shortDay(first.from), p1: shortDay(first.date), p2: first.days });
  }

  function firstPeriodText(first) {
    return `${firstPeriodLabel(first)}: ${fmtMoney(first.interest)}`;
  }

  /** A percentage with the decimals it needs: «1», «0,5», «0,25». */
  function pctText(value) {
    const decimals = Number.isInteger(value) ? 0 : Number.isInteger(value * 10) ? 1 : 2;
    return fmtNum(value, decimals);
  }

  /** What an early repayment was and what it did, in words. */
  function eventText(e) {
    const parts = [];
    if (e.kind === 'cancel') {
      parts.push(t('Cancelación: {p0}', { p0: fmtMoney(e.amount) }));
    } else {
      parts.push(t('Amortización: {p0}', { p0: fmtMoney(e.amount) }));
      if (e.payments_left === 0 && e.payment_after === null) parts.push(t('préstamo pagado'));
      else if (e.reduce === 'payment' && e.payment_after !== null) parts.push(t('cuota de {p0}', { p0: fmtMoney(e.payment_after) }));
      else parts.push(t('quedan {p0} cuotas', { p0: e.payments_left }));
    }
    if (e.accrued > 0) parts.push(t('intereses de {p0} días: {p1}', { p0: e.days, p1: fmtMoney(e.accrued) }));
    if (e.fee_pct !== null && e.fee_pct !== undefined && e.fee_pct > 0) parts.push(t('comisión {p0} % ({p1})', { p0: pctText(e.fee_pct), p1: fmtMoney(e.fee) }));
    else if (e.fee) parts.push(t('comisión {p0}', { p0: fmtMoney(e.fee) }));
    return parts.join(' · ');
  }

  /** The list of early repayments with a delete button for the owner, in `list` (the window's or the Costes card's). */
  function renderEvents(list, events, editable = true) {
    list.replaceChildren();
    if (!events || !events.length) {
      const li = document.createElement('li');
      li.className = 'loan-event-empty';
      li.textContent = list.dataset.empty || '';
      list.appendChild(li);
      return;
    }
    events.forEach((e) => {
      const li = document.createElement('li');
      li.className = 'loan-event';
      const text = document.createElement('span');
      text.className = 'loan-event-text';
      const when = document.createElement('strong');
      when.textContent = day(e.date);
      const what = document.createElement('span');
      what.className = 'loan-event-sub';
      what.textContent = eventText(e);
      text.append(when, what);
      if (e.issue) {
        const issue = document.createElement('span');
        issue.className = 'loan-event-issue';
        issue.textContent = e.issue;
        text.appendChild(issue);
      }
      li.appendChild(text);
      if (editable && isOwner() && e.id) {
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'loan-event-del';
        del.setAttribute('aria-label', t('Borrar la amortización del {p0}', { p0: day(e.date) }));
        del.textContent = '×';
        del.addEventListener('click', () => deleteEvent(e));
        li.appendChild(del);
      }
      list.appendChild(li);
    });
  }

  function setError(text) {
    const box = byId('loanError');
    box.textContent = text || '';
    box.hidden = !text;
  }

  function show(next) {
    mode = next;
    byId('loanOverview').hidden = mode !== 'overview';
    byId('loanTerms').hidden = mode !== 'terms';
    byId('loanRepay').hidden = mode !== 'repay';
    byId('loanClose').hidden = mode !== 'overview';
    setError('');
  }

  function renderOverview() {
    const s = data && data.status;
    byId('loanSummary').textContent = summaryText(s);
    renderEvents(byId('loanEvents'), s ? s.events : []);
    const over = !s || !!s.cancelled_on || s.finished;
    byId('loanRepayBtn').hidden = over;
    byId('loanCancelBtn').hidden = over;
    show('overview');
  }

  function fillTerms() {
    const terms = (data && data.terms) || {};
    const set = (id, value) => { byId(id).value = value ?? ''; };
    set('loanAmount', terms.amount); set('loanRate', terms.rate_pct); set('loanMonths', terms.months); set('loanFirst', terms.first_payment);
    set('loanSigned', terms.signed);
    set('loanPayment', terms.payment); set('loanBalloon', terms.balloon); set('loanLinked', terms.linked_costs);
    const fixedFee = terms.opening_fee_pct === null && terms.opening_fee !== null && terms.opening_fee !== undefined;
    set('loanFee', fixedFee ? terms.opening_fee : terms.opening_fee_pct);                // a percentage unless a fixed amount was kept
    const kind = document.querySelector(`input[name="loanOpeningKind"][value="${fixedFee ? 'eur' : 'pct'}"]`);
    if (kind) kind.checked = true;
    setAuto(terms.payment === null || terms.payment === undefined);         // a stored payment is the person's; none: worked out
    byId('loanRemove').hidden = !data || !data.terms;
    byId('loanTermsBack').textContent = data && data.terms ? t('Volver') : t('Cancelar');
    if (!data || !data.terms) suggestFirst();
    preview();
  }

  /** The payment field: automatic (filled from the other figures, sent as null) or typed by the person (sent as it is). */
  function setAuto(auto) {
    byId('loanPayment').dataset.auto = auto ? '1' : '0';
    byId('loanPaymentAuto').hidden = !auto;
    byId('loanPaymentCalc').hidden = auto;
  }

  /** «Calcular»: the worked-out payment again, automatic from then on. */
  function autoPayment() {
    setAuto(true);
    preview();
  }

  /** The same day `months` later, the 29th–31st becoming the last day of a shorter month (services/financing.add_months). */
  function addMonths(iso, months) {
    const [y, m, d] = iso.split('-').map(Number);
    const total = y * 12 + (m - 1) + months;
    const year = Math.floor(total / 12), month = total % 12;
    const last = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
    return `${year}-${String(month + 1).padStart(2, '0')}-${String(Math.min(d, last)).padStart(2, '0')}`;
  }

  /** With no first payment yet, one month after the signing date (or else after the car's delivery), to be changed if not so. */
  function suggestFirst() {
    if (byId('loanFirst').value) return;
    const delivery = ((currentVehicle() || {}).delivery_date || '').slice(0, 10);
    const from = byId('loanSigned').value || delivery;
    if (from) byId('loanFirst').value = addMonths(from, 1);
  }

  /** The window: the loan with its repayments, or straight to its form when there is none (or to a repayment, `start`). */
  async function open(start) {
    if (!currentVin) return;
    byId('loanModal').classList.add('open');
    setError('');
    try {
      await fetchLoan();
    } catch (e) {
      show('overview');
      setError(t('No se pudo cargar el préstamo: {p0}', { p0: readableError(e) }));
      return;
    }
    if (!data.terms) { if (isOwner()) { fillTerms(); show('terms'); } else renderOverview(); return; }
    renderOverview();
    if (start === 'partial' || start === 'cancel') showRepay(start);
  }

  function close() {
    byId('loanModal').classList.remove('open');
  }

  function back() {
    if (data && data.terms) renderOverview();
    else close();
  }

  function showTerms() {
    fillTerms();
    show('terms');
  }

  /** The payment worked out from the other figures (the formula of services/financing.py: with a final payment, one month of the
   *  term is that payment), written in the payment field while it is automatic. Typing in it makes it the person's. */
  function preview(event) {
    const target = event && event.target;
    if (target && target.id === 'loanPayment') setAuto(false);
    if (target && target.id === 'loanSigned') suggestFirst();
    const field = byId('loanPayment');
    const auto = field.dataset.auto === '1';
    const amount = num('loanAmount'), rate = num('loanRate'), months = num('loanMonths'), balloon = num('loanBalloon') || 0;
    const n = balloon > 0 ? months - 1 : months;
    let payment = null;
    if (amount > 0 && n >= 1 && rate !== null && rate >= 0 && balloon <= amount) {
      const i = rate / 1200;
      payment = i === 0 ? (amount - balloon) / n : (amount - balloon * (1 + i) ** -(n + 1)) * i / (1 - (1 + i) ** -n);
    }
    if (auto) field.value = payment !== null ? payment.toFixed(2) : '';
    const count = n >= 1 ? (balloon > 0 ? t('{p0} cuotas mensuales y la cuota final', { p0: n }) : t('{p0} cuotas mensuales', { p0: n })) : '';
    byId('loanPaymentHint').textContent = auto ? count : [count, t('Escrita a mano: manda sobre el TIN.')].filter(Boolean).join(' · ');
    const fee = num('loanFee');
    byId('loanOpeningHint').textContent = openingIsPct() && fee !== null && amount > 0
      ? t('{p0} % del importe financiado: {p1}', { p0: pctText(fee), p1: fmtMoney(amount * fee / 100) })
      : openingIsPct() ? t('Un porcentaje del importe financiado; o pulsa € para escribir la cifra.') : '';
  }

  const openingIsPct = () => ((document.querySelector('input[name="loanOpeningKind"]:checked') || {}).value || 'pct') === 'pct';

  async function afterChange(answer) {
    data = answer;
    renderSheetRow(answer);
    if (typeof loadCosts === 'function') loadCosts();
  }

  async function saveTerms() {
    const body = {
      amount: num('loanAmount'), rate_pct: num('loanRate'), months: num('loanMonths'), first_payment: byId('loanFirst').value || null,
      signed: byId('loanSigned').value || null,
      // an automatic payment goes as null: the server works it out (no rounding to the cent on the way)
      payment: byId('loanPayment').dataset.auto === '1' ? null : num('loanPayment'),
      balloon: num('loanBalloon'), linked_costs: num('loanLinked'),
      opening_fee: openingIsPct() ? null : num('loanFee'), opening_fee_pct: openingIsPct() ? num('loanFee') : null,
    };
    if (!(body.amount > 0)) return fieldError('loanAmount', t('Escribe el importe financiado.'));
    if (!body.months) return fieldError('loanMonths', t('Escribe el plazo en meses.'));
    if (!body.first_payment) return fieldError('loanFirst', t('Escribe la fecha de la primera cuota.'));
    if (body.rate_pct === null && body.payment === null) return fieldError('loanRate', t('Escribe el TIN o la cuota mensual.'));
    if (body.opening_fee_pct !== null && (body.opening_fee_pct < 0 || body.opening_fee_pct > 10)) return fieldError('loanFee', t('La comisión en porcentaje va de 0 a 10 %.'));
    if (body.signed && body.signed > body.first_payment) return fieldError('loanSigned', t('La fecha de firma no puede ser posterior a la primera cuota.'));
    if (body.balloon !== null && body.balloon > body.amount) return fieldError('loanBalloon', t('La cuota final no puede ser mayor que el importe financiado.'));
    try {
      await afterChange(await apiJson('PUT', `/api/vehicles/${currentVin}/loan`, body));
    } catch (e) {
      setError(readableError(e));
      return;
    }
    showToast(t('Préstamo guardado'), 'success');
    renderOverview();
  }

  async function remove() {
    if (!(await confirmDialog(t('¿Quitar el préstamo y sus amortizaciones? Sus intereses dejarán de contar en Costes.'), { confirmText: t('Quitar'), danger: true }))) return;
    try {
      await afterChange(await apiJson('DELETE', `/api/vehicles/${currentVin}/loan`));
    } catch (e) {
      setError(readableError(e));
      return;
    }
    showToast(t('Préstamo quitado'), 'success');
    close();
  }

  /** The repayment form: «Amortizar» (part of the capital) or «Cancelar el préstamo» (all of it). */
  function showRepay(kind) {
    repayKind = kind === 'cancel' ? 'cancel' : 'partial';
    const cancel = repayKind === 'cancel';
    byId('loanRepayTitle').textContent = cancel ? t('Cancelar el préstamo') : t('Amortizar');
    byId('loanRepayAmountField').hidden = cancel;
    byId('loanPaidField').hidden = !cancel;
    byId('loanReduceField').hidden = cancel;
    byId('loanRepaySave').textContent = cancel ? t('Cancelar el préstamo') : t('Guardar');
    byId('loanRepayDate').value = todayIso();
    byId('loanRepayAmount').value = '';
    byId('loanPaid').value = '';
    byId('loanRepayFee').value = '';
    const pct = document.querySelector('input[name="loanFeeKind"][value="pct"]');
    if (pct) pct.checked = true;                                    // a percentage of what is repaid: the usual form
    owed = null;
    clearTimeout(whatIf.timer);
    Object.assign(whatIf, { key: '', data: null, dataKey: '', issue: '' });
    const term = document.querySelector('input[name="loanReduce"][value="term"]');
    if (term) term.checked = true;
    show('repay');
    owedOn();
  }

  /** What is owed on the chosen day: the capital and, apart, the interest of the days since the previous payment. */
  async function owedOn() {
    const at = byId('loanRepayDate').value;
    owed = null;
    feePreview();
    if (!at) return;
    try {
      const answer = await apiJson('GET', `/api/vehicles/${currentVin}/loan?at=${at}`);
      if (byId('loanRepayDate').value !== at) return;
      owed = answer.owed_at;
    } catch (e) {
      owed = null;
    }
    feePreview();
  }

  const feeIsPct = () => ((document.querySelector('input[name="loanFeeKind"]:checked') || {}).value || 'pct') === 'pct';

  /** The fee in euros as it is typed, and what is owed that day (for a cancellation, the sum of everything it pays). */
  function feeEuros() {
    const value = num('loanRepayFee');
    if (value === null) return 0;
    const pct = feeIsPct();
    if (!pct) return value;
    const base = repayKind === 'cancel' ? (owed ? owed.capital : 0) : (num('loanRepayAmount') || 0);
    return base * value / 100;
  }

  function cancelTotal() {
    if (!owed) return null;
    const paid = num('loanPaid');
    return (paid !== null ? paid : owed.capital + owed.interest) + feeEuros();
  }

  function feePreview() {
    if (mode !== 'repay') return;
    scheduleWhatIf();
    const value = num('loanRepayFee');
    const pct = feeIsPct();
    const fee = feeEuros();
    byId('loanFeeHint').textContent = pct && value !== null
      ? t('{p0} % de lo amortizado: {p1}', { p0: pctText(value), p1: fmtMoney(fee) })
      : pct ? t('Suele ser un porcentaje de lo amortizado (0,5 % o 1 %).') : '';
    const box = byId('loanOwed');
    const at = byId('loanRepayDate').value;
    if (!owed || !at) { box.textContent = ''; return; }
    if (repayKind === 'cancel') {
      box.textContent = t('Capital pendiente {p0} + intereses de {p1} días {p2} + comisión {p3} = {p4}', {
        p0: fmtMoney(owed.capital), p1: owed.days, p2: fmtMoney(owed.interest), p3: fmtMoney(fee), p4: fmtMoney(owed.capital + owed.interest + fee) });
    } else {
      box.textContent = t('Capital pendiente el {p0}: {p1}', { p0: day(at), p1: fmtMoney(owed.capital) });
    }
  }

  /** «¿Y si amortizo?»: asks the server what the repayment being typed would do (300 ms after the last keystroke), or clears it when
   *  the form does not describe one yet. Only the mode changed: the answer already has both ways, it is painted again. */
  function scheduleWhatIf() {
    const at = byId('loanRepayDate').value, amount = num('loanRepayAmount'), fee = num('loanRepayFee');
    const pct = feeIsPct();
    const valid = mode === 'repay' && repayKind === 'partial' && at && amount > 0 && (fee === null || (fee >= 0 && (!pct || fee <= 10)));
    const body = valid ? { date: at, amount, ...(fee === null ? {} : pct ? { fee_pct: fee } : { fee }) } : null;
    const key = body ? JSON.stringify(body) : '';
    if (key !== whatIf.key) {
      whatIf.key = key;
      whatIf.issue = '';
      clearTimeout(whatIf.timer);
      if (body) whatIf.timer = setTimeout(() => fetchWhatIf(body, key), 300);
    }
    renderWhatIf();
  }

  async function fetchWhatIf(body, key) {
    const isNewest = takeTurn('loanWhatIf'), vin = currentVin;
    let answer = null, issue = '';
    try {
      answer = await apiJson('POST', `/api/vehicles/${vin}/loan/events/preview`, body);
    } catch (e) {
      // a repayment that would be refused says why (the server's words); anything else stays quiet: it is only a preview
      const detail = e && e.status === 422 && e.data ? e.data.detail : null;
      issue = typeof detail === 'string' ? detail : '';
    }
    if (!isNewest() || key !== whatIf.key || vin !== currentVin || mode !== 'repay') return;      // an older or forgotten question
    Object.assign(whatIf, { data: answer, dataKey: answer ? key : '', issue });
    renderWhatIf();
  }

  /** One way of the comparison: its name, the interest it saves and what it does to the payments. */
  function whatIfColumn(name, m, chosen, before) {
    const col = document.createElement('div');
    col.className = `loan-whatif-col${chosen ? ' is-chosen' : ''}`;
    if (chosen) col.setAttribute('aria-current', 'true');
    const line = (cls, text) => {
      const el = document.createElement(cls === 'loan-whatif-saved' ? 'strong' : 'span');
      el.className = cls;
      el.textContent = text;
      col.appendChild(el);
    };
    line('loan-whatif-mode', name);
    line('loan-whatif-saved', fmtMoney(m.interest_saved));
    line('loan-whatif-label', t('intereses ahorrados'));
    if (m.paid_off) {
      line('loan-whatif-line', t('Préstamo pagado'));
    } else if (m.mode === 'term') {
      line('loan-whatif-line', m.payments_saved > 0 ? (m.payments_saved === 1 ? t('1 cuota menos') : t('{p0} cuotas menos', { p0: m.payments_saved }))
        : t('Las mismas cuotas'));
      if (m.last_payment) line('loan-whatif-line', t('Última cuota: {p0}', { p0: day(m.last_payment) }));
    } else {
      line('loan-whatif-line', t('Cuota: {p0}', { p0: fmtMoney(m.payment) }));
      if (before !== null && before !== undefined) line('loan-whatif-line', t('antes {p0}', { p0: fmtMoney(before) }));
    }
    return col;
  }

  function renderWhatIf() {
    const box = byId('loanWhatIf'), issueBox = byId('loanWhatIfIssue');
    const p = whatIf.key ? whatIf.data : null;
    issueBox.textContent = whatIf.key ? whatIf.issue : '';
    issueBox.hidden = !(whatIf.key && whatIf.issue);
    box.hidden = !p || !!(whatIf.key && whatIf.issue);
    if (box.hidden) return;
    box.classList.toggle('is-stale', whatIf.dataKey !== whatIf.key);          // the figures of what was typed a moment ago
    const reduce = (document.querySelector('input[name="loanReduce"]:checked') || {}).value || 'term';
    byId('loanWhatIfCols').replaceChildren(
      whatIfColumn(t('Reducir plazo'), { ...p.modes.term, mode: 'term' }, reduce === 'term', p.payment_before),
      whatIfColumn(t('Reducir cuota'), { ...p.modes.payment, mode: 'payment' }, reduce === 'payment', p.payment_before));
    byId('loanRepayTotal').textContent = t('Amortización {p0} + intereses de {p1} días {p2} + comisión {p3} = {p4}', {
      p0: fmtMoney(p.amount), p1: p.days, p2: fmtMoney(p.interest), p3: fmtMoney(p.fee), p4: fmtMoney(p.total) });
  }

  async function saveRepay() {
    const cancel = repayKind === 'cancel';
    const body = { date: byId('loanRepayDate').value || null, kind: repayKind };
    if (!body.date) return fieldError('loanRepayDate', t('Escribe la fecha.'));
    const fee = num('loanRepayFee');
    if (fee !== null) {
      if (feeIsPct()) {
        if (fee < 0 || fee > 10) return fieldError('loanRepayFee', t('La comisión en porcentaje va de 0 a 10 %.'));
        body.fee_pct = fee;
      } else {
        if (fee < 0) return fieldError('loanRepayFee', t('La comisión no puede ser negativa.'));
        body.fee = fee;
      }
    }
    if (cancel) {
      body.amount = num('loanPaid');
      const total = cancelTotal();
      const question = total !== null
        ? t('¿Cancelar el préstamo el {p0}? Pagarás {p1} en total. Desde ese día no habrá más cuotas ni intereses.', { p0: day(body.date), p1: fmtMoney(total) })
        : t('¿Cancelar el préstamo el {p0}? Desde ese día no habrá más cuotas ni intereses.', { p0: day(body.date) });
      if (!(await confirmDialog(question, { confirmText: t('Cancelar el préstamo') }))) return;
    } else {
      body.amount = num('loanRepayAmount');
      if (!(body.amount > 0)) return fieldError('loanRepayAmount', t('Escribe el importe amortizado.'));
      body.reduce = (document.querySelector('input[name="loanReduce"]:checked') || {}).value || 'term';
    }
    try {
      await afterChange(await apiJson('POST', `/api/vehicles/${currentVin}/loan/events`, body));
    } catch (e) {
      setError(readableError(e));
      return;
    }
    showToast(cancel ? t('Préstamo cancelado') : t('Amortización guardada'), 'success');
    renderOverview();
  }

  async function deleteEvent(e) {
    const question = e.kind === 'cancel' ? t('¿Borrar la cancelación del {p0}? El préstamo seguirá como antes.', { p0: day(e.date) })
      : t('¿Borrar la amortización del {p0}?', { p0: day(e.date) });
    if (!(await confirmDialog(question, { confirmText: t('Borrar'), danger: true }))) return;
    try {
      await afterChange(await apiJson('DELETE', `/api/loan-events/${e.id}`));
    } catch (err) {
      showToast(t('No se pudo borrar: {p0}', { p0: readableError(err) }), 'error');
      return;
    }
    if (byId('loanModal').classList.contains('open')) renderOverview();
  }

  /** The sheet's line in «Compra»: the loan in a few words and «Añadir» or «Editar» for the owner. */
  async function renderSheetRow(answer) {
    const line = byId('vpLoanSummary'), btn = byId('vpLoanBtn');
    if (!line || !currentVin) return;
    try {
      const d = answer || await fetchLoan();
      if (!d) return;
      line.textContent = summaryText(d.status);
      btn.textContent = d.terms ? t('Editar') : t('Añadir');
      btn.hidden = !isOwner() && !d.terms;
      if (!isOwner() && d.terms) btn.textContent = t('Ver');
    } catch (e) {
      line.textContent = '--';
    }
  }

  window.Loan = { open, close, back, showTerms, showRepay, preview, autoPayment, saveTerms, remove, saveRepay, owedOn, feePreview, firstPeriodLabel, renderSheetRow, renderEvents, summaryText, isOwner };
})();
