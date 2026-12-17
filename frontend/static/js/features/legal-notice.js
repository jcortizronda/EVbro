/* EVbro — The legal side of the app.
 *
 *   - Ajustes → Sistema → Versión: where the source code of what runs here is (`SOURCE_URL`, GET /api/legal/source; the
 *     address used to be fixed in /legal only, legal audit L-4).
 *   - Ajustes → Cuenta → «Tus datos» of a member account: its own data as a ZIP (POST /api/account/my-data). A member could not
 *     download anything of its own; a manager's full export carries the same part (legal audit P-7).
 *   - The notice screen (modals/privacy-notice.html), once: an account that has not acknowledged the current /legal, and a member
 *     account until it has seen whose account it is and what is recorded of the car (legal audit P-2, P-3).
 * Nothing here may stop the app: if a request fails, the row stays hidden and /legal still says it all.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  'use strict';

  async function loadSource() {
    const row = document.getElementById('sourceCodeRow');
    if (!row) return;
    try {
      const data = await apiJson('GET', '/api/legal/source');
      const link = byId('sourceCodeLink');
      link.href = data.source_url;
      link.textContent = data.source_label;
      row.hidden = false;
    } catch (e) { /* offline or an old server: /legal keeps the link */ }
  }

  /** «Tus datos» for a member account (a manager has the full export in its own card). */
  function showMyDataCard() {
    const card = document.getElementById('myDataCard');
    if (card) card.hidden = !(window.accountInfo && window.accountInfo.role === 'member');
  }

  async function downloadMine() {
    // It carries the IPs of the sessions and the places of the notices: the password, as for the full export
    const password = await promptDialog(t('Escribe tu contraseña de EVbro para descargar tus datos.'), {
      title: t('Descargar tus datos'), confirmText: t('Descargar'), type: 'password', autocomplete: 'current-password' });
    if (!password) return;
    const btn = byId('myDataExport');
    btn.disabled = true;
    try {
      const res = await fetch('/api/account/my-data', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password }) });
      if (!res.ok) {
        const detail = await res.json().then((d) => d.detail).catch(() => null);
        throw new Error(detail || res.status);
      }
      const blob = await res.blob();
      const name = (res.headers.get('Content-Disposition') || '').match(/filename\*?=(?:UTF-8'')?"?([^";]+)/);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name ? decodeURIComponent(name[1]) : 'evbro-mis-datos.zip';
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
      showToast('Datos descargados.', 'success');
    } catch (e) {
      showToast(t('No se pudieron descargar tus datos: {p0}', { p0: e.message || e }), 'error', 6000);
    } finally {
      btn.disabled = false;
    }
  }

  // ───────────────────────── the notice screen (modals/privacy-notice.html) ─────────────────────────
  // Shown right after a sign-in, to an account that has not acknowledged the current /legal (managers created by the administrator,
  // accounts that accepted an older text) and to a member account until it has seen whose account it is (legal audit P-2, P-3). A
  // member's first time in the app is always a sign-in. «Ahora no» closes it and it comes back at the next sign-in; a failure
  // anywhere leaves the app as it was and the screen comes back at the next sign-in too. Only after a sign-in made in this tab (its
  // form or the fingerprint, in core/auth.js's screen): an open session is not interrupted in the middle of what it was doing.
  const SIGNED_IN_KEY = 'evbro_notice_after_sign_in';
  let noticeVersion = null;

  function markSignIn() {
    try { sessionStorage.setItem(SIGNED_IN_KEY, '1'); } catch (e) { /* no storage: the screen waits for another sign-in */ }
  }

  function signedInJustNow() {
    try {
      const yes = sessionStorage.getItem(SIGNED_IN_KEY) === '1';
      sessionStorage.removeItem(SIGNED_IN_KEY);
      return yes;
    } catch (e) { return false; }
  }

  // Capture phase: noted before core/auth.js handles the form (it reloads the page on a new sign-in)
  document.addEventListener('submit', (e) => {
    if (e.target && e.target.closest && e.target.closest('#authOverlay')) markSignIn();
  }, true);
  document.addEventListener('click', (e) => {
    if (e.target && e.target.closest && e.target.closest('#authPasskey')) markSignIn();
  }, true);
  // The same person signing in again after the session expired gets the page back without a reload (core/auth.js)
  document.addEventListener('evbro:session-restored', () => { if (signedInJustNow()) checkNotice(); });

  function noticeModal() { return document.getElementById('privacyNoticeModal'); }

  function closeNotice() {
    const modal = noticeModal();
    if (modal) modal.classList.remove('open');
  }

  function fillNotice(state) {
    const member = state.role === 'member';
    byId('privacyNoticeShared').hidden = !member;
    if (member) {
      const cars = (state.cars || []).map((c) => c.name).filter(Boolean);
      const who = state.manager || t('otra cuenta');
      byId('privacyNoticeWhose').textContent = cars.length
        ? t('Esta cuenta te la ha creado {p0} para usar {p1}.', { p0: who, p1: cars.join(', ') })
        : t('Esta cuenta te la ha creado {p0}, que decide qué coches puedes usar.', { p0: who });
    }
    const changed = !!state.accepted_version && state.accepted_version !== state.legal_version;
    byId('privacyNoticeChanged').hidden = !changed;
    byId('privacyNoticeFirst').hidden = changed;
    byId('privacyNoticeVersion').textContent = t('(versión {p0})', { p0: state.legal_version });
  }

  async function checkNotice() {
    const modal = noticeModal();
    if (!modal) return;
    try {
      const state = await apiJson('GET', '/api/account/privacy');
      if (!state || !state.needs_notice) return;
      noticeVersion = state.legal_version;
      fillNotice(state);
      modal.classList.add('open');
    } catch (e) { /* offline or an old server: the app goes on, the screen is asked for at the next sign-in */ }
  }

  async function acknowledge() {
    const btn = byId('privacyNoticeOk');
    btn.disabled = true;
    try {
      await apiJson('POST', '/api/account/privacy', { version: noticeVersion });
    } catch (e) {
      // Not recorded (offline, or the text changed meanwhile): nobody is held here; it is asked again at the next sign-in
      showToast(t('No se pudo guardar: {p0}', { p0: e.message || e }), 'error', 6000);
    } finally {
      btn.disabled = false;
      closeNotice();
    }
  }

  window.LegalNotice = { downloadMine, acknowledge, closeNotice };

  window.addEventListener('DOMContentLoaded', async () => {
    if (window.EbroAuth && !(await EbroAuth.ready())) return;
    showMyDataCard();
    loadSource();
    if (signedInJustNow()) checkNotice();
  });
})();
