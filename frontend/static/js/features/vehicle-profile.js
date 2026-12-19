/* EVbro — Vehicle sheet (Ajustes → Coche): identity, purchase, paperwork, tyres, energy, and the photo.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

const VP_DEFAULT_BANNER = "url('/static/images/banner-exterior.jpg')";

/** The header pencil and the «Cambiar en la ficha» links lead to the full sheet. */
function openVehicleSettings() {
  switchTab('vehicle');                                    // the «Coches» section (Más → Coches)
  if (typeof setVehiclePane === 'function') setVehiclePane('data');
}
function openEditVehicleModal() { openVehicleSettings(); }

/** Vehicle photo as the Inicio header background (if there is none, the usual image). */
function applyVehiclePhoto(v) {
  const banner = byId('overviewBanner');
  if (!banner) return;
  banner.style.setProperty('--banner', v && v.photo_url ? `url('${v.photo_url}')` : VP_DEFAULT_BANNER);
}

function renderPhoto(v) {
  const has = !!(v && v.photo_url);
  const img = byId('vpPhotoImg');
  if (has) img.src = v.photo_url;
  img.hidden = !has;
  byId('vpPhotoEmpty').hidden = has;
  byId('vpPhotoRemove').hidden = !has;
  byId('vpPhotoPick').textContent = has ? 'Cambiar foto' : 'Subir foto';
}

// ───────────────────────── Collapsible sections ─────────────────────────
// Which sections are open is remembered per browser; the first time only «Identidad» is open (less vertical scrolling on a phone).
const VP_FOLD_KEY = 'evbro_vp_open';

function vpOpenSections() {
  try { const v = JSON.parse(localStorage.getItem(VP_FOLD_KEY)); if (Array.isArray(v)) return v; } catch (e) { /* no storage */ }
  return ['identity'];
}
function vpSaveSections() {
  const open = [...document.querySelectorAll('#tabVehicle .vp-section[open]')].map((d) => d.dataset.key);   // Ajustes reuses the look, not this memory
  try { localStorage.setItem(VP_FOLD_KEY, JSON.stringify(open)); } catch (e) { /* does not matter */ }
}
function initVehicleFolds() {
  const saved = vpOpenSections();
  document.querySelectorAll('#tabVehicle .vp-section').forEach((d) => {
    d.open = saved.includes(d.dataset.key);
    d.addEventListener('toggle', vpSaveSections);
  });
}
function foldVehicleSections(open) {
  document.querySelectorAll('#tabVehicle .vp-section').forEach((d) => { d.open = open; });
  vpSaveSections();
}
/** Opens the section that holds a field (before focusing it after a validation error). */
function vpRevealField(el) { const d = el && el.closest('details'); if (d) d.open = true; }

// ───────────────────────── Brand, model and chassis number ─────────────────────────
const VP_BRAND_OTHER = '__other';
const VP_CHASSIS_RE = /^[A-Z0-9]{11,17}$/;

/** Selects the stored brand; one that is not in the list is kept as an extra option (like the model). */
function vpSetBrand(brand) {
  const sel = byId('vpBrand');
  sel.querySelectorAll('option[data-extra]').forEach((o) => o.remove());
  const value = (brand || '').trim() || 'EBRO';
  const match = Array.from(sel.options).find((o) => o.value !== VP_BRAND_OTHER && o.value.toLowerCase() === value.toLowerCase());
  if (match) sel.value = match.value;
  else {
    const extra = new Option(value, value); extra.dataset.extra = '1';
    sel.add(extra, sel.options[sel.options.length - 1]);           // before «Otra…»
    sel.value = value;
  }
  byId('vpBrandOther').value = '';
  byId('vpBrandOther').hidden = true;
}

function vpBrandValue() {
  const sel = byId('vpBrand');
  return sel.value === VP_BRAND_OTHER ? byId('vpBrandOther').value.trim() : sel.value;
}

