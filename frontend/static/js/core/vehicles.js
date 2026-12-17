/* EVbro — Vehicles: picker, header, car editing and telemetry reading.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

/** The car chosen in the header (null before the list arrives). It lived in features/vehicle-profile.js although the core uses it
 *  (structure audit M7); here it sits next to `allVehiclesList` and `currentVin` (core/state.js). */
function currentVehicle() {
  return (allVehiclesList || []).find((v) => v.vin === currentVin) || null;
}

/**
 * Whether the car has ever sent one of these raw keys (`reported_keys` of the vehicle, filled by the server read after read).
 * The models differ: the S900 never sends the cabin temperature, the S700 has no middle seats… What a car never reports is not
 * shown to it. No list yet (a car never read) counts as «yes»: nothing is hidden before the first readings.
 */
function carReports(...keys) {
  const vehicle = currentVehicle();
  const seen = vehicle && Array.isArray(vehicle.reported_keys) ? vehicle.reported_keys : null;
  if (!seen || !seen.length) return true;
  return keys.some((k) => seen.includes(k));
}

/**
 * Whether the Ebro cloud refused this command on the current car (`rejected_commands`: A00084 «no permission», remembered by the
 * server per car; an accepted send clears it). The control is not hidden — the car said no, so it says so.
 */
function carRejects(commandKey) {
  const vehicle = currentVehicle();
  const refused = vehicle && Array.isArray(vehicle.rejected_commands) ? vehicle.rejected_commands : [];
  return refused.includes(commandKey);
}

/**
 * Whether the car's cloud says this car does not have the function of this command (`unsupported_commands`: its permission list,
 * read by the server once a day). Its control is hidden. No list yet counts as «it has it»: nothing is hidden before it is read.
 */
function carLacks(commandKey) {
  const vehicle = currentVehicle();
  const lacking = vehicle && Array.isArray(vehicle.unsupported_commands) ? vehicle.unsupported_commands : [];
  return lacking.includes(commandKey);
}

/**
 * Syncs the vehicle header information (name and VIN).
 * Keeps the VIN visible in the main view.
 * @param {Object} [vehicle] - Optional vehicle metadata (name, model, vin).
 */
function updateVehicleHeaderInfo(vehicle) {
  const nameEl = document.getElementById('vehicleName');
  const vinEl = document.getElementById('vehicleVin');

  if (!vehicle && currentVin) {
    vehicle = (allVehiclesList || []).find(v => v.vin === currentVin);
  }

  const displayName = vehicle?.name || (vehicle?.model ? `Ebro ${vehicle.model}` : 'Ebro');
  const modelName = vehicle?.model || 'Ebro Auto';
  // with «Ocultar matrícula y bastidor» on (features/theme.js `privateId`), shown masked: «••••-•••», «LSJ••••…»
  const hide = (text, kind) => (typeof privateId === 'function' ? privateId(text, kind) : text);
  const plateText = vehicle?.license_plate ? hide(vehicle.license_plate, 'plate') : (vehicle?.model || 'EBRO');

  if (nameEl) {
    nameEl.innerText = displayName;
  }

  // Update the header subtitle
  const headerSubtitle = document.getElementById('headerVehicleSubtitle');
  if (headerSubtitle) {
    headerSubtitle.innerText = modelName;
  }

  // Update the plate in the home header (only there: the charge header names the connectors)
  const plateBadge = document.getElementById('heroPlateBadge');
  if (plateBadge) plateBadge.innerText = plateText;

  // Update the info panel in Ajustes -> Cuenta
  const setName = document.getElementById('settingsVehicleNameDisplay');
  if (setName) setName.innerText = displayName;
  const setModel = document.getElementById('settingsVehicleModelDisplay');
  if (setModel) setModel.innerText = modelName;
  const setPlate = document.getElementById('settingsVehiclePlateDisplay');
  if (setPlate) setPlate.innerText = vehicle?.license_plate ? hide(vehicle.license_plate, 'plate') : '-';
  const setVin = document.getElementById('settingsVehicleVinDisplay');
  if (setVin) setVin.innerText = hide(vehicle?.vin || currentVin, 'vin') || '-';
  if (typeof applyVehiclePhoto === 'function') applyVehiclePhoto(vehicle);

  if (typeof applyAccessLevel === 'function') applyAccessLevel();

  // Update the browser title
  document.title = t('EVbro — {p0}', {p0: displayName});

  if (vinEl) {
    const vin = vehicle?.vin || currentVin;
    vinEl.innerText = vin ? `VIN: ${hide(vin, 'vin')}` : 'VIN: No detectado';
    vinEl.title = vin ? t('Bastidor (VIN): {p0}', {p0: hide(vin, 'vin')}) : 'Sin VIN detectado';
  }
}

