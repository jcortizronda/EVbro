/* EVbro — Linked accounts (Ajustes → Cuentas): who else can use your cars and with which permission, and cars without an Ebro account.
 * Only managers (and the admin, in their own space) see this. Levels: view < edit < control; the owner is always you.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let accMembers = [];
const LEVEL_LABELS = { '': 'Sin acceso', view: 'Ver', edit: 'Ver y editar', view_control: 'Ver y controlar', control: 'Ver, editar y controlar' };

function ownCars() { return (allVehiclesList || []).filter((v) => v.access_level === 'owner'); }

/** Coches → «Tus coches»: tapping one makes it the car the whole app works on. A manager's are the cars it owns, with how many
 *  it may have. A member's are the cars shared with it, each with what it may do there: it used to read «Todavía no tienes ningún
 *  coche» over the sheet of the car it was looking at, beside a button to add one that the server refuses (QA, 29-11-2026). */
function renderOwnCars() {
  const box = byId('accCars');
  if (!box) return;
  const info = window.accountInfo || {};
  const member = info.role === 'member';
  const cars = member ? (allVehiclesList || []) : ownCars();
  byId('accCarsLimit').textContent = member ? '' : limitText(info.vehicleLimit, cars.length, t('coche'), t('coches'));
  const level = (c) => (member && LEVEL_LABELS[c.access_level] ? `<span class="acc-badge">${LEVEL_LABELS[c.access_level]}</span>` : '');
  box.innerHTML = cars.length ? cars.map((c) => `
    <button type="button" class="car-pick ${c.vin === currentVin ? 'is-current' : ''}" data-on-click="selectVehicle('${c.vin}')" aria-pressed="${c.vin === currentVin}">
      <div class="acc-row-top"><div><div class="acc-name">${escapeHtml(c.name || 'Ebro')}</div>
        <div class="acc-badges"><span class="acc-badge">${escapeHtml(c.model || '')}</span><span class="acc-badge">${c.is_manual ? 'Sin cuenta conectada' : 'Cuenta conectada'}</span>${level(c)}</div></div></div>
      ${c.vin === currentVin ? '<span class="car-pick-check">Elegido</span>' : ''}
    </button>`).join('')
    : `<div class="acc-empty">${member ? 'Todavía no se ha compartido ningún coche contigo. Pídeselo a quien gestiona la cuenta.' : 'Todavía no tienes ningún coche.'}</div>`;
}

async function loadAccounts() {
  if (!byId('accMembers') || featureOff('members')) return;
  try {
    accMembers = await fetch('/api/members').then((r) => (r.ok ? r.json() : []));
    renderAccounts();
  } catch (e) {
    console.warn('Could not load the linked accounts:', e);
  }
}

function limitText(n, used, one, many) {
  if (n === undefined || n === null) return '';
  const noun = t(used === 1 ? one : many);          // the noun through t() too: «1 coche (no limit)» in English (QA audit M6)
  return n < 0 ? t('{p0} {p1} (sin límite)', {p0: used, p1: noun}) : t('{p0} de {p1} {p2}', { p0: used, p1: n, p2: t(many) });
}

