/* EVbro — Ebro account: status, connection and disconnection.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let currentAccountInfo = null;

// The header dot: green = account and car channel fine; orange = the account works but the car's live channel (MQTT) is stopped;
// red = no Ebro account, or the cloud no longer accepts its session and password
const CHANNEL_STOPPED = ['conflict', 'rejected', 'error', 'no_certs'];
function paintAccountDot(level, title) {
  const dot = document.getElementById('accountStatusDot');
  if (!dot) return;
  dot.classList.remove('connected', 'disconnected', 'error');
  dot.classList.add({ ok: 'connected', channel: 'disconnected', account: 'error' }[level]);
  const btn = document.getElementById('btnAccountStatus');
  if (btn) btn.title = title;
}

// The car's MQTT channel stopped because another app used the account: shown on Inicio (where nobody misses it) and in the
// account card; «Sincronizar» in either place brings it back. With the account fine, a stopped channel turns the dot orange.
async function showAccountChannelNotice() {
  const notes = ['settingsAccountChannel', 'homeChannelBanner'].map((id) => document.getElementById(id)).filter(Boolean);
  // A member has no Ebro account, so no channel of its own: the server answers 403 (it did at every start-up and every time Inicio
  // was opened; QA audit M4)
  if (typeof currentRole === 'function' && currentRole() === 'member') { notes.forEach((note) => { note.hidden = true; }); return; }
  let state = null;
  try {
    const res = await fetch('/api/car-events/status');
    const s = res.ok ? await res.json() : null;
    state = s && s.enabled !== false ? s.state : null;
  } catch (e) {
    state = null;
  }
  notes.forEach((note) => { note.hidden = state !== 'conflict'; });
  const accountOk = !!(currentAccountInfo && currentAccountInfo.connected && currentAccountInfo.session_ok !== false);
  if (accountOk) {
    paintAccountDot(CHANNEL_STOPPED.includes(state) ? 'channel' : 'ok',
      CHANNEL_STOPPED.includes(state) ? t('Cuenta del coche conectada, pero el canal en directo del coche está parado') : t('Cuenta del coche conectada'));
  }
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && currentAccountInfo) showAccountChannelNotice(); });

// The brands this server can connect an account with (GET /api/account/status `brands`; services/cloud_brand.py): only Ebro unless
// the server enables the other brands of the same platform, and then the connection form shows a brand choice
const EBRO_ONLY = [{ key: 'ebro', login_types: ['phone'], pin_length: 6 }];
const BRAND_LABELS = { ebro: 'Ebro', omoda_jaecoo: 'Omoda · Jaecoo', chery: 'Chery', lepas: 'Lepas' };     // brand names: never translated
let accountBrands = EBRO_ONLY;

function chosenAccountBrand() {
  const select = document.getElementById('accBrand');
  const key = accountBrands.length > 1 && select ? select.value : 'ebro';
  return accountBrands.find((b) => b.key === key) || accountBrands[0];
}

function chosenLoginType(brand) {
  const select = document.getElementById('accLoginType');
  const types = brand.login_types || ['phone'];
  return types.length > 1 && select && types.includes(select.value) ? select.value : types[0];
}

/** The brand choice, filled from the server's list; hidden (the Ebro form as always) when there is only one brand. */
function renderAccountBrands(data) {
  accountBrands = (data && Array.isArray(data.brands) && data.brands.length) ? data.brands : EBRO_ONLY;
  const box = document.getElementById('accBrandFields');
  const select = document.getElementById('accBrand');
  if (!box || !select) return;
  const several = accountBrands.length > 1;
  box.hidden = !several;
  if (several && select.options.length !== accountBrands.length) {
    const was = select.value;
    select.textContent = '';
    accountBrands.forEach((b) => select.add(new Option(BRAND_LABELS[b.key] || b.key, b.key)));
    select.value = accountBrands.some((b) => b.key === was) ? was : 'ebro';
  }
  accountFormChanged();
}

/** The form for the chosen brand: e-mail or phone, its texts (Ebro's, or neutral ones for another brand) and its PIN length. */
function accountFormChanged() {
  const brand = chosenAccountBrand();
  const loginType = chosenLoginType(brand);
  const isEbro = brand.key === 'ebro';
  const typeRow = document.getElementById('accLoginTypeRow');
  if (typeRow) typeRow.hidden = (brand.login_types || []).length < 2;
  const emailRow = document.getElementById('accEmailRow');
  if (emailRow) emailRow.hidden = loginType !== 'email';
  const phoneRow = document.getElementById('accPhoneRow');
  if (phoneRow) phoneRow.hidden = loginType === 'email';
  document.querySelectorAll('#accountModal [data-brand-only]').forEach((el) => {
    el.hidden = (el.dataset.brandOnly === 'ebro') !== isEbro;
  });
  const password = document.getElementById('accPassword');
  if (password) password.placeholder = isEbro ? t('La de tu cuenta de Ebro') : t('La de la cuenta del coche');
  const pin = document.getElementById('accPin');
  if (pin) {
    const digits = brand.pin_length || 6;
    pin.maxLength = digits;
    pin.placeholder = t('{p0} dígitos', { p0: digits });
  }
}