/** An account without any car yet (a new manager, or a member nobody has shared a car with): say what to do instead of a made-up
 *  car and screens «Cargando…» for ever (QA audit A1). `body[data-no-car]` lets the CSS (layout/native-app.css) hide what needs a
 *  car — the widgets of Inicio, the car sheet of Coches, «Actualizar» — and every page that needs a car (`data-needs-car`) gets a
 *  copy of the card of Inicio under its title, with the same way to add one. */
function showNoCarYet() {
  document.body.dataset.noCar = '1';
  const card = document.getElementById('noCarCard');
  if (card) card.hidden = false;
  const name = document.getElementById('vehicleName');
  if (name) name.innerText = t('Sin coche todavía');
  const badge = document.getElementById('vehicleStatusBadge');
  if (badge) badge.hidden = true;
  if (card) markPagesWithoutCar(() => card.cloneNode(true));
}

/** The list of cars could not be read (QA audit M2): the same pages as without a car, each saying so with «Reintentar» (and Coches
 *  too, whose list would otherwise claim there is no car). */
function showVehiclesFailed() {
  document.body.dataset.noCar = 'failed';
  const card = document.getElementById('noCarCard');
  if (card) card.hidden = true;
  setReadBanner('No se pudo leer la lista de tus coches.');
  const sel = document.getElementById('vehicleSelector');
  if (sel) sel.innerHTML = `<option value="">${escapeHtml(t('Sin lectura'))}</option>`;
  markPagesWithoutCar(() => {
    const box = document.createElement('div');
    box.className = 'glass details-card no-car-card';
    box.innerHTML = readFailedHtml('No se pudo leer la lista de tus coches.');
    return box;
  }, '#tabVehicle .native-app-container');
}

/** Puts a fresh card made by `make()` under the title of every page that needs a car (and of `extra`), replacing the old ones. */
function markPagesWithoutCar(make, extra) {
  document.querySelectorAll('.no-car-copy').forEach((el) => el.remove());
  const boxes = document.querySelectorAll('.tab-content[data-needs-car] .native-app-container' + (extra ? `, ${extra}` : ''));
  boxes.forEach((box) => {
    const copy = make();
    copy.removeAttribute('id');
    copy.hidden = false;
    copy.classList.add('no-car-copy');
    const head = box.querySelector(':scope > .native-section-header');
    if (head) head.after(copy); else box.prepend(copy);
  });
}

function hideNoCarYet() {
  delete document.body.dataset.noCar;
  document.querySelectorAll('.no-car-copy').forEach((el) => el.remove());
  const card = document.getElementById('noCarCard');
  if (card) card.hidden = true;
}

/** A read that failed and would otherwise leave a page silent or «Cargando…» for ever (QA audit M2): a plain line with a way to
 *  retry. `retryRead()` is that way: the list of cars if it never arrived, else the car's reading and whatever the open page loads. */
