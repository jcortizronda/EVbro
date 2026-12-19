/* EVbro — admin console. No dependencies on the rest of the web app: it is another application, on another port.
 * The admin manages accounts, limits and server settings; of the managers it only sees counts and status, never their cars.
 * All text coming from the server is rendered with textContent (never innerHTML) and there are no inline handlers (CSP).
 * An installation may add tabs and controls of its own (app/extensions/*.js, loaded after this file): `addTab`, `tabLoaders`,
 * `allLoaders`, `AUDIT_LABELS`, `sortableTable` and the helpers below are what they use. */
'use strict';

const $ = (id) => document.getElementById(id);
let setupRequired = false;
let setupInfo = {};
let managers = [];

/** Builds an element: h('button', {class: 'ghost', onclick: fn}, 'text', childNode). */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (v !== false && v !== null && v !== undefined) el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}

let toastTimer = null;
function toast(msg, isError = false, ms = 4500) {
  const t = $('toast');
  t.textContent = msg;
  t.className = isError ? 'toast error' : 'toast';
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}

async function api(url, method = 'GET', body) {
  const res = await fetch(url, { method, credentials: 'same-origin', headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !url.startsWith('/api/auth/')) { showAuth(); throw new Error('Sesión caducada.'); }
  if (!res.ok) throw new Error(Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join(' · ') : (data.detail || `HTTP ${res.status}`));
  return data;
}

const fmtDate = (iso) => (iso ? new Date(iso).toLocaleDateString(I18n.locale) : '—');
const limit = (n) => (n < 0 ? '∞' : String(n));
const storageLimit = (mb) => (mb < 0 ? 'sin límite' : `${Number(mb).toLocaleString(I18n.locale)} MB`);
/** Empty field = null (the server default); otherwise an integer, or NaN when it is not a number. */
const optionalInt = (id) => { const raw = $(id).value.trim(); return raw === '' ? null : parseInt(raw, 10); };

// ───────────────────────── field help: a «?» after a label that shows or hides what the field means ─────────────────────────
// A tooltip alone does not work on a phone (owner, 01-12-2026): the button opens the explanation under the field with a tap, a click,
// Enter or Space, and its `title` repeats it for the mouse.
let helpCount = 0;
/** Gives a field (a label holding a span with its name and the input) a «?» button after its name that shows or hides `help` right after the
 * label; in an `.inline-form` the explanation takes a whole row. `field`: the input or select, or its id. `help`: a `.field-help`
 * element already in the page (index.html, `data-help-for`: translated like any other text) or a text already in the page's
 * language (an extension passes its own). The label keeps naming the field alone (`aria-labelledby`) and the explanation describes
 * it (`aria-describedby`), open or not. Returns the explanation's element. */
function fieldHelp(field, help) {
  const input = typeof field === 'string' ? $(field) : field;
  const label = input && input.closest('label');
  const name = label && label.querySelector(':scope > span');
  if (!name || label.querySelector('.help-btn')) return null;
  const n = ++helpCount;
  if (!input.id) input.id = 'help-field-' + n;
  if (!name.id) name.id = input.id + '-name';
  const box = typeof help === 'string' ? h('p', {}, help) : help;
  const text = box.textContent.trim().replace(/\s+/g, ' ');
  box.id = box.id || input.id + '-help';
  box.classList.add('field-help');
  box.hidden = true;
  box.prepend(h('strong', { class: 'field-help-name' }, name.textContent.trim()), ' ');    // on a computer it may sit a row below
  label.after(box);
  const what = h('span', { class: 'sr-only', id: input.id + '-what' }, 'Qué significa');
  const btn = h('button', { type: 'button', class: 'help-btn', 'aria-expanded': 'false', 'aria-controls': box.id,
    'aria-labelledby': what.id + ' ' + name.id, title: text }, h('span', { 'aria-hidden': 'true' }, '?'), what);
  const row = h('span', { class: 'label-row' });
  name.replaceWith(row);
  row.append(name, btn);
  label.htmlFor = input.id;                       // a button is labelable too: the label must keep pointing at the field
  input.setAttribute('aria-labelledby', name.id);
  input.setAttribute('aria-describedby', [input.getAttribute('aria-describedby'), box.id].filter(Boolean).join(' '));
  const toggle = (open) => { box.hidden = !open; btn.setAttribute('aria-expanded', String(open)); };
  btn.addEventListener('click', () => toggle(box.hidden));
  btn.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && !box.hidden) { ev.preventDefault(); ev.stopPropagation(); toggle(false); } });
  return box;
}
document.querySelectorAll('.field-help[data-help-for]').forEach((el) => fieldHelp(el.dataset.helpFor, el));

// ───────────────────────── own dialog (no browser alert / confirm / prompt) ─────────────────────────
let askResolve = null;
/** Opens the console's dialog. Without `input` it resolves true/false; with it, the text or null when cancelled. */
function ask(message, { title = 'Confirmar', okText = 'Aceptar', danger = false, input = null } = {}) {
  const dlg = $('dlgAsk');
  $('askTitle').textContent = title;
  $('askMessage').textContent = message;
  $('askField').hidden = !input;
  if (input) {
    $('askLabel').textContent = input.label || '';
    $('askInput').type = input.type || 'text';
    $('askInput').value = input.value || '';
    $('askInput').placeholder = input.placeholder || '';
    $('askInput').autocomplete = input.autocomplete || 'off';
  }
  $('askOk').textContent = okText;
  $('askOk').className = danger ? 'danger' : 'primary';
  if (askResolve) askResolve(input ? null : false);
  dlg.showModal();
  if (input) setTimeout(() => $('askInput').focus(), 30);
  return new Promise((resolve) => { askResolve = (v) => { askResolve = null; if (dlg.open) dlg.close(); resolve(v); }; });
}
const confirmAsk = (message, opts = {}) => ask(message, opts);
const promptAsk = (message, opts = {}) => ask(message, { ...opts, input: opts.input || { } });
$('formAsk').addEventListener('submit', (ev) => { ev.preventDefault(); if (askResolve) askResolve($('askField').hidden ? true : $('askInput').value); });
$('askCancel').addEventListener('click', () => { if (askResolve) askResolve($('askField').hidden ? false : null); });
$('dlgAsk').addEventListener('cancel', (ev) => { ev.preventDefault(); if (askResolve) askResolve($('askField').hidden ? false : null); });