async function checkAccountStatus() {
  if (typeof currentRole === 'function' && currentRole() === 'member') return;      // members have no Ebro account
  try {
    const data = await apiJson('GET', '/api/account/status');
    currentAccountInfo = data;
    renderAccountBrands(data);
    renderPinPolicy(data);                 // the choice exists whether or not an Ebro account is connected right now

    const btnText = document.getElementById('accountBtnText');
    const settingsBadge = document.getElementById('settingsAccountBadge');
    const settingsPhone = document.getElementById('settingsAccountPhone');
    const settingsVehicles = document.getElementById('settingsAccountVehicles');
    const settingsPin = document.getElementById('settingsAccountPinStatus');
    const connectBtn = document.getElementById('btnSettingsConnect');     // «Conectar» or «Desconectar», depending on the state
    const syncBtn = document.getElementById('btnSettingsSync');           // only makes sense with a connected account

    if (data.connected) {
      // `session_ok === false`: the cloud rejects the stored session and password; only connecting the account again fixes it
      const expired = data.session_ok === false;
      if (expired) paintAccountDot('account', t('La nube del coche ya no acepta la sesión: vuelve a conectar la cuenta'));
      else paintAccountDot('ok', t('Cuenta del coche conectada'));      // orange if the car channel turns out to be stopped
      if (btnText) {
        btnText.innerText = expired ? "Sesión caducada" : (data.phone || data.email || "Conectado");
      }
      if (settingsBadge) {
        settingsBadge.className = expired ? "status-badge plugged" : "status-badge driving";
        settingsBadge.innerText = expired ? "Sesión caducada" : "Conectado";
      }
      if (settingsPhone) settingsPhone.innerText = data.phone || data.email || "Conectado";
      if (settingsVehicles) settingsVehicles.innerText = data.vehicles_count === 1 ? t('1 coche') : t('{p0} coches', { p0: data.vehicles_count });
      if (settingsPin) {
        settingsPin.innerText = data.has_pin ? "Guardado" : "No guardado";
        settingsPin.style.color = data.has_pin ? "var(--accent-green)" : "var(--text-secondary)";
      }
      if (connectBtn) {
        connectBtn.textContent = "Desconectar";
        connectBtn.className = "btn-secondary is-danger";
        connectBtn.onclick = logoutEbroAccount;
      }
      if (syncBtn) syncBtn.disabled = false;
      const pwdBtn = document.getElementById('btnEbroPassword');
      if (pwdBtn) pwdBtn.hidden = data.source !== 'web_login';      // the server's own `.env` account is changed in the file
      const pinBtn = document.getElementById('btnEbroPin');
      if (pinBtn) pinBtn.hidden = data.source !== 'web_login' || !(data.vehicles || []).length;
      showAccountChannelNotice();
    } else {
      ['btnEbroPassword', 'btnEbroPin'].forEach((id) => { const b = document.getElementById(id); if (b) b.hidden = true; });
      paintAccountDot('account', t('Sin cuenta del coche conectada'));
      if (btnText) {
        btnText.innerText = "Conectar cuenta";
      }
      if (settingsBadge) {
        settingsBadge.className = "status-badge parked";
        settingsBadge.innerText = "Sin conectar";
      }
      if (settingsPhone) settingsPhone.innerText = "No conectado";
      if (settingsVehicles) settingsVehicles.innerText = data.vehicles_count === 1 ? t('1 guardado') : t('{p0} guardados', { p0: data.vehicles_count });
      if (settingsPin) settingsPin.innerText = "No guardado";
      if (connectBtn) {
        connectBtn.textContent = "Conectar";
        connectBtn.className = "btn-primary";
        connectBtn.onclick = openAccountModal;
      }
      if (syncBtn) syncBtn.disabled = true;
      showAccountChannelNotice();            // no account, no channel: the notice goes away
    }
  } catch (err) {
    console.warn("Failed to check the account status:", err);
    // Not «Comprobando…» for ever next to a made-up «No conectado» (QA audit M2): only while nothing was ever read
    const settingsBadge = document.getElementById('settingsAccountBadge');
    if (!currentAccountInfo && settingsBadge) {
      settingsBadge.className = 'status-badge parked';
      settingsBadge.innerText = t('Sin lectura');
      const phone = document.getElementById('settingsAccountPhone');
      if (phone && typeof readFailedHtml === 'function') phone.innerHTML = readFailedHtml('No se pudo leer el estado de la cuenta del coche.');
      ['settingsAccountVehicles', 'settingsAccountPinStatus'].forEach((id) => { const el = document.getElementById(id); if (el) el.innerText = '--'; });
    }
  }
}

async function openAccountModal() {
  await checkAccountStatus();
  // Connected: its card in Ajustes → Cuenta already shows the phone, the cars, «Sincronizar» and «Desconectar» (dialogs audit 5.3)
  if (currentAccountInfo && currentAccountInfo.connected) {
    switchTab('settings');
    switchSettingsSubTab('account');
    const card = document.querySelector('details[data-key="ebro"]');
    if (card) { card.open = true; card.scrollIntoView({ block: 'start', behavior: 'smooth' }); }
    return;
  }
  const errBox = document.getElementById('accLoginError');
  if (errBox) errBox.style.display = 'none';
  const modal = document.getElementById('accountModal');
  if (modal) modal.classList.add('open');
}

function closeAccountModal() {
  const modal = document.getElementById('accountModal');
  if (modal) modal.classList.remove('open');
  showEbroPassword(false);                                  // never left readable behind a closed dialog
  // …nor left typed: after connecting (or cancelling) the password and the PIN stayed in the closed window, and «Mostrar» showed
  // them again the next time it opened, for instance after «Desconectar» (QA of 30-11-2026). The phone is not a secret: it stays.
  ['accPassword', 'accPin'].forEach((id) => { const f = document.getElementById(id); if (f) f.value = ''; });
}

/** «Mostrar»: the manager sees the Ebro password about to be sent (the cloud blocks the account for 5 minutes after five wrong ones). */
function showEbroPassword(show) {
  const field = document.getElementById('accPassword');
  const btn = document.getElementById('accPasswordShow');
  if (!field || !btn) return;
  field.type = show ? 'text' : 'password';
  btn.textContent = show ? t('Ocultar') : t('Mostrar');
  btn.setAttribute('aria-pressed', String(show));
}
function toggleEbroPassword() {
  showEbroPassword(document.getElementById('accPassword').type === 'password');
}

/** The toast after connecting: Ebro's words for an Ebro account, neutral ones for another brand. */
function accountConnectedText(isEbro, n) {
  if (isEbro) {
    return n === 1 ? t('Cuenta de Ebro conectada: un coche en la cuenta.') : n ? t('Cuenta de Ebro conectada: {p0} coches en la cuenta.', { p0: n })
      : t('Cuenta de Ebro conectada. No se ha encontrado ningún coche en ella.');
  }
  return n === 1 ? t('Cuenta del coche conectada: un coche en la cuenta.') : n ? t('Cuenta del coche conectada: {p0} coches en la cuenta.', { p0: n })
    : t('Cuenta del coche conectada. No se ha encontrado ningún coche en ella.');
}

