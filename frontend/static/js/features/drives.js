/* EVbro — Trips (Viajes): filters, summary, editing and route.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

async function loadGeofencesForFilter() {
  try {
    const geofences = await apiJson('GET', '/api/geofences');
    const sel = document.getElementById('filterGeofence');
    if (!sel) return;
    const curVal = sel.value;
    sel.innerHTML = '<option value="">Todas</option>';
    geofences.forEach(gf => {
      const opt = document.createElement('option');
      opt.value = gf.id;
      opt.innerText = gf.name;
      sel.appendChild(opt);
    });
    sel.value = curVal;
  } catch (e) {
    console.debug("Geofences filter load:", e);
  }
}

let drivesPage = { offset: 0, months: {}, lastMonth: null, params: '', gen: 0 };
let drivesPicker = null;
const drivesPickerOf = () => drivesPicker || (drivesPicker = PeriodPicker.create('drivesPeriod', { storageKey: 'evbro_period_drives', presets: ['all', '7d', '30d', '90d', 'month', 'year'], onChange: loadDrives }));

function driveFilterParams() {
  const val = (id) => { const el = document.getElementById(id); return el ? el.value.trim() : ''; };
  const params = new URLSearchParams();
  if (val('filterGeofence')) params.append('geofence_id', val('filterGeofence'));
  if (val('filterLocation')) params.append('location', val('filterLocation'));
  if (driveMinimum('filterMinDistance')) params.append('min_distance', driveMinimum('filterMinDistance'));
  if (driveMinimum('filterMinSpeed')) params.append('min_speed', driveMinimum('filterMinSpeed'));
  drivesPickerOf().params(params);                                   // period=<preset> or custom from/to
  driveFilterSummary();
  return params;
}

/** The heading of the folded filters says what is applied: «30 días · Casa · ≥ 5 km». */
function driveFilterSummary() {
  const out = document.getElementById('drivesFilterSummary');
  if (!out) return;
  const val = (id) => { const el = document.getElementById(id); return el ? el.value.trim() : ''; };
  const parts = [drivesPickerOf().label()];
  const gf = document.getElementById('filterGeofence');
  if (gf && gf.value) parts.push(gf.options[gf.selectedIndex].textContent.trim());
  if (val('filterLocation')) parts.push(`«${val('filterLocation')}»`);
  if (driveMinimum('filterMinDistance')) parts.push(`≥ ${driveMinimum('filterMinDistance')} km`);
  if (driveMinimum('filterMinSpeed')) parts.push(`≥ ${driveMinimum('filterMinSpeed')} km/h`);
  out.textContent = parts.join(' · ');
}

/** A minimum of the filters, only when it is above zero: a negative one was sent as is, the server refused it and the list just
 *  went empty with no word (exploratory QA, 29-11-2026). */
function driveMinimum(id) {
  const el = document.getElementById(id);
  const n = el ? parseNum(el.value) : null;
  return n !== null && n > 0 ? String(n) : '';
}

/** Reloads the trip list from the first page with the current filters (summary cards and incomplete trips too). */
async function loadDrives() {
  if (!currentVin) return;
  const list = document.getElementById('drivesList');
  const params = driveFilterParams().toString();
  const open = historyReloadStart(list, `${currentVin}|${params}`, '<p class="hist-empty">Cargando viajes…</p>');
  historyMore(document.getElementById('drivesMore'), false);
  drivesPage = { offset: 0, months: {}, lastMonth: null, params, gen: drivesPage.gen + 1, open };
  cachedDrives = {};
  await fetchDrivesPage(true);
}

async function loadMoreDrives() {
  const btn = document.getElementById('drivesMore');
  if (btn) btn.disabled = true;
  await fetchDrivesPage(false);
}