/** The S700/S800/S900 list is EBRO's (closed); Omoda, Jaecoo, Chery and Lepas have theirs plus «Otro modelo…»; any other brand types it. */
function vpIsEbroBrand() { return vpBrandValue().toLowerCase() === 'ebro'; }

const VP_EBRO_MODELS = ['S700 PHEV', 'S800 PHEV', 'S900 PHEV'];
const VP_MODEL_OTHER = '__other';
/** The models EVbro knows of a brand, with their factory figures (GET /api/vehicles/specs, services/vehicle_profiles.py): the
 *  electric and plug-in Omoda, Jaecoo and Chery Tiggo (08-12-2026). Ebro's list does not wait for the server. */
function vpKnownModels(brand) {
  const b = String(brand || '').trim().toLowerCase();
  if (b === 'ebro') return VP_EBRO_MODELS;
  return Object.entries(ebroModelSpecs || {}).filter(([, spec]) => String(spec.brand || '').toLowerCase() === b).map(([m]) => m);
}
/** The model in the form: the list's choice, or what was typed (another brand, or «Otro modelo…»). */
function vpModelValue() {
  const sel = byId('vpModel');
  if (!sel.hidden && sel.value !== VP_MODEL_OTHER) return sel.value;
  return byId('vpModelText').value.trim();
}
/** Shows the model field the brand asks for. `current` (when given) is the model to show; otherwise the one in the form stays. */
function vpSyncModelField(current) {
  const sel = byId('vpModel');
  const text = byId('vpModelText');
  if (vpIsEbroBrand()) {
    // back from another brand's list: Ebro's three (an old value kept as an extra option is loadVehicleProfile's business)
    if ([...sel.options].some((o) => !o.dataset.extra && !VP_EBRO_MODELS.includes(o.value))) {
      sel.replaceChildren(...VP_EBRO_MODELS.map((m) => new Option(m, m)));
      // the car's own value outside the list (an older install: «Ebro Auto») comes back as the extra option it was
      const stored = (currentVehicle() || {}).model || '';
      const own = stored && !VP_EBRO_MODELS.includes(stored) && !(ebroModelSpecs && stored in ebroModelSpecs);
      if (own) { const extra = new Option(stored, stored); extra.dataset.extra = '1'; sel.add(extra, 0); }
      sel.value = own || VP_EBRO_MODELS.includes(stored) ? stored : 'S900 PHEV';
    }
    sel.hidden = false;
    text.hidden = true;
    return;
  }
  const value = current !== undefined ? (current || '') : vpModelValue();
  const models = vpKnownModels(vpBrandValue());
  if (!models.length) {
    sel.hidden = true;
    text.hidden = false;
    text.value = value;
    return;
  }
  sel.replaceChildren(...models.map((m) => new Option(m, m)), new Option(t('Otro modelo…'), VP_MODEL_OTHER));
  const hit = models.find((m) => m.toLowerCase() === value.toLowerCase());
  sel.value = hit || (value ? VP_MODEL_OTHER : models[0]);
  text.value = hit ? '' : value;
  sel.hidden = false;
  text.hidden = sel.value !== VP_MODEL_OTHER;
}

