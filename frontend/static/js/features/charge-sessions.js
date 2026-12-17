/* EVbro — Energía: charging sessions (history and charts), charts, mini map and PVPC banner.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let chargesPage = { offset: 0, months: {}, lastMonth: null, gen: 0 };


const CHARGE_MODE_LABEL = { pvpc: 'PVPC', pvpc_estimated: 'PVPC estimado', time_of_use: '2.0TD', manual: 'Manual', free: 'Gratis' };

let chargesPicker = null;
const chargesPickerOf = () => chargesPicker || (chargesPicker = PeriodPicker.create('chgPeriod', { storageKey: 'evbro_period_charges', presets: ['all', 'month', 'last_month', 'year', '12m'], onChange: loadCharges }));

/** Reloads the charge history from the first page; the heading of its fold adds up every charge (server side), the list follows the period picker. */
async function loadCharges() {
  if (!currentVin) return;
  const list = document.getElementById('chargesList');
  const open = historyReloadStart(list, `${currentVin}|${chargesPickerOf().query()}`, '<p class="hist-empty">Cargando cargas…</p>');
  historyMore(document.getElementById('chargesMore'), false);
  chargesPage = { offset: 0, months: {}, lastMonth: null, gen: chargesPage.gen + 1, open };
  const gen = chargesPage.gen;
  const vin = currentVin;
  try {
    const sum = await apiJson('GET', `/api/vehicles/${vin}/charges/summary`);
    if (gen !== chargesPage.gen) return;                  // a newer load (or another car) took over
    // the totals of every charge, in the heading of the fold (seen while it is closed too)
    const totals = { p0: sum.count, p1: historyNum(sum.kwh_added), p2: historyNum(sum.cost, 2) };
    document.getElementById('chargesTotals').textContent = !sum.count ? t('Todavía no hay cargas')
      : (sum.count === 1 ? t('1 carga · {p1} kWh · {p2} €', totals) : t('{p0} cargas · {p1} kWh · {p2} €', totals));
    (sum.months || []).forEach((m) => { chargesPage.months[m.month] = m; });
    if (!sum.count) { list.removeAttribute('aria-busy'); list.innerHTML = '<p class="hist-empty">Todavía no hay cargas.</p>'; return; }
  } catch (err) {
    list.removeAttribute('aria-busy');
    list.innerHTML = `<p class="hist-empty is-error">${t('No se pudieron leer las cargas: {p0}', {p0: escapeHtml(readableError(err))})}</p>`;
    return;
  }
  await fetchChargesPage(true);
}

async function loadMoreCharges() {
  const btn = document.getElementById('chargesMore');
  if (btn) btn.disabled = true;
  await fetchChargesPage(false);
}

async function fetchChargesPage(first) {
  const list = document.getElementById('chargesList');
  const vin = currentVin;
  const gen = chargesPage.gen;
  try {
    // One extra row tells whether there is another page
    const rows = await apiJson('GET', `/api/vehicles/${vin}/charges?limit=${HISTORY_PAGE_SIZE + 1}&offset=${chargesPage.offset}&${chargesPickerOf().query()}`);
    if (gen !== chargesPage.gen) return;
    const charges = rows.slice(0, HISTORY_PAGE_SIZE);
    if (first) list.innerHTML = '';
    charges.forEach((c) => {
      historyMaybeMonth(list, chargesPage, c.start_time, (key) => {
        const m = chargesPage.months[key];
        if (!m) return '';
        const cost = m.cost ? ` · ${fmtMoney(m.cost)}` : '';
        return `${m.count === 1 ? t('1 carga') : t('{p0} cargas', { p0: m.count })} · ${historyNum(m.kwh_added)} kWh${cost}`;
      });
      list.appendChild(chargeRow(c));
    });
    chargesPage.offset += charges.length;
    if (first) historyReloadEnd(list, chargesPage.open);
    historyMore(document.getElementById('chargesMore'), rows.length > HISTORY_PAGE_SIZE);
  } catch (err) {
    list.removeAttribute('aria-busy');
    if (first) list.innerHTML = `<p class="hist-empty is-error">${t('No se pudieron leer las cargas: {p0}', {p0: escapeHtml(readableError(err))})}</p>`;
    else showToast('No se pudieron cargar más cargas.', 'error');
    historyMore(document.getElementById('chargesMore'), !first);
  }
}

