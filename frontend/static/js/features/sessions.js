/* EVbro — the account's open sessions (Ajustes → Cuenta → «Sesiones abiertas»; security audit of 27-11-2026, E4).
 *
 * Where the account is signed in (browser and system in plain words, when it was opened and last used), which one is this, and
 * closing one or all the others. The server only tells about the caller's own sessions and never sends a token or an address
 * (api/routes_sessions.py). The rows reuse the look of the neighbouring «Acceso con huella» list (css/features/passkeys.css).
 */
(function () {
  'use strict';

  const fmtDate = (iso) => fmtDateTime(iso);      // the common format (core/helpers.js, widgets audit B2)

  /** «Chrome en Android»; what the browser did not say is left out rather than made up. */
  function deviceName(s) {
    if (s.browser && s.system) return t('{p0} en {p1}', { p0: s.browser, p1: s.system });
    return s.browser || s.system || t('Navegador desconocido');
  }

  async function closeOne(session) {
    const name = deviceName(session);
    const ok = await confirmDialog(t('¿Cerrar la sesión de «{p0}»? Para volver a entrar desde ahí hará falta la contraseña o la huella.', { p0: name }),
      { title: 'Cerrar sesión', confirmText: 'Cerrar', danger: true });
    if (!ok) return;
    try {
      await apiJson('DELETE', '/api/sessions/' + encodeURIComponent(session.id));
      showToast('Sesión cerrada.', 'success');
    } catch (e) {
      showToast(e.message || 'No se pudo cerrar la sesión.', 'error');
    }
    refresh();
  }

  async function closeOthers() {
    const ok = await confirmDialog('¿Cerrar todas las demás sesiones? Solo seguirá abierta esta.',
      { title: 'Cerrar las demás', confirmText: 'Cerrar las demás', danger: true });
    if (!ok) return;
    const btn = byId('btnSessionsCloseOthers');
    if (btn) btn.disabled = true;
    try {
      const out = await apiJson('POST', '/api/sessions/close-others');
      if (!out.closed) showToast('No había más sesiones abiertas.', 'info');
      else showToast(out.closed === 1 ? 'Se ha cerrado 1 sesión.' : t('Se han cerrado {p0} sesiones.', { p0: out.closed }), 'success');
    } catch (e) {
      showToast(e.message || 'No se pudieron cerrar las sesiones.', 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
    refresh();
  }

  function row(session) {
    const li = document.createElement('li');
    li.className = 'passkey-item';
    const info = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = deviceName(session);
    name.setAttribute('data-i18n-skip', '');
    info.append(name);
    if (session.current) {
      const badge = document.createElement('span');
      badge.className = 'badge session-current';
      badge.dataset.tone = 'ok';
      badge.textContent = t('Esta sesión');
      info.append(badge);
    }
    const meta = document.createElement('small');
    meta.textContent = t('Abierta el {p0} · último uso el {p1}', { p0: fmtDate(session.created_at), p1: fmtDate(session.last_seen) });
    meta.setAttribute('data-i18n-skip', '');
    info.append(meta);
    li.append(info);
    if (!session.current) {
      const close = document.createElement('button');
      close.type = 'button';
      close.className = 'btn-secondary';
      close.textContent = t('Cerrar');
      close.setAttribute('aria-label', t('Cerrar la sesión de «{p0}»', { p0: deviceName(session) }));
      close.addEventListener('click', () => closeOne(session));
      li.append(close);
    }
    return li;
  }

  async function refresh() {
    const list = byId('sessionList');
    const card = byId('sessionsCard');
    if (!list || !card || !card.open) return;                // folded: nothing to show, nothing to ask
    let rows;
    try {
      rows = await apiJson('GET', '/api/sessions');
    } catch (e) {                                            // no network or a failed answer: the list stays as it was
      if (!list.children.length && typeof readFailedHtml === 'function') {      // …but an empty card says why (QA audit M2)
        const li = document.createElement('li');
        li.className = 'passkey-empty';
        li.innerHTML = readFailedHtml('No se pudo leer la lista de sesiones.');
        list.append(li);
      }
      return;
    }
    list.replaceChildren(...rows.map(row));
    const others = rows.filter((s) => !s.current).length;
    const btn = byId('btnSessionsCloseOthers');
    if (btn) btn.hidden = others === 0;
    const only = byId('sessionOnlyThis');
    if (only) only.hidden = others > 0;
  }

  window.EbroSessions = { refresh };

  document.addEventListener('DOMContentLoaded', () => {
    const card = byId('sessionsCard');
    if (card) card.addEventListener('toggle', () => { if (card.offsetParent !== null) refresh(); });   // opened by hand: load now
    const btn = byId('btnSessionsCloseOthers');
    if (btn) btn.addEventListener('click', closeOthers);
  });
})();