async function submitEbroLogin() {
  const brand = chosenAccountBrand();
  const isEbro = brand.key === 'ebro';
  const loginType = chosenLoginType(brand);
  const area = document.getElementById('accAreaCode').value.trim() || '34';
  const phone = document.getElementById('accPhone').value.trim();
  const emailField = document.getElementById('accEmail');
  const email = emailField ? emailField.value.trim() : '';
  const password = document.getElementById('accPassword').value;
  const pin = document.getElementById('accPin').value.trim();
  const pinDigits = brand.pin_length || 6;
  const errBox = document.getElementById('accLoginError');
  const btn = document.getElementById('btnSubmitLogin');
  const btnText = document.getElementById('btnLoginText');

  // what is missing or wrong, under its own field (accessibility audit A3b); the box below keeps the server's answers
  if (errBox) errBox.style.display = 'none';
  if (loginType === 'email') {
    if (!email) return fieldError('accEmail', 'Escribe el correo y la contraseña.');
    if (!password) return fieldError('accPassword', 'Escribe el correo y la contraseña.');
  } else {
    if (!phone) return fieldError('accPhone', 'Escribe el teléfono y la contraseña.');
    if (!password) return fieldError('accPassword', 'Escribe el teléfono y la contraseña.');
  }
  if (pin && !new RegExp(`^[0-9]{${pinDigits}}$`).test(pin)) {
    return fieldError('accPin', t('El PIN del coche tiene {p0} dígitos.', { p0: pinDigits }));
  }

  if (errBox) errBox.style.display = 'none';
  btn.disabled = true;
  btnText.innerText = isEbro ? "Comprobando con Ebro…" : t('Comprobando…');

  // Ebro's request as always; the brand and the e-mail only go when the server offers a choice of brand
  const body = { area_code: area, phone: loginType === 'email' ? '' : phone, password: password, pin: pin || null };
  if (accountBrands.length > 1) Object.assign(body, { brand: brand.key, login_type: loginType, email: loginType === 'email' ? email : null });

  try {
    const res = await fetch('/api/account/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });

    const data = await res.json();
    if (res.ok) {
      closeAccountModal();
      await checkAccountStatus();
      await loadVehicles();
      const n = data.vehicles ? data.vehicles.length : 0;
      showToast(accountConnectedText(isEbro, n), 'success', 6000);
      if (window.EbroPush && EbroPush.suggest) EbroPush.suggest();       // without a channel the notices would only stay in the bell
    } else {
      if (errBox) {
        errBox.innerText = data.detail || "Error de autenticación. Comprueba tus datos.";
        // 424 = the cloud refused the phone or password: an account used only with codes may have no password at all
        if (res.status === 424) {
          errBox.innerText += ' ' + (isEbro ? t('Si siempre entras con un código por SMS, puede que tu cuenta de Ebro no tenga contraseña.')
            : t('Si siempre entras con un código, puede que tu cuenta no tenga contraseña.'));
        }
        errBox.style.display = 'block';
      }
    }
  } catch (err) {
    if (errBox) {
      errBox.innerText = t('Sin conexión.');
      errBox.style.display = 'block';
    }
  } finally {
    btn.disabled = false;
    btnText.innerText = t("Conectar");
  }
}

async function logoutEbroAccount() {
  if (!await confirmDialog('¿Desconectar la cuenta del coche? No verás el coche ni podrás mandarle órdenes hasta conectarla otra vez. Se borran la contraseña y el PIN guardados; lo demás no se borra.',
    { confirmText: 'Desconectar', danger: true })) return;

  try {
    const res = await fetch('/api/account/logout', { method: 'POST' });
    if (res.ok) {
      closeAccountModal();
      await checkAccountStatus();
      showToast('Cuenta del coche desconectada.', 'success');
    } else {
      showToast('No se pudo desconectar la cuenta.', 'error');
    }
  } catch (err) {
    showToast('Sin conexión.', 'error');
  }
}


// ───────────────────────── Changing the password of the Ebro account ─────────────────────────
const EBRO_PASSWORD_FIELDS = ['ebroPwdCurrent', 'ebroPwdNew', 'ebroPwdRepeat'];
const EBRO_PASSWORD_SPECIAL = '!@#$%~&*()_-+=}[]:;"\'<>,.?/';

/** The official app's rule (core/ebro_account.py): 8 to 16 characters with a letter, a digit and a special character. */
function ebroPasswordFormatOk(pw) {
  return pw.length >= 8 && pw.length <= 16 && /[A-Za-z]/.test(pw) && /[0-9]/.test(pw) && [...pw].some((c) => EBRO_PASSWORD_SPECIAL.includes(c));
}

function showEbroPasswordError(text) {
  const box = document.getElementById('ebroPwdError');
  if (!box) return;
  box.textContent = text || '';
  box.hidden = !text;
}

function setEbroPasswordFieldsVisible(show) {
  EBRO_PASSWORD_FIELDS.forEach((id) => { const f = document.getElementById(id); if (f) f.type = show ? 'text' : 'password'; });
  const btn = document.getElementById('ebroPwdShow');
  if (btn) {
    btn.textContent = show ? t('Ocultar') : t('Mostrar');
    btn.setAttribute('aria-pressed', String(show));
  }
}
function toggleEbroPasswordFields() {
  setEbroPasswordFieldsVisible(document.getElementById('ebroPwdNew').type === 'password');
}

/** «¿No la recuerdas?» only for an account that can reset with a code (the server says how, or that it cannot: `reset`). */
function showEbroResetLink(modalId) {
  const link = document.querySelector(`#${modalId} .ebro-reset-link`);
  if (link) link.hidden = !!currentAccountInfo && 'reset' in currentAccountInfo && !currentAccountInfo.reset;
}
function openEbroPasswordModal() {
  EBRO_PASSWORD_FIELDS.forEach((id) => { const f = document.getElementById(id); if (f) f.value = ''; });
  setEbroPasswordFieldsVisible(false);
  showEbroPasswordError('');
  showEbroResetLink('ebroPasswordModal');
  document.getElementById('ebroPasswordModal').classList.add('open');
  document.getElementById('ebroPwdCurrent').focus();
}

function closeEbroPasswordModal() {
  document.getElementById('ebroPasswordModal').classList.remove('open');
  EBRO_PASSWORD_FIELDS.forEach((id) => { const f = document.getElementById(id); if (f) f.value = ''; });   // never left behind
  setEbroPasswordFieldsVisible(false);
}

async function submitEbroPassword() {
  const current = document.getElementById('ebroPwdCurrent').value;
  const fresh = document.getElementById('ebroPwdNew').value;
  const repeat = document.getElementById('ebroPwdRepeat').value;
  // what is missing or wrong, under its own field (as the window to connect does: accessibility audit A3b); the box keeps Ebro's answers
  showEbroPasswordError('');
  if (!current || !fresh) return fieldError(current ? 'ebroPwdNew' : 'ebroPwdCurrent', t('Escribe la contraseña actual y la nueva.'));
  if (!ebroPasswordFormatOk(fresh)) return fieldError('ebroPwdNew', t('La contraseña nueva debe tener de 8 a 16 caracteres, con letras, números y algún carácter especial.'));
  if (fresh !== repeat) return fieldError('ebroPwdRepeat', t('Las dos contraseñas nuevas no coinciden.'));
  if (fresh === current) return fieldError('ebroPwdNew', t('La contraseña nueva es igual que la actual.'));

  const btn = document.getElementById('btnEbroPwdSubmit');
  btn.disabled = true;
  showEbroPasswordError('');
  try {
    const res = await fetch('/api/account/ebro-password', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password: current, new_password: fresh }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.status);
    closeEbroPasswordModal();
    await checkAccountStatus();
    if (data.session_renewed) showToast(t('Contraseña de la cuenta cambiada. EVbro ya usa la nueva.'), 'success', 9000);
    else alertDialog(t('La nube del coche todavía no deja entrar con la nueva. EVbro lo seguirá intentando; si no conecta, vuelve a conectar la cuenta.'), { title: 'Contraseña cambiada' });
  } catch (e) {
    showEbroPasswordError(e.message || String(e));
  } finally {
    btn.disabled = false;
  }
}


