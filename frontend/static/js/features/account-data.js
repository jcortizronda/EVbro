/* EVbro — Tus datos (Ajustes → Cuenta): download everything as a ZIP, import an EVbro ZIP into this account, and delete the account.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  async function download() {
    // It carries every document and every position of the account: the password, so a borrowed session cannot take it away
    const password = await promptDialog(t('Escribe tu contraseña de EVbro para descargar la copia.'), {
      title: t('Descargar tus datos'), confirmText: t('Descargar'), type: 'password', autocomplete: 'current-password' });
    if (!password) return;
    const btn = byId('adExport');
    btn.disabled = true;
    try {
      const res = await fetch('/api/account/export', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password }) });
      if (!res.ok) throw new Error(apiErrorText(res, await res.json().catch(() => ({}))));   // words, not the code (QA audit M3)
      const blob = await res.blob();
      const name = (res.headers.get('Content-Disposition') || '').match(/filename\*?=(?:UTF-8'')?"?([^";]+)/);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name ? decodeURIComponent(name[1]) : 'evbro-export.zip';
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 2000);
      showToast('Copia descargada. Guárdala bien: lleva tus documentos.', 'success', 6000);
    } catch (e) {
      showToast(t('No se pudo exportar: {p0}', {p0: readableError(e)}), 'error', 6000);
    } finally {
      btn.disabled = false;
    }
  }

  function pick() { byId('adImportFile').click(); }

  async function importFile(input) {
    const file = input.files && input.files[0];
    input.value = '';
    if (!file) return;
    if (!await confirmDialog(t('¿Importar «{p0}»? Los coches que ya tienes se saltan; los demás se añaden sin cuenta conectada.', {p0: file.name}), { confirmText: 'Importar' })) return;
    const box = byId('adImportReport');
    box.hidden = false;
    box.textContent = 'Importando… puede tardar un poco si lleva muchos ficheros.';
    try {
      const form = new FormData();
      form.append('file', file);
      const res = await fetch('/api/account/import', { method: 'POST', body: form });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(apiErrorText(res, data));
      const lines = data.vehicles.map((v) => t('{p0}: {p1} viajes, {p2} cargas, {p3} repostajes, {p4} gastos, {p5} intervenciones, {p6} piezas, {p7} documentos', {p0: v.name || privateId(v.vin, 'vin'), p1: v.drives, p2: v.charges, p3: v.refuels, p4: v.expenses, p5: v.maintenance, p6: v.parts, p7: v.documents}));
      data.skipped.forEach((s) => lines.push(t('{p0}: no importado ({p1})', {p0: privateId(s.vin, 'vin'), p1: s.reason})));
      if (data.geofences) lines.push(t('{p0} geocercas nuevas', {p0: data.geofences}));
      box.textContent = lines.length ? lines.join('\n') : 'El fichero no traía nada que importar.';
      showToast('Importación terminada', 'success');
      if (typeof loadVehicles === 'function') loadVehicles();
    } catch (e) {
      box.textContent = t('No se pudo importar: {p0}', {p0: readableError(e)});
    }
  }

  // ───────────────────────── deleting the account ─────────────────────────
  // It cannot be undone: the button stays off until the username is typed by hand, and the server also asks for the password.
  const typedName = () => byId('adDeleteConfirm').value.trim().toLowerCase();
  const ownName = () => String(EbroAuth.username || '').toLowerCase();

  function deleteError(message) {
    const box = byId('adDeleteError');
    box.textContent = message || '';
    box.hidden = !message;
  }

  function checkDelete() {
    byId('adDeleteSubmit').disabled = !ownName() || typedName() !== ownName() || !byId('adDeletePassword').value;
  }

  function openDelete() {
    byId('adDeleteConfirm').value = '';
    byId('adDeletePassword').value = '';
    byId('adDeleteComment').value = '';
    document.querySelectorAll('input[name="adReason"]').forEach((box) => { box.checked = false; });
    byId('adSurvey').open = false;                     // the survey starts folded, as it was emptied
    byId('adDeleteConfirmLabel').textContent = t('Escribe «{p0}» para confirmar', {p0: EbroAuth.username || ''});
    deleteError('');
    checkDelete();
    byId('accountDeleteModal').classList.add('open');
    byId('accountDeleteModal').querySelector('.modal-card').scrollTop = 0;
  }

  function closeDelete() {
    byId('accountDeleteModal').classList.remove('open');
    byId('adDeletePassword').value = '';
  }

  /** What this browser kept of the account: the offline copy of its data and the choices tied to its cars (theme and colour stay). */
  async function forgetAccountHere() {
    try {
      Object.keys(localStorage).filter((k) => k.startsWith('evbro_') && k !== 'evbro_theme' && k !== 'evbro_accent').forEach((k) => localStorage.removeItem(k));
    } catch (e) { /* private mode: nothing was kept */ }
    try {
      if (window.caches) await caches.delete('evbro-api-v1');
      const reg = navigator.serviceWorker && await navigator.serviceWorker.getRegistration();
      const sub = reg && reg.pushManager && await reg.pushManager.getSubscription();
      if (sub) await sub.unsubscribe();
    } catch (e) { /* best effort: the server no longer has anything to send or to show */ }
  }

  async function submitDelete(event) {
    event.preventDefault();
    if (byId('adDeleteSubmit').disabled) return;
    const btn = byId('adDeleteSubmit');
    btn.disabled = true;
    deleteError('');
    try {
      await apiJson('POST', '/api/account/delete', {
        confirm: typedName(), password: byId('adDeletePassword').value,
        // the optional survey: why the account is deleted
        reasons: [...document.querySelectorAll('input[name="adReason"]:checked')].map((box) => box.value),
        comment: byId('adDeleteComment').value.trim() || null,
      });
      await forgetAccountHere();
      window.location.reload();                                  // no session any more: the sign-in screen
    } catch (e) {
      deleteError(e.status ? e.message : t('No hay conexión con el servidor.'));   // the server's answer, or no answer at all
      checkDelete();
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    const form = byId('accountDeleteForm');
    if (!form) return;
    form.addEventListener('submit', submitDelete);
    ['adDeleteConfirm', 'adDeletePassword'].forEach((id) => byId(id).addEventListener('input', checkDelete));
  });

  window.AccountData = { download, pick, importFile, openDelete, closeDelete };
})();