function renderAccounts() {
  const info = window.accountInfo || {};
  const cars = ownCars();
  byId('accMembersLimit').textContent = limitText(info.memberLimit, accMembers.length, t('cuenta asociada'), t('cuentas asociadas'));

  byId('accMembers').innerHTML = accMembers.length ? accMembers.map((m) => {
    const links = cars.map((c) => {
      const cur = (m.access.find((a) => a.vin === c.vin) || {}).level || '';
      return `<label class="acc-link"><span>${escapeHtml(c.name || 'Ebro')}</span>
        <select class="form-control" data-on-change="setMemberLevel('${c.vin}', ${m.id}, this.value)" aria-label="Permiso de ${escapeHtml(m.username)} sobre ${escapeHtml(c.name || 'Ebro')}">
          ${Object.entries(LEVEL_LABELS).map(([k, l]) => `<option value="${k}" ${k === cur ? 'selected' : ''}>${l}</option>`).join('')}
        </select></label>`;
    }).join('');
    return `<div class="acc-row">
      <div class="acc-row-top"><div><div class="acc-name">${escapeHtml(m.username)}</div>
        <div class="acc-badges">${m.is_active ? '' : '<span class="acc-badge is-off">Desactivada</span>'}
          ${m.last_login ? `<span class="acc-badge">${t('Último acceso: {p0}', { p0: serverDate(m.last_login).toLocaleDateString(I18n.locale) })}</span>` : '<span class="acc-badge">Nunca ha entrado</span>'}</div></div></div>
      <div class="acc-links">${links || '<div class="acc-empty">Añade un coche para poder compartirlo.</div>'}</div>
      <div class="acc-actions">
        <button type="button" class="btn-secondary btn-sm" data-on-click="toggleMemberActive(${m.id}, ${!m.is_active})">${m.is_active ? 'Desactivar' : 'Activar'}</button>
        <button type="button" class="btn-secondary btn-sm" data-on-click="resetMemberPassword(${m.id})">Nueva contraseña</button>
        <button type="button" class="btn-secondary btn-sm is-danger danger" data-on-click="removeMember(${m.id}, ${escapeHtml(JSON.stringify(String(m.username)))})">Borrar</button>
      </div></div>`;
  }).join('') : '<div class="acc-empty">No has creado ninguna cuenta asociada.</div>';
}

async function setMemberLevel(vin, memberId, level) {
  try {
    if (level) await apiJson('PUT', `/api/vehicles/${vin}/access/${memberId}`, { level });
    else await apiJson('DELETE', `/api/vehicles/${vin}/access/${memberId}`);
    showToast('Permiso actualizado', 'success');
    loadAccounts();
  } catch (e) { showToast(t('No se pudo cambiar el permiso: {p0}', {p0: e.message}), 'error', 6000); loadAccounts(); }
}

async function toggleMemberActive(id, value) {
  try { await apiJson('PATCH', `/api/members/${id}`, { is_active: value }); loadAccounts(); } catch (e) { showToast(e.message, 'error'); }
}
async function resetMemberPassword(id) {
  const pw = await promptDialog('Mínimo 10 caracteres. Se cerrarán sus sesiones.', { title: 'Contraseña nueva', type: 'password', autocomplete: 'new-password', confirmText: 'Cambiar' });
  if (!pw) return;
  try { await apiJson('PATCH', `/api/members/${id}`, { new_password: pw }); showToast('Contraseña cambiada', 'success'); } catch (e) { showToast(e.message, 'error', 6000); }
}
async function removeMember(id, name) {
  if (!await confirmDialog(t('¿Borrar la cuenta «{p0}»? Perderá el acceso a tus coches. Los datos de los coches no se borran.', {p0: name}), { confirmText: 'Borrar', danger: true })) return;
  try { await apiJson('DELETE', `/api/members/${id}`); loadAccounts(); } catch (e) { showToast(e.message, 'error'); }
}

// ───────────────────────── Modals ─────────────────────────
function openMemberModal() {
  for (const id of ['memUser', 'memPass', 'memOwnPass']) byId(id).value = '';
  byId('memberModal').classList.add('open');
}
function closeMemberModal() { byId('memberModal').classList.remove('open'); }

async function saveMember() {
  try {
    await apiJson('POST', '/api/members', { username: byId('memUser').value.trim(), password: byId('memPass').value, current_password: byId('memOwnPass').value });
    closeMemberModal();
    showToast('Cuenta creada. Ahora asígnale un coche.', 'success', 6000);
    loadAccounts();
  } catch (e) { showToast(t('No se pudo crear: {p0}', {p0: e.message}), 'error', 6000); }
}

/** The brand list is the car sheet's («EBRO» first, then the usual brands, then «Otra…»): one list, copied at open time. */
function manFillBrands() {
  const sel = byId('manBrand');
  sel.innerHTML = '';
  document.querySelectorAll('#vpBrand option:not([data-extra])').forEach((o) => sel.add(new Option(o.textContent, o.value)));
  sel.value = 'EBRO';
}
function manBrandValue() {
  const sel = byId('manBrand');
  return sel.value === VP_BRAND_OTHER ? byId('manBrandOther').value.trim() : sel.value;
}
/** The brand's models (the car sheet's lists, features/vehicle-profile.js): Ebro's closed list, Omoda/Jaecoo/Chery's plus «Otro
 *  modelo…», and a text box for any other brand. */
