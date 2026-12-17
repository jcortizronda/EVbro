/* EVbro — Orders to the car: action sheets, PIN dialog and sending.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

/* The sheets of the doors, windows, sunroof and lock: every order in a fixed order (open, close, vent) and the one that matches what
 * the car reports now highlighted, so the sheet reads as «this is how it is» (25-11-2026: the windows highlighted «Abrir» while
 * they were closed). Nothing is highlighted without data or with a mix (some windows open, some closed). */
function markCurrent(actions, current) {
  return actions.map((a, i) => ({ ...a, type: i === current ? 'primary' : '' }));
}

const isReported = (v) => v !== null && v !== undefined;     // the car has sent this value

function openTrunkActionSheet() {
  const trunk = latestTelemetryData?.doors?.trunk;
  const statusStr = t('Estado actual: {p0}', {p0: t(openClosedText(trunk, "Abierto", "Cerrado").replace(/^./, (c) => c.toUpperCase()))});

  openActionSheet("Maletero", statusStr, markCurrent([
    {
      label: "Abrir el maletero",
      action: "executeCommandDirect('maletero_abrir', 'Abrir maletero'); closeActionSheet();"
    },
    {
      label: "Cerrar el maletero",
      action: "executeCommandDirect('maletero_cerrar', 'Cerrar maletero'); closeActionSheet();"
    }
  ], !isReported(trunk) ? -1 : trunk ? 0 : 1));
}

function openWindowsActionSheet() {
  const w = latestTelemetryData?.windows || {};
  const statusStr = t('Estado actual: {p0}', {p0: t(window.windowsStateText(w))});
  // each window: 0 closed, 1-2 ajar («Ventilar»), 3 or more open; all four the same → that option
  const levels = ['fl', 'fr', 'rl', 'rr'].map((k) => (!isReported(w[k]) ? null : Number(w[k]) === 0 ? 1 : Number(w[k]) <= 2 ? 2 : 0));
  const current = levels.every((l) => l !== null && l === levels[0]) ? levels[0] : -1;

  openActionSheet("Ventanillas", statusStr, markCurrent([
    {
      label: "Abrir las ventanillas",
      action: "executeCommandDirect('ventanillas_abrir', 'Abrir ventanillas'); closeActionSheet();"
    },
    {
      label: "Cerrar las ventanillas",
      action: "executeCommandDirect('ventanillas_cerrar', 'Cerrar ventanillas'); closeActionSheet();"
    },
    {
      label: "Ventilar",
      desc: "Bajan una rendija",
      action: "executeCommandDirect('ventilar_ventanillas', 'Ventilar ventanillas'); closeActionSheet();"
    }
  ], current));
}

function openSunroofActionSheet() {
  const sunroof = latestTelemetryData?.windows?.sunroof;                       // 0 closed, 2 tilted («Ventilar»), 3 open
  const statusStr = t('Estado actual: {p0}', {p0: t(openClosedText(sunroof, sunroof === 2 ? "Entreabierto" : "Abierto", "Cerrado").replace(/^./, (c) => c.toUpperCase()))});
  const current = !isReported(sunroof) ? -1 : Number(sunroof) === 0 ? 1 : Number(sunroof) === 2 ? 2 : 0;

  openActionSheet("Techo solar", statusStr, markCurrent([
    {
      label: "Abrir el techo",
      action: "executeCommandDirect('techo_abrir', 'Abrir techo solar'); closeActionSheet();"
    },
    {
      label: "Cerrar el techo",
      action: "executeCommandDirect('techo_cerrar', 'Cerrar techo solar'); closeActionSheet();"
    },
    {
      label: "Ventilar",
      desc: "Se levanta el cristal",
      action: "executeCommandDirect('techo_ventilar', 'Ventilar techo solar'); closeActionSheet();"
    }
  ], current));
}

// Central locking: always a sheet with the car's REAL state and both orders, like the trunk and the windows (one tap on the tile
// used to send the opposite order straight away, 25-11-2026: too easy to open the car by mistake). The current state is highlighted.
function toggleLockState() {
  const locked = latestTelemetryData ? latestTelemetryData.is_locked : null;
  const state = locked === true ? "Cerrado" : locked === false ? "Abierto" : "Sin datos";
  openActionSheet("Cierre centralizado", t('Estado actual: {p0}', {p0: t(state)}), markCurrent([
    { label: "Abrir el coche", desc: "Desbloquea las puertas",
      action: "executeCommandDirect('desbloquear', 'Abrir el coche'); closeActionSheet();" },
    { label: "Cerrar el coche", desc: "Bloquea las puertas",
      action: "executeCommandDirect('bloquear', 'Cerrar el coche'); closeActionSheet();" }
  ], locked === true ? 1 : locked === false ? 0 : -1));
}