// ───────────────────────── Changing the PIN of the Ebro account (in the cloud, not EVbro's copy) ─────────────────────────
const EBRO_PIN_FIELDS = ['ebroPinCurrent', 'ebroPinNew', 'ebroPinRepeat'];

/** The car the change goes through: the one on screen when it is a car of the account, else the account's first one. */
function ebroPinCar() {
  const cars = (currentAccountInfo && currentAccountInfo.vehicles) || [];
  return cars.find((c) => typeof currentVin !== 'undefined' && c.vin === currentVin) || cars[0] || null;
}

function showEbroPinError(text) {
  const box = document.getElementById('ebroPinError');
  if (!box) return;
  box.textContent = text || '';
  box.hidden = !text;
}

function setEbroPinFieldsVisible(show) {
  EBRO_PIN_FIELDS.forEach((id) => { const f = document.getElementById(id); if (f) f.type = show ? 'text' : 'password'; });
  const btn = document.getElementById('ebroPinShow');
  if (btn) {
    btn.textContent = show ? t('Ocultar') : t('Mostrar');
    btn.setAttribute('aria-pressed', String(show));
  }
}
function toggleEbroPinFields() {
  setEbroPinFieldsVisible(document.getElementById('ebroPinNew').type === 'password');
}

function openEbroPinModal() {
  EBRO_PIN_FIELDS.forEach((id) => { const f = document.getElementById(id); if (f) f.value = ''; });
  setEbroPinFieldsVisible(false);
  showEbroPinError('');
  showEbroResetLink('ebroPinModal');
  const cars = (currentAccountInfo && currentAccountInfo.vehicles) || [];
  const car = ebroPinCar();
  const carLine = document.getElementById('ebroPinCar');
  if (carLine) {                       // with several cars, say through which one it goes (whether the PIN is per car is not known)
    carLine.hidden = cars.length < 2 || !car;
    if (car) carLine.textContent = t('Se cambia a través de {p0}.', {p0: car.name || privateId(car.vin, 'vin')});
  }
  document.getElementById('ebroPinModal').classList.add('open');
  document.getElementById('ebroPinCurrent').focus();
}

function closeEbroPinModal() {
  document.getElementById('ebroPinModal').classList.remove('open');
  EBRO_PIN_FIELDS.forEach((id) => { const f = document.getElementById(id); if (f) f.value = ''; });     // never left behind
  setEbroPinFieldsVisible(false);
}

async function submitEbroPin() {
  const current = document.getElementById('ebroPinCurrent').value.trim();
  const fresh = document.getElementById('ebroPinNew').value.trim();
  const repeat = document.getElementById('ebroPinRepeat').value.trim();
  const car = ebroPinCar();
  if (!car) { showEbroPinError(t('La cuenta del coche no tiene ningún coche.')); return; }
  // what is missing or wrong, under its own field (accessibility audit A3b); the box keeps Ebro's answers
  showEbroPinError('');
  if (!/^[0-9]{6}$/.test(current)) return fieldError('ebroPinCurrent', t('Escribe el PIN actual.'));
  if (!/^[0-9]{6}$/.test(fresh)) return fieldError('ebroPinNew', t('El PIN nuevo tiene que tener 6 dígitos.'));
  if (fresh !== repeat) return fieldError('ebroPinRepeat', t('Los dos PIN nuevos no coinciden.'));
  if (fresh === current) return fieldError('ebroPinNew', t('El PIN nuevo es igual que el actual.'));

  const btn = document.getElementById('btnEbroPinSubmit');
  if (btn.disabled) return;            // already on its way (Enter in the field while the button works): two wrong tries lock the PIN
  btn.disabled = true;
  showEbroPinError('');
  try {
    const res = await fetch('/api/account/ebro-pin', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ vin: car.vin, current_pin: current, new_pin: fresh }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.status);
    closeEbroPinModal();
    if (typeof commandPinMap !== 'undefined') commandPinMap = null;
    await checkAccountStatus();
    showToast(data.stored_pin_updated ? t('PIN de la cuenta cambiado. El PIN guardado en EVbro ya es el nuevo.') : t('PIN de la cuenta cambiado. Úsalo en las órdenes que te lo pidan.'), 'success', 7000);
  } catch (e) {
    showEbroPinError(e.message || String(e));
  } finally {
    btn.disabled = false;
  }
}