function chargeRow(c) {
  const pct = (v) => (v === null || v === undefined ? null : Math.round(v));
  const start = pct(c.start_battery_pct);
  const end = pct(c.end_battery_pct);
  // a charge written down by the user has no start and end, only what was gained (if it was said)
  const added = c.manual ? pct(c.battery_gain_pct) : (start !== null && end !== null ? end - start : null);
  const cost = c.charge_cost !== null && c.charge_cost !== undefined ? c.charge_cost : null;
  // a PVPC charge priced with the fallback (its day's prices were missing) carries «≈» until it is priced again (calculations audit E2)
  const costText = c.cost_mode === 'free' ? 'Gratis' : (cost ? `${c.cost_mode === 'pvpc_estimated' ? '≈ ' : ''}${fmtMoney(cost)}` : '');
  const figs = [added !== null ? `+${added} %` : '', costText].filter(Boolean).join(' · ') || (c.manual ? '' : historyDuration(c.duration_seconds));

  const dc = c.charge_type === 'dc';                       // AC unless the car (or the user) said DC
  const head = {
    when: escapeHtml(c.date_unknown ? t('Sin fecha · antes de EVbro') : (c.manual ? historyWhen(c.start_time).split(' · ')[0] : historyWhen(c.start_time))),
    place: `${c.manual ? `<span class="hist-tag is-manual">${t('Manual')}</span>` : ''}<span class="hist-tag ${dc ? 'is-dc' : 'is-ac'}">${dc ? 'DC' : 'AC'}</span>${escapeHtml(c.address || (c.manual ? t('Sin lugar') : 'Ubicación de carga'))}`,
    // a manual charge shows the charger's kWh when it has them; only the battery estimate (from the %) carries «≈»
    big: c.manual && !c.kwh_used ? `≈ +${escapeHtml(historyNum(c.kwh_added))} kWh` : `+${escapeHtml(historyNum(c.manual ? c.kwh_used : c.kwh_added))} kWh`,
    small: escapeHtml(figs),
  };

  // charger side (kWh of the charger, and the battery estimated from the % when given) or battery side (only the %)
  const batteryEstimate = c.manual && c.kwh_added && (!c.kwh_used || Math.abs(c.kwh_added - c.kwh_used) > 0.005);
  // only with 10 points or more: one point either way on 2 points is 31-94 % (calculations audit A14)
  const efficiency = batteryEstimate && c.kwh_used && (c.battery_gain_pct === null || c.battery_gain_pct === undefined || c.battery_gain_pct >= 10)
    ? Math.round(c.kwh_added / c.kwh_used * 100) : null;
  const facts = c.manual ? historyFacts([
    ['Añadida', t('A mano')],
    ['Del cargador', c.kwh_used ? `${historyNum(c.kwh_used)} kWh` : null],
    ['Batería', added !== null ? `+${added} %` : null],
    ['A la batería', batteryEstimate ? t('≈ {p0} kWh (estimada por el %)', {p0: historyNum(c.kwh_added)}) : null],
    ['Eficiencia', efficiency !== null ? t('≈ {p0} % (estimada)', {p0: efficiency}) : null],
    ['Tipo', dc ? 'Corriente continua (rápida)' : 'Corriente alterna'],
    ['Coste', costText || null],
    ['Precio', c.effective_cost_per_kwh ? `${historyNum(c.effective_cost_per_kwh, 3)} €/kWh` : null],
    ['Fecha', c.date_unknown ? t('No se sabe') : historyWhen(c.start_time)],
  ]) : historyFacts([
    ['Duración', historyDuration(c.duration_seconds)],
    ['Batería', start !== null && end !== null ? `${start} % → ${end} %` : null],
    ['A la batería', t('{p0} kWh (estimada)', {p0: historyNum(c.kwh_added)})],
    ['Del cargador', c.kwh_used ? `${historyNum(c.kwh_used)} kWh` : null],
    ['Tipo', dc ? 'Corriente continua (rápida)' : 'Corriente alterna'],
    ['Potencia máx.', c.max_charge_power_kw ? `${historyNum(c.max_charge_power_kw)} kW` : null],
    ['Coste', costText || null],
    ['Precio', c.effective_cost_per_kwh ? `${historyNum(c.effective_cost_per_kwh, 3)} €/kWh` : null],
    ['Tarifa', CHARGE_MODE_LABEL[c.cost_mode] || null],
    ['Fin', c.end_time ? historyWhen(c.end_time) : 'En curso'],
  ]);
  const detail = c.manual ? `
    ${facts}
    <div class="hist-actions needs-edit">
      <button type="button" class="btn-secondary btn-sm" data-on-click="ManualCharges.open(${Number(c.id)})">${t('Editar')}</button>
      <button type="button" class="btn-secondary btn-sm is-danger" data-on-click="ManualCharges.remove(${Number(c.id)})">${t('Borrar')}</button>
    </div>` : `
    ${facts}
    <div class="hist-actions">
      <button type="button" class="btn-secondary btn-sm" data-on-click="viewChargeDetails(${Number(c.id)})">Ver detalle y gráfica</button>
      <button type="button" class="btn-secondary btn-sm" data-on-click="setChargeType(${Number(c.id)}, '${dc ? 'ac' : 'dc'}')">${dc ? 'Marcar como AC' : 'Marcar como DC rápida'}</button>
      ${c.end_time ? `<button type="button" class="btn-secondary btn-sm is-danger needs-edit" data-on-click="ManualCharges.remove(${Number(c.id)})">${t('Borrar')}</button>` : ''}
    </div>`;
  const row = historyRow(head, detail, c.id);
  row.querySelector('.hist-big').classList.add('is-added');
  return row;
}