function locateGps() {
  executeCommandDirect('localizar_coche_gps', 'Localizar el coche');
}

/**
 * Sends a remote command or asks for confirmation first.
 */
async function promptCommand(commandKey, commandName, extraParams = null) {
  if (!currentVin) {
    showToast("Elige un coche primero.", "warning");
    return;
  }
  await executeCommandDirect(commandKey, commandName, extraParams);
}

/** The climate on at the setpoint of Confort, the one Inicio shows: without it the order went with the catalogue's 21 °C. */
function climateOnAtSetpoint() {
  return promptCommand('clima_on', 'Encender el clima', { temperature: currentTargetTemp.toFixed(1) });
}

/* One notice per order that goes through the car's cloud, in the same words whatever the order (the owner, 12-12-2026: each
 * screen had its own, and an answer of the car that came after the notice had gone read «Comando ejecutado y confirmado por el
 * coche», without the order):
 *
 *   «X: enviando…» → «X: enviado, esperando al coche» → «X: ejecutado y confirmado»
 *                                                     | «X: el coche no ha podido. <why>»
 *                                                     | «X: el coche no ha contestado. <how it is now>»
 *
 * The notice stays until the car answers over its channel (websocket.js → applyCommandResult) or ORDER_WAIT_MS pass: one in
 * five accepted orders never got an answer (30 days to 11-12-2026) and the notice just went away. Then the car is read once
 * and the notice says how it is. An answer to an order this page did not send (a schedule, another device, another app) shows
 * nothing here: the Cronología has it. Used by every screen that sends an order: here, features/charge-control.js and
 * features/departure.js. */
const ORDER_WAIT_MS = 45000;
const ORDER_RUNNING_WAIT_MS = 90000;       // the car said it is still at it (windows, sunroof): it gets this long in all
const pendingOrders = [];

function orderSending(name) {
  return showToast(t('{p0}: enviando…', {p0: name}), 'loading', 0);
}

/** The cloud accepted the order: the notice waits for the car. `keys`: the catalogue keys whose answer ends it. */
function orderAccepted(keys, name, toast) {
  const text = t('{p0}: enviado, esperando al coche', {p0: name});
  keys = [].concat(keys);
  // A newer order of the same kind takes the place of one still waiting (the dial of Confort sends «clima on» again at each
  // temperature): one notice, not a pile of them over the page, and the car's next answer is told as the newer one's
  for (const older of pendingOrders.filter((o) => o.vin === currentVin && o.keys.some((k) => keys.includes(k)))) {
    clearTimeout(older.timer);
    pendingOrders.splice(pendingOrders.indexOf(older), 1);
    if (older.toast !== toast) older.toast.remove();
  }
  if (toast && toast.alive) toast.update(text, 'loading', 0);
  else toast = showToast(text, 'loading', 0);
  const order = { keys, name, toast, vin: currentVin, at: Date.now(), timer: null };
  order.timer = setTimeout(() => orderUnanswered(order), ORDER_WAIT_MS);
  pendingOrders.push(order);
  return order;
}

function orderEnded(order, text, type, duration) {
  clearTimeout(order.timer);
  const at = pendingOrders.indexOf(order);
  if (at >= 0) pendingOrders.splice(at, 1);
  if (order.toast.alive) order.toast.update(text, type, duration);
  else showToast(text, type, duration);                      // tapped away, or pushed out by three newer notices
}

/** What the car answered (`command_result` of the WebSocket): `command`, the order it answers (null when EVbro did not send
 *  it); `applied`, `failed` or `running`; `reason`, why it could not, in words (services/car_results.py). */