// ───────────────────────── sign-in ─────────────────────────
function showAuth() {
  $('viewApp').hidden = true;
  $('who').hidden = true;
  $('viewAuth').hidden = false;
  $('authTitle').textContent = setupRequired ? 'Crear el administrador' : 'Iniciar sesión';
  $('authHint').textContent = setupRequired
    ? 'Aún no hay administrador. Escribe el código de configuración que aparece en el log del servidor (docker compose logs app) y elige tu usuario y contraseña. El administrador no tiene coches: gestiona el servidor.'
    : 'Solo para el administrador del servidor.';
  $('rowCode').hidden = !setupRequired;
  $('rowPass2').hidden = !setupRequired;
  $('rowCatalog').hidden = !setupRequired || !setupInfo.catalog_server;
  $('rowTelemetry').hidden = !setupRequired || !setupInfo.telemetry_available;
  if (setupInfo.catalog_server) $('setupCatalogServer').textContent = setupInfo.catalog_server.replace(/^https?:\/\//, '');
  $('authSubmit').textContent = setupRequired ? 'Crear administrador y entrar' : 'Entrar';
  $('authPass').autocomplete = setupRequired ? 'new-password' : 'current-password';
  $('authError').hidden = true;
}

function showApp(username) {
  $('viewAuth').hidden = true;
  $('viewApp').hidden = false;
  $('who').hidden = false;
  $('whoName').textContent = username;
  loadAll();
}

async function init() {
  try {
    const s = await api('/api/auth/status');
    setupRequired = s.setup_required;
    setupInfo = s;
    if (s.authenticated) showApp(s.username); else showAuth();
  } catch (e) { showAuth(); $('authError').textContent = 'No hay conexión con el servidor.'; $('authError').hidden = false; }
}

$('authForm').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const username = $('authUser').value.trim();
  const password = $('authPass').value;
  const fail = (m) => { $('authError').textContent = m; $('authError').hidden = false; };
  if (!username || !password) return fail('Escribe el usuario y la contraseña.');
  if (setupRequired && password !== $('authPass2').value) return fail('Las contraseñas no coinciden.');
  try {
    const picked = (name) => { const el = document.querySelector(`input[name="${name}"]:checked`); return el ? el.value : null; };
    const tel = picked('setupTelemetry');
    const body = setupRequired ? { username, password, setup_code: $('authCode').value.trim(),
      catalog: setupInfo.catalog_server ? picked('setupCatalog') : null, telemetry: tel === null ? null : tel === 'yes' } : { username, password };
    if (setupRequired && body.catalog === 'online') { $('authSubmit').disabled = true; $('authSubmit').textContent = t('Creando y conectando al catálogo…'); }
    let r;
    try { r = await api(setupRequired ? '/api/auth/setup' : '/api/auth/login', 'POST', body); } finally { $('authSubmit').disabled = false; }
    $('authPass').value = ''; $('authPass2').value = '';
    setupRequired = false;
    showApp(r.username);
    if (r.catalog_error) toast(t('La cuenta está creada, pero no se pudo conectar al catálogo del proyecto: {p0} Puedes reintentarlo en «Origen del catálogo de este servidor».', {p0: r.catalog_error}), true, 12000);
  } catch (e) { fail(e.message); }
});

$('btnLogout').addEventListener('click', async () => { try { await api('/api/auth/logout', 'POST'); } catch (e) { /* does not matter */ } init(); });
$('btnPassword').addEventListener('click', async () => {
  const current = await promptAsk('Escribe tu contraseña actual.', { title: 'Cambiar contraseña', okText: 'Siguiente', input: { label: 'Contraseña actual', type: 'password', autocomplete: 'current-password' } });
  if (!current) return;
  const next = await promptAsk('Mínimo 10 caracteres. Se cerrarán tus otras sesiones.', { title: 'Cambiar contraseña', okText: 'Cambiar', input: { label: 'Contraseña nueva', type: 'password', autocomplete: 'new-password' } });
  if (!next) return;
  try { await api('/api/auth/password', 'POST', { current_password: current, new_password: next }); toast('Contraseña cambiada.'); } catch (e) { toast(e.message, true, 7000); }
});

// ───────────────────────── sortable tables ─────────────────────────
/** Lets a table be sorted by its columns. A header `<th data-sort="num|date|text">` gets a button around its name; the first click
 *  sorts by that column with the largest or latest first (a text column: A→Z), the next one the other way round, and the `<th>` says
 *  which with `aria-sort` (the sheet draws the triangle from it: the header's text stays its name alone). Each cell says what it
 *  sorts by in `data-sort-value` (the number, the bytes, the ISO date: never the formatted text); without it a text column uses what
 *  the cell shows, and a cell with no value («Nunca», «—») stays last whichever the direction. Equal values keep the order they
 *  were rendered in, which is also the order until a header is clicked; the choice is applied again whenever the rows are replaced,
 *  so the code that fills the table needs to know nothing about it. `table`: the element or its id. `onSort(rows)`: called with the
 *  rows in their new order every time they are put in order. */
function sortableTable(table, { onSort = null } = {}) {
  const el = typeof table === 'string' ? $(table) : table;
  const body = el && el.tBodies[0];
  if (!body || !el.tHead || el.dataset.sortable) return;
  el.dataset.sortable = 'true';
  const heads = [...el.tHead.rows[0].cells];
  const first = (type) => (type === 'text' ? 'ascending' : 'descending');
  const rendered = new WeakMap();                  // row → its place as the table was filled
  let active = null;                               // { index, type, dir } once a header has been clicked
  const stamp = () => [...body.rows].forEach((row, i) => rendered.set(row, i));
  const valueOf = (row, index, type) => {
    const cell = row.cells[index];
    if (!cell) return null;
    const raw = cell.dataset.sortValue;
    if (type === 'text') { const text = (raw === undefined ? cell.textContent : raw).trim(); return text && text !== '—' ? text : null; }
    if (raw === undefined || raw === '') return null;
    const n = type === 'date' ? Date.parse(raw) : Number(raw);
    return Number.isNaN(n) ? null : n;
  };
  const apply = () => {
    if (!active) return;
    const { index, type, dir } = active, sign = dir === 'ascending' ? 1 : -1;
    const rows = [...body.rows].map((row) => ({ row, v: valueOf(row, index, type), at: rendered.get(row) || 0 }));
    rows.sort((a, b) => {
      if (a.v === null || b.v === null) return a.v === b.v ? a.at - b.at : (a.v === null ? 1 : -1);
      const c = type === 'text' ? a.v.localeCompare(b.v, I18n.locale, { numeric: true, sensitivity: 'base' }) : a.v - b.v;
      return c ? sign * c : a.at - b.at;
    });
    body.append(...rows.map((r) => r.row));
    watcher.takeRecords();                         // its own reordering is not a new filling of the table
    if (onSort) onSort(rows.map((r) => r.row));
  };
  const watcher = new MutationObserver(() => { stamp(); apply(); });
  heads.forEach((th, index) => {
    const type = th.dataset.sort;
    if (!type) return;
    const btn = h('button', { type: 'button', class: 'th-sort', title: t('Ordenar por esta columna') });
    btn.append(...th.childNodes);
    th.append(btn);
    btn.addEventListener('click', () => {
      active = { index, type, dir: active && active.index === index ? (active.dir === 'ascending' ? 'descending' : 'ascending') : first(type) };
      heads.forEach((other) => other.removeAttribute('aria-sort'));
      th.setAttribute('aria-sort', active.dir);
      apply();
    });
  });
  stamp();
  watcher.observe(body, { childList: true });
}