async function fetchDrivesPage(first) {
  const list = document.getElementById('drivesList');
  const vin = currentVin;
  const gen = drivesPage.gen;
  try {
    const data = await apiJson('GET', `/api/vehicles/${vin}/drives?${drivesPage.params}&limit=${HISTORY_PAGE_SIZE}&offset=${drivesPage.offset}`);
    if (gen !== drivesPage.gen) return;                   // a newer load (filters or another car) took over
    const drives = data.drives || [];
    if (first) {
      renderDriveSummary(data.summary || {});
      renderIncompleteDrives(data.incomplete_drives || []);
      (data.months || []).forEach((m) => { drivesPage.months[m.month] = m; });
      list.innerHTML = '';
      if (!drives.length) list.innerHTML = '<p class="hist-empty">No se encontraron viajes con los filtros aplicados.</p>';
    }
    drives.forEach((d) => {
      cachedDrives[d.id] = d;
      historyMaybeMonth(list, drivesPage, d.start_time, (key) => {
        const m = drivesPage.months[key];
        return m ? `${m.count === 1 ? t('1 viaje') : t('{p0} viajes', { p0: m.count })} · ${historyNum(m.distance_km)} km` : '';
      });
      list.appendChild(driveRow(d));
    });
    drivesPage.offset += drives.length;
    if (first) historyReloadEnd(list, drivesPage.open);
    historyMore(document.getElementById('drivesMore'), !!data.has_more);
  } catch (err) {
    list.removeAttribute('aria-busy');
    if (first) list.innerHTML = `<p class="hist-empty is-error">${t('No se pudieron cargar los viajes: {p0}', {p0: escapeHtml(readableError(err))})}</p>`;
    else showToast('No se pudieron cargar más viajes.', 'error');
    historyMore(document.getElementById('drivesMore'), !first);
  }
}

/** A trip of under 5 km or 5 battery points: its consumption is an estimate, said as one («≈») and, in the detail, with the range one
 *  battery point either way gives (calculations audit A15). Empty when the server sent none. */
function driveApproxConsumption(d, withRange) {
  if (d.consumption_kwh_100km_approx === null || d.consumption_kwh_100km_approx === undefined) return '';
  const range = d.consumption_kwh_100km_range;
  if (withRange && Array.isArray(range) && range.length === 2) {
    return t('≈ {p0} kWh/100 km (entre {p1} y {p2})', { p0: historyNum(d.consumption_kwh_100km_approx), p1: historyNum(range[0]), p2: historyNum(range[1]) });
  }
  return t('≈ {p0} kWh/100 km', { p0: historyNum(d.consumption_kwh_100km_approx) });
}

/** A trip's Consumo Combinado below 10 tank points: an estimate with the range of one point either way (the gauge is read in whole
 *  points and lags about half a point behind the engine). The server sends none on an electric trip, under 3 points or 10 km. */
function driveApproxPetrol(d) {
  if (d.consumption_l_100km_approx === null || d.consumption_l_100km_approx === undefined) return null;
  const range = d.consumption_l_100km_range;
  if (Array.isArray(range) && range.length === 2) {
    return t('≈ {p0} l/100 km (entre {p1} y {p2})', { p0: historyNum(d.consumption_l_100km_approx), p1: historyNum(range[0]), p2: historyNum(range[1]) });
  }
  return t('≈ {p0} l/100 km', { p0: historyNum(d.consumption_l_100km_approx) });
}

/** Battery spent on a trip in % (the stored figure, or start − end). */
function driveBatteryUsed(d) {
  if (d.battery_used_pct !== null && d.battery_used_pct !== undefined) return d.battery_used_pct;
  if (d.start_battery_pct !== null && d.end_battery_pct !== null && d.start_battery_pct !== undefined && d.end_battery_pct !== undefined) {
    return d.start_battery_pct - d.end_battery_pct;
  }
  return null;
}

/** The trip has no position at all: the cloud never placed the car (some S800). Only when the server says so: a list without the
 *  field (an old cached answer) keeps the route buttons. */
function driveWithoutPosition(d) {
  return d.has_position === false;
}

/** Start or end of a trip for the lists: the address, or «Sin posición» for a trip the cloud never placed. */
function drivePlace(d, address) {
  return escapeHtml(driveWithoutPosition(d) ? t('Sin posición') : (address || t('Sin posición')));
}