// ───────────────────────── Resetting the password or PIN of the car's account with a code ─────────────────────────
// Ebro: the cloud only sends the SMS after its own puzzle: the piece is slid along the background and `x` is measured on the cloud's
// 310 px wide image, whatever width it is shown at (core/ebro_reset.py). The other brands: Alibaba Cloud's captcha, run in a
// sandboxed page of its own (GET /captcha/aliyun) that hands its proof back with postMessage; the code then comes by SMS, or by
// e-mail to an account that signs in with one. Which of them the account uses comes from the server (`reset` in the status).
window.EbroReset = (function () {
  let purpose = 'pin';
  let width = 310;            // the width `x` is measured on (the server says it)
  let busy = false;
  let resendTimer = null;     // the countdown to «Pedir otro SMS»: a minute, as the official app
  let kind = 'puzzle';        // 'puzzle' (Ebro), 'aliyun_sms' or 'aliyun_email'
  let frame = null;           // the captcha page's frame, while it is shown

  const aliyun = () => kind !== 'puzzle';
  const byEmail = () => kind === 'aliyun_email';

  function stopCountdown() { if (resendTimer) { clearInterval(resendTimer); resendTimer = null; } }
  function countdown(seconds) {
    stopCountdown();
    const btn = byId('ebroResetResend');
    let left = Math.max(0, Math.round(seconds || 0));
    const paint = () => {
      btn.disabled = left > 0;
      if (byEmail()) btn.textContent = left > 0 ? t('Pedir otro código ({p0} s)', {p0: left}) : t('Pedir otro código');
      else btn.textContent = left > 0 ? t('Pedir otro SMS ({p0} s)', {p0: left}) : t('Pedir otro SMS');
    };
    paint();
    if (left > 0) resendTimer = setInterval(() => { left -= 1; paint(); if (left <= 0) stopCountdown(); }, 1000);
  }
  /** Back to the puzzle for a new SMS (the server keeps the minute and the cap anyway). */
  function resend() {
    stopCountdown();
    byId('ebroResetCode').value = '';
    step(false);
    newCaptcha();
  }

  function error(text) { const box = byId('ebroResetError'); box.textContent = text || ''; box.hidden = !text; }
  function step(code) {
    byId('ebroResetStepCaptcha').hidden = code;
    byId('ebroResetStepCode').hidden = !code;
    byId('btnEbroResetSubmit').hidden = !code;
  }
  /** Pixels on the shown background that the slider stands for, and the scale from the cloud's image to it. */
  function geometry() {
    const shown = byId('ebroCaptchaBg').clientWidth || width;
    const piece = byId('ebroCaptchaPiece').clientWidth || 0;
    return { scale: shown / width, travel: Math.max(0, shown - piece) };
  }
  function move(value) {
    const { travel } = geometry();
    byId('ebroCaptchaPiece').style.left = `${(travel * value) / 1000}px`;
  }

  function dropFrame() {
    if (frame) { frame.remove(); frame = null; }
  }
  /** Alibaba's captcha: what it starts with comes from the account's cloud, through EVbro; the page that runs it has no access to
   * EVbro (its own sandboxed origin). */
  async function newAliyunCaptcha(keepError) {
    if (!keepError) error('');
    dropFrame();
    byId('ebroAliyunLoading').hidden = false;
    try {
      const res = await fetch('/api/account/ebro-reset/scene', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ purpose }) });
      const data = await res.json().catch(() => ({}));
      if (res.status === 429) {
        byId('ebroAliyunLoading').hidden = true;
        error(typeof data.detail === 'string' ? data.detail : t('Espera un poco antes de pedir otro código.'));
        return;
      }
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.status);
      const query = new URLSearchParams({ sceneId: data.scene_id || '', prefix: data.prefix || '', encryptedSceneId: data.encrypted_scene_id || '',
                                          region: data.region || 'sgp', lang: (document.documentElement.lang || 'es').slice(0, 2) });
      frame = document.createElement('iframe');
      frame.className = 'ebro-aliyun-frame';
      frame.title = t('Captcha');
      frame.setAttribute('sandbox', 'allow-scripts');
      frame.setAttribute('referrerpolicy', 'no-referrer');
      frame.src = `/captcha/aliyun?${query}`;
      byId('ebroAliyunBox').appendChild(frame);
    } catch (e) {
      byId('ebroAliyunLoading').hidden = true;
      error(t('No se pudo cargar el captcha: {p0}', {p0: e.message || e}));
    }
  }
  /** What the captcha page says. Only its own frame is listened to. */
  function onFrameMessage(event) {
    if (!frame || event.source !== frame.contentWindow) return;
    const data = event.data || {};
    if (data.source !== 'evbro-aliyun-captcha') return;
    if (data.type === 'ready') byId('ebroAliyunLoading').hidden = true;
    else if (data.type === 'success' && typeof data.proof === 'string' && data.proof) sendCode(data.proof);
    else if (data.type === 'fail') error(t('No se ha resuelto el captcha. Inténtalo otra vez.'));
    else if (data.type === 'error') { byId('ebroAliyunLoading').hidden = true; error(t('No se pudo cargar el captcha: {p0}', {p0: t('Alibaba Cloud no responde')})); }
  }
  window.addEventListener('message', onFrameMessage);

  async function sendCode(proof) {
    if (busy) return;
    busy = true;
    error('');
    try {
      const res = await fetch('/api/account/ebro-reset/send', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ verification: proof }) });
      const data = await res.json().catch(() => ({}));
      if (res.status === 409) {                                   // the captcha expired: a new one
        error(typeof data.detail === 'string' ? data.detail : t('El captcha ha caducado: pide otro.'));
        busy = false;
        await newAliyunCaptcha(true);
        return;
      }
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.status);
      dropFrame();
      byId('ebroResetSent').textContent = data.channel === 'email'
        ? t('Código enviado por correo a {p0}.', {p0: data.email || t('tu correo')})
        : t('Código enviado por SMS a {p0}.', {p0: data.phone || t('tu teléfono')});
      step(true);
      countdown(data.resend_in || 60);
      byId('ebroResetCode').focus();
    } catch (e) {
      error(e.message || String(e));
      await newAliyunCaptcha(true);                               // each captcha is good for one try
    } finally {
      busy = false;
    }
  }

  async function newCaptcha(keepError) {
    if (aliyun()) return newAliyunCaptcha(keepError);
    if (!keepError) error('');
    byId('ebroCaptchaSlider').value = 0;
    byId('ebroCaptchaSlider').disabled = true;
    byId('ebroCaptchaLoading').hidden = false;
    byId('ebroCaptchaBg').removeAttribute('src');
    byId('ebroCaptchaPiece').removeAttribute('src');
    try {
      const res = await fetch('/api/account/ebro-reset/captcha', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ purpose }) });
      const data = await res.json().catch(() => ({}));
      if (res.status === 429) {                                   // too soon for another SMS: say so as it is
        byId('ebroCaptchaLoading').hidden = true;
        error(typeof data.detail === 'string' ? data.detail : t('Espera un poco antes de pedir otro SMS.'));
        return;
      }
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.status);
      width = data.width || 310;
      byId('ebroCaptchaBg').src = `data:image/png;base64,${data.background}`;
      byId('ebroCaptchaPiece').src = `data:image/png;base64,${data.piece}`;
      byId('ebroCaptchaLoading').hidden = true;
      byId('ebroCaptchaSlider').disabled = false;
      move(0);
    } catch (e) {
      byId('ebroCaptchaLoading').hidden = true;
      error(t('No se pudo cargar el captcha: {p0}', {p0: e.message || e}));
    }
  }

  async function release() {
    if (busy || byId('ebroCaptchaSlider').disabled) return;
    const value = Number(byId('ebroCaptchaSlider').value);
    if (!value) return;
    const { scale, travel } = geometry();
    const x = Math.round(((travel * value) / 1000 / scale) * 100) / 100;
    busy = true;
    byId('ebroCaptchaSlider').disabled = true;
    error('');
    try {
      const res = await fetch('/api/account/ebro-reset/sms', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ x }) });
      const data = await res.json().catch(() => ({}));
      if (res.status === 422 || res.status === 409) {           // the piece did not fit, or the puzzle expired: a new one
        error(typeof data.detail === 'string' ? data.detail : t('No has colocado bien la pieza. Prueba con otro captcha.'));
        busy = false;
        await newCaptcha(true);                                   // the reason stays on screen
        return;
      }
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.status);
      byId('ebroResetSent').textContent = t('Código enviado por SMS a {p0}.', {p0: data.phone || t('tu teléfono')});
      step(true);
      countdown(data.resend_in || 60);
      byId('ebroResetCode').focus();
    } catch (e) {
      error(e.message || String(e));
      byId('ebroCaptchaSlider').disabled = false;
    } finally {
      busy = false;
    }
  }

  function setShow(show) {
    ['ebroResetNew', 'ebroResetRepeat'].forEach((id) => { byId(id).type = show ? 'text' : 'password'; });
    byId('ebroResetShow').textContent = show ? t('Ocultar') : t('Mostrar');
    byId('ebroResetShow').setAttribute('aria-pressed', String(show));
  }
  function toggleShow() { setShow(byId('ebroResetNew').type === 'password'); }

  function open(what) {
    purpose = what === 'password' ? 'password' : 'pin';
    const pin = purpose === 'pin';
    const reset = currentAccountInfo && currentAccountInfo.reset;
    kind = reset === 'aliyun_sms' || reset === 'aliyun_email' ? reset : 'puzzle';
    document.querySelectorAll('#ebroResetModal [data-reset-only]').forEach((el) => {
      el.hidden = (el.dataset.resetOnly === 'puzzle') === aliyun();
    });
    byId('ebroResetAliyunIntro').textContent = byEmail()
      ? t('Resuelve el captcha y la nube de tu coche te enviará un código por correo.')
      : t('Resuelve el captcha y la nube de tu coche te enviará un código por SMS.');
    byId('ebroResetCodeLabel').textContent = byEmail() ? t('Código del correo') : t('Código del SMS');
    byId('ebroResetTitle').textContent = pin ? t('Restablecer el PIN de la cuenta') : t('Restablecer la contraseña de la cuenta');
    byId('ebroResetNewLabel').textContent = pin ? t('PIN nuevo') : t('Contraseña nueva');
    byId('ebroResetRepeatLabel').textContent = pin ? t('Repite el PIN nuevo') : t('Repite la contraseña nueva');
    byId('ebroResetHint').textContent = pin ? t('6 dígitos.') : t('De 8 a 16 caracteres, con letras, números y algún carácter especial (por ejemplo ! @ # $ % * . -).');
    byId('ebroResetNew').maxLength = pin ? 6 : 16;
    byId('ebroResetRepeat').maxLength = pin ? 6 : 16;
    byId('ebroResetNew').inputMode = pin ? 'numeric' : 'text';
    byId('ebroResetRepeat').inputMode = pin ? 'numeric' : 'text';
    ['ebroResetCode', 'ebroResetNew', 'ebroResetRepeat'].forEach((id) => { byId(id).value = ''; });
    setShow(false);
    step(false);
    error('');
    closeEbroPinModal();              // with their own functions: what was typed in them (the current PIN or password) is not kept
    closeEbroPasswordModal();
    byId('ebroResetModal').classList.add('open');
    newCaptcha();
  }

  function close() {
    stopCountdown();
    dropFrame();
    byId('ebroResetModal').classList.remove('open');
    ['ebroResetCode', 'ebroResetNew', 'ebroResetRepeat'].forEach((id) => { byId(id).value = ''; });     // never left behind
    setShow(false);
  }

  async function submit() {
    const code = byId('ebroResetCode').value.trim();
    const fresh = byId('ebroResetNew').value;
    const repeat = byId('ebroResetRepeat').value;
    const pin = purpose === 'pin';
    // what is missing or wrong, under its own field (accessibility audit A3b); the box keeps Ebro's answers
    error('');
    if (!/^[0-9]{4,8}$/.test(code)) {
      return fieldError('ebroResetCode', byEmail() ? t('Escribe el código que te ha llegado por correo.') : t('Escribe el código que te ha llegado por SMS.'));
    }
    if (pin ? !/^[0-9]{6}$/.test(fresh) : !ebroPasswordFormatOk(fresh)) {
      return fieldError('ebroResetNew', pin ? t('El PIN nuevo tiene que tener 6 dígitos.') : t('La contraseña nueva debe tener de 8 a 16 caracteres, con letras, números y algún carácter especial.'));
    }
    if (fresh !== repeat) return fieldError('ebroResetRepeat', pin ? t('Los dos PIN nuevos no coinciden.') : t('Las dos contraseñas nuevas no coinciden.'));
    const car = pin ? ebroPinCar() : null;
    if (pin && !car) { error(t('La cuenta del coche no tiene ningún coche.')); return; }
    const btn = byId('btnEbroResetSubmit');
    btn.disabled = true;
    error('');
    try {
      const res = await fetch(pin ? '/api/account/ebro-reset/pin' : '/api/account/ebro-reset/password', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(pin ? { vin: car.vin, code, new_pin: fresh } : { code, new_password: fresh }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.status);
      close();
      if (pin && typeof commandPinMap !== 'undefined') commandPinMap = null;
      await checkAccountStatus();
      if (!pin && !data.session_renewed) {
        alertDialog(t('La nube del coche todavía no deja entrar con la nueva. EVbro lo seguirá intentando; si no conecta, vuelve a conectar la cuenta.'), { title: 'Contraseña cambiada' });
      } else {
        showToast(pin
          ? (data.stored_pin_updated ? t('PIN de la cuenta restablecido. El PIN guardado en EVbro ya es el nuevo.') : t('PIN de la cuenta restablecido.'))
          : t('Contraseña de la cuenta restablecida. EVbro ya usa la nueva.'),
          'success', 8000);
      }
    } catch (e) {
      error(e.message || String(e));
    } finally {
      btn.disabled = false;
    }
  }

  return { open, close, move, release, newCaptcha: () => newCaptcha(false), resend, toggleShow, submit };
})();
function openEbroResetModal(kind) { EbroReset.open(kind); }
function closeEbroResetModal() { EbroReset.close(); }


