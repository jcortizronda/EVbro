/* EVbro — Interface according to the account's access level on the current car and its role.
 * The SERVER enforces everything (backend/src/app/security/access.py); this only hides what would answer 403.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// A level is a set of permissions (mirror of LEVEL_GRANTS in security/access.py): «ver y controlar» does not include editing.
const LEVEL_GRANTS = {
  view: ['view'], edit: ['view', 'edit'], view_control: ['view', 'control'], control: ['view', 'edit', 'control'],
  owner: ['view', 'edit', 'control', 'owner'],
};

// Which elements each level requires (by selector: so the HTML need not be tagged one by one).
const ACCESS_SELECTORS = {
  control: [
    '[data-on-click*="promptCommand"]', '[data-on-click*="toggleLockState"]', '[data-on-click*="openWindowsActionSheet"]', '[data-on-click*="openTrunkActionSheet"]',
    '[data-on-click*="openSunroofActionSheet"]', '[data-on-click*="comfortPreset"]', '[data-on-click*="toggleComfort"]', "[data-on-click*=\"switchTab('climate')\"]",
    '#chargeControl', '#chargeSchedulePanel', '#climateSchedulePanel', '#tabClimate',
    '[data-on-click*="locateGps"]',                     // «Localizar coche» is an order too (exploratory QA, 29-11-2026)
  ],
  edit: [
    '[data-on-click*="openExpenseModal"]', '[data-on-click*="openRefuelModal"]', '[data-on-click*="proposePart"]', '[data-on-click*="openPartModal"]', '[data-on-click*="showAddMaintenanceModal"]',
    '[data-on-click*="showMaintEventModal"]', '[data-on-click*="showRegisterOfficialRevisionModal"]', '[data-on-click*="showItvModal"]',
    '#btnEditChargeCost', '#btnChargeMeter', '#maintBaselineCard', '.maint-card-actions', '.maintenance-card button',
    // what the server answers 403 to without «editar» (QA audit of 27-11-2026, M4): saving or deleting an expense or a refuel
    // (a row still opens its form, to read it), the maintenance mode and the history's buttons, and «Actualizar» (POST …/poll)
    '[data-on-click*="saveExpense"]', '[data-on-click*="deleteExpense"]', '[data-on-click*="saveRefuel"]', '[data-on-click*="deleteRefuel"]',
    '[data-on-click*="setMaintenanceMode"]', '[data-on-click*="deleteMaintenanceLog"]', '[data-on-click*="triggerAttachInvoice"]',
    '[data-on-click*="deleteMaintenanceInvoice"]', '[data-on-click*="pollCurrentVehicle"]',
    '[data-on-click*="AccidentReport.start"]', '#accidentList',          // accident statements: a third party's data (edit level)
  ],
  owner: ['[data-on-click*="openVehicleSettings"]', '[data-on-click*="openEditVehicleModal"]', '#btnSettingsSubVehicle',
    '[data-on-click*="saveVehicleProfile"]'],                     // PUT /api/vehicles/{vin}: the owner's
  // geofences and the connections (MQTT, the car's channel, Traccar) belong to the manager's account. Ajustes → «Cuenta» is not
  // here: a member has its own password, e-mail, fingerprint, sessions and data there (the server gives them to any account), and
  // the cards that are the manager's alone (the Ebro account, the whole export, deleting the account) carry `needs-root` themselves
  root: ['#btnSettingsSubAccounts', '#btnSettingsSubConnections', '[data-on-click*="openCreateGeofenceModal"]',
    '[data-on-click*="openEditGeofenceModal"]', '[data-on-click*="deleteGeofence"]', '[data-on-click*="triggerVehicleDiscovery"]',
    '[data-on-click*="openManualVehicleModal"]'],                    // POST /api/vehicles: only a manager adds a car
};

function currentRole() { return (window.accountInfo && window.accountInfo.role) || null; }

function currentLevel() {
  const v = currentVehicle();
  if (v) return v.access_level || 'owner';
  return currentRole() === 'member' ? 'view' : 'owner';          // without a car: a member can do nothing; owners can still add one
}

function tagAccessElements(root = document) {
  for (const [need, selectors] of Object.entries(ACCESS_SELECTORS)) {
    const query = selectors.join(',');
    if (root !== document && root.matches && root.matches(query)) root.classList.add(`needs-${need}`);
    root.querySelectorAll(query).forEach((el) => el.classList.add(`needs-${need}`));
  }
}

// Rows and cards painted later (geofences, the maintenance history…) are tagged as they arrive: tagging only the page as it loaded
// left their buttons visible to an account the server then refused (QA audit of 27-11-2026, M4)
new MutationObserver((records) => {
  for (const r of records) r.addedNodes.forEach((n) => { if (n.nodeType === 1) tagAccessElements(n); });
}).observe(document.documentElement, { childList: true, subtree: true });

/** Sets body classes from the role and the level on the current car; CSS hides what each level cannot use. */
function applyAccessLevel() {
  const grants = LEVEL_GRANTS[currentLevel()] || ['view'];
  const role = currentRole();
  const b = document.body;
  b.classList.toggle('can-edit', grants.includes('edit'));
  const veh = currentVehicle();
  b.classList.toggle('can-control', grants.includes('control') && !(veh && veh.is_manual));     // a manual car has no connection: no orders
  b.classList.toggle('can-owner', grants.includes('owner'));
  b.classList.toggle('is-root', role === 'admin' || role === 'manager');
  b.dataset.level = currentLevel();
}

document.addEventListener('DOMContentLoaded', () => { tagAccessElements(); applyAccessLevel(); });