function driveRow(d) {
  const used = driveBatteryUsed(d);
  // An electric car has no tank: none of the petrol lines, whatever the trip may hold (core/vehicles.js, carIsElectric)
  const petrol = !carIsElectric();
  // Spent on the row: battery % and the petrol if any, else the energy; everything else is in the detail
  const spent = [];
  if (used !== null) spent.push(`${used > 0 ? '−' : ''}${Math.round(Math.abs(used))} %`);
  if (petrol && d.fuel_used_l) spent.push(`${historyNum(d.fuel_used_l)} L`);
  else if (d.energy_consumed_kwh) spent.push(`${historyNum(d.energy_consumed_kwh)} kWh`);
  const head = {
    when: `${d.start_estimated ? '≈ ' : ''}${escapeHtml(historyWhen(d.start_time))}`,
    place: `${drivePlace(d, d.start_address)} → ${drivePlace(d, d.end_address)}`,
    big: `${escapeHtml(historyNum(d.distance_km))} km`,
    small: escapeHtml([d.unseen ? t('No visto') : '', spent.length ? spent.join(' · ') : historyDuration(d.duration_seconds)].filter(Boolean).join(' · ')),
  };

  const pct = (v) => (v === null || v === undefined ? null : `${Math.round(v)} %`);
  const battery = pct(d.start_battery_pct) && pct(d.end_battery_pct) ? `${pct(d.start_battery_pct)} → ${pct(d.end_battery_pct)}` : null;
  // The same names as every other screen (owner's decision, 05-12-2026). One trip has no HEV figure: the EV odometer counts whole
  // km out of step with the total one, so per trip it is noise (services/stats.py, `ev_km`); the l/100 km is the litres ÷ all km.
  // A trip with the petrol engine has no electric consumption: the engine charged the battery on the way (docs/stats.md)
  const evConsumption = petrol && d.electric_only === false && d.energy_consumed_kwh
    ? t('Sin medir: el motor de gasolina recargó la batería')
    : (d.consumption_kwh_100km ? `${historyNum(d.consumption_kwh_100km)} kWh/100 km` : driveApproxConsumption(d, true));
  const facts = historyFacts([
    ['Duración', historyDuration(d.duration_seconds)],
    ['Batería gastada', used !== null ? `${Math.round(used)} %` : null],
    ['Batería', battery],
    ['Energía', d.energy_consumed_kwh ? `${historyNum(d.energy_consumed_kwh)} kWh` : null],
    ['Gasolina', petrol && d.fuel_used_l ? `${historyNum(d.fuel_used_l)} L` : null],
    ['Depósito', petrol && pct(d.start_fuel) && pct(d.end_fuel) ? `${pct(d.start_fuel)} → ${pct(d.end_fuel)}` : null],
    ['Repostado en ruta', petrol && d.fuel_refuelled_pct ? `${Math.round(d.fuel_refuelled_pct)} %` : null],
    ['Consumo EV', evConsumption || null],
    ['Consumo Combustible Combinado', !petrol ? null : d.consumption_l_100km ? `${historyNum(d.consumption_l_100km)} l/100 km` : driveApproxPetrol(d)],
    ['Vel. media', d.speed_avg_kmh ? `${Math.round(d.speed_avg_kmh)} km/h` : null],
    ['Vel. máxima', d.speed_max_kmh ? `${Math.round(d.speed_max_kmh)} km/h` : null],
    ['Potencia máx.', d.max_power_kw ? `${Math.round(d.max_power_kw)} kW` : null],
    ['Temp. exterior', d.outside_temp_avg !== null && d.outside_temp_avg !== undefined ? `${historyNum(d.outside_temp_avg)} °C` : null],
    ['Climatización', d.climate_used ? 'Usada' : null],
  ]);
  // No start nor end position: the cloud never placed the car during this trip (no route, no addresses)
  const noPosition = driveWithoutPosition(d);
  const detail = `
    <p class="hist-route"><b>${drivePlace(d, d.start_address)}</b> → <b>${drivePlace(d, d.end_address)}</b></p>
    ${facts}
    ${d.unseen ? `<p class="hist-note">${escapeHtml(petrol ? t('Viaje no visto: EVbro no leyó el coche durante este trayecto (dormía entre dos lecturas). Los kilómetros, la batería y el depósito son la diferencia entre la lectura anterior y la siguiente; las horas son aproximadas y no hay ruta.')
      : t('Viaje no visto: EVbro no leyó el coche durante este trayecto (dormía entre dos lecturas). Los kilómetros y la batería son la diferencia entre la lectura anterior y la siguiente; las horas son aproximadas y no hay ruta.'))}</p>` : ''}
    ${d.start_estimated && !d.unseen ? '<p class="hist-note">Inicio estimado: el viaje se detectó con el coche ya en marcha; la hora, el origen y el odómetro de inicio son los de la última lectura en parado.</p>' : ''}
    ${noPosition ? '<p class="hist-note">Sin posición: Ebro no da la ubicación de este coche, así que el viaje no tiene ruta ni direcciones; los kilómetros son del cuentakilómetros.</p>' : ''}
    ${d.notes ? `<p class="hist-note">${escapeHtml(d.notes)}</p>` : ''}
    <div class="hist-actions">
      ${noPosition || d.unseen ? '' : `<button type="button" class="btn-secondary btn-sm" data-on-click="openRouteModal(${Number(d.id)})">Ver trazado</button>
      <a class="btn-secondary btn-sm" href="/api/drives/${Number(d.id)}/gpx" download title="Descargar la ruta en GPX">GPX</a>`}
      <button type="button" class="btn-secondary btn-sm needs-edit" data-on-click="openEditDriveModal(${Number(d.id)})">Editar</button>
      <button type="button" class="btn-secondary btn-sm needs-edit is-danger" data-on-click="deleteDrive(${Number(d.id)})">Borrar</button>
    </div>`;
  const row = historyRow(head, detail, d.id);
  if (spent.length) row.querySelector('.hist-small').classList.add('is-used');
  return row;
}