function applyCommandResult(result) {
  const mine = pendingOrders.filter((o) => o.vin === result.vin);
  const order = result.command ? mine.find((o) => o.keys.includes(result.command)) : (mine.length === 1 ? mine[0] : null);
  if (!order) return;
  if (result.applied) {
    orderEnded(order, t('{p0}: ejecutado y confirmado', {p0: order.name}), 'success', 4500);
  } else if (result.failed) {
    const base = t('{p0}: el coche no ha podido', {p0: order.name});
    orderEnded(order, result.reason ? `${base}. ${result.reason}` : base, 'error', 8000);
  } else if (result.running) {
    clearTimeout(order.timer);
    order.timer = setTimeout(() => orderUnanswered(order), Math.max(5000, ORDER_RUNNING_WAIT_MS - (Date.now() - order.at)));
  }                                                          // anything else is an answer EVbro cannot read: it keeps waiting
}

/* How the car is now, for the orders whose effect the car reports: said when the car never answered. '' without data. */
const lockNow = (d) => (d.is_locked === true ? t('Ahora está cerrado.') : d.is_locked === false ? t('Ahora está abierto.') : '');
const trunkNow = (d) => {
  const trunk = d.doors ? d.doors.trunk : null;
  return !isReported(trunk) ? '' : trunk ? t('Ahora el maletero está abierto.') : t('Ahora el maletero está cerrado.');
};
const windowsNow = (d) => {
  const levels = ['fl', 'fr', 'rl', 'rr'].map((k) => (d.windows || {})[k]);
  if (!levels.every(isReported)) return '';
  return levels.every((l) => Number(l) === 0) ? t('Ahora las ventanillas están cerradas.') : t('Ahora hay ventanillas abiertas.');
};
const sunroofNow = (d) => {
  const sunroof = d.windows ? d.windows.sunroof : null;
  return !isReported(sunroof) ? '' : Number(sunroof) === 0 ? t('Ahora el techo está cerrado.') : t('Ahora el techo está abierto.');
};
const climateNow = (d) => (d.climate_on === true ? t('Ahora el clima está encendido.') : d.climate_on === false ? t('Ahora el clima está apagado.') : '');
const ORDER_STATE_NOW = {
  bloquear: lockNow, desbloquear: lockNow,
  maletero_abrir: trunkNow, maletero_cerrar: trunkNow,
  ventanillas_abrir: windowsNow, ventanillas_cerrar: windowsNow, ventilar_ventanillas: windowsNow,
  techo_abrir: sunroofNow, techo_cerrar: sunroofNow, techo_ventilar: sunroofNow,
  clima_on: climateNow, clima_off: climateNow,
};

/* The reading of the car for the orders it did not answer: two orders sent together (lock and close the windows) share one */
const ORDER_READING_SHARED_MS = 15000;
let orderReading = null;
function readCarForOrders(vin) {
  if (!orderReading || orderReading.vin !== vin || Date.now() - orderReading.at > ORDER_READING_SHARED_MS) {
    orderReading = { vin, at: Date.now(), reading: apiJson('POST', `/api/vehicles/${vin}/poll`) };
  }
  return orderReading.reading;
}

/** The car did not answer in time: one reading of the car (its cloud; it does not wake it) and the notice says how it is. */
async function orderUnanswered(order) {
  const base = t('{p0}: el coche no ha contestado', {p0: order.name});
  const stateNow = ORDER_STATE_NOW[order.keys[0]];
  let state = '';
  if (stateNow && order.vin === currentVin) {
    try {
      const data = await readCarForOrders(order.vin);
      if (data.telemetry && order.vin === currentVin) {
        applyTelemetry(data.telemetry);
        state = stateNow(data.telemetry);
      }
    } catch (e) { /* no reading: the notice says only that the car did not answer */ }
  }
  if (!pendingOrders.includes(order)) return;                // the car answered while it was being read
  orderEnded(order, state ? `${base}. ${state}` : base, 'warning', 9000);
}

// The server decides which commands need the PIN (`requires_pin` field of the catalogue).
let commandPinMap = null;

async function commandRequiresPin(commandKey) {
  if (!commandPinMap) {
    try {
      commandPinMap = Object.fromEntries((await apiJson('GET', '/api/commands/catalog')).map((c) => [c.key, !!c.requires_pin]));
    } catch (e) { /* if it does not load, the server will require it anyway and the dialog will open */ }
  }
  return commandPinMap ? !!commandPinMap[commandKey] : false;
}

function setPinModalError(message) {
  const el = document.getElementById('pinModalError');
  if (!el) return;
  el.textContent = message || '';
  el.hidden = !message;
}