// ───────────────────────── When orders ask for the PIN ─────────────────────────
const PIN_POLICY_HINT = {
  open: 'Las órdenes que abren, desbloquean o desarman el coche (puertas, maletero, ventanillas, techo, ventilar y quitar la alarma) piden el PIN cada vez; las demás (clima, luces, cerrar…) usan el PIN guardado.',
  always: 'Todas las órdenes piden el PIN, también encender el clima o cerrar. La carga y la salida programada usan el PIN guardado.',
  never: 'Ninguna orden pide el PIN: con el PIN guardado, quien entre en EVbro con tu cuenta puede abrir el coche.',
};

function renderPinPolicy(data) {
  const box = document.getElementById('pinPolicyBox');
  if (!box) return;
  const policy = data.pin_policy || 'open';
  box.querySelectorAll('.theme-seg-btn').forEach((b) => {
    const on = b.dataset.policy === policy;
    b.classList.toggle('selected', on);
    b.setAttribute('aria-checked', String(on));
  });
  const hint = document.getElementById('pinPolicyHint');
  // each sentence through t() on its own: glued together they matched no key and stayed in Spanish (QA audit M6)
  if (hint) hint.textContent = t(PIN_POLICY_HINT[policy] || '') + (!data.has_pin && policy !== 'always' ? ' ' + t('Sin PIN guardado, toda orden lo pide.') : '');
}