/** «Resumen del periodo» cards: totals of every filtered trip, computed by the server. */
function renderDriveSummary(summary) {
  const energy = summary.total_energy_kwh || 0;
  document.getElementById('sumEnergy').innerText = energy >= 1000 ? `${historyNum(energy / 1000, 2)} MWh` : `${historyNum(energy, 1)} kWh`;
  document.getElementById('sumFuel').innerText = t('{p0} L Gasolina', {p0: historyNum(summary.total_fuel_l, 1)});

  const durDays = summary.total_duration_days || 0;
  const durHours = Math.floor((summary.total_duration_seconds || 0) / 3600);
  const durMins = Math.round(((summary.total_duration_seconds || 0) % 3600) / 60);
  document.getElementById('sumDuration').innerText = durDays >= 1 ? (durDays === 1 ? t('1 día') : t('{p0} días', {p0: durDays})) : t('{p0} h {p1} min', {p0: durHours, p1: durMins});
  document.getElementById('sumDurationDays').innerText = t('{p0} horas netas', {p0: historyNum((summary.total_duration_seconds || 0) / 3600, 1)});

  document.getElementById('sumDistance').innerText = `${historyNum(summary.total_distance_km, 1)} km`;
  document.getElementById('sumTripsCount').innerText = summary.count === 1 ? t('1 viaje') : t('{p0} viajes', { p0: summary.count || 0 });

  // services/fuel_consumption.py: «--» with fewer than 5 battery / tank points behind a figure (or 20 km of petrol), «≈ » below 10
  const lp = (v, approx) => (v === null || v === undefined || v === 0 ? '--' : `${approx ? '≈ ' : ''}${historyNum(v, 1)}`);
  document.getElementById('sumAvgConsumption').innerText = t('EV {p0} kWh/100 km', { p0: lp(summary.avg_consumption_wh_km ? summary.avg_consumption_wh_km / 10 : null, summary.avg_consumption_approx) });
  document.getElementById('sumAvgFuel').innerText = t('HEV {p0} · Combustible combinado {p1} l/100 km', { p0: lp(summary.avg_fuel_hev_l_100km, summary.avg_fuel_hev_approx), p1: lp(summary.avg_fuel_consumption_l_100km, summary.avg_fuel_consumption_approx) });
  // (the litres and the petrol figures carry `data-petrol` in tabs/drives.html: an electric car does not show them)
}