// ───────────────────────── tabs ─────────────────────────
// The tab pattern whole (accessibility audit B-6: tablist without panels): each tab controls its panel (index.html), the arrows,
// Home and End move between the visible tabs and open the one reached
document.querySelector('.tabs[role="tablist"]')?.addEventListener('keydown', (e) => {
  const tabs = [...document.querySelectorAll('.tab')].filter((t) => !t.hidden);
  const i = tabs.indexOf(document.activeElement);
  if (i < 0) return;
  const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
  if (next === undefined) return;
  e.preventDefault();
  const tab = tabs[(next + tabs.length) % tabs.length];
  tab.focus();
  tab.click();
});
const tabLoaders = { audit: () => loadAudit(), managers: () => { loadExitSurveys(); loadBrakes(); } };     // tab → what to load when it is opened
const allLoaders = [];                                                                   // extensions: more to load with loadAll()

function showTab(name) {
  document.querySelectorAll('.tab').forEach((t) => { const on = t.dataset.tab === name; t.classList.toggle('is-active', on); t.setAttribute('aria-selected', String(on)); });
  document.querySelectorAll('#viewApp > .pane').forEach((pane) => { pane.hidden = pane.id !== `tab${name[0].toUpperCase()}${name.slice(1)}`; });
  if (tabLoaders[name]) tabLoaders[name]();
}
document.querySelector('.tabs[role="tablist"]')?.addEventListener('click', (e) => {
  const tab = e.target.closest('.tab');
  if (tab) showTab(tab.dataset.tab);
});

/** A tab of an extension: its button goes among the others by `order` (data-order: Gestores 10, Servidor 50, Catálogo 60, Registro 90) and its
 *  panel holds `html` (static markup of the extension, never text from the server). Returns the panel. */
function addTab(name, label, order, html, { onShow = null, onLoad = null } = {}) {
  const id = name[0].toUpperCase() + name.slice(1);
  const nav = document.querySelector('.tabs[role="tablist"]');
  const next = [...nav.querySelectorAll('.tab')].find((t) => Number(t.dataset.order) > order);
  nav.insertBefore(h('button', { type: 'button', role: 'tab', class: 'tab', id: `tabBtn${id}`, 'aria-controls': `tab${id}`, 'data-tab': name,
    'data-order': order, 'aria-selected': 'false' }, label), next || null);
  const pane = h('section', { id: `tab${id}`, class: 'pane', role: 'tabpanel', 'aria-labelledby': `tabBtn${id}`, hidden: true });
  pane.innerHTML = html;
  $('tabAudit').before(pane);
  if (onShow) tabLoaders[name] = onShow;
  if (onLoad) allLoaders.push(onLoad);
  return pane;
}

async function loadAll() { await Promise.all([loadManagers(), loadExitSurveys(), loadBrakes(), loadServer(), loadCatalogSource(), loadCatalog(), loadAudit(), loadTelemetry(), ...allLoaders.map((f) => f())]); }

// ───────────────────────── managers ─────────────────────────
async function loadManagers() {
  try { managers = await api('/api/admin/users'); } catch (e) { return; }
  const body = $('tblManagers').querySelector('tbody');
  body.replaceChildren();
  const rows = managers.filter((u) => u.role === 'manager');
  $('emptyManagers').hidden = rows.length > 0;
  for (const u of rows) {
    const chips = [h('span', { class: u.is_active ? 'chip ok' : 'chip off' }, u.is_active ? 'Activo' : 'Desactivado')];
    if (u.read_only) chips.push(h('span', { class: 'chip warn' }, 'Solo lectura'));
    if (u.previews && u.previews.length) chips.push(h('span', { class: 'chip' }, 'Vista previa'));
    // `data-sort-value`: what each column sorts by (sortableTable), the figure and not its text
    const row = h('tr', {},
      h('td', { 'data-sort-value': u.username }, h('strong', {}, u.username)),
      h('td', { class: 'limit', 'data-sort-value': u.vehicle_count }, `${u.vehicle_count} / ${limit(u.vehicle_limit)}`),
      h('td', { class: 'limit', 'data-sort-value': u.member_count }, `${u.member_count} / ${limit(u.member_limit)}`),
      h('td', { class: 'limit', 'data-sort-value': u.storage_used_bytes, title: u.storage_limit_mb === null ? 'Límite por defecto del servidor' : null },
        `${bytes(u.storage_used_bytes)} / ${storageLimit(u.storage_limit_effective_mb)}`),
      h('td', {}, h('span', { class: u.ebro_connected ? 'chip ok' : 'chip' }, u.ebro_connected ? 'Conectada' : 'Sin cuenta')),
      h('td', { 'data-sort-value': u.expires_at }, fmtDate(u.expires_at)),
      h('td', { 'data-sort-value': u.last_login }, u.last_login ? fmtDate(u.last_login) : 'Nunca'),
      h('td', {}, chips),
      h('td', {}, h('div', { class: 'row-actions' },
        h('button', { type: 'button', onclick: () => editLimits(u) }, 'Límites'),
        h('button', { type: 'button', onclick: () => setActive(u, !u.is_active) }, u.is_active ? t('Desactivar') : t('Activar')),
        h('button', { type: 'button', onclick: () => resetPassword(u) }, 'Contraseña'),
        h('button', { type: 'button', class: 'danger', onclick: () => deleteSpace(u) }, 'Borrar espacio'))));
    managerOfRow.set(row, u);
    body.append(row);
  }
  document.dispatchEvent(new CustomEvent('admin:managers'));        // extensions that list the managers too
}

