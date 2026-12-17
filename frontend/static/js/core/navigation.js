/* EVbro — Navigation: tabs, sub-tabs and accordions.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// Tab switcher: the desktop sidebar (`.side-item[data-tab]`) and the touch bottom dock (`#mobTab…`) share the same sections
// Tabs that are a whole area an installation may not offer to the account (core/auth.js `featureOff`)
const TAB_AREAS = { stats: 'stats', maintenance: 'maintenance', expenses: 'costs', costs: 'costs' };

// An element that acts as a button without being one (role="button" with an action) answers Enter and Space like a button
// (accessibility audit of 27-11-2026, M3: the «Detalle de la carga» fold could not be reached with the keyboard)
document.addEventListener('keydown', (e) => {
  const el = e.target;
  if ((e.key === 'Enter' || e.key === ' ') && el && el.getAttribute && el.getAttribute('role') === 'button' && el.tagName !== 'BUTTON'
      && el.hasAttribute('data-on-click')) {
    e.preventDefault();
    el.click();
  }
});

/** Says which page is shown (accessibility audit of 27-11-2026, A6): `aria-current` on the buttons that lead to it, the page's title
 *  in the window title (it always said «EVbro — <car>»), and the keyboard focus on the new page's heading. */
function announceTab(tab) {
  document.querySelectorAll('.side-item[data-tab], .dock-item').forEach((btn) => {
    if (btn.classList.contains('active')) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
  });
  const heading = tab && tab.querySelector('h1, h2');
  const name = heading ? heading.textContent.trim() : '';
  const car = typeof vehicleLabel === 'function' && typeof currentVehicle === 'function' && currentVehicle() ? vehicleLabel(currentVehicle()) : '';
  if (name) document.title = [name, car, 'EVbro'].filter(Boolean).join(' · ');
  // only when the change came from the keyboard or a screen reader: on a tap, moving the focus would scroll for nothing
  if (heading && document.activeElement && document.activeElement !== document.body && document.activeElement.matches(':focus-visible')) {
    if (!heading.hasAttribute('tabindex')) heading.setAttribute('tabindex', '-1');
    heading.focus({ preventScroll: false });
  }
}

// What each page loads when its tab is shown (structure audit M7, point 2). Each page's script registers its loader once
// (`registerTab('drives', …)`, next to the functions it calls), so this file no longer knows every page's load functions by name
// and a renamed function fails in its own file instead of being skipped by a `typeof` check here. Loaders run in the order they
// were registered.
const TAB_LOADERS = {};

function registerTab(tab, load) {
  (TAB_LOADERS[tab] = TAB_LOADERS[tab] || []).push(load);
}
// What a page does when another one is shown instead (Lectura OBD cuts the link with the adapter: nothing keeps talking to the
// car unseen)
const TAB_LEAVERS = {};
function onTabLeave(tab, leave) {
  (TAB_LEAVERS[tab] = TAB_LEAVERS[tab] || []).push(leave);
}
// Pages that only some accounts are given (app/previews.py; none today, «obd» was opened on 17-12-2026): without it, Inicio
const TAB_PREVIEWS = {};

function switchTab(tabName) {
  if (TAB_AREAS[tabName] && typeof featureOff === 'function' && featureOff(TAB_AREAS[tabName])) tabName = 'overview';
  if (TAB_PREVIEWS[tabName] && !(document.documentElement.dataset.previews || '').split(' ').includes(TAB_PREVIEWS[tabName])) tabName = 'overview';
  const left = window.currentTabName;
  if (left && left !== tabName) (TAB_LEAVERS[left] || []).forEach((leave) => leave());
  window.currentTabName = tabName;
  document.querySelectorAll('.tab-btn, .mobile-nav-item, .dock-item').forEach(btn => btn.classList.remove('active'));
  document.querySelectorAll('.side-item[data-tab]').forEach(btn => btn.classList.toggle('active', btn.dataset.tab === tabName));
  document.querySelectorAll('.tab-content').forEach(tab => tab.classList.remove('active'));

  const mobBtnId = 'mobTab' + tabName.charAt(0).toUpperCase() + tabName.slice(1);
  const tabId = 'tab' + tabName.charAt(0).toUpperCase() + tabName.slice(1);

  const mobBtn = document.getElementById(mobBtnId);
  const tab = document.getElementById(tabId);
  if (mobBtn) mobBtn.classList.add('active');
  if (tab) tab.classList.add('active');

  // In a submenu on a phone, highlight the Más button if there is no button of its own
  if (['drives', 'maintenance', 'geofences', 'settings', 'costs', 'expenses', 'refuels', 'timeline', 'stats', 'vehicle', 'sensors', 'obd'].includes(tabName)) {
    const mobMore = document.getElementById('mobTabMore');
    if (mobMore && !mobBtn) mobMore.classList.add('active');
  }
  announceTab(tab);

  if (window.WidgetBoards) WidgetBoards.onTab(tabName);       // other pages stop editing; this page's widgets (maintenance, last trip…) load
  (TAB_LOADERS[tabName] || []).forEach((load) => load());
}