function readFailedHtml(message) {
  return `<span class="read-failed">${escapeHtml(t(message))}</span> <button type="button" class="btn-secondary btn-sm read-failed-retry" data-on-click="retryRead()">${escapeHtml(t('Reintentar'))}</button>`;
}

function retryRead() {
  if (!vehiclesLoaded) {
    // once the list arrives, the open page loads its own data as if it had just been opened
    loadVehicles().then(() => { if (vehiclesLoaded && window.currentTabName) switchTab(window.currentTabName); });
    return;
  }
  loadLatestTelemetry(currentVin);
  if (window.currentTabName) switchTab(window.currentTabName);
}

/** Shows or clears the banner of Inicio that says the car (or the list of cars) could not be read. */
function setReadBanner(message) {
  const banner = document.getElementById('readFailedBanner');
  if (!banner) return;
  banner.hidden = !message;
  banner.innerHTML = message ? readFailedHtml(message) : '';
}

/** A reading arrived by another way (the live channel): the «could not read the car» banner is no longer true. */
function readingArrived() {
  if (vehiclesLoaded) setReadBanner('');
}

let vehiclesLoaded = false;

async function loadVehicles() {
  let vehicles;
  try {
    vehicles = await earlyJson('/api/vehicles');
    if (vehicles === null) vehicles = await apiJson('GET', '/api/vehicles');
  } catch (err) {
    // Without the list nothing else can load: say so on Inicio instead of a page that looks empty (QA audit M2)
    console.error('Error loading vehicles:', err);
    if (!vehiclesLoaded) showVehiclesFailed();
    return;
  }
  vehiclesLoaded = true;
  setReadBanner('');
  try {
    const sel = document.getElementById('vehicleSelector');
    sel.innerHTML = '';

    if (!vehicles || vehicles.length === 0) {
      sel.innerHTML = '<option value="">Sin coches registrados</option>';
      allVehiclesList = [];
      updateVehicleHeaderInfo(null);
      showNoCarYet();
      return;
    }
    hideNoCarYet();

    allVehiclesList = vehicles;

    vehicles.forEach(v => {
      const opt = document.createElement('option');
      opt.value = v.vin;
      opt.innerText = vehicleLabel(v);
      sel.appendChild(opt);
    });

    // The car chosen last time (per browser) if it is still there; otherwise the first one
    let saved = null;
    try { saved = localStorage.getItem(VEHICLE_KEY); } catch (e) { /* no storage */ }
    const chosen = vehicles.find(v => v.vin === saved) || vehicles[0];
    currentVin = chosen.vin;
    sel.value = currentVin;
    // remembered also when nobody picked it: the next start asks for its reading at once (core/auth.js, performance audit A3)
    try { localStorage.setItem(VEHICLE_KEY, currentVin); } catch (e) { /* no storage */ }

    // Update name and VIN in the main header
    updateVehicleHeaderInfo(chosen);
    applyVehicleCapabilities();                     // fuel type and «no Ebro account» decide what the interface shows
    if (window.WidgetBoards) WidgetBoards.onTab(window.currentTabName || 'overview');   // the shown page's widgets, for this car (Inicio is the first screen)
    if (window.Dock) Dock.sync();                    // the account's bottom bar (features/dock.js)
    if (window.AppShortcuts) AppShortcuts.run();     // the icon's shortcuts (manifest.json): open a page or ask before an order

    // Load telemetry of the chosen car. The last charge (its whole curve) only for Carga, which loads it when shown: on any other
    // first screen its two charts were drawn on a 0 px canvas (performance audit of 27-11-2026, A3)
    loadLatestTelemetry(currentVin);
    if (window.currentTabName === 'charges') loadLatestCharge(currentVin);
  } catch (err) {
    console.error("Error loading vehicles:", err);
  }
}

const VEHICLE_KEY = 'evbro_vin';

/** Name shown in the car pickers: the car's name, and a hint when it has no Ebro account. */
function vehicleLabel(v) {
  return `${v.name || 'Ebro'}${v.is_manual ? ' · ' + t('sin cuenta conectada') : ''}`;
}