/** The stored PIN, typed to confirm a change that weakens its protection (the server checks it). null when cancelled. */
async function askStoredPin(message, title, confirmText) {
  const pin = await promptDialog(message, { title, type: 'password', inputmode: 'numeric', placeholder: '••••••', maxLength: 6, confirmText });
  return pin === null ? null : pin.trim();
}

const PIN_POLICY_STRICTNESS = { always: 2, open: 1, never: 0 };

async function setPinPolicy(policy) {
  const current = currentAccountInfo?.pin_policy || 'open';
  let pin = null;
  if (PIN_POLICY_STRICTNESS[policy] < PIN_POLICY_STRICTNESS[current]) {
    // Asking for it less often needs the PIN itself: being signed in to EVbro is not enough (security audit, 27-11-2026)
    if (!currentAccountInfo?.has_pin) { showToast('Guarda primero el PIN en la cuenta.', 'warning', 5000); return; }
    const message = policy === 'never'
      ? 'Ninguna orden pedirá el PIN: quien entre en EVbro con tu cuenta podrá abrir el coche sin teclearlo. Escribe el PIN para confirmarlo.'
      : 'Escribe el PIN para confirmar el cambio.';
    pin = await askStoredPin(message, policy === 'never' ? 'No pedir nunca el PIN' : 'Pedir el PIN solo para abrir', 'Confirmar');
    if (pin === null) return;
  }
  try {
    await apiJson('PUT', '/api/account/pin-policy', { policy, pin });
    if (typeof commandPinMap !== 'undefined') commandPinMap = null;      // the catalogue's requires_pin changes with the policy
    showToast('Guardado.', 'success');
    await checkAccountStatus();
  } catch (e) {
    showToast(t('No se pudo cambiar: {p0}', {p0: e.message || e}), 'error', 6000);
  }
}


