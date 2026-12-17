/* EVbro — «Qué tiene acceso a tu cuenta» (modals/account-access.html).
 *
 * Security audit of 27-11-2026, M2 (2): changing the password closes the other sessions, but a borrowed session may have left
 * behind a member account, a passkey, a browser that receives the notices, an MQTT broker, a Traccar link or a notice channel,
 * and all of them outlive the new password. This window lists them (GET /api/account/access: names and dates, never a secret)
 * with where each one lives and, where one call removes it, a «Quitar».
 * It opens by itself after the password is changed (core/auth.js) and after a reset by e-mail, once the account signs in with the
 * new one; and from Ajustes → Cuenta → Cuenta de EVbro.
 * «Sesiones abiertas» belongs to features/sessions.js: the window gives it its own slot (see the template) and tells it when it
 * opens with `evbro:account-access-open`.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  'use strict';

  // A reset by e-mail ends on the sign-in screen: the review waits in this tab until the account is in (sessionStorage)
  const REVIEW_KEY = 'evbro_review_access';
  const modal = () => byId('accountAccessModal');
  const day = (iso) => (iso ? serverDate(iso).toLocaleDateString(I18n.locale, { dateStyle: 'medium' }) : null);
  const CHANNEL_NAMES = { telegram: 'Telegram', pushover: 'Pushover', webhook: 'Webhook' };

  /** Ajustes, its tab and the section open and in view (they fold: core/navigation.js). */
  function goTo(subTab, key) {
    close();
    if (typeof switchTab === 'function') switchTab('settings');
    if (typeof switchSettingsSubTab === 'function') switchSettingsSubTab(subTab);
    const section = document.querySelector(`#tabSettings .set-section[data-key="${key}"]`);
    if (section) {
      section.open = true;
      setTimeout(() => section.scrollIntoView({ behavior: 'smooth', block: 'start' }), 60);
    }
  }

  async function removeWith(question, call, done) {
    if (!await confirmDialog(question, { confirmText: 'Quitar', danger: true })) return;
    try {
      await call();
    } catch (e) {
      showToast(t('No se pudo quitar: {p0}', { p0: e.message || e }), 'error');
      return;
    }
    showToast(done, 'success');
    refreshPanels();
    load();
  }

  /** The panels of Ajustes that show the same things, if they were already painted. */
  function refreshPanels() {
    if (window.EbroPasskeys && typeof EbroPasskeys.refresh === 'function') EbroPasskeys.refresh();
    if (window.EbroPush && typeof EbroPush.refresh === 'function') EbroPush.refresh();
    if (window.currentSettingsSubTab === 'connections' && typeof switchSettingsSubTab === 'function') switchSettingsSubTab('connections');
    if (window.currentSettingsSubTab === 'notifs' && typeof loadNotificationConfig === 'function') loadNotificationConfig();
  }

  const CLEAR_CHANNEL = {
    telegram: { telegram_enabled: false, telegram_bot_token: '', telegram_chat_id: '' },
    pushover: { pushover_enabled: false, pushover_user_key: '', pushover_api_token: '' },
    webhook: { webhook_enabled: false, webhook_url: '' },
  };

  function row(name, meta, action) {
    const li = document.createElement('li');
    li.className = 'aa-row';
    const info = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = name;
    info.append(title);
    for (const part of meta) {
      if (!part) continue;
      const line = document.createElement('small');
      line.textContent = part.text || part;
      if (part.warn) line.className = 'is-warn';
      info.append(line);
    }
    li.append(info);
    if (action) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn-secondary';
      btn.textContent = action.label;
      btn.setAttribute('aria-label', action.label + ': ' + name);
      btn.addEventListener('click', action.run);
      li.append(btn);
    }
    return li;
  }

  function group(title, place, go, empty, rows) {
    const section = document.createElement('section');
    section.className = 'aa-group';
    const head = document.createElement('div');
    head.className = 'aa-head';
    const text = document.createElement('div');
    const h = document.createElement('h4');
    h.textContent = title;
    const where = document.createElement('span');
    where.className = 'aa-place';
    where.textContent = place;
    text.append(h, where);
    head.append(text);
    if (go) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn-sm btn-secondary';
      btn.textContent = 'Ir';
      btn.setAttribute('aria-label', t('Ir a {p0}', { p0: place }));
      btn.addEventListener('click', go);
      head.append(btn);
    }
    section.append(head);
    if (rows.length) {
      const ul = document.createElement('ul');
      ul.className = 'aa-rows';
      ul.append(...rows);
      section.append(ul);
    } else {
      const p = document.createElement('p');
      p.className = 'aa-empty';
      p.textContent = empty;
      section.append(p);
    }
    return section;
  }

  function render(data) {
    const list = byId('accountAccessList');
    const out = [];
    if (data.members) {
      out.push(group('Cuentas asociadas', 'Ajustes → Compartir', () => goTo('accounts', 'members'), 'Ninguna cuenta asociada.',
        data.members.map((m) => row(m.username, [
          m.cars === 1 ? 'Entra a 1 coche' : t('Entra a {p0} coches', { p0: m.cars }),
          m.last_login ? t('Último acceso: {p0}', { p0: day(m.last_login) }) : 'Sin entrar aún',
          !m.is_active ? 'Desactivada' : (m.read_only ? 'Solo lectura' : null),
        ]))));
    }
    out.push(group('Acceso con huella', 'Ajustes → Cuenta → Acceso con huella', () => goTo('account', 'passkeys'), 'Ninguna huella.',
      data.passkeys.map((p) => row(p.label || 'Dispositivo', [
        t('Añadida el {p0}', { p0: day(p.created_at) || '--' }),
        p.last_used_at ? t('Último uso: {p0}', { p0: day(p.last_used_at) }) : 'Sin usar aún',
      ], { label: 'Quitar', run: () => removeWith(t('¿Quitar «{p0}»? Ya no podrá entrar con la huella.', { p0: p.label || 'este dispositivo' }),
        () => apiJson('DELETE', '/api/passkeys/' + encodeURIComponent(p.id)), 'Dispositivo quitado.') }))));
    out.push(group('Dispositivos con avisos', 'Ajustes → Avisos → Este dispositivo', () => goTo('notifs', 'notif-device'), 'Ningún dispositivo.',
      data.push_devices.map((d) => row(d.label || 'Dispositivo', [
        t('Añadido el {p0}', { p0: day(d.created_at) || '--' }),
        d.last_success ? t('Último aviso: {p0}', { p0: day(d.last_success) }) : 'Sin avisos aún',
      ], { label: 'Quitar', run: () => removeWith(t('¿Quitar «{p0}»? Dejará de recibir tus avisos.', { p0: d.label || 'este dispositivo' }),
        () => apiJson('DELETE', '/api/notifications/push/devices/' + encodeURIComponent(d.id)), 'Dispositivo quitado.') }))));
    out.push(group('Canales de avisos', 'Ajustes → Avisos', () => goTo('notifs', 'notif-telegram'), 'Ningún canal.',
      data.channels.map((c) => row(CHANNEL_NAMES[c.channel] || c.channel, [
        c.enabled ? 'Activo' : 'Apagado, con el destino guardado',
        c.updated_at ? t('Cambiado el {p0}', { p0: day(c.updated_at) }) : null,
      ], { label: 'Quitar', run: () => removeWith(t('¿Quitar {p0}? Dejarás de recibir los avisos por ahí.', { p0: CHANNEL_NAMES[c.channel] || c.channel }),
        () => apiJson('PUT', '/api/notifications/config', CLEAR_CHANNEL[c.channel] || {}), 'Canal quitado.') }))));
    if (Array.isArray(data.traccar)) {                 // a manager's (a member account has no broker nor Traccar of its own)
      const m = data.mqtt;
      out.push(group('Home Assistant (MQTT)', 'Ajustes → Conexiones → Home Assistant (MQTT)', () => goTo('connections', 'mqtt'), 'Ningún broker.',
        m ? [row(m.host, [
          m.use_tls ? 'Cifrada (TLS)' : { text: 'Sin cifrar', warn: true },
          m.allow_open_commands ? { text: 'Puede abrir el coche', warn: true } : null,
          m.enabled ? null : 'Apagada',
          m.created_at ? t('Desde el {p0}', { p0: day(m.created_at) }) : null,
        ], { label: 'Quitar', run: () => removeWith('¿Quitar la conexión con Home Assistant? Dejará de recibir el coche.',
          () => apiJson('DELETE', '/api/account/mqtt'), 'Conexión MQTT quitada') })] : []));
      out.push(group('Posición por GPS (Traccar)', 'Ajustes → Conexiones → Posición por GPS (Traccar)', () => goTo('connections', 'traccar'),
        'Ningún coche enlazado.',
        (data.traccar || []).map((l) => row(l.car, [
          l.device_name ? `${l.host} · ${l.device_name}` : l.host,
          l.enabled ? null : 'Apagada',
          l.created_at ? t('Desde el {p0}', { p0: day(l.created_at) }) : null,
        ], { label: 'Quitar', run: () => removeWith('¿Quitar la conexión con Traccar? Dejan de llegar posiciones. Los viajes guardados se conservan.',
          () => apiJson('DELETE', `/api/vehicles/${encodeURIComponent(l.vin)}/traccar`), 'Conexión con Traccar quitada') }))));
    }
    list.replaceChildren(...out);
  }

  /** The account's other open sessions (api/routes_sessions.py): after a password change they are already closed, but this is
   *  also where a manager checking their account from Ajustes looks first. Fills the slot at the top of the window. */
  async function loadSessions() {
    const slot = byId('accountAccessSessions');
    if (!slot) return;
    let sessions;
    try {
      sessions = await apiJson('GET', '/api/sessions');
    } catch (e) { slot.hidden = true; return; }                 // without the list the window still says the rest
    const others = sessions.filter((s) => !s.current);
    const name = (s) => (s.browser && s.system ? t('{p0} en {p1}', { p0: s.browser, p1: s.system }) : (s.browser || s.system || t('Navegador desconocido')));
    const rows = others.map((s) => row(name(s), [t('Último uso el {p0}', { p0: day(s.last_seen) || '--' })], {
      label: t('Cerrar'),
      run: () => removeWith(t('¿Cerrar la sesión de «{p0}»? Para volver a entrar desde ahí hará falta la contraseña o la huella.', { p0: name(s) }),
        () => apiJson('DELETE', '/api/sessions/' + encodeURIComponent(s.id)), 'Sesión cerrada.'),                // removeWith reloads the window, sessions included
    }));
    const built = group('Sesiones abiertas', 'Ajustes → Cuenta → Sesiones abiertas', () => goTo('account', 'sessions'),
      'Solo esta sesión.', rows);
    slot.replaceChildren(...built.childNodes);
    slot.hidden = false;
    if (window.EbroSessions && typeof EbroSessions.refresh === 'function') EbroSessions.refresh();
  }

  async function load() {
    loadSessions();
    const list = byId('accountAccessList');
    if (!list) return;
    try {
      render(await apiJson('GET', '/api/account/access'));
    } catch (e) {
      const p = document.createElement('p');
      p.className = 'aa-empty';
      p.textContent = 'No se pudo cargar la lista. Vuelve a intentarlo.';
      list.replaceChildren(p);
    }
  }

  /** `afterPassword`: opened right after the password changed (the text says what was closed and what was not). */
  function open(options) {
    const el = modal();
    if (!el) return;
    const after = !!(options && options.afterPassword);
    byId('accountAccessIntro').textContent = after
      ? 'Contraseña cambiada y demás sesiones cerradas. Esto sigue teniendo acceso a tu cuenta o a sus avisos: quita lo que no reconozcas.'
      : 'Esto puede ver tu cuenta o recibir sus avisos aunque cambies la contraseña. Quita lo que no reconozcas.';
    const empty = document.createElement('p');
    empty.className = 'aa-empty';
    empty.textContent = 'Comprobando…';
    byId('accountAccessList').replaceChildren(empty);
    el.classList.add('open');
    document.dispatchEvent(new CustomEvent('evbro:account-access-open', { detail: { slot: byId('accountAccessSessions'), afterPassword: after } }));
    load();
  }

  function close() {
    const el = modal();
    if (el) el.classList.remove('open');
  }

  /** The password was reset by e-mail: the review opens once the account is in, in this tab. */
  function reviewAfterSignIn() {
    try { sessionStorage.setItem(REVIEW_KEY, '1'); } catch (e) { /* no storage: the review is still in Ajustes → Cuenta */ }
  }

  /** At start-up the page may still be on the sign-in screen (`ready()` false: the sign-in reloads it, or restores the session
   *  with `evbro:session-restored`, where the account is in for sure). */
  async function reviewIfPending(event) {
    let pending = false;
    try { pending = sessionStorage.getItem(REVIEW_KEY) === '1'; } catch (e) { pending = false; }
    if (!pending) return;
    const signedIn = event && event.type === 'evbro:session-restored';
    if (!signedIn && (!window.EbroAuth || !(await EbroAuth.ready()))) return;
    try { sessionStorage.removeItem(REVIEW_KEY); } catch (e) { /* nothing to do */ }
    open({ afterPassword: true });
  }

  window.AccountAccess = { open, close, reviewAfterSignIn };
  document.addEventListener('DOMContentLoaded', reviewIfPending);
  document.addEventListener('evbro:session-restored', reviewIfPending);
})();