function renderIncompleteDrives(incomplete) {
  const wrapper = document.getElementById('incompleteDrivesWrapper');
  const list = document.getElementById('incompleteDrivesList');
  if (!incomplete.length) { wrapper.style.display = 'none'; return; }
  wrapper.style.display = 'block';
  list.innerHTML = '';
  // one list row each (widgets audit M5): where it started, when and with how much battery; the km so far and «Corregir» on the right
  incomplete.forEach((inc) => {
    cachedDrives[inc.id] = inc;
    const row = document.createElement('div');
    row.className = 'tl-row is-static';
    const start = fmtDateTime(inc.start_time);
    const battery = inc.start_battery_pct !== null && inc.start_battery_pct !== undefined ? `${Math.round(inc.start_battery_pct)} %` : '--';
    row.innerHTML = `
      <span class="tl-ico" aria-hidden="true">${icon('clock', 18)}</span>
      <span class="tl-main"><strong>${drivePlace(inc, inc.start_address)}</strong><small>${escapeHtml(start)} · ${escapeHtml(battery)}</small></span>
      <span class="tl-side"><b>${escapeHtml(historyNum(inc.distance_km))} km</b></span>
      <span class="tl-action tl-actions">
        <button type="button" class="btn-primary btn-sm needs-edit" data-on-click="closeOpenDrive(${Number(inc.id)})">Cerrar</button>
        <button type="button" class="btn-secondary btn-sm needs-edit" data-on-click="openEditDriveModal(${Number(inc.id)})">Corregir</button>
      </span>
    `;
    list.appendChild(row);
  });
}

/** Closes a trip left open with what EVbro stored of it: no km or battery to type (the server works them out from the readings). */
async function closeOpenDrive(driveId) {
  const ok = await confirmDialog('¿Cerrar este viaje? EVbro lo termina en la última lectura en marcha que guardó, con los kilómetros y la batería de sus lecturas.',
    { confirmText: 'Cerrar el viaje' });
  if (!ok) return;
  try {
    const out = await apiJson('POST', `/api/drives/${Number(driveId)}/close`);
    showToast(out && out.deleted ? 'No había kilómetros: el viaje se ha quitado.' : 'Viaje cerrado.', 'success');
  } catch (e) {
    showToast(t('No se pudo cerrar el viaje: {p0}', { p0: readableError(e) }), 'error');
  }
  loadDrives();
}

// Edit trip modal
function openEditDriveModal(driveId) {
  const d = cachedDrives[driveId];
  if (!d) return;

  document.getElementById('editDriveId').value = driveId;
  document.getElementById('editStartAddr').value = d.start_address || "";
  document.getElementById('editEndAddr').value = d.end_address || "";
  document.getElementById('editDist').value = d.distance_km || 0;
  document.getElementById('editDurationMin').value = d.duration_min || 0;
  document.getElementById('editBatteryUsed').value = d.battery_used_pct || 0;
  document.getElementById('editFuelUsed').value = d.fuel_used_l || 0;
  document.getElementById('editSpeedAvg').value = d.speed_avg_kmh || 0;
  document.getElementById('editSpeedMax').value = d.speed_max_kmh || 0;
  document.getElementById('editNotes').value = d.notes || "";

  document.getElementById('editDriveModal').classList.add('open');
}

function closeEditDriveModal() {
  document.getElementById('editDriveModal').classList.remove('open');
}

async function saveEditedDrive() {
  const driveId = document.getElementById('editDriveId').value;
  if (!driveId) return;

  const durationMin = parseFloat(document.getElementById('editDurationMin').value) || 0;
  const payload = {
    start_address: document.getElementById('editStartAddr').value.trim(),
    end_address: document.getElementById('editEndAddr').value.trim(),
    distance_km: parseFloat(document.getElementById('editDist').value) || 0,
    duration_seconds: Math.round(durationMin * 60),
    battery_used_pct: parseFloat(document.getElementById('editBatteryUsed').value) || 0,
    fuel_used_l: parseFloat(document.getElementById('editFuelUsed').value) || 0,
    speed_avg_kmh: parseFloat(document.getElementById('editSpeedAvg').value) || 0,
    speed_max_kmh: parseFloat(document.getElementById('editSpeedMax').value) || 0,
    notes: document.getElementById('editNotes').value.trim()
  };

  try {
    await apiJson('PUT', `/api/drives/${driveId}`, payload);
    closeEditDriveModal();
    showToast('Viaje guardado.', 'success');
    loadDrives();
  } catch (e) {
    // an answer with an error status (e.status) or no answer at all
    showToast(e.status ? 'No se pudo guardar el viaje.' : 'Sin conexión.', 'error');
  }
}