let currentChargeData = null;

let chargeMiniMapInstance = null;

let chargeMiniMapMarker = null;

/** «Batería y autonomía» of the charge detail: «25 → 95 % · 20 → 76 km» and, under it, what was added («+70 % · +56 km»).
 *  A reading the car did not give is a dash, never a made-up 0 (calculations E17), and without any range reading the range part
 *  is left out. `null` = no charge to show. */
function renderChargeFromTo(c) {
  const known = (v) => v !== null && v !== undefined;
  const whole = (v) => (known(v) ? String(Math.round(v)) : '--');
  const rangeBox = document.getElementById('kpiRangeBox');
  if (!c) {
    document.getElementById('kpiBattery').innerText = '--';
    document.getElementById('kpiAdded').innerText = '';
    rangeBox.hidden = true;
    return;
  }
  document.getElementById('kpiBattery').innerText = `${whole(c.start_battery_pct)} → ${whole(c.end_battery_pct)} %`;
  const hasRange = known(c.start_range_km) || known(c.end_range_km);
  rangeBox.hidden = !hasRange;
  if (hasRange) document.getElementById('kpiRange').innerText = `${whole(c.start_range_km)} → ${whole(c.end_range_km)} km`;
  const added = [];
  if (known(c.added_battery_pct)) added.push(`+${Math.round(c.added_battery_pct)} %`);
  if (known(c.added_range_km)) added.push(`+${Math.round(c.added_range_km)} km`);
  document.getElementById('kpiAdded').innerText = added.join(' · ');
}