// An extension that adds something to these rows may pair them with `managers` by their position (the rows used to be always in the
// order of the list): when the rows are sorted, the list follows the order on the screen.
const managerOfRow = new WeakMap();
sortableTable('tblManagers', { onSort: (rows) => {
  const shown = rows.map((row) => managerOfRow.get(row)).filter(Boolean);
  managers = [...shown, ...managers.filter((u) => !shown.includes(u))];
} });
$('btnNewManager').addEventListener('click', () => { $('formManager').hidden = false; $('mgrUser').focus(); });
$('btnCancelManager').addEventListener('click', () => { $('formManager').hidden = true; });
$('formManager').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const n = (id) => { const v = parseInt($(id).value, 10); return Number.isNaN(v) ? null : v; };
  try {
    const sto = optionalInt('mgrSto');
    if (Number.isNaN(sto)) { toast('El espacio debe ser un número de MB.', true); return; }
    await api('/api/admin/managers', 'POST', { username: $('mgrUser').value.trim(), password: $('mgrPass').value, vehicle_limit: n('mgrVeh'), member_limit: n('mgrMem'),
      storage_limit_mb: sto });
    toast('Gestor creado. Dale el usuario y la contraseña.');
    $('formManager').reset(); $('mgrVeh').value = 2; $('mgrMem').value = 5; $('formManager').hidden = true;
    loadManagers();
  } catch (e) { toast(e.message, true, 7000); }
});

let limitsUser = null;
/** The checkboxes of the preview features (index.html, `#limPreviews`): one per name the server knows (app/previews.py). */
const previewBoxes = () => [...$('limPreviews').querySelectorAll('input[name=preview]')];
function editLimits(u) {
  limitsUser = u;
  $('limTitle').textContent = t('Límites de «{p0}»', {p0: u.username});
  $('limVeh').value = u.vehicle_limit; $('limMem').value = u.member_limit;
  $('limSto').value = u.storage_limit_mb === null ? '' : u.storage_limit_mb;
  $('limSto').placeholder = t('Por defecto ({p0})', {p0: storageLimit(u.storage_limit_effective_mb)});
  $('limExp').value = u.expires_at ? u.expires_at.slice(0, 10) : ''; $('limRo').checked = !!u.read_only;
  for (const box of previewBoxes()) box.checked = (u.previews || []).includes(box.value);
  $('dlgLimits').showModal();
  $('limMem').focus();
}
$('btnLimCancel').addEventListener('click', () => $('dlgLimits').close());
$('formLimits').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const v = parseInt($('limVeh').value, 10), m = parseInt($('limMem').value, 10), sto = optionalInt('limSto');
  if (Number.isNaN(v) || Number.isNaN(m) || Number.isNaN(sto)) { toast('Los límites deben ser números.', true); return; }
  try {
    await api(`/api/admin/users/${limitsUser.id}`, 'PATCH', { vehicle_limit: v, member_limit: m, storage_limit_mb: sto, read_only: $('limRo').checked,
      expires_at: $('limExp').value ? `${$('limExp').value}T23:59:59` : null, previews: previewBoxes().filter((box) => box.checked).map((box) => box.value) });
    $('dlgLimits').close();
    toast('Límites guardados.');
    loadManagers();
  } catch (e) { toast(e.message, true, 7000); }
});

const setActive = (u, value) => api(`/api/admin/users/${u.id}`, 'PATCH', { is_active: value }).then(loadManagers).catch((e) => toast(e.message, true));

async function resetPassword(u) {
  const pw = await promptAsk(t('Mínimo 10 caracteres. Se cerrará la sesión de «{p0}» en todos los dispositivos.', {p0: u.username}), { title: t('Nueva contraseña para {p0}', {p0: u.username}), okText: 'Cambiar', input: { label: 'Contraseña nueva', type: 'password', autocomplete: 'new-password' } });
  if (!pw) return;
  api(`/api/admin/users/${u.id}`, 'PATCH', { new_password: pw }).then(() => toast('Contraseña cambiada.')).catch((e) => toast(e.message, true, 7000));
}

async function deleteSpace(u) {
  const typed = await promptAsk(t('Se borrará TODO el espacio de «{p0}»: sus coches, historiales, cuentas asociadas y datos. No se puede deshacer.', {p0: u.username}), { title: 'Borrar espacio', okText: 'Borrar', danger: true, input: { label: 'Escribe su nombre de usuario para confirmar', placeholder: u.username } });
  if (typed === null) return;
  api(`/api/admin/users/${u.id}?confirm=${encodeURIComponent(typed.trim())}`, 'DELETE')
    .then((r) => { toast(t('Espacio borrado ({p0} coches, {p1} cuentas asociadas).', {p0: r.removed.vehicles, p1: r.removed.members}), false, 7000); loadManagers(); })
    .catch((e) => toast(e.message, true, 7000));
}

// ───────────────────────── numbers ─────────────────────────
const num = (n) => (n === null || n === undefined ? '—' : Number(n).toLocaleString(I18n.locale));
const bytes = (n) => {
  if (n === null || n === undefined) return '—';
  const u = ['B', 'KB', 'MB', 'GB']; let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
  return `${v.toLocaleString(I18n.locale, { maximumFractionDigits: v < 10 && i ? 1 : 0 })} ${u[i]}`;
};
// ───────────────────────── why accounts are deleted (services/exit_survey.py) ─────────────────────────
// The optional answers of the managers who deleted their own account, with the username they had.
const EXIT_REASONS = {
  not_interested: 'No me interesa el servicio',
  dislike: 'No me gusta el servicio',
  not_working: 'No funciona bien con mi coche',
  missing_features: 'Le faltan funciones que necesito',
  hard_to_use: 'Es difícil de usar',
  privacy: 'Me preocupan mis datos o la seguridad',
  other_app: 'Prefiero otra aplicación',
  sold_car: 'Ya no tengo el coche',
  just_testing: 'Solo estaba probando',
  other: 'Otro motivo',
};
// ───────────────────────── Bloqueos de entrada (the app's sign-in limits) ─────────────────────────
async function loadBrakes() {
  let data;
  try { data = await api('/api/admin/sign-in-brakes'); } catch (e) { return; }
  $('brakesStatus').textContent = data.braked
    ? t('Ahora esperan {p0} (conexiones o usuarios).', {p0: data.braked})
    : t('Ahora no hay nadie esperando.');
  $('btnClearBrakes').disabled = !data.braked;
}
$('btnClearBrakes').addEventListener('click', async () => {
  try {
    const data = await api('/api/admin/sign-in-brakes/clear', 'POST');
    toast(t('Bloqueos quitados: {p0}. Ya pueden volver a intentarlo.', {p0: data.cleared}));
  } catch (e) { toast(e.message, true); }
  loadBrakes();
});