// The shell's own pages: Inicio (the live map) and Ajustes (its sub-tabs live in this file)
registerTab('overview', () => {
  setTimeout(() => {
    if (liveMap) liveMap.invalidateSize();
  }, 200);
  if (typeof refreshGpsPosition === 'function') refreshGpsPosition(true);
  if (typeof showAccountChannelNotice === 'function') showAccountChannelNotice();     // the live channel may have stopped meanwhile
});
registerTab('settings', () => {
  const sub = window.currentSettingsSubTab || 'account';
  if (sub !== 'account') checkAccountStatus();         // «Cuenta» checks it itself: asking here too doubled both status reads
  loadNotificationConfig();
  updateThemeSettingsUI();
  switchSettingsSubTab(sub);                             // (re)load the panel on show: MQTT, Traccar, passkeys…
});

/**
 * Sub-tab navigation inside the Ajustes (settings) module.
 * Each section is decoupled and lazy-loaded on demand.
 * @param {'account'|'accounts'|'notifs'|'connections'|'system'} subTabName
 */
function switchSettingsSubTab(subTabName) {
  if (subTabName === 'theme') subTabName = 'system';      // «Tema» became the «Apariencia» section of Sistema
  const validSubTabs = ['account', 'accounts', 'notifs', 'connections', 'system'];
  if (!validSubTabs.includes(subTabName)) {
    console.warn(`[Ajustes] Unknown sub-tab: ${subTabName}`);
    return;
  }
  // A sub-tab whose button this account does not have (a member has no «Compartir» nor «Conexiones»; an installation may turn
  // «Compartir» off) is never shown: its content would be on screen with no button lit and no way back to it. The first one the
  // account does have opens instead.
  const subTabButton = (name) => document.getElementById('btnSettingsSub' + name.charAt(0).toUpperCase() + name.slice(1));
  const offered = (name) => { const b = subTabButton(name); return !!b && getComputedStyle(b).display !== 'none'; };
  if (!offered(subTabName)) subTabName = validSubTabs.find(offered) || subTabName;
  window.currentSettingsSubTab = subTabName;

  // Deactivate the submenu buttons
  // the chosen one is also said, not only drawn (accessibility audit A6)
  document.querySelectorAll('.settings-sub-nav .sub-nav-btn').forEach(btn => { btn.classList.remove('active'); btn.removeAttribute('aria-current'); });

  // Hide every sub-panel
  validSubTabs.forEach(tab => {
    const panelId = 'settingsSubTab' + tab.charAt(0).toUpperCase() + tab.slice(1);
    const panel = document.getElementById(panelId);
    if (panel) panel.classList.remove('active');
  });

  // Activate the selected button and panel
  const btnId = 'btnSettingsSub' + subTabName.charAt(0).toUpperCase() + subTabName.slice(1);
  const panelId = 'settingsSubTab' + subTabName.charAt(0).toUpperCase() + subTabName.slice(1);

  const btn = document.getElementById(btnId);
  const panel = document.getElementById(panelId);
  if (btn) { btn.classList.add('active'); btn.setAttribute('aria-current', 'true'); }
  if (panel) panel.classList.add('active');

  // Load the section on demand
  if (subTabName === 'account') {
    if (typeof checkAccountStatus === 'function') checkAccountStatus();
    if (window.EbroPasskeys) EbroPasskeys.refresh();        // «Acceso con huella» lives here
    if (window.EbroSessions) EbroSessions.refresh();        // and «Sesiones abiertas» (only asks when its section is open)
    if (typeof loadStorageUsage === 'function') loadStorageUsage();   // «Espacio usado» for documents, invoices and photos
  } else if (subTabName === 'accounts') {
    if (typeof loadAccounts === 'function') loadAccounts();
  } else if (subTabName === 'notifs') {
    if (typeof loadNotificationConfig === 'function') loadNotificationConfig();
  } else if (subTabName === 'connections') {
    if (typeof loadCarChannelStatus === 'function') loadCarChannelStatus();   // the live channel with the car
    if (window.MqttHa) MqttHa.load();                   // the manager's own broker for Home Assistant
    if (window.Traccar) Traccar.load();                 // «Posición por GPS (Traccar)» of the chosen car
  } else if (subTabName === 'system') {
    if (typeof updateThemeSettingsUI === 'function') updateThemeSettingsUI();   // «Apariencia»
    loadAppVersion();
  }
}