/** Changes the car the whole app works on: every tab, the car sheet, expenses, costs, maintenance, notifications thresholds... */
function selectVehicle(vin) {
  if (!vin) return;
  currentVin = vin;
  lastCarTargetTemp = null;   // the next reading brings this car's temperature
  syncInsideTemp(null);       // nor the other car's cabin temperature until this one's reading arrives
  try { localStorage.setItem(VEHICLE_KEY, vin); } catch (e) { /* does not matter */ }
  const sel = document.getElementById('vehicleSelector');
  if (sel && sel.value !== vin) sel.value = vin;
  updateVehicleHeaderInfo();
  applyVehicleCapabilities();
  // «Todos los datos» is painted from the reading in memory when it is shown, and the new car's reading arrives after: without
  // painting it again the page kept the other car's values until «Actualizar» (two cars, QA of 30-11-2026)
  loadLatestTelemetry(vin).then(() => {
    if (vin === currentVin && window.currentTabName === 'sensors' && typeof filterSensorsList === 'function') filterSensorsList();
  });
  // reload what is on screen for the new car (each tab loads its data when it is opened; Carga, its last charge)
  if (window.currentTabName) switchTab(window.currentTabName);
  if (window.currentTabName === 'settings' && window.currentSettingsSubTab) switchSettingsSubTab(window.currentSettingsSubTab);
}

function onVehicleChange(vin) { selectVehicle(vin); }

// Load the latest telemetry
/** The answer `core/auth.js` asked for while the page loaded (performance audit A3), when it is a good one; null otherwise, and the
 *  caller asks as usual. An offline copy is not taken here: asked again through the wrappers, it shows the «Sin conexión» strip. */
async function earlyJson(url) {
  const pending = window.EbroAuth && EbroAuth.takeEarly ? EbroAuth.takeEarly(url) : null;
  const res = pending && await pending;
  if (!res || !res.ok || res.headers.get('X-EVbro-Offline')) return null;
  try { return await res.json(); } catch (e) { return null; }
}

async function loadLatestTelemetry(vin) {
  if (!vin) return;
  try {
    const early = await earlyJson(`/api/vehicles/${vin}/latest`);
    if (early && vin === currentVin) { setReadBanner(''); applyTelemetry(early); return; }
    const res = await fetch(`/api/vehicles/${vin}/latest`);
    // A car without an Ebro account has no readings, and never will: that is not a failed read (Inicio said «No se pudo leer el
    // estado del coche» with a «Reintentar» that could not work; QA of 30-11-2026)
    if (res.status === 404 && vin === currentVin && (currentVehicle() || {}).is_manual) { setReadBanner(''); return; }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (vin !== currentVin) return;                  // the car was changed meanwhile
    setReadBanner('');
    applyTelemetry(data);
  } catch (err) {
    // A failed reading used to go only to the console: Inicio said nothing (QA audit M2). A later good reading clears it.
    console.error('Error loading the latest telemetry:', err);
    if (vin === currentVin) setReadBanner('No se pudo leer el estado del coche.');
  }
}