async function loadLatestCharge(vin = currentVin, chargeId = null) {
  if (!vin) return;
  try {
    const url = chargeId ? `/api/charges/${chargeId}` : `/api/vehicles/${vin}/charges/latest`;
    const res = await fetch(url);
    if (!res.ok) return;
    const data = await res.json();
    if (vin !== currentVin) return;                  // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    currentChargeData = data;

    // Session picker
    const select = document.getElementById('chargeSessionSelect');
    if (select && data.recent_sessions && data.recent_sessions.length > 0) {
      select.innerHTML = '';
      data.recent_sessions.forEach(s => {
        const opt = document.createElement('option');
        opt.value = s.id;
        const d = serverDate(s.start_time);
        const dateStr = d.toLocaleDateString(I18n.locale, { day: '2-digit', month: 'short' });
        const timeStr = d.toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit' });
        // The day, the hour and the energy first: the closed list shows one line and cuts its end with «…», and the place of the
        // chosen charge is already written above the list (it used to read «22 nov 05:44 · Puerta d», cut behind the arrow)
        const active = s.is_active ? `${t('En curso')} · ` : '';
        const kwh = s.kwh_added ? ` · +${historyNum(s.kwh_added)} kWh` : '';
        opt.innerText = `${active}${dateStr} ${timeStr}${kwh} · ${s.address || t('Punto de carga')}`;
        if (data.charge && s.id === data.charge.id) {
          opt.selected = true;
        }
        select.appendChild(opt);
      });
    } else if (select) {
      select.replaceChildren(new Option(t('Todavía no hay cargas'), ''));
    }

    if (!data.charge) {
      const badge = document.getElementById('chargeStatusBadge');
      if (badge) {
        badge.className = 'status-badge parked';
        badge.innerText = 'Sin datos';
      }
      document.getElementById('chargeLocationText').innerText = 'Conecta la cuenta del coche para registrar las cargas';
      document.getElementById('chargeChartTimeRange').innerText = '-- : --';
      document.getElementById('kpiCost').innerText = fmtMoney(0);
      document.getElementById('kpiCostMode').innerText = 'Tarifa: Fija';
      document.getElementById('kpiDuration').innerText = '00m:00s';
      document.getElementById('kpiDurationDates').innerText = '-- : --';
      document.getElementById('kpiEnergyAdded').innerText = '--';
      document.getElementById('kpiEnergyUsed').innerText = '--';
      document.getElementById('kpiEfficiency').innerText = '--';
      document.getElementById('kpiEnergyNote').innerText = '';
      document.getElementById('btnEditChargeCost').hidden = true;
      window.currentChargeDetail = null;
      renderChargeFromTo(null);
      document.getElementById('kpiAvgPower').innerText = `${historyNum(0, 1)} kW`;
      document.getElementById('kpiMaxPower').innerText = `${historyNum(0, 1)} kW`;
      renderChargeTemporalChart([], null);
      renderChargingCurveChart([]);
      return;
    }

    const c = data.charge;

    // Status (live vs completed)
    const badge = document.getElementById('chargeStatusBadge');
    if (badge) {
      if (c.is_active) {
        badge.className = 'status-badge charging';
        badge.innerText = 'En curso';
      } else {
        badge.className = 'status-badge parked';
        badge.innerText = 'Completada';
      }
    }

    // Location
    const locElem = document.getElementById('chargeLocationText');
    if (locElem) {
      locElem.innerText = `${c.address || 'Punto de carga'}`;
    }

    // Times and duration
    const startDate = serverDate(c.start_time);
    const endDate = c.end_time ? serverDate(c.end_time) : new Date();
    const startTimeStr = startDate.toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit' });
    const endTimeStr = endDate.toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit' });
    
    const timeRangeElem = document.getElementById('chargeChartTimeRange');
    if (timeRangeElem) {
      const dateHeader = startDate.toLocaleDateString(I18n.locale, { day: '2-digit', month: 'short' });
      timeRangeElem.innerText = `${dateHeader} · ${startTimeStr} → ${endTimeStr}`;
    }

    const durSec = c.duration_seconds || Math.max(0, Math.floor((endDate - startDate) / 1000));
    const durMin = Math.floor(durSec / 60);
    const durRemSec = durSec % 60;
    const durHours = Math.floor(durMin / 60);
    const durFormatted = durHours > 0 
      ? `${durHours}h ${durMin % 60}m` 
      : `${durMin}m:${durRemSec < 10 ? '0' : ''}${durRemSec}s`;

    document.getElementById('kpiDuration').innerText = durFormatted;
    document.getElementById('kpiDurationDates').innerText = `${startTimeStr} - ${endTimeStr}`;

    // Cost: a charge without a tariff (outside geofences and with no default price) is shown WITHOUT a cost, not as 0,00 €
    window.currentChargeDetail = c;
    const costLabels = { fixed: 'Tarifa fija', free: 'Gratis', pvpc: 'Tarifa PVPC (horaria)', pvpc_estimated: 'PVPC estimado: faltaban los precios de ese día', time_of_use: 'Tarifa 2.0TD', default: 'Sin tarifa (0 €/kWh)' };
    const effectiveCost = c.effective_cost_per_kwh ? ` (${historyNum(c.effective_cost_per_kwh, 3)} €/kWh)` : '';
    document.getElementById('kpiCost').innerText = c.has_cost ? fmtMoney(c.charge_cost) : '-- €';
    document.getElementById('kpiCostMode').innerText = c.has_cost
      ? `${costLabels[c.cost_mode] || c.cost_source}${effectiveCost}` : 'Sin tarifa: toca «Añadir coste»';
    const editBtn = document.getElementById('btnEditChargeCost');
    editBtn.hidden = !!c.is_active;                              // a charge in progress cannot be priced yet
    editBtn.textContent = c.has_cost ? 'Editar coste' : 'Añadir coste';

    // Energy. The battery energy is ESTIMATED (% gained × usable battery); grid energy and efficiency only exist if you enter the meter kWh
    const fmtKwh = (n) => `${historyNum(n, 1)} kWh`;
    document.getElementById('kpiEnergyAdded').innerText = fmtKwh(c.kwh_added || 0);
    document.getElementById('kpiEnergyUsed').innerText = c.kwh_used ? fmtKwh(c.kwh_used) : '--';
    // below 10 points gained only its range of one point either way, with «≈» (calculations audit A14)
    const effRange = c.efficiency_range_pct;
    document.getElementById('kpiEfficiency').innerText = c.efficiency_pct ? `${historyNum(c.efficiency_pct, 1)} %`
      : (effRange ? `≈ ${effRange[0]}–${effRange[1]} %` : '--');
    const cap = c.battery_capacity_kwh ? localNum(c.battery_capacity_kwh) : localNum(19.27);
    document.getElementById('kpiEnergyNote').innerText = c.kwh_used
      ? (c.efficiency_source === 'curve'
        ? t('Eficiencia = energía medida en la curva ÷ energía de la red.')
        : effRange
          ? t('Con menos de 10 puntos ganados la eficiencia solo se da como horquilla: un punto arriba o abajo cambia mucho la cifra.')
          : t('Eficiencia = energía a la batería ÷ energía de la red. La de la batería es estimada: {p0} % ganado × {p1} kWh de batería útil.', {p0: Math.round(c.added_battery_pct || 0), p1: cap}))
      : t('La energía a la batería es una estimación: {p0} % ganado × {p1} kWh de batería útil. La eficiencia solo se puede calcular si indicas los kWh de tu contador.', {p0: Math.round(c.added_battery_pct || 0), p1: cap});

    // A second figure, measured: the power readings of the curve added up (services/charge_curve.py); only when the curve has no big holes
    const measured = document.getElementById('kpiEnergyCurve');
    if (measured) {
      measured.hidden = !c.kwh_curve;
      measured.textContent = c.kwh_curve ? t('Medida en la curva: {p0} kWh', { p0: historyNum(c.kwh_curve, 1) }) : '';
    }
    if (c.kwh_curve) {
      document.getElementById('kpiEnergyNote').innerText += ' ' + t('Sumando la potencia medida en la curva salen {p0} kWh: es lo que entró en la batería, y una parte se pierde en calor.', { p0: historyNum(c.kwh_curve, 1) });
    }

    const meterBtn = document.getElementById('btnChargeMeter');
    if (meterBtn) meterBtn.textContent = c.kwh_used ? t('Cambiar kWh del contador') : t('Indicar kWh del contador');

    // Battery and range, from what to what
    renderChargeFromTo(c);

    // Power
    document.getElementById('kpiAvgPower').innerText = `${historyNum(c.avg_charge_power_kw, 1)} kW`;
    document.getElementById('kpiMaxPower').innerText = `${historyNum(c.max_charge_power_kw, 1)} kW`;

    // Leaflet mini map
    if (c.latitude && c.longitude) {
      initOrUpdateChargeMiniMap(c.latitude, c.longitude, c.address);
    }

    // Render the canvases
    renderChargeTemporalChart(data.curve || [], c);
    renderChargingCurveChart(data.curve || []);

  } catch (err) {
    console.error("Error loading the charge details:", err);
  }
}