// ───────────────────────── colour: Ebro's own paints per model (Carwow, 25-11-2026), or any other written by hand ─────────────────────────
// The car figure tints the car with it (features/car-figure.js knows these names; «… + …» is a two-tone car with a black roof).
const VP_PAINTS = {
  'S700 PHEV': ['Blanco Khaki', 'Gris Phantom', 'Negro Carbono', 'Blanco Khaki + Negro Carbono', 'Rojo Blood Stone + Negro Carbono'],
  'S800 PHEV': ['Blanco Khaki', 'Gris Bambú', 'Negro Carbono', 'Verde Aurora', 'Gris Eclipse (mate)'],
  'S900 PHEV': ['Blanco Nieve', 'Gris Tech', 'Negro Tinta', 'Verde Aurora', 'Gris Galaxia'],
  // Omoda and Jaecoo: their Spanish site; Chery: its UK site (not sold as Chery in Spain). Read on 08-12-2026
  'OMODA 5 EV': ['Negro Ópalo', 'Blanco Perlado', 'Gris Titanio', 'Gris Platinum', 'Blanco Perlado Bitono', 'Gris Titanio Bitono'],
  'OMODA 7 SHS': ['Plata Moonlight', 'Moon Dust', 'Blanco Sparkling', 'Mint Cloud', 'Negro Perla', 'Gris Powder'],
  'OMODA 9 SHS': ['Negro Onyx', 'Blanco Ivory', 'Negro Mate', 'Gris Tech', 'Gris'],
  'JAECOO 5 EV': ['Negro Crystal Black', 'Blanco Aura', 'Verde Posidonia', 'Azul Índigo', 'Gris Antracita', 'Blanco + Techo Negro', 'Verde Posidonia + Techo Negro'],
  'JAECOO 7 SHS': ['Negro Crystal Black', 'Blanco Aura', 'Gris Artemis', 'Plata Moonlight', 'Plata Moonlight + Techo Negro', 'Gris Artemis + Techo Negro'],
  'JAECOO 8 SHS': ['Negro Crystal Black', 'Blanco Aura', 'Gris Artemis', 'Gris Artemis + Techo Negro'],
  'TIGGO 7 PHEV': ['Arctic White', 'Ocean Blue', 'Storm Grey', 'Lunar Silver', 'Slate Grey', 'Midnight Black', 'Chery Red + Black Roof', 'Arctic White + Black Roof'],
  'TIGGO 8 PHEV': ['Arctic White', 'Reef Blue', 'Forest Green', 'Midnight Black', 'Fossil Grey'],
  'TIGGO 9 PHEV': ['Arctic White Mist', 'Forest Green', 'Eclipse Black', 'Nightfall Ice Grey', 'Slate Grey'],
  // Lepas: as Carwow lists them for Spain (carwow.es/lepas, read on 18-12-2026)
  'LEPAS L8 PHEV': ['Blanco Glaciar', 'Negro Onyx', 'Verde Oceánico', 'Violeta Boreal', 'Gris Lunar (mate)'],
  'LEPAS L6 PHEV': ['Blanco Glaciar', 'Gris Antracita', 'Naranja Ámbar', 'Negro Onyx', 'Plata Mica'],
};
const VP_PAINT_OTHER = '__other';
const vpPaintKey = (s) => String(s || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/\s+/g, ' ').trim();

/** The colour field: a list of the model's paints (plus «Otro…» with a text box), or only the text box for another brand. */
function vpRenderColour(current) {
  const select = byId('vpColorSelect');
  const input = byId('vpColor');
  if (!select || !input) return;
  const paints = vpKnownModels(vpBrandValue()).length ? (VP_PAINTS[vpModelValue()] || []) : [];
  const value = current !== undefined ? (current || '') : vpColourValue() || '';
  select.replaceChildren(new Option(t('Sin indicar'), ''), ...paints.map((p) => new Option(p, p)), new Option(t('Otro…'), VP_PAINT_OTHER));
  const hit = paints.find((p) => vpPaintKey(p) === vpPaintKey(value));
  select.value = hit || (value ? VP_PAINT_OTHER : '');
  input.value = hit ? '' : value;
  select.hidden = !paints.length;
  input.hidden = paints.length > 0 && select.value !== VP_PAINT_OTHER;
}

function vpColourValue() {
  const select = byId('vpColorSelect');
  if (select && !select.hidden && select.value !== VP_PAINT_OTHER) return select.value || null;
  return byId('vpColor').value.trim() || null;
}

function vpOnColourChange() {
  const other = byId('vpColorSelect').value === VP_PAINT_OTHER;
  byId('vpColor').hidden = !other;
  if (other) byId('vpColor').focus();
}

