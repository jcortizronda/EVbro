/* EVbro — sign-in (own login, cookie session).
 *
 * Loaded before the feature scripts and core/bootstrap.js. It does three things:
 *   1. Intercepts fetch: if the API answers 401 (no session or expired) it shows the sign-in
 *      screen. Ebro account errors do NOT use 401 (see routes_commands.py), so they are not
 *      confused with this.
 *   2. Offers `EbroAuth.ready()` so the app does not load data until it knows whether there is a session.
 *   3. Handles first start (create user), sign-in/sign-out (also with fingerprint), password change, the account's e-mail and
 *      «¿Olvidaste la contraseña?» (a link by e-mail that opens the app with `#reset=<token>`; the fragment never reaches a server).
 *
 * The session lives in an HttpOnly cookie: this script never sees the token.
 */
(function () {
  'use strict';

  const nativeFetch = window.fetch.bind(window);
  const state = { locked: false, authenticated: false, username: null, noAccounts: false, readyPromise: null,
                  mode: 'login', passwordReset: false, email: null, resetToken: null, notice: null };

  function apiPath(input) {
    try {
      const url = new URL(typeof input === 'string' ? input : input.url, window.location.origin);
      return url.origin === window.location.origin ? url.pathname : null;
    } catch (e) {
      return null;
    }
  }

  let toldArea = false;
  // 401 from the API (except the sign-in routes themselves) = no valid session.
  // A read of the API that never gets an answer gives up after 30 s instead of leaving «Cargando…» on screen for ever (QA audit
  // of 27-11-2026, M2). Only plain reads without a signal of their own: an upload or an order may legitimately take longer.
  const READ_TIMEOUT_MS = 30000;
  // A save that never gets an answer left its button disabled for ever (core/actions.js) with no word (QA audit M2): two minutes,
  // far beyond the server's own limits with the Ebro servers (25 s a call). Not for uploads (a big file on a slow line) nor for
  // the orders to the car, which wake it and have their own notice and confirmation.
  const WRITE_TIMEOUT_MS = 120000;
  const CAR_ORDER = /^\/api\/vehicles\/[^/]+\/(commands|charge\/|alarm|departure|poll)/;
  function timeoutFor(path, method, init) {
    if (!path || !path.startsWith('/api/') || (init && init.signal) || typeof AbortSignal === 'undefined' || !AbortSignal.timeout) return 0;
    if (method === 'GET') return READ_TIMEOUT_MS;
    const body = init && init.body;
    if (body && typeof body !== 'string') return 0;              // FormData, a file: an upload
    return CAR_ORDER.test(path) ? 0 : WRITE_TIMEOUT_MS;
  }
  // At start-up the session check, the list of cars and the car's reading went one after the other: three round trips before the
  // first figure on Inicio (performance audit A3). The three start together, as soon as this script runs, while the rest of the
  // scripts load; `fetchStatus`, `loadVehicles` and `loadLatestTelemetry` (core/vehicles.js) take each answer once (`takeEarly`).
  // The car is the one chosen last time on this browser (`evbro_vin`); if it is gone, that answer is simply not used. Without a
  // session the two speculative answers (401) are never used either: they go through no wrapper, so no sign-in screen is drawn and
  // no offline copy is erased because of them.
  const early = new Map();
  function startEarly(url) {
    try {
      const signal = typeof AbortSignal !== 'undefined' && AbortSignal.timeout ? AbortSignal.timeout(READ_TIMEOUT_MS) : undefined;
      early.set(url, nativeFetch(url, { credentials: 'same-origin', signal }).catch(() => null));
    } catch (e) { /* an old browser: everything is asked for later, as before */ }
  }
  function takeEarly(url) {
    const answer = early.get(url);
    early.delete(url);
    return answer || null;
  }
  // Not when the address brings something for the sign-in page (`#reset=<token>`, or a link one of this installation's own
  // scripts reads): what comes next is a form, not the app.
  if (!/^#[a-z]+=/.test(window.location.hash)) {
    startEarly('/api/auth/status');
    startEarly('/api/vehicles');
    let vin = null;
    try { vin = localStorage.getItem('evbro_vin'); } catch (e) { /* no storage */ }
    if (vin && /^[A-Za-z0-9]{5,20}$/.test(vin)) startEarly(`/api/vehicles/${vin}/latest`);
  }

  window.fetch = async function (input, init) {
    const path = apiPath(input);
    const method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    const limit = method === 'GET' || typeof input === 'string' || input instanceof URL ? timeoutFor(path, method, init) : 0;
    if (limit) init = { ...(init || {}), signal: AbortSignal.timeout(limit) };
    const res = await nativeFetch(input, init);
    if (res.status === 401 && path && path.startsWith('/api/') && !path.startsWith('/api/auth/')) {
      state.locked = true;
      showOverlay();
      // The server says there is no session (expired, closed elsewhere, password changed): the offline copy of its data goes
      try { if (window.caches) caches.delete('evbro-api-v1').catch(() => {}); } catch (e) { /* best effort */ }
    }
    // An area the account does not have: said once, not on every request that touches one
    if (res.status === 403 && res.headers.get('X-EVbro-Feature') && !toldArea) {
      toldArea = true;
      if (typeof showToast === 'function') showToast('Tu cuenta no incluye esta función.', 'info', 6000);
    }
    return res;
  };

  /** Has this installation switched `area` off for the account? (app/entitlements.py; never, unless the server has a rule) */
  window.featureOff = function (area) {
    return !!(window.accountInfo && (window.accountInfo.disabledFeatures || []).includes(area));
  };

  async function fetchStatus() {
    const res = (await takeEarly('/api/auth/status')) || await nativeFetch('/api/auth/status', { credentials: 'same-origin' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    state.authenticated = !!data.authenticated;
    state.username = data.username || null;
    state.noAccounts = !!data.no_accounts;
    state.passwordReset = !!data.password_reset;
    state.email = data.email || null;
    // Areas this installation does not offer to the account (always none unless the server has a rule of its own): the sheet
    // `base/reset.css` hides whatever is marked `data-feature` with one of them.
    const off = Array.isArray(data.disabled_features) ? data.disabled_features : [];
    document.documentElement.dataset.off = off.join(' ');
    // Preview functions this account has been given (app/previews.py; none by default): `base/reset.css` shows what is marked
    // `data-preview` with one of them
    const previews = Array.isArray(data.previews) ? data.previews : [];
    document.documentElement.dataset.previews = previews.join(' ');
    window.accountInfo = { role: data.role || null, vehicleLimit: data.vehicle_limit, memberLimit: data.member_limit, disabledFeatures: off, previews,
      historyDays: data.history_days || null };
    if (off.includes('history_full') && typeof t === 'function') {
      const note = t('Aquí se ven los últimos {p0} días. Lo anterior sigue guardado.', { p0: window.accountInfo.historyDays || 30 });
      document.querySelectorAll('[data-history-note]').forEach((n) => { n.textContent = note; });
    }
    if (typeof applyAccessLevel === 'function') applyAccessLevel();
    return data;
  }

  // A status code is no help to the person: the fallbacks say what failed and what to do (texts audit 4.2f)
  function errorText(data, fallback) {
    if (data && typeof data.detail === 'string') return data.detail;
    if (data && Array.isArray(data.detail)) return 'Revisa los datos introducidos.';
    return fallback;
  }

  function setError(id, message) {
    const el = byId(id);
    if (!el) return;
    el.textContent = message || '';
    el.hidden = !message;
  }

  // ───────────────────────── sign-in screen ─────────────────────────
  async function showOverlay() {
    const overlay = byId('authOverlay');
    if (!overlay) return;
    try {
      await fetchStatus();
      if (state.authenticated && state.mode !== 'reset') { state.locked = false; return; }   // the session is still alive: false alarm
    } catch (e) { /* no network: show the login anyway */ }
    configureForm();
    overlay.hidden = false;
    document.body.classList.add('auth-open');
    const first = byId({ forgot: 'authForgotLogin', reset: 'authResetNew' }[state.mode] || 'authUsername');
    if (first) setTimeout(() => first.focus(), 50);
  }

  function configureForm() {
    const mode = state.mode;
    const alt = mode === 'forgot' || mode === 'reset';
    byId('authForm').hidden = alt;
    byId('authForgotForm').hidden = mode !== 'forgot';
    byId('authResetForm').hidden = mode !== 'reset';
    byId('authForgotRow').hidden = alt || !state.passwordReset;
    if (alt) {
      byId('authTitle').textContent = mode === 'forgot' ? 'Recuperar la contraseña' : 'Contraseña nueva';
      byId('authSubtitle').textContent = mode === 'forgot'
        ? 'Te mandamos un enlace para elegir otra contraseña.'
        : 'Al menos 10 caracteres. Se cerrarán tus sesiones abiertas.';
      if (byId('authPasskeyRow')) byId('authPasskeyRow').hidden = true;
      setError('authForgotError', '');
      setError('authResetError', '');
      paintExtensions();
      return;
    }
    byId('authTitle').textContent = 'Iniciar sesión';
    byId('authSubtitle').textContent = state.notice || (state.noAccounts
      ? 'Este servidor todavía no tiene cuentas. El administrador debe crearlas desde la consola de administración.'
      : 'Introduce tu usuario y contraseña de EVbro.');
    byId('authSubmit').textContent = 'Entrar';
    const pk = byId('authPasskeyRow');
    if (pk) pk.hidden = !window.PublicKeyCredential;             // sign-in with the fingerprint (features/passkeys.js)
    setError('authError', '');
    paintExtensions();
  }

  // ───────────────────────── this installation's own additions to the sign-in page ─────────────────────────
  /* One of this installation's own scripts (core/extensions.js; the public repository has none) may add fields of its own to the
   * sign-in page with `EbroAuth.extendSignIn({ paint, submit })`: `paint(info)` runs after every paint of the page, with
   * `info = { mode, notice, noAccounts }` (`mode` is 'login', 'forgot' or 'reset'), and `submit(event)` runs before the sign-in is
   * sent: when it returns true the script has dealt with the form itself. It returns a function that paints the page again (for
   * when the script changes what it shows); `EbroAuth.showSignIn()` brings the sign-in form back, on screen. */
  const signInExtensions = [];
  function paintExtensions() {
    const info = { mode: state.mode, notice: state.notice, noAccounts: state.noAccounts };
    for (const ext of signInExtensions) {
      try { if (typeof ext.paint === 'function') ext.paint(info); } catch (e) { console.warn('Sign-in extension:', e); }
    }
  }
  function extendSignIn(ext) {
    const repaint = () => { state.notice = null; if (byId('authForm')) configureForm(); };
    if (!ext || typeof ext !== 'object') return repaint;
    signInExtensions.push(ext);
    if (byId('authForm')) configureForm();
    return repaint;
  }
  /** The sign-in form (not «¿Olvidaste la contraseña?»), on screen unless there is a session. */
  function showSignIn() {
    state.mode = 'login';
    state.notice = null;
    if (state.authenticated) return;
    state.locked = true;
    configureForm();
    showOverlay();
  }
  /** Resolves when this installation's own scripts have run (at once when it has none, and never later than three seconds): the
   *  sign-in page is painted once, with whatever they add to it. */
  function extensionsRun() {
    const parsed = document.readyState === 'loading'
      ? new Promise((done) => document.addEventListener('DOMContentLoaded', done, { once: true })) : Promise.resolve();
    return Promise.race([parsed.then(() => window.extensionScripts), new Promise((done) => setTimeout(done, 3000))]);
  }

  /** After signing in again: the same person whose session expired mid-use gets the page back as it was (a half-filled form
   *  included; QA audit B4: the reload lost it); anybody else, or a first sign-in, starts the app afresh. */
  async function resumeOrReload() {
    let same = false;
    try { await fetchStatus(); same = !!(state.appUser && state.authenticated && state.username === state.appUser); } catch (e) { same = false; }
    if (!same) { window.location.reload(); return; }
    state.locked = false;
    const overlay = byId('authOverlay');
    if (overlay) overlay.hidden = true;
    document.body.classList.remove('auth-open');
    byId('authPassword').value = '';
    document.dispatchEvent(new CustomEvent('evbro:session-restored'));
    if (typeof showToast === 'function') showToast('Has vuelto a entrar. Si estabas guardando algo, vuelve a tocar «Guardar».', 'info', 8000);
  }

  async function submitPasskey() {
    const btn = byId('authPasskey');
    if (!window.EbroPasskeys) { setError('authError', 'El acceso con huella no está disponible.'); return; }
    btn.disabled = true;
    setError('authError', '');
    try {
      await window.EbroPasskeys.signIn(byId('authUsername').value.trim());
      await resumeOrReload();          // same as a password login
    } catch (e) {
      setError('authError', (e && e.message) || 'No se pudo entrar con la huella.');
    } finally {
      btn.disabled = false;
    }
  }

  async function submitAuthForm(event) {
    event.preventDefault();
    if (signInExtensions.some((ext) => typeof ext.submit === 'function' && ext.submit(event) === true)) return;
    const username = byId('authUsername').value.trim();
    const password = byId('authPassword').value;
    if (!username || !password) { setError('authError', 'Escribe el usuario y la contraseña.'); return; }

    const btn = byId('authSubmit');
    btn.disabled = true;
    setError('authError', '');
    try {
      const res = await nativeFetch('/api/auth/login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        await resumeOrReload();
        return;
      }
      setError('authError', errorText(data, 'No se pudo iniciar sesión. Vuelve a intentarlo en unos minutos.'));
      byId('authPassword').value = '';
    } catch (e) {
      setError('authError', 'No hay conexión con el servidor.');
    } finally {
      btn.disabled = false;
    }
  }

  function setMode(mode) {
    state.mode = mode;
    state.notice = null;
    if (mode !== 'reset') state.resetToken = null;
    configureForm();
    showOverlay();
  }

  // ───────────────────────── «¿Olvidaste la contraseña?» ─────────────────────────
  async function submitForgot(event) {
    event.preventDefault();
    const login = byId('authForgotLogin').value.trim();
    if (!login) { setError('authForgotError', 'Escribe tu usuario o tu email.'); return; }
    const btn = byId('authForgotSubmit');
    btn.disabled = true;
    setError('authForgotError', '');
    byId('authForgotSent').hidden = true;
    try {
      const res = await nativeFetch('/api/auth/password-reset', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ login }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) byId('authForgotSent').hidden = false;
      else setError('authForgotError', errorText(data, 'No se pudo pedir el enlace. Vuelve a intentarlo en unos minutos.'));
    } catch (e) {
      setError('authForgotError', 'No hay conexión con el servidor.');
    } finally {
      btn.disabled = false;
    }
  }

  async function submitReset(event) {
    event.preventDefault();
    const next = byId('authResetNew').value;
    if (!next) { setError('authResetError', 'Escribe la contraseña nueva.'); return; }
    if (next !== byId('authResetNew2').value) { setError('authResetError', 'Las contraseñas nuevas no coinciden.'); return; }
    const btn = byId('authResetSubmit');
    btn.disabled = true;
    setError('authResetError', '');
    try {
      const res = await nativeFetch('/api/auth/password-reset/confirm', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: state.resetToken, new_password: next }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { setError('authResetError', errorText(data, 'No se pudo cambiar la contraseña. Vuelve a intentarlo en unos minutos.')); return; }
      ['authResetNew', 'authResetNew2', 'authPassword'].forEach((id) => { byId(id).value = ''; });
      if (window.AccountAccess) window.AccountAccess.reviewAfterSignIn();   // what can still reach the account, once it is in (M2)
      byId('authUsername').value = data.username || '';
      state.authenticated = false;               // every session of the account was closed, this one too if it was its own
      setMode('login');
      state.notice = 'Contraseña cambiada. Ya puedes entrar con la nueva.';      // kept: showOverlay paints the form again
      configureForm();
      setTimeout(() => byId('authPassword').focus(), 60);
    } catch (e) {
      setError('authResetError', 'No hay conexión con el servidor.');
    } finally {
      btn.disabled = false;
    }
  }

  /** The link of the e-mail (`#reset=<token>`): keep the token and take it out of the address bar (and of the history) at once. */
  function takeResetToken() {
    const hash = window.location.hash || '';
    if (!hash.startsWith('#reset=')) return false;
    state.resetToken = decodeURIComponent(hash.slice(7));
    state.mode = 'reset';
    history.replaceState(null, '', window.location.pathname + window.location.search);
    return true;
  }
  // The link opened in a tab where EVbro already runs: only the fragment changes and the page does not load again
  window.addEventListener('hashchange', () => {
    if (takeResetToken()) { state.locked = true; configureForm(); showOverlay(); }
  });

  // ───────────────────────── the account's e-mail ─────────────────────────
  function paintEmail() {
    const label = byId('authCurrentEmail');
    if (label) label.textContent = state.email || 'sin poner';
    const noMail = byId('authEmailNoMail');
    if (noMail) noMail.hidden = state.passwordReset;
  }

  function openEmailModal() {
    byId('emailNew').value = state.email || '';
    byId('emailPassword').value = '';
    setError('emailError', '');
    byId('emailModal').classList.add('open');
    setTimeout(() => byId('emailNew').focus(), 50);
  }

  function closeEmailModal() {
    byId('emailModal').classList.remove('open');
    byId('emailPassword').value = '';
  }

  async function submitEmail(event) {
    event.preventDefault();
    const email = byId('emailNew').value.trim();
    const password = byId('emailPassword').value;
    if (!password) { setError('emailError', 'Escribe tu contraseña de EVbro.'); return; }
    const btn = byId('emailSubmit');
    btn.disabled = true;
    setError('emailError', '');
    try {
      const res = await fetch('/api/auth/email', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: email || null, current_password: password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { setError('emailError', errorText(data, 'No se pudo guardar el email.')); return; }
      state.email = data.email || null;
      paintEmail();
      closeEmailModal();
      if (typeof showToast === 'function') showToast(state.email ? 'Email guardado.' : 'Email quitado.', 'success', 4000);
    } catch (e) {
      setError('emailError', 'No hay conexión con el servidor.');
    } finally {
      btn.disabled = false;
    }
  }

  // ───────────────────────── sign-out and password ─────────────────────────
  /** The offline copy of the account's data (trips, positions, zones) and the car it had open: whoever uses this browser next, or
   *  signs in with another account, must not find them. Screen preferences (theme, layout) stay. */
  async function forgetOfflineCopy() {
    try { ['evbro_vin', 'evbro_car_photo'].forEach((k) => localStorage.removeItem(k)); } catch (e) { /* private mode: nothing was kept */ }
    try { if (window.caches) await caches.delete('evbro-api-v1'); } catch (e) { /* best effort */ }
  }

  async function logout() {
    try { await nativeFetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' }); } catch (e) { /* does not matter */ }
    await forgetOfflineCopy();
    window.location.reload();
  }

  function openPasswordModal() {
    ['pwdCurrent', 'pwdNew', 'pwdNew2'].forEach((id) => { if (byId(id)) byId(id).value = ''; });
    setError('pwdError', '');
    byId('passwordModal').classList.add('open');
    setTimeout(() => byId('pwdCurrent').focus(), 50);
  }

  function closePasswordModal() {
    byId('passwordModal').classList.remove('open');
  }

  async function submitPasswordChange(event) {
    event.preventDefault();
    const current = byId('pwdCurrent').value;
    const next = byId('pwdNew').value;
    // An empty form went to the server and came back as «La contraseña actual no es correcta.», counting as a failed attempt
    // against the sign-in limit (exploratory QA, 29-11-2026): say what is missing first, like the e-mail dialog does
    if (!current) { setError('pwdError', 'Escribe tu contraseña actual.'); return; }
    if (!next) { setError('pwdError', 'Escribe la contraseña nueva.'); return; }
    if (next !== byId('pwdNew2').value) { setError('pwdError', 'Las contraseñas nuevas no coinciden.'); return; }
    const btn = byId('pwdSubmit');
    btn.disabled = true;
    setError('pwdError', '');
    try {
      const res = await fetch('/api/auth/password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: current, new_password: next }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        closePasswordModal();
        if (typeof showToast === 'function') showToast('Contraseña cambiada. Las demás sesiones se han cerrado.', 'success', 4500);
        // What a borrowed session may have left outlives the new password (security audit, M2): show it now
        if (window.AccountAccess) window.AccountAccess.open({ afterPassword: true });
      } else {
        setError('pwdError', errorText(data, 'No se pudo cambiar la contraseña.'));
      }
    } catch (e) {
      setError('pwdError', 'No hay conexión con el servidor.');
    } finally {
      btn.disabled = false;
    }
  }

  // ───────────────────────── public API ─────────────────────────
  /** Resolves to true if the app can load; to false if the sign-in screen has been shown. */
  function ready() {
    if (!state.readyPromise) {
      state.readyPromise = (async () => {
        takeResetToken();
        try {
          await fetchStatus();
        } catch (e) {
          if (state.mode !== 'reset') return true;   // no network: the app works as before (Service Worker cache)
        }
        const label = byId('authCurrentUser');
        if (label) label.textContent = state.username || '--';
        paintEmail();
        if (state.mode === 'reset') { state.locked = true; showOverlay(); return false; }
        if (state.authenticated) { state.appUser = state.username; return true; }
        await extensionsRun();
        state.locked = true;
        showOverlay();
        return false;
      })();
    }
    return state.readyPromise;
  }

  /** Is there still a session? Used by the WebSocket before reconnecting. No network → true (it retries). */
  async function verify() {
    try {
      await fetchStatus();
    } catch (e) {
      return true;
    }
    if (!state.authenticated) { state.locked = true; showOverlay(); }
    return state.authenticated;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const form = byId('authForm');
    if (form) form.addEventListener('submit', submitAuthForm);
    const pk = byId('authPasskey');
    if (pk) pk.addEventListener('click', submitPasskey);
    const pwdForm = byId('passwordForm');
    if (pwdForm) pwdForm.addEventListener('submit', submitPasswordChange);
    const forgot = byId('authForgotLink');
    if (forgot) forgot.addEventListener('click', () => {
      byId('authForgotLogin').value = byId('authUsername').value.trim();
      byId('authForgotSent').hidden = true;
      setMode('forgot');
    });
    document.querySelectorAll('[data-auth-back]').forEach((b) => b.addEventListener('click', () => setMode('login')));
    const forgotForm = byId('authForgotForm');
    if (forgotForm) forgotForm.addEventListener('submit', submitForgot);
    const resetForm = byId('authResetForm');
    if (resetForm) resetForm.addEventListener('submit', submitReset);
    const emailForm = byId('emailForm');
    if (emailForm) emailForm.addEventListener('submit', submitEmail);
  });

  window.EbroAuth = {
    get locked() { return state.locked; },
    get username() { return state.username; },
    ready, verify, logout, takeEarly, openPasswordModal, closePasswordModal, openEmailModal, closeEmailModal,
    extendSignIn, showSignIn,
  };
})();