function onChargeSessionChanged(chargeId) {
  if (chargeId) {
    loadLatestCharge(currentVin, parseInt(chargeId));
  }
}

function initOrUpdateChargeMiniMap(lat, lon, address) {
  const container = document.getElementById('chargeMiniMap');
  if (!container || !lat || !lon) return;

  const latLng = [lat, lon];
  if (!chargeMiniMapInstance) {
    chargeMiniMapInstance = L.map('chargeMiniMap', {
      zoomControl: false,
      attributionControl: false,
      dragging: false,
      scrollWheelZoom: false,
      doubleClickZoom: false,
      touchZoom: false
    }).setView(latLng, 14);

    createStandardTileLayer().addTo(chargeMiniMapInstance);
    addMapCredit(chargeMiniMapInstance);
  } else {
    chargeMiniMapInstance.setView(latLng, 14);
  }

  const chargeIcon = L.divIcon({
    className: 'custom-charge-pin',
    html: `<span class="map-dot is-charge">${icon('bolt', 12)}</span>`,     // --charge, not a fixed green (widgets audit M10)
    iconSize: [26, 26],
    iconAnchor: [13, 13]
  });

  if (!chargeMiniMapMarker) {
    // a picture of where it charged: named, not a keyboard stop (accessibility audit M2a)
    chargeMiniMapMarker = L.marker(latLng, { icon: chargeIcon, title: t('Lugar de la carga'), keyboard: false }).addTo(chargeMiniMapInstance);
  } else {
    chargeMiniMapMarker.setLatLng(latLng);
    chargeMiniMapMarker.setIcon(chargeIcon);
  }

  if (address) {
    chargeMiniMapMarker.bindPopup(`<b>${escapeHtml(address)}</b>`);     // Leaflet popups are HTML; the address comes from OpenStreetMap
  }

  setTimeout(() => {
    if (chargeMiniMapInstance) chargeMiniMapInstance.invalidateSize();
  }, 150);
}