// ───────────────────────── Home Assistant: the manager's own MQTT broker ─────────────────────────
window.MqttHa = (function () {
  let link = null;

  /** Does this broker address stay inside the home network? IP literals of the private, loopback, link-local and CGNAT ranges
   *  (Tailscale), names without a dot (`core-mosquitto`) and the local suffixes. A public name may still point inside the house:
   *  the warning says «si está en internet». */
  function isLocalHost(host) {
    const h = String(host || '').trim().toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '');
    if (!h || h === 'localhost' || (!h.includes('.') && !h.includes(':'))) return true;
    if (/\.(local|lan|home|internal|localdomain|localhost|home\.arpa)$/.test(h)) return true;
    const v4 = h.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
    if (v4) {
      const a = Number(v4[1]); const b = Number(v4[2]);
      return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 169 && b === 254)
        || (a === 100 && b >= 64 && b <= 127);
    }
    if (h.includes(':')) return h === '::1' || /^f[cd][0-9a-f]{0,2}:/.test(h) || /^fe[89ab][0-9a-f]?:/.test(h);
    return false;
  }

  /** E10 of the security audit: without TLS the car's position and the broker's password travel in clear, which to a broker on
   *  the internet means to anybody on the way. Only a warning: a broker of the house without TLS is the usual case. */
  function checkTls() {
    const warn = byId('mqTlsWarn');
    if (!warn) return;
    const host = byId('mqHost').value;
    warn.hidden = byId('mqTls').checked || isLocalHost(host);
  }

  function form() {
    return { host: byId('mqHost').value.trim(), port: byId('mqPort').value ? parseInt(byId('mqPort').value, 10) : null, username: byId('mqUser').value.trim() || null,
             password: byId('mqPass').value || null, use_tls: byId('mqTls').checked, ha_discovery: byId('mqDiscovery').checked, enabled: byId('mqEnabled').checked,
             allow_open_commands: byId('mqOpen').checked };
  }

  function render() {
    if (!byId('mqHost')) return;
    byId('mqHost').value = link ? link.host : '';
    byId('mqPort').value = link && link.port ? link.port : '';
    byId('mqUser').value = link ? (link.username || '') : '';
    byId('mqPass').value = '';
    byId('mqPass').placeholder = link && link.has_password ? 'Guardada (déjala vacía para no cambiarla)' : '';
    byId('mqTls').checked = link ? !!link.use_tls : false;
    byId('mqDiscovery').checked = link ? !!link.ha_discovery : true;
    byId('mqEnabled').checked = link ? !!link.enabled : true;
    byId('mqOpen').checked = link ? !!link.allow_open_commands : false;
    byId('mqDelete').hidden = !link;
    checkTls();
    const st = byId('mqStatus');
    if (!link) { st.textContent = 'Sin conectar. Tus coches no se publican en ningún broker.'; st.dataset.tone = 'neutral'; return; }
    if (!link.enabled) { st.textContent = 'En pausa: no se publica nada.'; st.dataset.tone = 'neutral'; return; }
    if (link.last_error) { st.textContent = t('Sin conexión con el broker: {p0}', {p0: link.last_error}); st.dataset.tone = 'bad'; return; }
    st.textContent = link.connected ? t('Conectado a {p0}. Coches publicados: {p1}.', {p0: link.host, p1: link.cars.length}) : t('Conectando con {p0}…', {p0: link.host});
    st.dataset.tone = link.connected ? 'ok' : 'neutral';
  }

  async function load() {
    if (!byId('mqHost') || featureOff('integrations')) return;
    try {
      const res = await fetch('/api/account/mqtt');
      if (res.status === 403) { byId('mqttCard').hidden = true; return; }
      link = res.ok ? (await res.json()).link : null;
    } catch (e) { link = null; }
    render();
  }

  const call = (method, body) => apiJson(method, '/api/account/mqtt', body || undefined);

  async function test() {
    const body = form();
    if (!body.host) { showToast('Indica el broker.', 'warning'); return; }
    byId('mqTest').disabled = true;
    try {
      const data = await apiJson('POST', '/api/account/mqtt/test', body);
      showToast(data.ok ? 'Conexión correcta.' : t('No se pudo conectar: {p0}', {p0: data.error}), data.ok ? 'success' : 'error', 7000);
    } catch (e) {
      showToast(t('No se pudo probar: {p0}', {p0: e.message || e}), 'error', 6000);
    } finally { byId('mqTest').disabled = false; }
  }

  async function save() {
    const body = form();
    if (!body.host) { showToast('Indica el broker.', 'warning'); return; }
    if (body.allow_open_commands && !(link && link.allow_open_commands && link.host === body.host)) {
      // Whoever writes to that broker could open the car: switching it on asks for the PIN (the server checks it)
      body.pin = await askStoredPin('Home Assistant, y cualquiera que pueda escribir en ese broker, podrá abrir y desbloquear el coche. Escribe el PIN para permitirlo.',
        'Abrir el coche desde Home Assistant', 'Permitir');
      if (body.pin === null) return;
    }
    try {
      link = (await call('PUT', body)).link;
      render();
      showToast(link.connected ? 'Conectado: tus coches ya salen en Home Assistant.' : 'Guardado. Conectando con el broker…', 'success', 6000);
      setTimeout(load, 3000);
    } catch (e) { showToast(t('No se pudo guardar: {p0}', {p0: e.message || e}), 'error', 7000); }
  }

  async function remove() {
    if (!await confirmDialog('¿Quitar la conexión con Home Assistant? Dejará de recibir el coche.', { confirmText: 'Quitar', danger: true })) return;
    try { await call('DELETE'); link = null; render(); showToast('Conexión MQTT quitada', 'success'); }
    catch (e) { showToast(t('No se pudo quitar: {p0}', {p0: e.message || e}), 'error'); }
  }

  return { load, test, save, remove, checkTls, isLocalHost };
})();