async function deleteDrive(driveId) {
  if (!await confirmDialog("¿Borrar este viaje? No se puede deshacer.", { confirmText: 'Borrar', danger: true })) return;
  try {
    await apiJson('DELETE', `/api/drives/${driveId}`);
    showToast('Viaje borrado.', 'success');
    loadDrives();
  } catch (e) {
    showToast(e.status ? 'No se pudo borrar el viaje.' : 'Sin conexión.', 'error');
  }
}

// Trip route modal
async function openRouteModal(driveId) {
  const modal = document.getElementById('routeMapModal');
  modal.classList.add('open');

  if (!routeModalMap) {
    routeModalMap = L.map('routeModalMap', {
      zoomControl: true,
      attributionControl: false
    }).setView([40.4168, -3.7038], 13);

    createStandardTileLayer().addTo(routeModalMap);
    addMapCredit(routeModalMap);
  }

  setTimeout(() => routeModalMap.invalidateSize(), 200);

  try {
    const trackData = await apiJson('GET', `/api/drives/${driveId}/track`);
    const geojson = trackData.geojson;
    const points = trackData.points || [];

    const statsElem = document.getElementById('routeModalStats');
    statsElem.innerHTML = `<span>${historyNum(geojson.properties.distance_km)} km · ${Math.round(geojson.properties.duration_s / 60)} min · ${escapeHtml(t('máx. {p0} km/h', {p0: geojson.properties.speed_max}))}</span>`;

    if (routePolyline) routeModalMap.removeLayer(routePolyline);
    if (routeStartMarker) routeModalMap.removeLayer(routeStartMarker);
    if (routeEndMarker) routeModalMap.removeLayer(routeEndMarker);

    if (points.length > 0) {
      const latLngs = points.map(p => [p.lat, p.lon]);
      routePolyline = L.polyline(latLngs, {
        color: themeAccent(),
        weight: 5,
        opacity: 0.9,
        lineCap: 'round'
      }).addTo(routeModalMap);

      // theme colours (widgets audit M10) and a name for each pin, which Leaflet makes a focusable button (accessibility audit M2a)
      const startIcon = L.divIcon({ className: 'pin-start', html: '<span class="map-dot is-start"></span>', iconSize: [16, 16] });
      const endIcon = L.divIcon({ className: 'pin-end', html: '<span class="map-dot is-end"></span>', iconSize: [16, 16] });

      routeStartMarker = L.marker(latLngs[0], { icon: startIcon, title: t('Inicio del viaje') }).addTo(routeModalMap).bindPopup(t('Inicio del viaje'));
      routeEndMarker = L.marker(latLngs[latLngs.length - 1], { icon: endIcon, title: t('Fin del viaje') }).addTo(routeModalMap).bindPopup(t('Fin del viaje'));

      routeModalMap.fitBounds(routePolyline.getBounds(), { padding: [40, 40] });
    }
    setupRouteReplay(points);
  } catch (e) {
    console.error("Error loading the route:", e);
  }
}

function closeRouteModal() {
  stopRouteReplay();
  document.getElementById('routeMapModal').classList.remove('open');
}

// ───────────────────────── Trip replay ─────────────────────────
let routeReplay = { points: [], index: 0, timer: null, marker: null };

function setupRouteReplay(points) {
  stopRouteReplay();
  routeReplay.points = points;
  routeReplay.index = 0;
  const box = document.getElementById('routeReplay');
  const slider = document.getElementById('routeReplaySlider');
  box.hidden = points.length < 2;
  slider.max = Math.max(0, points.length - 1);
  slider.value = 0;
  if (routeReplay.marker) { routeModalMap.removeLayer(routeReplay.marker); routeReplay.marker = null; }
  if (points.length >= 2) {
    routeReplay.marker = L.circleMarker([points[0].lat, points[0].lon], { radius: 8, color: '#fff', weight: 2, fillColor: themeAccent(), fillOpacity: 1 }).addTo(routeModalMap);
    seekRouteReplay(0, false);                       // the map has just been fitted to the whole trip: it stays there
  }
  renderDriveChart(points);                          // features/drive-chart.js: battery, fuel and speed along the trip
}