// ───────────────────────── Edit a charge's cost and energy ─────────────────────────
function openChargeCostModal() {
  const c = window.currentChargeDetail;
  if (!c) return;
  document.getElementById('chargeCostIntro').textContent =
    t('Carga del {p0}: {p1} kWh a la batería (estimados).', {p0: serverDate(c.start_time).toLocaleDateString(I18n.locale, { day: '2-digit', month: 'long' }), p1: localNum(c.kwh_added)});
  document.getElementById('chargeCostPrice').value = c.effective_cost_per_kwh ?? '';
  document.getElementById('chargeCostTotal').value = c.has_cost ? c.charge_cost : '';
  document.getElementById('chargeCostMeter').value = c.kwh_used ?? '';
  chargeCostEdited = null;
  syncChargeCost(null);
  document.getElementById('chargeCostModal').classList.add('open');
}

// Which of the two figures the manager wrote last: that one is sent, the other only follows it on screen
let chargeCostEdited = null;

/** The kWh the cost is counted over: the meter's if written in the dialog, otherwise the ones estimated into the battery. */
function chargeCostEnergy() {
  const c = window.currentChargeDetail || {};
  const meter = parseNum(byId('chargeCostMeter').value);
  return meter > 0 ? { kwh: meter, meter: true } : { kwh: c.kwh_added || 0, meter: false };
}

/** Works out the figure that was not written from the one that was (`source`: 'total', 'price' or null for none yet). */
function syncChargeCost(source) {
  if (source) chargeCostEdited = source;
  const energy = chargeCostEnergy();
  const total = document.getElementById('chargeCostTotal');
  const price = document.getElementById('chargeCostPrice');
  const value = (el) => parseNum(el.value);
  if (energy.kwh > 0) {
    if (chargeCostEdited === 'total') price.value = value(total) === null ? '' : (value(total) / energy.kwh).toFixed(3);
    if (chargeCostEdited === 'price') total.value = value(price) === null ? '' : (value(price) * energy.kwh).toFixed(2);
  }
  // the estimated kWh are already in the intro line above: only the meter's are worth saying here
  document.getElementById('chargeCostBase').textContent = energy.kwh > 0 && energy.meter
    ? t('Calculado sobre {p0} kWh de tu contador.', { p0: localNum(energy.kwh) })
    : '';
}