async function loadExitSurveys() {
  let data;
  try { data = await api('/api/admin/exit-surveys'); } catch (e) { return; }
  const ticked = Object.entries(data.reasons).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
  $('exitReasons').replaceChildren(...ticked.map(([key, n]) => h('span', { class: 'chip' }, t(EXIT_REASONS[key] || key), h('strong', {}, String(n)))));
  const body = $('tblExit').querySelector('tbody');
  body.replaceChildren();
  $('emptyExit').hidden = data.entries.length > 0;
  $('tblExit').hidden = data.entries.length === 0;
  for (const e of data.entries) {
    body.append(h('tr', {},
      h('td', { class: 'num' }, e.created_at ? new Date(e.created_at + (e.created_at.endsWith('Z') ? '' : 'Z')).toLocaleString(I18n.locale, { dateStyle: 'short', timeStyle: 'short' }) : '—'),
      h('td', { 'data-i18n-skip': true }, h('strong', {}, e.username || '—')),
      h('td', {}, e.reasons.length ? h('ul', {}, e.reasons.map((key) => h('li', {}, t(EXIT_REASONS[key] || key)))) : '—'),
      h('td', { class: 'exit-comment', 'data-i18n-skip': true }, e.comment || '—'),
      h('td', { class: 'num' }, t('{p0} coches · {p1} cuentas asociadas', { p0: e.vehicles, p1: e.members })),
      h('td', { class: 'num' }, e.account_age_days === null ? '—' : t('{p0} días', { p0: e.account_age_days }))));
  }
}

// ───────────────────────── server ─────────────────────────
const info = (x) => (x.count ? (x.oldest ? t('{p0} guardados, el más antiguo del {p1}', {p0: x.count.toLocaleString(I18n.locale), p1: fmtDate(x.oldest)})
  : t('{p0} guardados', {p0: x.count.toLocaleString(I18n.locale)})) : 'Nada guardado');

// Each retention field: input id → [setting, kind of what it keeps] (the smaller tables since 29-11-2026, operations audit M6)
const RETENTION_FIELDS = {
  retTrips: ['trips_days', 'trips'], retCharges: ['charges_days', 'charges'], retSnap: ['snapshots_days', 'snapshots'],
  retCommands: ['commands_days', 'commands'], retNotices: ['notifications_days', 'notifications'],
  retGeoEvents: ['geofence_events_days', 'geofence_events'], retAdminAudit: ['admin_audit_days', 'admin_audit'],
  retResets: ['password_resets_days', 'password_resets'], retCloudUsage: ['cloud_usage_days', 'cloud_usage'],
  retGeocode: ['geocode_cache_days', 'geocode_cache'],
};

async function loadServer() {
  try {
    const r = await api('/api/settings/retention');
    for (const [id, [setting, kind]] of Object.entries(RETENTION_FIELDS)) {
      $(id).value = r.config[setting];
      $(`${id}Info`).textContent = info(r.stored[kind]);
    }
    // The reset links' period only where this server sends «¿Olvidaste la contraseña?» e-mails (owner, 01-12-2026). Hidden, its
    // value stays in the field, so «Guardar y aplicar» keeps it, and the daily run still applies it.
    const resets = $('retResets').closest('label');
    resets.hidden = !r.password_reset_available;
    if (resets.hidden && $('retResets-help')) {
      $('retResets-help').hidden = true;
      resets.querySelector('.help-btn').setAttribute('aria-expanded', 'false');
    }
    const p = await api('/api/server/polling');
    $('polParked').value = p.poll_interval_parked_min; $('polPlugged').value = p.poll_interval_plugged_min; $('polCharging').value = p.poll_interval_charging_min;
    $('polDriving').value = p.poll_interval_driving_min; $('polIdle').value = p.poll_interval_driving_idle_min;
  } catch (e) { /* no session: the sign-in screen is already shown */ }
}

$('formRetention').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const n = (id) => Math.max(0, Math.min(3650, parseInt($(id).value || '0', 10) || 0));
  if (!await confirmAsk('Se borrará de forma definitiva el historial que supere los plazos nuevos. ¿Continuar?', { title: 'Aplicar plazos', okText: 'Aplicar', danger: true })) return;
  try {
    await api('/api/settings/retention', 'PUT', Object.fromEntries(Object.entries(RETENTION_FIELDS).map(([id, [setting]]) => [setting, n(id)])));
    const run = await api('/api/settings/retention/run', 'POST');
    const total = Object.values(run.deleted || {}).reduce((a, b) => a + b, 0);
    toast(total ? t('Plazos guardados. Se borraron {p0} registros antiguos.', {p0: total}) : 'Plazos guardados.');
    loadServer();
  } catch (e) { toast(e.message, true, 7000); }
});

$('formPolling').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const n = (id) => parseInt($(id).value, 10);
  try {
    await api('/api/server/polling', 'POST', { parked_min: n('polParked'), plugged_min: n('polPlugged'), charging_min: n('polCharging'), driving_min: n('polDriving'), driving_idle_min: n('polIdle') });
    toast('Intervalos de sondeo guardados.');
    loadServer();
  } catch (e) { toast(e.message, true, 7000); }
});

// Once the page is parsed: the extensions' scripts (/ext/*.js, added by admin_app.py after this one, classic and without defer) have
// run by then and registered their tabs and loaders, so the first loadAll() has them all (a fast /api/auth/status used to win the
// race against their download and leave their tabs empty until the next load; interface review of 01-12-2026, B4).
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
else init();