function manOnBrandChange() {
  const other = byId('manBrand').value === VP_BRAND_OTHER;
  byId('manBrandOther').hidden = !other;
  const brand = manBrandValue();
  const ebro = brand.toLowerCase() === 'ebro';
  const models = vpKnownModels(brand);
  const sel = byId('manModel');
  sel.replaceChildren(...models.map((m) => new Option(m, m)), ...(ebro || !models.length ? [] : [new Option(t('Otro modelo…'), VP_MODEL_OTHER)]));
  if (ebro) sel.value = 'S900 PHEV';
  sel.hidden = !models.length;
  byId('manModelText').hidden = models.length > 0;
  manOnModelChange();
  if (other) byId('manBrandOther').focus();
}
/** «Otro modelo…» opens the text box; a known model sets the engine (unless the person chose it): an Ebro is a PHEV, an
 *  electric Omoda or Jaecoo an EV, and any other brand petrol unless said otherwise. */
function manOnModelChange() {
  const sel = byId('manModel');
  const typed = sel.hidden || sel.value === VP_MODEL_OTHER;
  byId('manModelText').hidden = !typed;
  if (!sel.hidden && sel.value === VP_MODEL_OTHER) byId('manModelText').focus();
  if (byId('manFuel').dataset.touched) return;
  const spec = !typed && ebroModelSpecs ? ebroModelSpecs[sel.value] : null;
  byId('manFuel').value = spec ? spec.fuel_type : (manBrandValue().toLowerCase() === 'ebro' ? 'phev' : 'gasoline');
}

function openManualVehicleModal() {
  byId('manName').value = '';
  manFillBrands();
  byId('manBrandOther').value = '';
  byId('manModelText').value = '';
  if (!ebroModelSpecs) loadModelSpecs().then(() => manOnBrandChange());   // the other brands' lists come with the factory figures
  delete byId('manFuel').dataset.touched;
  byId('manFuel').onchange = () => { byId('manFuel').dataset.touched = '1'; };
  manOnBrandChange();
  byId('manualVehicleModal').classList.add('open');
}
function closeManualVehicleModal() { byId('manualVehicleModal').classList.remove('open'); }

async function saveManualVehicle() {
  const name = byId('manName').value.trim();
  if (!name) { showToast('Ponle un nombre al coche.', 'warning'); return; }
  const brand = manBrandValue();
  if (!brand) { showToast('Indica la marca del coche.', 'warning'); return; }
  const sel = byId('manModel');
  const model = !sel.hidden && sel.value !== VP_MODEL_OTHER ? sel.value : byId('manModelText').value.trim();
  if (!model) { showToast('Indica el modelo del coche.', 'warning'); return; }
  try {
    const created = await apiJson('POST', '/api/vehicles', { name, brand, model, fuel_type: byId('manFuel').value });
    closeManualVehicleModal();
    showToast('Coche añadido y elegido', 'success');
    await loadVehicles();
    selectVehicle(created.vin);                       // the new car becomes the one the app works on
    renderOwnCars();
  } catch (e) { showToast(t('No se pudo añadir: {p0}', {p0: e.message}), 'error', 6000); }
}

/** Car sheet → danger zone: deletes the car and everything recorded about it. */
async function deleteCurrentVehicle() {
  const v = currentVehicle();
  if (!v) return;
  const typed = await promptDialog(t('Se borra con todo su historial y no se puede deshacer. Escribe su nombre para confirmar.'), { title: t('¿Borrar «{p0}»?', {p0: v.name}), placeholder: v.name || '', confirmText: 'Borrar', danger: true, maxLength: 100 });
  if (typed === null) return;
  if (typed.trim() !== (v.name || '').trim()) { showToast('El nombre no coincide: no se ha borrado nada.', 'warning', 5000); return; }
  try {
    await apiJson('DELETE', `/api/vehicles/${v.vin}`);
    showToast('Coche borrado', 'success');
    currentVin = null;
    await loadVehicles();
    switchTab('overview');
  } catch (e) { showToast(t('No se pudo borrar: {p0}', {p0: e.message}), 'error', 6000); }
}