/** The grid kWh from the owner's meter or charger (the only way to know the real efficiency: the battery kWh are estimated). Its field
 *  lives in «Coste de la carga»: the button opens that window with the cursor in it (dialogs audit 5.2: it used to be a second window). */
function editChargeMeter() {
  if (!window.currentChargeDetail) return;
  openChargeCostModal();
  const field = document.getElementById('chargeCostMeter');
  if (field) setTimeout(() => { field.focus(); field.scrollIntoView({ block: 'center' }); }, 60);
}

function closeChargeCostModal() {
  document.getElementById('chargeCostModal').classList.remove('open');
}

async function saveChargeCost() {
  const c = window.currentChargeDetail;
  if (!c) return;
  const num = (id) => parseNum(byId(id).value);
  const body = {};
  // The figure written by hand is the one that counts; the other was only worked out from it
  if (chargeCostEdited === 'price' && num('chargeCostPrice') !== null) body.price_per_kwh = num('chargeCostPrice');
  if (chargeCostEdited === 'total' && num('chargeCostTotal') !== null) body.total_cost = num('chargeCostTotal');
  if (num('chargeCostMeter') !== null && num('chargeCostMeter') !== c.kwh_used) body.kwh_meter = num('chargeCostMeter');
  if (!Object.keys(body).length) return fieldError('chargeCostPrice', 'Indica el precio, el coste total o los kWh del contador.');   // accessibility audit A3b
  try {
    await apiJson('PUT', `/api/charges/${c.id}/cost`, body);
    closeChargeCostModal();
    showToast('Coste de la carga guardado', 'success');
    loadLatestCharge(); loadCharges();
    if (typeof loadCosts === 'function') loadCosts();
  } catch (e) {
    showToast(t('No se pudo guardar: {p0}', {p0: e.message || e}), 'error', 6000);
  }
}

document.addEventListener('DOMContentLoaded', () => {
  const on = (id, source) => { const el = document.getElementById(id); if (el) el.addEventListener('input', () => syncChargeCost(source)); };
  on('chargeCostTotal', 'total');
  on('chargeCostPrice', 'price');
  on('chargeCostMeter', null);            // other kWh: the figure that was written stays, the other follows
});


/** AC or DC by hand (the detector marks DC when the car reports the fast gun or a power beyond AC; everything else is AC). */
async function setChargeType(chargeId, chargeType) {
  try {
    await apiJson('PUT', `/api/charges/${chargeId}/type`, { charge_type: chargeType });
    showToast(chargeType === 'dc' ? 'Carga marcada como DC rápida' : 'Carga marcada como AC', 'success');
    if (typeof loadCharges === 'function') loadCharges();
  } catch (e) {
    showToast(t('No se pudo cambiar el tipo: {p0}', {p0: e.message || e}), 'error', 6000);
  }
}

registerTab('charges', () => { // what its tab loads when shown (core/navigation.js)
  // Charge control: what EVbro stores paints the state and the buttons at once; the car's real schedule (a cloud query,
  // seconds) completes it after. It used to wait for the 3 s refresh timer and then for that query.
  if (window.ChargeControl) ChargeControl.load(false).then(() => ChargeControl.load(true));
  loadLatestCharge();
  loadCharges();
  if (typeof refreshEvConsumptionKpi === 'function') refreshEvConsumptionKpi();
  if (window.ChargeStations) ChargeStations.load();          // only when its card is unfolded
  setTimeout(() => {
    if (chargeMiniMapInstance) chargeMiniMapInstance.invalidateSize();
    if (typeof redrawChargeCharts === 'function') redrawChargeCharts();
  }, 200);
});