// ───────────────────────── Online catalogue: where this server takes its catalogue from (services/catalog_remote.py) ─────────────────────────
async function loadCatalogSource() {
  let c;
  try { c = await api('/api/admin/catalog/source'); } catch (e) { return; }
  $('srcMode').value = c.source;
  $('srcLink').value = '';
  $('srcLink').placeholder = c.has_link ? t('guardado: {p0}#… (pega otro para cambiarlo)', {p0: c.server || t('enlace')}) : 'ebc_…';
  $('srcLinkInfo').textContent = c.has_link ? t('Deja el campo vacío para conservar la clave guardada.')
    : (c.default_server ? t('Una clave sola se usa con {p0}.', {p0: c.default_server}) : '');
  const parts = [];
  if (c.source === 'remote') parts.push(t('Espejo: {p0} entradas', {p0: c.entries}));
  if (c.last_sync_at) parts.push(t('última sincronización {p0}', {p0: new Date(c.last_sync_at).toLocaleString(I18n.locale)}));
  if (c.last_error) parts.push(t('Error: {p0}', {p0: c.last_error}));
  $('srcStatus').textContent = parts.join(' · ');
  $('srcStatus').className = c.last_error ? 'hint error' : 'hint';
  $('btnCatalogSync').disabled = !c.has_link;
  // also when the default catalogue refused the stored key (one obtained with a click expires there when unused): signing up again replaces it
  $('rowCatalogConnect').hidden = !c.default_server || (c.has_link && !c.can_reconnect);
  $('catalogAsk').hidden = c.decided || !c.default_server || c.has_link || c.source !== 'own';
}
async function connectCatalog() {
  ['btnCatYes', 'btnCatalogConnect'].forEach((id) => { $(id).disabled = true; });
  try {
    const c = await api('/api/admin/catalog/source/connect', 'POST');
    toast(c.last_error ? t('Conectado, pero la primera descarga falló: {p0}', {p0: c.last_error}) : t('Conectado al catálogo del proyecto: {p0} entradas.', {p0: c.entries}), !!c.last_error, 8000);
    document.dispatchEvent(new CustomEvent('admin:catalog'));
  } catch (e) { toast(e.message, true, 9000); }
  ['btnCatYes', 'btnCatalogConnect'].forEach((id) => { $(id).disabled = false; });
  loadCatalogSource();
}
$('btnCatYes').addEventListener('click', connectCatalog);
$('btnCatalogConnect').addEventListener('click', connectCatalog);
$('btnCatNo').addEventListener('click', async () => {
  try { await api('/api/admin/catalog/source/keep-own', 'POST'); toast('De acuerdo. Puedes conectarlo cuando quieras en «Origen del catálogo de este servidor».'); } catch (e) { toast(e.message, true); }
  loadCatalogSource();
});
$('formCatalogSource').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const link = $('srcLink').value.trim();
  try {
    await api('/api/admin/catalog/source', 'PUT', { source: $('srcMode').value, link: link || null });
    toast('Origen del catálogo guardado.');
    loadCatalogSource();
  } catch (e) { toast(e.message, true, 8000); }
});
$('btnCatalogSync').addEventListener('click', async () => {
  $('btnCatalogSync').disabled = true;
  try {
    const r = await api('/api/admin/catalog/source/sync', 'POST');
    toast(t('Catálogo sincronizado: {p0} entradas de {p1}.', {p0: r.entries, p1: r.server}));
    document.dispatchEvent(new CustomEvent('admin:catalog'));
  } catch (e) { toast(e.message, true, 8000); }
  loadCatalogSource();
});

// ───────────────────────── This server's own catalogue: the review queue (api/routes_admin_catalog.py) ─────────────────────────
// Every installation reviews what its accounts propose; connected to an online catalogue, each proposal is also sent to that server.
const CAT_STATES = { pending: 'Pendiente', approved: 'Aprobada', rejected: 'Rechazada' };
let catalogRows = [];
const qty = (n) => (n === null || n === undefined ? null : Number(n).toLocaleString(I18n.locale));
async function loadCatalog() {
  try { catalogRows = await api(`/api/admin/catalog?status=${encodeURIComponent($('catStatus').value)}`); } catch (e) { return; }
  const body = $('tblCatalog').querySelector('tbody');
  body.replaceChildren();
  $('emptyCatalog').hidden = catalogRows.length > 0;
  for (const e of catalogRows) {
    const state = h('span', { class: e.status === 'approved' ? 'chip ok' : (e.status === 'rejected' ? 'chip warn' : 'chip') }, CAT_STATES[e.status] || e.status);
    const detail = e.reject_reason ? h('small', { class: 'hint' }, ' ' + e.reject_reason) : '';
    // Each category has its own specification (viscosity, size, standard...) and unit (litres, units): show them by name
    const details = [e.spec ? `${e.spec_label}: ${e.spec}` : null, qty(e.quantity) !== null ? `${e.qty_label}: ${qty(e.quantity)}` : null].filter(Boolean).join(' · ');
    const actions = h('span', {}, h('button', { type: 'button', class: 'ghost', onclick: () => editCatalog(e) }, 'Editar'), ' ');
    if (e.status === 'pending') {
      actions.append(h('button', { type: 'button', class: 'primary', onclick: () => reviewCatalog(e.id, true) }, 'Aprobar'), ' ',
                     h('button', { type: 'button', class: 'danger', onclick: () => reviewCatalog(e.id, false) }, 'Rechazar'));
    } else if (e.confirmations) {
      actions.append(`×${e.confirmations + 1}`);
    }
    body.append(h('tr', {},
      h('td', { class: 'cell-fits' }, (e.fitments || []).map((f) => h('div', { class: 'fit-line' },
        h('strong', {}, [f.make, f.model].filter(Boolean).join(' ')), f.years ? h('span', { class: 'fit-years' }, f.years) : '',
        f.oem_reference ? h('small', { class: 'hint' }, t('ref. fab. {p0}', {p0: f.oem_reference})) : ''))),
      h('td', {}, `${e.category_label}${e.position_label ? ' · ' + e.position_label.toLowerCase() : ''}`, h('br'), h('small', { class: 'hint' }, e.name || '')),
      h('td', {}, [e.brand, e.reference].filter(Boolean).join(' · ') || '—'),
      h('td', {}, details || '—', e.notes ? h('br') : '', e.notes ? h('small', { class: 'hint' }, e.notes) : ''),
      h('td', {}, (e.proposed_by || (e.remote_note ? t('servidor «{p0}»', {p0: e.remote_note}) : '—')) + (e.proposed_at ? ` · ${fmtDate(e.proposed_at)}` : '') + (e.forwarded_at ? ' · enviada al catálogo en línea' : '')),
      h('td', {}, state, detail),
      h('td', {}, actions)));
  }
}
async function reviewCatalog(id, approve) {
  let body;
  if (!approve) {
    const reason = await promptAsk('Lo verá quien la propuso. Puede quedar vacío.', { title: 'Rechazar propuesta', okText: 'Rechazar', danger: true, input: { label: 'Motivo del rechazo' } });
    if (reason === null) return;
    body = { reason: reason.trim() || null };
  }
  api(`/api/admin/catalog/${id}/${approve ? 'approve' : 'reject'}`, 'POST', body).then(loadCatalog).catch((e) => toast(e.message, true));
}
let catalogEntry = null;      // the entry being edited; null while adding a new one
let catalogCategories = [];
const FIT_FIELDS = [['make', 'Marca del coche', 50, 'Ebro'], ['model', 'Modelo', 80, 'S700'], ['years', 'Años', 20, '2024-2026'], ['oem_reference', 'Ref. fabricante', 120, 'Opcional']];