/** With the map closer than the whole trip (zoomed in, or moved away from it), the map follows the chosen point and keeps it in
 * the middle. While the whole trip is in sight the map stays still and only the marker moves. */
function followRoutePoint(p) {
  if (!routePolyline || !routeModalMap.hasLayer(routePolyline)) return;
  if (routeModalMap.getBounds().contains(routePolyline.getBounds())) return;
  const still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  routeModalMap.panTo([p.lat, p.lon], still ? { animate: false } : { animate: true, duration: 0.25, easeLinearity: 1 });
}

function seekRouteReplay(i, follow = true) {
  const p = routeReplay.points[Number(i)];
  if (!p || !routeReplay.marker) return;
  routeReplay.index = Number(i);
  document.getElementById('routeReplaySlider').value = routeReplay.index;
  routeReplay.marker.setLatLng([p.lat, p.lon]);
  if (follow) followRoutePoint(p);
  const t = serverDate(p.ts).toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit' });
  const parts = [t];
  if (p.speed !== null && p.speed !== undefined) parts.push(`${Math.round(p.speed)} km/h`);
  if (p.battery !== null && p.battery !== undefined) parts.push(`${Math.round(p.battery)} %`);
  document.getElementById('routeReplayInfo').textContent = parts.join(' · ');
  markDriveChart(routeReplay.index);
}

function toggleRouteReplay() {
  if (routeReplay.timer) { stopRouteReplay(); return; }
  if (routeReplay.index >= routeReplay.points.length - 1) routeReplay.index = 0;
  document.getElementById('routeReplayBtn').textContent = 'Pausa';
  const stepMs = Math.max(40, Math.min(250, 20000 / routeReplay.points.length));   // the whole trip in about 20 s
  routeReplay.timer = setInterval(() => {
    if (routeReplay.index >= routeReplay.points.length - 1) { stopRouteReplay(); return; }
    seekRouteReplay(routeReplay.index + 1);
  }, stepMs);
}

function stopRouteReplay() {
  if (routeReplay.timer) clearInterval(routeReplay.timer);
  routeReplay.timer = null;
  const btn = document.getElementById('routeReplayBtn');
  if (btn) btn.textContent = 'Reproducir';
}

// ───────────────────────── Frequent places ─────────────────────────
async function loadPlaces() {
  const card = document.getElementById('placesCard');
  if (!card || !currentVin) return;
  try {
    const vin = currentVin;
    const { places } = await apiJson('GET', `/api/vehicles/${vin}/places?limit=6`);
    if (vin !== currentVin) return;                  // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    card.hidden = !places.length;
    document.getElementById('placesList').innerHTML = places.map((p) => `
      <div class="place-row">
        <div class="place-main">
          <strong>${escapeHtml(p.address || `${p.latitude.toFixed(4)}, ${p.longitude.toFixed(4)}`)}</strong>
          <small>${p.visits === 1 ? t('1 visita') : t('{p0} visitas', { p0: p.visits })}${p.last_visit ? ` · ${t('última {p0}', { p0: escapeHtml(historyWhen(p.last_visit)) })}` : ''}${p.geofence_id ? ` · ${t('con geocerca')}` : ''}</small>
        </div>
        ${p.geofence_id ? '' : `<button type="button" class="btn-secondary btn-sm" data-on-click="openCreateGeofenceModal(${p.latitude}, ${p.longitude})">Crear geocerca</button>`}
      </div>`).join('');
  } catch (e) {
    card.hidden = true;
  }
}

registerTab('drives', () => { // what its tab loads when shown (core/navigation.js)
  loadDrives();
  if (window.Journeys) Journeys.load();                  // «Viajes largos»
  loadGeofencesForFilter();
  loadPlaces();
});