async function triggerVehicleDiscovery() {
  // «Sincronizar» (Ajustes → Cuenta and the account dialog): asks Ebro for the cars of the connected account.
  const buttons = [...document.querySelectorAll('[data-on-click*="triggerVehicleDiscovery"]')];
  buttons.forEach((b) => { b.disabled = true; b.dataset.label = b.textContent; b.textContent = 'Buscando en la cuenta…'; });
  try {
    const data = await apiJson('POST', '/api/vehicles/discover');
    const n = data.count || 0;
    showToast(n === 1 ? t('Sincronizado: un coche en la cuenta.') : n ? t('Sincronizado: {p0} coches en la cuenta.', { p0: n })
      : 'Sincronizado: la cuenta no tiene coches nuevos.', 'success', 5000);
    loadVehicles();
    // The server restarts the car's channel after a good sync; it takes a few seconds to come up
    setTimeout(() => {
      if (typeof showAccountChannelNotice === 'function') showAccountChannelNotice();
      if (typeof loadCarChannelStatus === 'function') loadCarChannelStatus();
    }, 5000);
  } catch (err) {
    if (err.status) showToast(err.message, 'error', 6000);            // the server's answer (the Ebro account's error, in words)
    else showToast('Sin conexión.', 'error');
  } finally {
    buttons.forEach((b) => { b.disabled = false; b.textContent = b.dataset.label || 'Sincronizar'; });
    if (typeof checkAccountStatus === 'function') checkAccountStatus();      // keeps «Sincronizar» disabled when there is no account
  }
}


/** What the chosen car can do decides what the app shows (body[data-fuel], body[data-manual], body[data-gps]):
 *  Energía and the battery only for PHEV/EV; Repostajes and the tank not for an EV; and for a car without an Ebro account
 *  nothing that needs live data (figure, orders, tyres, Confort, ranges) — only the map, and only when a Traccar fix exists. */
async function applyVehicleCapabilities() {
  const v = currentVehicle();
  const fuel = (v && v.fuel_type) || 'phev';
  const manual = !!(v && v.is_manual);
  const before = document.body.dataset.fuel;
  document.body.dataset.fuel = fuel;
  // The same car set to another engine on its sheet: the widgets already drawn (consumption, last trip…) are drawn again with or
  // without their petrol lines; another car is reloaded anyway by whoever chose it
  if (before && before !== fuel && window.WidgetBoards) WidgetBoards.redrawShown();
  document.body.dataset.manual = manual ? '1' : '0';
  // «Compartir la posición» (Inicio's map): only the car's owner makes links (the server checks it too, security/access.py)
  const share = document.getElementById('btnMapShare');
  if (share) share.hidden = !(v && v.access_level === 'owner');
  if (window.YearReview) YearReview.checkBanner();
  if (window.MonthReview) MonthReview.checkBanner();
  if (window.CarTimers) CarTimers.refresh(true);         // another car: its own parking and charge times
  if (window.News) News.load();                          // «Novedades»: the list and, once, the notice on Inicio (features/news.js)       // «Tu año» on Inicio in December and January (features/year-review.js)
  // A car without an Ebro account has no state: the badge of the header kept the one of the car chosen before («Estacionado»,
  // «Cargando»), because only a reading paints it and this car has none (QA of 30-11-2026)
  const badge = document.getElementById('vehicleStatusBadge');
  if (manual && badge) badge.hidden = true;
  const electric = fuel === 'phev' || fuel === 'ev';
  if ((!electric || manual) && window.currentTabName === 'charges') switchTab('overview');
  // «Todos los datos» is live data too: left open, it kept showing the values of the car chosen before (QA of 30-11-2026)
  if (manual && ['climate', 'sensors'].includes(window.currentTabName)) switchTab('overview');
  if (fuel === 'ev' && window.currentTabName === 'refuels') switchTab('overview');
  if (!manual) { document.body.dataset.gps = '1'; return; }
  // a manual car shows the map only when something (Traccar) has ever placed it
  try {
    const data = featureOff('integrations') ? { position: null } : await apiJson('GET', `/api/vehicles/${currentVin}/gps/latest`);
    document.body.dataset.gps = data.position ? '1' : '0';
  } catch (e) { document.body.dataset.gps = '0'; }
}
const applyFuelType = applyVehicleCapabilities;      // older name

/** The chosen car is fully electric (`fuel_type` «ev»): it has no tank, so nothing about petrol is drawn for it. Read from
 *  body[data-fuel], which applyVehicleCapabilities sets when a car is chosen; never from the brand or the model. */
function carIsElectric() {
  return document.body.dataset.fuel === 'ev';
}