function openPinModalForCommand(commandKey, commandName, extraParams = null, errorMessage = '') {
  pendingCommand = { key: commandKey, name: commandName, params: extraParams };
  const titleEl = document.getElementById('pinModalTitle');
  const inputEl = document.getElementById('pinInput');
  if (titleEl) titleEl.innerText = commandName;
  if (inputEl) inputEl.value = '';
  setPinModalError(errorMessage);
  // Saving the PIN only makes sense if none is saved yet.
  const rememberRow = document.getElementById('pinRememberRow');
  if (rememberRow) rememberRow.hidden = !!currentAccountInfo?.has_pin;
  const rememberChk = document.getElementById('chkRememberPin');
  if (rememberChk) rememberChk.checked = false;
  const modal = document.getElementById('pinModal');
  if (modal) modal.classList.add('open');
  if (inputEl) inputEl.focus();
}

/**
 * What to do when the server rejects a command. Decided by `reason` (a stable value), not by
 * the message text. Ebro account errors never use 401, which is reserved for the login.
 */
function handleCommandFailure(data, commandKey, commandName, extraParams) {
  const reason = data.reason || null;
  const detail = data.detail || data.message || 'No se pudo enviar la orden al coche.';
  if (reason === 'pin_required' || reason === 'pin_invalid' || reason === 'pin') {
    openPinModalForCommand(commandKey, commandName, extraParams, reason === 'pin_required' ? '' : detail);
  } else if (reason === 'reauth') {
    showToast('La cuenta del coche ha caducado: conéctala otra vez en Ajustes → Cuenta.', 'error', 7000);
  } else if (data.code === 'A00084') {
    // The cloud refuses this command on this car: the server remembers it (`rejected_commands`) and the control says so from now on
    const v = currentVehicle();
    if (v) v.rejected_commands = Array.from(new Set([...(v.rejected_commands || []), commandKey]));
    if (typeof renderComfort === 'function') renderComfort();
    showToast(detail, 'error', 7000);                  // the server's plain text, in the user's language (services/command_messages.py)
  } else {
    showToast(detail, 'error', 6000);                  // showToast escapes it: escaping it here too showed &quot; and the like
  }
}

/**
 * Sends a command with unobtrusive visual feedback (toast + loading).
 * Commands that open or disarm ask for the PIN on every send; the PIN is not stored in the browser.
 */
async function executeCommandDirect(commandKey, commandName, extraParams = null, pin = null) {
  if (!(pin && pin.trim()) && await commandRequiresPin(commandKey)) {
    openPinModalForCommand(commandKey, commandName, extraParams);
    return false;
  }

  const btnId = getCommandButtonId(commandKey);
  const btn = btnId ? document.getElementById(btnId) : null;
  if (btn) {
    btn.disabled = true;
    btn.style.opacity = '0.7';
  }

  const toast = orderSending(commandName);
  let accepted = false;

  try {
    const res = await fetch(`/api/vehicles/${currentVin}/commands`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        command: commandKey,
        pin: (pin && pin.trim()) ? pin.trim() : null,
        params: extraParams
      })
    });

    const data = await res.json().catch(() => ({}));
    if (res.ok && data.success) {
      orderAccepted(commandKey, commandName, toast);         // the same notice, until the car answers
      accepted = true;
      window.dispatchEvent(new CustomEvent('evbro:command-accepted', { detail: { key: commandKey } }));
    } else {
      toast.remove();
      handleCommandFailure(data, commandKey, commandName, extraParams);
    }
  } catch (err) {
    toast.update(t('Sin conexión.'), 'error', 4500);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.style.opacity = '1';
    }
  }
  return accepted;
}

function getCommandButtonId(commandKey) {
  const map = {
    'bloquear': 'btnLockAction',
    'desbloquear': 'btnLockAction',
    'maletero_abrir': 'btnTrunkCard',
    'maletero_cerrar': 'btnTrunkCard',
    'ventanillas_abrir': 'btnWindowsCard',
    'ventanillas_cerrar': 'btnWindowsCard',
    'ventilar_ventanillas': 'btnWindowsCard',
    'techo_abrir': 'btnSunroofCard',
    'techo_cerrar': 'btnSunroofCard',
    'techo_ventilar': 'btnSunroofCard',
    'clima_on': 'btnClimatePowerToggle',
    'clima_off': 'btnClimatePowerToggle',
    'encontrar_coche_luces': 'btnFindCar',
    'defrost_parabrisas': 'btnDefrost',
    'carga_iniciar': 'btnToggleCharge',
    'carga_detener': 'btnToggleCharge'
  };
  return map[commandKey] || null;
}