/* Ajustes sections (<details class="set-section">): every card folds like the car sheet's, and which ones are open is
 * remembered on this device. A section this device has not seen yet starts as the page says (`data-open-default` = open: «Cuenta
 * de Ebro», the only card of Compartir and «Este dispositivo» of Avisos); the rest show just their title (and status badge). */
const SETTINGS_FOLD_KEY = 'evbro_settings_open';
const SETTINGS_SEEN_KEY = 'evbro_settings_seen';
function initSettingsFolds() {
  let open = null;
  let seen = null;
  try {
    open = JSON.parse(localStorage.getItem(SETTINGS_FOLD_KEY));
    seen = JSON.parse(localStorage.getItem(SETTINGS_SEEN_KEY));
  } catch (e) { /* no storage */ }
  const sections = [...document.querySelectorAll('#tabSettings .set-section')];
  if (!Array.isArray(open)) open = null;
  if (!Array.isArray(seen)) {
    // A device that remembered its sections before this list existed had seen every section that starts closed, and «ebro»
    seen = open ? sections.filter((d) => !d.hasAttribute('data-open-default') || d.dataset.key === 'ebro').map((d) => d.dataset.key) : [];
  }
  sections.forEach((d) => {
    d.open = open && seen.includes(d.dataset.key) ? open.includes(d.dataset.key) : d.hasAttribute('data-open-default');
  });
  try { localStorage.setItem(SETTINGS_SEEN_KEY, JSON.stringify(sections.map((d) => d.dataset.key))); } catch (e) { /* does not matter */ }
  sections.forEach((d) => {
    d.addEventListener('toggle', () => {
      const now = [...document.querySelectorAll('#tabSettings .set-section[open]')].map((s) => s.dataset.key);
      try { localStorage.setItem(SETTINGS_FOLD_KEY, JSON.stringify(now)); } catch (e) { /* does not matter */ }
    });
  });
}
document.addEventListener('DOMContentLoaded', initSettingsFolds);

/** Ajustes → Sistema: the running version and, when the image was built with it, the commit. Asked once. */
let appVersionLoaded = false;
async function loadAppVersion() {
  if (appVersionLoaded) return;
  try {
    const data = await apiJson('GET', '/api/version');
    byId('appVersion').textContent = `EVbro ${data.version}`;
    const commit = document.getElementById('appCommit');
    if (data.commit) document.getElementById('appCommitHash').textContent = data.commit;
    commit.hidden = !data.commit;
    appVersionLoaded = true;
  } catch (e) { /* offline: try again when coming back to the tab */ }
}

/**
 * Carga: one charge's detail and the charge history are two widgets now (they used to be sub-tabs of one accordion).
 * Kept for older calls: it brings the asked one into view and loads what it shows.
 * @param {'details'|'history'} subTabName
 */
function switchChargesSubTab(subTabName) {
  const key = subTabName === 'history' ? 'charges' : 'session';
  const widget = document.querySelector(`#energyWidgets > .home-widget[data-widget="${key}"]`);
  if (subTabName === 'history') {
    if (typeof loadCharges === 'function') loadCharges();
  } else {
    const acc = document.getElementById('accBatteryTelemetry');
    if (acc) acc.classList.add('open');
    if (!currentChargeData && typeof loadLatestCharge === 'function') loadLatestCharge(currentVin);
    setTimeout(() => {
      if (chargeMiniMapInstance) chargeMiniMapInstance.invalidateSize();
      if (typeof redrawChargeCharts === 'function') redrawChargeCharts();
    }, 150);
  }
  if (widget && !widget.hidden) widget.scrollIntoView({ block: 'start', behavior: 'smooth' });
}

/**
 * From a row of the charge history to that charge's detail and chart.
 * @param {number} chargeId - Unique id of the charging session.
 */
function viewChargeDetails(chargeId) {
  const widget = document.querySelector('#energyWidgets > .home-widget[data-widget="session"]');
  if (!widget || widget.hidden) {
    showToast(t('Para ver cada carga, añade «Detalle de la carga» con «Personalizar Widgets de Carga».'), 'info', 6000);
    return;
  }
  loadLatestCharge(currentVin, chargeId);
  switchChargesSubTab('details');
}

function toggleNativeAccordion(id) {
  const card = document.getElementById(id);
  if (card) {
    card.classList.toggle('open');
    const header = document.querySelector(`[aria-controls="${id}"]`);
    if (header) header.setAttribute('aria-expanded', String(card.classList.contains('open')));
    if (id === 'accBatteryTelemetry' && card.classList.contains('open')) {
      setTimeout(() => {
        if (typeof redrawChargeCharts === 'function') redrawChargeCharts();
      }, 150);
    }
  }
}
