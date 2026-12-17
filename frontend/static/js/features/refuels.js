/* EVbro — Refuels (Más → Repostajes): real fuel consumption between fill-ups, cost per 100 km, price per litre,
 * km between refuels, monthly totals and the list of refuels (detected or manual) with its form.
 * The overall money balance stays in Costes; here only fuel.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let refuelsData = [];
let refuelsPicker = null;
const refuelsPickerOf = () => refuelsPicker || (refuelsPicker = PeriodPicker.create('refuelsPeriod', { storageKey: 'evbro_period_refuels', presets: ['all', 'year', 'last_year', '12m', 'month'], onChange: loadRefuels }));

const rfDay = (iso) => serverDate(iso).toLocaleDateString(I18n.locale);

async function loadRefuels() {
  if (!currentVin || !byId('tabRefuels')) return;
  if (window.FuelStations) FuelStations.load();          // the stations around the car, at the top of the page (features/fuel-stations.js)
  const isNewest = takeTurn('refuels');              // a save or another period loads again: only the newest answer paints
  try {
    const vin = currentVin;
    const data = await apiJson('GET', `/api/vehicles/${vin}/refuels/summary?${refuelsPickerOf().query()}`);
    if (vin !== currentVin || !isNewest()) return;   // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    refuelsData = data.refuels;
    fillStationList(data.stations || []);
    renderRefuels(data);
  } catch (err) {
    if (!isNewest()) return;
    console.warn('Could not load the refuels:', err);
    showToast(t('No se pudieron cargar los repostajes: {p0}', { p0: readableError(err) }), 'error');
  }
}

// The stations already used, most used first: the «Gasolinera» field suggests them as you type
function fillStationList(stations) {
  const list = byId('rfStationList');
  if (!list) return;
  list.replaceChildren(...stations.map((s) => Object.assign(document.createElement('option'), { value: s.name })));
}

function renderRefuels(d) {
  const real = d.l_per_100km !== null;
  const cons = real ? d.l_per_100km : d.gauge_l_per_100km;
  byId('rfHeroValue').textContent = cons === null ? '--' : `${fmtNum(cons)} l/100 km`;
  const everything = refuelsPickerOf().isEverything();
  // combined: the litres over all the km, electric and with petrol (the per-engine-km figure went away on 05-12-2026)
  byId('rfHeroLabel').textContent = t('Consumo Combustible Combinado · {p0}', {p0: everything ? t('desde el principio') : refuelsPickerOf().label().toLowerCase()});
  // with a period, every figure is of the refuels inside it: a stretch that began before it does not count (services/refuel_stats.py)
  byId('rfHeroSub').textContent = real
    ? (d.l_per_100km_segments === 1
      ? t('Litros echados ÷ todos los km, en eléctrico y con gasolina. Medido en 1 tramo entre dos llenados completos.')
      : t('Litros echados ÷ todos los km, en eléctrico y con gasolina. Medido en {p0} tramos entre llenados completos.', {p0: d.l_per_100km_segments}))
    : cons !== null
      ? t('Estimado por lo que bajó el indicador del depósito. Marca «Depósito lleno» en tus repostajes para medirlo con los litros reales.')
      : everything
        ? t('Hacen falta dos repostajes con el depósito lleno y el cuentakilómetros para medir el consumo real.')
        : t('Hacen falta dos llenados completos dentro de este periodo, con el cuentakilómetros, para medir el consumo.');
  // Consumo HEV: the same litres over the km with the engine running (total km less the EV odometer's), where the counters are known
  const hev = byId('rfHeroHev');
  if (hev) {
    hev.hidden = !real || d.l_per_100km_hev === null || d.l_per_100km_hev === undefined;
    hev.textContent = hev.hidden ? '' : t('Consumo HEV (con el motor en marcha): {p0} l/100 km', { p0: fmtNum(d.l_per_100km_hev) });
  }
  byId('rfCostPer100').textContent = d.fuel_cost_per_100km === null ? '--' : fmtMoney(d.fuel_cost_per_100km);
  byId('rfPriceLiter').textContent = d.avg_price_per_liter === null ? '--' : `${fmtNum(d.avg_price_per_liter, 3)} €/l`;
  const days = d.avg_days_between_refuels;          // average of the gaps between one refuel and the next (it replaced the full-tank range)
  byId('rfDaysBetween').textContent = days === null ? '--' : t('{p0} días', {p0: fmtNum(days, days < 10 ? 1 : 0)});
  byId('rfKmBetween').textContent = d.avg_km_between_refuels === null ? '--' : `${fmtNum(d.avg_km_between_refuels, 0)} km`;
  byId('rfTotalLiters').textContent = `${fmtNum(d.total_liters)} l`;
  byId('rfTotalCost').textContent = fmtMoney(d.total_cost);
  byId('rfCount').textContent = (d.count === 1 ? t('1 repostaje') : t('{p0} repostajes', { p0: d.count })) + (d.unpriced ? ` · ${t('{p0} sin precio', { p0: d.unpriced })}` : '');
  const fold = byId('rfFoldCount');                       // the heading of the folded list says how many there are
  if (fold) fold.textContent = !d.count ? t('Todavía no hay repostajes') : (d.count === 1 ? t('1 repostaje') : t('{p0} repostajes', { p0: d.count }));
  renderRefuelBars(d.months);
  renderRefuelList();
}

function renderRefuelBars(months) {
  const box = byId('rfBars');
  const data = (months || []).slice(0, 12).reverse();
  if (!data.length) { box.innerHTML = '<div class="costs-empty">Sin repostajes en este periodo.</div>'; return; }
  const max = Math.max(...data.map((m) => m.liters), 1);
  box.innerHTML = data.map((m) => {
    const [y, mo] = m.month.split('-');
    const label = new Date(Number(y), Number(mo) - 1, 1).toLocaleDateString(I18n.locale, { month: 'short' });
    return `<div class="costs-bar" title="${m.month}: ${fmtNum(m.liters)} l · ${fmtMoney(m.cost)}">
      <span class="costs-bar-total">${fmtNum(m.liters, 0)} l</span>
      <div class="costs-bar-stack rf-bar-stack"><i class="c-refuels" data-css="height:${Math.round(m.liters / max * 100)}%"></i></div>
      <span class="costs-bar-label">${label}</span></div>`;
  }).join('');
  applyDataStyles(box);
}

function renderRefuelList() {
  const box = byId('rfList');
  if (!refuelsData.length) { box.innerHTML = '<div class="costs-empty">Todavía no hay repostajes. Se detectan solos cuando sube el depósito, o puedes añadir uno.</div>'; return; }
  box.innerHTML = refuelsData.map((r) => {
    const meta = [];
    if (r.km_since_previous) meta.push(t('{p0} km desde el anterior', {p0: fmtNum(r.km_since_previous, 0)}));
    if (r.l_per_100km !== null && r.l_per_100km !== undefined) meta.push(`<strong class="rf-cons">${fmtNum(r.l_per_100km)} l/100 km</strong>`);
    if (r.l_per_100km_hev !== null && r.l_per_100km_hev !== undefined) meta.push(t('{p0} l/100 km HEV', { p0: fmtNum(r.l_per_100km_hev) }));
    if (r.price_per_liter) meta.push(`${fmtNum(r.price_per_liter, 3)} €/l`);
    const where = escapeHtml(r.station || r.address || (r.detected ? 'Detectado por el coche' : 'Añadido a mano'));
    return `
    <button type="button" class="costs-row costs-row-btn rf-row" data-on-click="openRefuelModal(${r.id})">
      <div class="costs-row-main">
        <strong>${rfDay(r.timestamp)} · ${fmtNum(r.liters, 2)} l${r.liters_estimated ? ' <span class="rf-tag">Estimados</span>' : ''}${r.full_tank ? ' <span class="rf-tag rf-tag-full">Lleno</span>' : ''}</strong>
        <small>${where}${meta.length ? ' · ' + meta.join(' · ') : ''}</small>
      </div>
      <span class="costs-row-amount ${r.needs_price ? 'is-pending' : ''}">${r.needs_price ? 'Añadir precio' : fmtMoney(r.total_cost)}</span>
    </button>`;
  }).join('');
}

// ───────────────────────── Form ─────────────────────────
// Litres, price per litre and total paid: any two give the third (as in «Añadir carga», features/charge-manual.js). `rfTyped` keeps
// the ones the person wrote, the most recent first; the third one is worked out and shown as such. Only the typed ones are sent.
const RF_TRIO = { liters: 'rfLiters', price: 'rfPrice', total: 'rfTotal' };
let rfTyped = [];
const rfNumOf = (id) => parseNum(byId(id).value);
const rfError = (text) => { const box = byId('rfError'); box.textContent = text || ''; box.hidden = !text; };

function rfEdited(key) {
  rfError('');
  rfTyped = rfTyped.filter((k) => k !== key);
  if (byId(RF_TRIO[key]).value.trim() !== '') rfTyped.unshift(key);
  rfRecompute();
}

function rfRecompute() {
  const [a, b] = rfTyped;
  const third = a && b ? Object.keys(RF_TRIO).find((k) => k !== a && k !== b) : null;
  Object.entries(RF_TRIO).forEach(([k, id]) => {
    const input = byId(id);
    const auto = k === third;
    if (!auto && !rfTyped.includes(k) && input.classList.contains('is-auto')) input.value = '';
    input.classList.toggle('is-auto', auto);
  });
  if (!third) return;
  const liters = rfNumOf('rfLiters'), price = rfNumOf('rfPrice'), total = rfNumOf('rfTotal');
  const round = (v, d) => String(Math.round(v * 10 ** d) / 10 ** d);
  let value = null;
  if (third === 'total' && liters !== null && price !== null) value = round(liters * price, 2);
  if (third === 'price' && liters && total !== null) value = round(total / liters, 3);
  if (third === 'liters' && price && total !== null) value = round(total / price, 2);
  byId(RF_TRIO[third]).value = value === null ? '' : value;
}

const rfPad = (n) => String(n).padStart(2, '0');
const rfLocalDay = (d) => `${d.getFullYear()}-${rfPad(d.getMonth() + 1)}-${rfPad(d.getDate())}`;

function openRefuelModal(id) {
  const r = id ? refuelsData.find((x) => x.id === id) : null;
  byId('rfId').value = r ? r.id : '';
  byId('refuelTitle').textContent = r ? t('Editar repostaje') : t('Añadir repostaje');
  const when = r ? serverDate(r.timestamp) : new Date();
  byId('rfDate').value = rfLocalDay(when);
  byId('rfDate').max = rfLocalDay(new Date());
  // a refuel added without an hour is kept at midday (local, or UTC for the old ones): the field stays empty for it
  const noHour = r && !r.detected && ((when.getHours() === 12 && when.getMinutes() === 0) || /T12:00:00$/.test(r.timestamp));
  byId('rfHour').value = r && !noHour ? `${rfPad(when.getHours())}:${rfPad(when.getMinutes())}` : '';
  // what the refuel has comes back as typed: the litres and the total (the price follows), or the litres alone
  byId('rfLiters').value = r && r.liters !== null && r.liters !== undefined ? r.liters : '';
  byId('rfTotal').value = r && r.total_cost !== null && r.total_cost !== undefined ? r.total_cost : '';
  byId('rfPrice').value = '';
  rfTyped = ['total', 'liters'].filter((k) => byId(RF_TRIO[k]).value !== '');
  byId('rfOdometer').value = r && r.odometer ? Math.round(r.odometer) : '';
  byId('rfFull').checked = r ? !!r.full_tank : true;
  // A refuel without a name at the spot of an earlier one gets that station's name (the hint says so)
  const suggested = r && !r.station && r.station_suggestion;
  byId('rfStation').value = r ? r.station || suggested || '' : '';
  byId('rfStationHint').hidden = !suggested;
  byId('rfNotes').value = r ? r.notes || '' : '';
  rfRecompute();
  byId('rfDelete').hidden = !r;
  rfError('');
  const note = byId('rfEstimateNote');
  note.hidden = !(r && r.liters_estimated);
  if (r && r.liters_estimated) note.textContent = t('El depósito pasó del {p0} % al {p1} %: los litros son una estimación. Pon los del ticket para que el precio por litro y el consumo sean exactos.', {p0: Math.round(r.fuel_before_pct), p1: Math.round(r.fuel_after_pct)});
  byId('refuelModal').classList.add('open');
  byId('refuelModal').querySelector('.modal-card').scrollTop = 0;
}
function closeRefuelModal() { byId('refuelModal').classList.remove('open'); }

async function saveRefuel() {
  const id = byId('rfId').value;
  const sent = (k) => (rfTyped.includes(k) ? rfNumOf(RF_TRIO[k]) : null);      // the worked-out one is the server's to work out
  const liters = sent('liters'), price = sent('price'), total = sent('total');
  if (!id && !liters && !(price && total !== null)) {
    return fieldError('rfLiters', t('Indica los litros, o el total y el precio por litro.'));      // under the field (accessibility audit A3b)
  }
  if (!byId('rfDate').value) return fieldError('rfDate', t('Indica la fecha.'));
  const body = { station: byId('rfStation').value.trim(), notes: byId('rfNotes').value.trim() || null, full_tank: byId('rfFull').checked };
  if (liters) body.liters = liters;
  if (price !== null) body.price_per_liter = price;
  if (total !== null) body.total_cost = total;
  if (rfNumOf('rfOdometer') !== null) body.odometer = rfNumOf('rfOdometer');
  // the local day and hour (midday when there is none), sent as UTC
  const [y, m, d] = byId('rfDate').value.split('-').map(Number);
  const [hh, mm] = byId('rfHour').value ? byId('rfHour').value.split(':').map(Number) : [12, 0];
  body.timestamp = new Date(y, m - 1, d, hh, mm).toISOString();
  const btn = byId('rfSave');
  btn.disabled = true;
  try {
    await apiJson(id ? 'PUT' : 'POST', id ? `/api/refuels/${id}` : `/api/vehicles/${currentVin}/refuels`, body);
    closeRefuelModal();
    showToast(t('Repostaje guardado'), 'success');
    loadRefuels();
  } catch (e) {
    rfError(t('No se pudo guardar: {p0}', {p0: e.message || e}));
  } finally {
    btn.disabled = false;
  }
}

async function deleteRefuel() {
  const id = byId('rfId').value;
  if (!id || !await confirmDialog(t('¿Borrar este repostaje?'), { confirmText: t('Borrar'), danger: true })) return;
  const res = await fetch(`/api/refuels/${id}`, { method: 'DELETE' });
  if (res.ok) { closeRefuelModal(); showToast(t('Repostaje borrado'), 'success'); loadRefuels(); }
}

// ───────────────────────── From a spreadsheet ─────────────────────────
// The same three steps as «Importar cargas» (features/charge-manual.js); server side: services/refuel_import.py.
// Importing a spreadsheet of refuels: features/data-import.js (DataImport.open('refuels')), shared with the charges.

document.addEventListener('DOMContentLoaded', () => {
  if (!byId('refuelModal')) return;
  Object.entries(RF_TRIO).forEach(([key, id]) => byId(id).addEventListener('input', () => rfEdited(key)));
});

registerTab('refuels', () => loadRefuels()); // what its tab loads when shown (core/navigation.js)