function closePinModal() {
  document.getElementById('pinModal').classList.remove('open');
  const input = document.getElementById('pinInput');
  if (input) input.value = '';
  setPinModalError('');
  pendingCommand = null;
}

async function executePendingCommand() {
  if (!pendingCommand || !currentVin) return;
  const cmd = pendingCommand;

  const pin = document.getElementById('pinInput').value.trim();
  if (!pin) {
    setPinModalError('Escribe el PIN.');
    return;
  }

  const rememberChk = document.getElementById('chkRememberPin');
  const remember = !!(rememberChk && rememberChk.checked) && !currentAccountInfo?.has_pin;

  const btn = document.getElementById('btnConfirmCommand');
  if (btn.disabled) return;            // already on its way (Enter in the field while the button works): the order went out twice
  btn.innerText = "Enviando...";
  btn.disabled = true;
  setPinModalError('');

  try {
    const res = await fetch(`/api/vehicles/${currentVin}/commands`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command: cmd.key, pin: pin, params: cmd.params })
    });

    const data = await res.json().catch(() => ({}));
    if (res.ok && data.success) {
      closePinModal();
      orderAccepted(cmd.key, cmd.name, null);
      window.dispatchEvent(new CustomEvent('evbro:command-accepted', { detail: { key: cmd.key } }));
      // Only if the user asks for it, and only after checking the PIN is valid (the command went through).
      if (remember) {
        saveAccountPin(pin).catch((e) => showToast(t('No se pudo guardar el PIN: {p0}', {p0: e.message || e}), 'error', 6000));
      }
    } else if (data.reason === 'pin_invalid' || data.reason === 'pin' || data.reason === 'pin_required') {
      // The dialog stays open to retry.
      setPinModalError(data.detail || data.message || 'PIN incorrecto.');
      const input = document.getElementById('pinInput');
      input.value = '';
      input.focus();
    } else {
      closePinModal();
      handleCommandFailure(data, cmd.key, cmd.name, cmd.params);
    }
  } catch (err) {
    setPinModalError(t('No se pudo enviar la orden: {p0}', {p0: err}));
  } finally {
    btn.innerText = t("Enviar");
    btn.disabled = false;
  }
}

/**
 * Saves or updates the PIN on the server's active account so it is not asked for again.
 * @param {string} pin - the 6-digit PIN of the Ebro account.
 */
async function saveAccountPin(pin, currentPin) {
  // a failed answer throws, in words for a person (it used to say «guardado» anyway)
  await apiJson('POST', '/api/account/pin', { pin: pin, current_pin: currentPin || null });
  await checkAccountStatus();
}

/**
 * Opens a dialog to change or save the PIN in Ajustes -> Cuenta Ebro.
 */
async function openUpdatePinModal() {
  // Whether a PIN is saved, and what «Pedir el PIN» does, are already on the card this dialog opens from
  const newPin = await promptDialog('EVbro lo usa en las órdenes que no te lo piden. Déjalo en blanco para quitarlo. No cambia el PIN de la cuenta del coche.',
    { title: 'PIN guardado en EVbro', type: 'password', inputmode: 'numeric', placeholder: '••••••', maxLength: 6, confirmText: 'Guardar' });
  if (newPin === null) return; // Cancelled
  const pin = newPin.trim();
  if (pin && !/^[0-9]{6}$/.test(pin)) { showToast(t('El PIN del coche tiene {p0} dígitos.', { p0: 6 }), 'warning', 6000); return; }
  let currentPin = null;
  if (pin && currentAccountInfo?.has_pin) {
    // Replacing the stored PIN asks for it (deleting it does not): a session alone must not be able to swap it
    currentPin = await askStoredPin('Escribe el PIN guardado ahora para sustituirlo.', 'PIN guardado en EVbro', 'Sustituir');
    if (currentPin === null) return;
  }

  try {
    await saveAccountPin(pin, currentPin);
    showToast(pin ? 'PIN guardado.' :'PIN borrado. Las órdenes volverán a pedirlo.', 'success', 6000);
  } catch (e) {
    showToast(t('No se pudo guardar el PIN: {p0}', {p0: e.message || e}), 'error', 6000);
  }
}