function vpOnBrandChange() {
  const other = byId('vpBrand').value === VP_BRAND_OTHER;
  byId('vpBrandOther').hidden = !other;
  if (other) byId('vpBrandOther').focus();
  // a model of another brand's list does not carry over («S900 PHEV» is no Omoda); a typed one does
  const prev = vpModelValue();
  vpSyncModelField(VP_EBRO_MODELS.includes(prev) || prev === 'Ebro Auto' || (ebroModelSpecs && prev in ebroModelSpecs) ? '' : prev);
  vpRenderColour();
}

/** Connected car: its real VIN, read-only. Manual car: its `vin` is internal, so the field edits the informative chassis number. */
function vpRenderChassis(v) {
  const input = byId('vpVin');
  input.readOnly = !v.is_manual;
  input.value = (v.is_manual ? v.chassis_number : v.vin) || '';
  input.placeholder = v.is_manual ? '17 letras y números' : '';
  byId('vpVinHint').textContent = v.is_manual
    ? 'Solo informativo: este coche no tiene cuenta conectada y EVbro le da un identificador propio.'
    : 'Se lee de la cuenta del coche; no se puede cambiar.';
}

/** A car with an Ebro account: its name is the nickname of the account (and «Sincronizar» takes it from there), so saving a new
 * one changes it in Ebro too (only the owner, who has the account). */
function vpNameInEbro(v) {
  return !!v && !v.is_manual && (v.access_level || 'owner') === 'owner';
}
function vpRenderNameField(v) {
  const inEbro = vpNameInEbro(v);
  byId('vpNameLabel').textContent = inEbro ? t('Nombre del coche (en su cuenta)') : t('Nombre del coche');
  byId('vpName').maxLength = inEbro ? 30 : 100;
}

/** Changes the name in the Ebro account first; on failure the sheet keeps the old name and says why. Returns the name to save. */
async function vpRenameInEbro(v, name) {
  try {
    await apiJson('PUT', `/api/vehicles/${v.vin}/ebro-name`, { name });
    return name;
  } catch (e) {
    showToast(t('No se pudo cambiar el nombre en la cuenta del coche: {p0}', {p0: readableError(e)}), 'error', 8000);
    return v.name;
  }
}

function loadVehicleProfile() {
  const v = currentVehicle();
  if (!v) return;
  const set = (id, val) => { const el = byId(id); if (el) el.value = val ?? ''; };
  const day = (iso) => (iso ? iso.slice(0, 10) : '');
  set('vpName', v.name); vpSetBrand(v.brand);
  vpRenderNameField(v); set('vpTrim', v.trim); set('vpEnvLabel', v.env_label);
  // Closed list of models; if the car carries another value (older installs) it is kept as an extra option
  const sel = byId('vpModel');
  sel.querySelectorAll('option[data-extra]').forEach((o) => o.remove());
  if (v.model && !Array.from(sel.options).some((o) => o.value === v.model)) {
    const extra = new Option(v.model, v.model); extra.dataset.extra = '1'; sel.add(extra, 0);
  }
  sel.value = v.model && Array.from(sel.options).some((o) => o.value === v.model) ? v.model : 'S900 PHEV';
  set('vpModelText', /^S[789]00 PHEV$/.test(v.model || '') || v.model === 'Ebro Auto' ? '' : v.model);
  vpSyncModelField(vpIsEbroBrand() ? undefined : (v.model === 'Ebro Auto' ? '' : v.model));
  vpRenderColour(v.color);
  // the lists of Omoda, Jaecoo and Chery come with the factory figures: drawn again once they arrive (only the first time)
  if (!ebroModelSpecs) loadModelSpecs().then(() => { if (!vpIsEbroBrand() && currentVehicle() === v) { vpSyncModelField(); vpRenderColour(); } });
  set('vpYear', v.model_year); set('vpPlate', v.license_plate);
  vpRenderChassis(v);
  set('vpPurchasePrice', v.purchase_price); set('vpPurchaseOdo', v.purchase_odometer ?? 0);
  set('vpRegDate', day(v.registration_date)); set('vpDeliveryDate', day(v.delivery_date));
  if (window.Loan) Loan.renderSheetRow();                                // the loan's one line in «Compra» (features/loan.js)
  set('vpInsurer', v.insurance_company); set('vpPolicy', v.insurance_policy);
  set('vpInsCoverage', v.insurance_coverage); set('vpInsPhone', v.insurance_assistance_phone); set('vpInsRenewal', day(v.insurance_renewal_date));
  updateInsurancePhoneLink();
  set('vpTyreFrontSize', v.tyre_front_size); set('vpTyreRearSize', v.tyre_rear_size);
  set('vpTyreFrontBar', v.tyre_front_pressure_bar); set('vpTyreRearBar', v.tyre_rear_pressure_bar);
  set('vpCapacity', v.battery_capacity_kwh ?? 19.27); set('vpTank', v.fuel_tank_liters ?? 50); set('vpChargeLoss', v.charge_loss_pct ?? 0); set('vpFuelType', v.fuel_type || 'phev');
  renderPhoto(v);
  vpRenderManual(v);
  vpLockSheet(v);
  if (typeof loadVehicleDocuments === 'function') loadVehicleDocuments();
  if (window.AccidentReport) AccidentReport.loadList();
}