/** One car the part fits: four separate fields (never one free line), so nothing gets lost or mixed up when saving. */
function fitRow(f = {}) {
  const row = h('div', { class: 'fit-row' });
  for (const [key, label, max, ph] of FIT_FIELDS) {
    row.append(h('label', {}, h('span', { class: 'fit-label' }, t(label)),
      h('input', { 'data-f': key, maxlength: max, placeholder: t(ph), value: f[key] || '', required: key === 'model', 'aria-label': t(label) })));
  }
  row.append(h('button', { type: 'button', class: 'ghost fit-del', title: t('Quitar este coche'), 'aria-label': t('Quitar este coche'), onclick: () => removeFit(row) }, '×'));
  return row;
}
function removeFit(row) {
  const box = $('catFits');
  if (box.children.length <= 1) { toast(t('La pieza tiene que valer al menos para un coche.'), true); return; }
  row.remove();
  syncFitButtons();
}
function syncFitButtons() {
  const rows = [...$('catFits').children];
  rows.forEach((r) => { r.querySelector('.fit-del').disabled = rows.length <= 1; });
  $('btnFitAdd').disabled = rows.length >= 20;
}
function fillFits(list) {
  $('catFits').replaceChildren(...(list.length ? list : [{}]).map(fitRow));
  syncFitButtons();
}
$('btnFitAdd').addEventListener('click', () => {
  const last = $('catFits').lastElementChild;
  // a new car usually shares the make and years of the one above
  const row = fitRow(last ? { make: last.querySelector('[data-f="make"]').value, years: last.querySelector('[data-f="years"]').value } : {});
  $('catFits').append(row);
  syncFitButtons();
  row.querySelector('[data-f="model"]').focus();
});
function readFits() {
  return [...$('catFits').children].map((r) => Object.fromEntries(FIT_FIELDS.map(([k]) => [k, r.querySelector(`[data-f="${k}"]`).value.trim() || null])))
    .filter((f) => f.model || f.make || f.years || f.oem_reference);
}

/** Position, specification and quantity labels follow the part type. */
function applyCategory(cat, position) {
  const positions = (cat && cat.positions) || [];
  $('catPositionWrap').hidden = !positions.length;
  $('catPosition').replaceChildren(h('option', { value: '' }, t('Sin indicar')), ...positions.map((p) => h('option', { value: p.key }, t(p.label))));
  $('catPosition').value = position || '';
  $('catSpecLabel').textContent = t((cat && cat.spec_label) || 'Especificación');
  $('catSpec').placeholder = (cat && cat.spec_hint) || '';
  $('catQtyLabel').textContent = t((cat && cat.qty_label) || 'Cantidad');
  $('catName').placeholder = cat && cat.label ? t(cat.label) : '';      // left empty, the entry takes the part type's name
}

function editCatalog(e) {
  catalogEntry = e;
  $('catTitle').textContent = t('{p0}{p1} (propuesta de {p2})', {p0: e.category_label, p1: e.position_label ? ' · ' + e.position_label.toLowerCase() : '', p2: e.proposed_by || '—'});
  $('catHint').textContent = t('Completa o corrige lo que haga falta; el tipo de pieza no cambia. Lo que dejes vacío se borra.');
  $('catCategoryWrap').hidden = true;
  fillFits(e.fitments || []);
  $('catName').value = e.name || ''; $('catBrand').value = e.brand || ''; $('catRef').value = e.reference || '';
  // Position (front / rear / spare) only for the part types that have one: pads, discs, tyres, wiper blades
  applyCategory({ positions: e.positions || [], spec_label: e.spec_label, qty_label: e.qty_label }, e.position);
  $('catSpec').value = e.spec || '';
  $('catQty').value = e.quantity === null || e.quantity === undefined ? '' : e.quantity;
  $('catNotes').value = e.notes || '';
  $('dlgCatalog').showModal();
}

async function addCatalog() {
  if (!catalogCategories.length) {
    try { catalogCategories = await api('/api/admin/catalog/categories'); } catch (e) { toast(e.message, true); return; }
  }
  catalogEntry = null;
  $('catTitle').textContent = t('Añadir pieza al catálogo');
  $('catHint').textContent = t('Se publica ya aprobada para los coches que indiques. Si la misma pieza ya está en el catálogo, edita esa entrada y añádele los coches.');
  $('catCategoryWrap').hidden = false;
  $('catCategory').replaceChildren(...catalogCategories.map((c) => h('option', { value: c.key }, t(c.label))));
  fillFits([{ make: 'Ebro' }]);
  for (const id of ['catName', 'catBrand', 'catRef', 'catSpec', 'catQty', 'catNotes']) $(id).value = '';
  applyCategory(catalogCategories[0]);
  $('dlgCatalog').showModal();
}
$('btnCatalogAdd').addEventListener('click', addCatalog);
$('catCategory').addEventListener('change', () => applyCategory(catalogCategories.find((c) => c.key === $('catCategory').value)));

$('btnCatCancel').addEventListener('click', () => $('dlgCatalog').close());
$('formCatalog').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const q = $('catQty').value.trim();
  const fitments = readFits();
  if (!fitments.length || fitments.some((f) => !f.model)) { toast(t('Cada coche necesita al menos el modelo.'), true); return; }
  const body = {
    fitments, name: $('catName').value, brand: $('catBrand').value, reference: $('catRef').value, spec: $('catSpec').value,
    quantity: q === '' ? null : parseFloat(q), notes: $('catNotes').value };
  if (!$('catPositionWrap').hidden) body.position = $('catPosition').value;
  try {
    if (catalogEntry) {
      await api(`/api/admin/catalog/${catalogEntry.id}`, 'PATCH', body);
      toast(t('Propuesta guardada.'));
    } else {
      await api('/api/admin/catalog', 'POST', { ...body, category: $('catCategory').value });
      toast(t('Pieza añadida al catálogo.'));
      if (!['approved', 'all'].includes($('catStatus').value)) $('catStatus').value = 'approved';
    }
    $('dlgCatalog').close();
    loadCatalog();
  } catch (e) { toast(e.message, true, 7000); }
});
$('catStatus').addEventListener('change', loadCatalog);
document.addEventListener('admin:catalog', () => loadCatalog());      // connected or synchronised: the mirror changed

// ───────────────────────── Action log ─────────────────────────
// What each action is called in the log (extensions add theirs)
const AUDIT_LABELS = { login: 'Entrada en la consola', 'manager.create': 'Gestor creado', 'manager.delete': 'Espacio de gestor borrado', 'user.update': 'Cuenta modificada', 'signin.brakes.clear': 'Bloqueos de entrada quitados',
  'telemetry.enabled': 'Informes activados', 'telemetry.disabled': 'Informes desactivados', 'telemetry.send': 'Informe enviado', 'telemetry.new_id': 'Informes: identificador nuevo',
  'catalog.source': 'Catálogo: origen cambiado', 'catalog.sync': 'Catálogo: sincronizado', 'catalog.connect': 'Catálogo: conectado al del proyecto',
  'catalog.approve': 'Catálogo: aprobada', 'catalog.create': 'Catálogo: añadida', 'catalog.reject': 'Catálogo: rechazada', 'catalog.edit': 'Catálogo: editada' };
async function loadAudit() {
  let list;
  try { list = await api('/api/admin/audit?limit=300'); } catch (e) { return; }
  const body = $('tblAudit').querySelector('tbody');
  body.replaceChildren();
  $('emptyAudit').hidden = list.length > 0;
  for (const r of list) {
    body.append(h('tr', {}, h('td', {}, r.created_at ? new Date(r.created_at + (r.created_at.endsWith('Z') ? '' : 'Z')).toLocaleString(I18n.locale) : '—'),
      h('td', {}, r.username), h('td', {}, AUDIT_LABELS[r.action] || r.action), h('td', {}, r.target || '—'), h('td', {}, r.detail || '—'), h('td', {}, r.ip || '—')));
  }
}

// ───────────────────────── anonymous reports: this server's choice (services/usage_reports.py, docs/telemetry.md) ─────────────────────────
let telemetryState = null;
async function loadTelemetry() {
  try { telemetryState = await api('/api/admin/telemetry'); } catch (e) { return; }
  const s = telemetryState;
  $('telemetryAsk').hidden = s.decided || !s.available;
  const parts = [];
  if (!s.available) parts.push(t('Este servidor no tiene dirección para los informes (TELEMETRY_URL vacía): no se envía nada.'));
  else parts.push(s.enabled ? t('Activados: se envían a {p0}.', {p0: s.url}) : (s.decided ? t('Desactivados.') : t('Sin decidir: no se envía nada.')));
  if (s.last) {
    const when = new Date(s.last.at + 'Z').toLocaleString(I18n.locale);
    parts.push(s.last.ok ? t('Último envío: {p0}, aceptado.', {p0: when}) : t('Último intento: {p0}, falló ({p1}).', {p0: when, p1: s.last.error || s.last.status || '?'}));
  }
  if (s.enabled) parts.push(t('{p0} fallos esperando al próximo informe.', {p0: s.pending_errors}));
  parts.push(t('Identificador de esta instalación: {p0}', {p0: s.install_id}));
  $('telStatus').textContent = parts.join(' · ');
  $('btnTelToggle').textContent = s.enabled ? t('Desactivar') : t('Activar');
  $('btnTelToggle').className = s.enabled ? 'ghost' : 'primary';
  $('btnTelToggle').disabled = !s.available;
  $('btnTelSend').disabled = !s.enabled;
}
async function setTelemetry(enabled) {
  try {
    await api('/api/admin/telemetry', 'PUT', { enabled });
    toast(enabled ? 'Informes activados. Gracias.' : 'Informes desactivados.');
  } catch (e) { toast(e.message, true, 7000); }
  loadTelemetry();
}
async function showTelemetryPreview() {
  let r;
  try { r = await api('/api/admin/telemetry/preview'); } catch (e) { toast(e.message, true); return; }
  $('telPreview').textContent = JSON.stringify(r, null, 2);
  $('dlgTelemetry').showModal();
}
$('btnTelYes').addEventListener('click', () => setTelemetry(true));
$('btnTelNo').addEventListener('click', () => setTelemetry(false));
$('btnTelPreviewAsk').addEventListener('click', showTelemetryPreview);
$('btnTelPreview').addEventListener('click', showTelemetryPreview);
$('btnTelToggle').addEventListener('click', () => setTelemetry(!(telemetryState && telemetryState.enabled)));
$('btnTelSend').addEventListener('click', async () => {
  $('btnTelSend').disabled = true;
  try {
    const r = await api('/api/admin/telemetry/send', 'POST');
    if (r.ok) toast('Informe enviado.'); else toast(t('El informe no se pudo enviar: {p0}', {p0: r.error || r.status}), true, 8000);
  } catch (e) { toast(e.message, true, 7000); }
  loadTelemetry();
});
$('btnTelNewId').addEventListener('click', async () => {
  if (!await confirmAsk('Los informes siguientes llevarán un identificador nuevo y no se podrán relacionar con los anteriores.', { title: 'Nuevo identificador', okText: 'Cambiar' })) return;
  try { await api('/api/admin/telemetry/new-id', 'POST'); toast('Identificador cambiado.'); } catch (e) { toast(e.message, true); }
  loadTelemetry();
});

// Language of the console (and of this administrator's account): saved on the server, the page reloads in it (docs/i18n.md)
(() => {
  const select = $('adminLanguage');
  if (!select) return;
  select.value = (window.I18n && I18n.lang) || 'es';
  select.addEventListener('change', async () => {
    try { await api('/api/auth/language', 'PUT', { language: select.value }); window.location.reload(); }
    catch (e) { select.value = (window.I18n && I18n.lang) || 'es'; }
  });
})();