/** The sheet of a car the account does not own (a member's shared car, a read-only account) is only read: the server refuses its
 *  `PUT /api/vehicles/{vin}` and «Guardar cambios» is hidden, so fields that take text would lose it without a word. */
function vpLockSheet(v) {
  const locked = (v.access_level || 'owner') !== 'owner';
  document.querySelectorAll('#vpPaneData .vp-form :is(input, select, textarea)').forEach((el) => { el.disabled = locked; });
  const note = byId('vpReadOnlyNote');
  if (note) note.hidden = !locked;
}

async function saveVehicleProfile() {
  const v = currentVehicle();
  if (!v) { showToast('Elige un coche primero.', 'warning'); return; }
  const text = (id) => byId(id).value.trim() || null;
  const num = (id) => parseNum(byId(id).value);
  const day = (id) => { const x = byId(id).value; return x ? `${x}T00:00:00` : null; };     // calendar day, no time zone
  const brand = vpBrandValue();
  // a wrong field says so under itself and takes the focus (fieldError, accessibility audit A3b)
  if (!brand) {
    vpRevealField(byId('vpBrandOther'));
    return fieldError('vpBrandOther', 'Escribe la marca del coche.');
  }
  const model = vpModelValue();
  if (!model) {
    vpRevealField(byId('vpModelText'));
    return fieldError('vpModelText', 'Escribe el modelo del coche.');
  }
  const body = {
    name: byId('vpName').value.trim() || 'Ebro', brand, model,
    model_year: num('vpYear'), license_plate: text('vpPlate'),
    purchase_price: num('vpPurchasePrice'), purchase_odometer: num('vpPurchaseOdo') ?? 0,
    registration_date: day('vpRegDate'), delivery_date: day('vpDeliveryDate'),
    insurance_company: text('vpInsurer'), insurance_policy: text('vpPolicy'),
    insurance_coverage: text('vpInsCoverage'), insurance_assistance_phone: text('vpInsPhone'), insurance_renewal_date: day('vpInsRenewal'),
    trim: text('vpTrim'), color: vpColourValue(), env_label: byId('vpEnvLabel').value || null,
    tyre_front_size: text('vpTyreFrontSize'), tyre_rear_size: text('vpTyreRearSize'),
    tyre_front_pressure_bar: num('vpTyreFrontBar'), tyre_rear_pressure_bar: num('vpTyreRearBar'),
  };
  for (const [key, id] of [['battery_capacity_kwh', 'vpCapacity'], ['fuel_tank_liters', 'vpTank'], ['charge_loss_pct', 'vpChargeLoss']]) {
    const n = num(id);
    if (n !== null) body[key] = n;
  }
  body.fuel_type = byId('vpFuelType').value;
  if (v.is_manual) {
    const chassis = byId('vpVin').value.replace(/\s+/g, '').toUpperCase();
    if (chassis && !VP_CHASSIS_RE.test(chassis)) {
      vpRevealField(byId('vpVin'));
      return fieldError('vpVin', 'El número de bastidor debe tener entre 11 y 17 letras o números.');
    }
    body.chassis_number = chassis || null;
  }
  const btn = byId('vpSave');
  btn.disabled = true;
  try {
    if (vpNameInEbro(v) && body.name !== v.name) body.name = await vpRenameInEbro(v, body.name);
    const res = await fetch(`/api/vehicles/${v.vin}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    // In words for a person: it showed the internal name of the field («purchase_price: …») or a bare status (QA audit M3)
    if (!res.ok) throw new Error(apiErrorText(res, data));
    replaceVehicle(data);
    showToast('Ficha del coche guardada', 'success');
    if (typeof renderCarFigure === 'function' && typeof latestTelemetryData !== 'undefined' && latestTelemetryData) renderCarFigure(latestTelemetryData);   // its new colour
    loadVehicleProfile();                                               // the brand decides the model field
    if (typeof loadMaintenance === 'function') loadMaintenance();      // dates and brand change the official plan and the ITV
  } catch (e) {
    showToast(t('No se pudo guardar: {p0}', {p0: readableError(e)}), 'error', 6000);
  } finally {
    btn.disabled = false;
  }
}

/** Replaces the vehicle in the in-memory list and refreshes whatever shows it. */
function replaceVehicle(updated) {
  const i = (allVehiclesList || []).findIndex((x) => x.vin === updated.vin);
  if (i !== -1) allVehiclesList[i] = updated;
  const sel = document.getElementById('vehicleSelector');
  if (sel) Array.from(sel.options).forEach((o) => { if (o.value === updated.vin) o.innerText = vehicleLabel(updated); });
  updateVehicleHeaderInfo(updated);
  if (typeof applyVehicleCapabilities === 'function') applyVehicleCapabilities();
}

// ───────────────────────── Photo ─────────────────────────
async function uploadVehiclePhoto(file) {
  const v = currentVehicle();
  if (!v || !file) return;
  if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) { showToast('La foto debe ser JPG, PNG o WebP.', 'warning'); return; }
  if (file.size > 6 * 1024 * 1024) { showToast('La foto pesa más de 6 MB.', 'warning'); return; }
  const form = new FormData();
  form.append('file', file);
  try {
    const res = await fetch(`/api/vehicles/${v.vin}/photo`, { method: 'POST', body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(apiErrorText(res, data));              // words, not the status code (QA audit M3)
    replaceVehicle(data);
    renderPhoto(data);
    showToast('Foto actualizada', 'success');
    if (typeof loadStorageUsage === 'function') loadStorageUsage();
  } catch (e) {
    showToast(t('No se pudo subir la foto: {p0}', {p0: readableError(e)}), 'error', 6000);
  }
}

async function removeVehiclePhoto() {
  const v = currentVehicle();
  if (!v || !await confirmDialog('¿Quitar la foto del coche?', { confirmText: 'Quitar', danger: true })) return;
  try {
    const data = await apiJson('DELETE', `/api/vehicles/${v.vin}/photo`);
    replaceVehicle(data);
    renderPhoto(data);
    if (typeof loadStorageUsage === 'function') loadStorageUsage();
  } catch (e) {
    showToast(t('No se pudo quitar: {p0}', {p0: readableError(e)}), 'error');
  }
}

document.addEventListener('DOMContentLoaded', () => {
  byId('vpPhotoPick')?.addEventListener('click', () => byId('vpPhotoInput').click());
  byId('vpPhotoInput')?.addEventListener('change', (e) => { uploadVehiclePhoto(e.target.files[0]); e.target.value = ''; });
  byId('vpPhotoRemove')?.addEventListener('click', removeVehiclePhoto);
});

/* Factory figures of the known models (services/vehicle_profiles.py, one table for the server and the sheet; each says its brand):
 * chosen from the list, they fill the sheet (the person can still correct them). Models without an entry leave the fields as they
 * are. Loaded once at start: the model lists of Omoda, Jaecoo and Chery come from it. */
let ebroModelSpecs = null;
async function loadModelSpecs() {
  if (ebroModelSpecs) return ebroModelSpecs;
  try {
    ebroModelSpecs = await apiJson('GET', '/api/vehicles/specs');
  } catch (e) { ebroModelSpecs = null; return {}; }      // tried again next time (a page opened before signing in)
  return ebroModelSpecs;
}
/** The card «Manual del propietario»: a link to the model's PDF on its maker's own site (the server lists them with the model's
 *  figures, and names the car's model as that list does: `model_key`). */
async function vpRenderManual(v) {
  const card = byId('vpManualCard');
  if (!card) return;
  const model = (v && v.model_key) || null;
  const spec = model ? (await loadModelSpecs())[model] : null;
  const fuses = byId('vpFusesCard');
  if (fuses) fuses.hidden = !(spec && spec.fuses);                 // the model's fuse boxes, when EVbro knows them (features/fuses.js)
  card.hidden = !(spec && spec.manual_url);
  if (card.hidden) return;
  card.href = spec.manual_url;
  byId('vpManualText').textContent = t('El oficial del {p0}, en PDF ({p1} MB).', { p0: model, p1: spec.manual_mb });
}
async function vpOnModelChange() {
  const other = byId('vpModel').value === VP_MODEL_OTHER;
  byId('vpModelText').hidden = !other;
  if (other) { byId('vpModelText').focus(); vpRenderColour(); return; }
  vpRenderColour();                                   // the new model's paints (the colour already chosen stays if it has it)
  const spec = (await loadModelSpecs())[byId('vpModel').value];
  if (!spec || String(spec.brand || '').toLowerCase() !== vpBrandValue().toLowerCase()) return;
  byId('vpEnvLabel').value = spec.env_label;
  if (spec.fuel_tank_liters != null) byId('vpTank').value = spec.fuel_tank_liters;
  byId('vpCapacity').value = spec.battery_capacity_kwh;
  byId('vpFuelType').value = spec.fuel_type;
  if (typeof showToast === 'function') showToast('Datos del modelo rellenados.', 'info', 3500);
}

document.addEventListener('DOMContentLoaded', () => { byId('vpBrand')?.addEventListener('change', vpOnBrandChange);
  byId('vpModel')?.addEventListener('change', vpOnModelChange);
  byId('vpBrandOther')?.addEventListener('input', () => { vpSyncModelField(); vpRenderColour(); });
  byId('vpColorSelect')?.addEventListener('change', vpOnColourChange);
});

document.addEventListener('DOMContentLoaded', initVehicleFolds);

/** The call button next to the assistance phone: a `tel:` link that only shows when there is a number. */
function updateInsurancePhoneLink() {
  const input = document.getElementById('vpInsPhone');
  const link = document.getElementById('vpInsPhoneCall');
  if (!input || !link) return;
  const digits = (input.value || '').replace(/[^\d+]/g, '');
  link.hidden = digits.length < 3;
  link.href = `tel:${digits}`;
}
document.addEventListener('DOMContentLoaded', () => {
  const input = document.getElementById('vpInsPhone');
  if (input) input.addEventListener('input', updateInsurancePhoneLink);
});

registerTab('vehicle', () => {       // «Coches» (the car picker and the car sheet): what its tab loads when shown (core/navigation.js)
  if (typeof renderOwnCars === 'function') renderOwnCars();
  loadVehicleProfile();
});
