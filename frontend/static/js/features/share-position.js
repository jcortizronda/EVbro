/* EVbro — «Compartir la posición» (Inicio, on the map): a link that shows where the car is, on a map, for 1 h, 4 h or until the
 * car stops. The server keeps only the link's hash, so its address is shown once, right after it is made. Only the car's owner
 * makes them (services/share_links.py, api/routes_shares.py). */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clock = (iso) => new Date(iso).toLocaleTimeString(document.documentElement.lang || undefined, { hour: '2-digit', minute: '2-digit' });
  let vin = null;
  let busy = false;

  async function api(method, path, body) {
    const res = await fetch(`/api/vehicles/${vin}/shares${path || ''}`, {
      method, headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, data };
  }

  function row(link) {
    const name = link.label ? esc(link.label) : esc(t('Sin nombre'));
    const ends = link.until_stop ? t('hasta que se pare (como tarde, {p0})', { p0: clock(link.expires_at) }) : t('hasta las {p0}', { p0: clock(link.expires_at) });
    return `<div class="share-row"><div class="share-row-main"><strong>${name}</strong><small>${esc(ends)}</small></div>`
      + `<button type="button" class="btn-sm btn-secondary" data-on-click="SharePosition.cut(${Number(link.id)})">${esc(t('Cortar'))}</button></div>`;
  }

  async function list() {
    const box = byId('shareList');
    if (!box || !vin) return;
    const r = await api('GET');
    if (!r.ok) { box.textContent = t('No se pudieron leer los enlaces.'); return; }
    box.innerHTML = r.data.length ? r.data.map(row).join('') : `<p class="share-empty">${esc(t('No hay enlaces activos.'))}</p>`;
  }

  function open() {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    vin = currentVin;
    byId('shareResult').hidden = true;
    byId('shareCreate').hidden = false;
    byId('shareUrl').value = '';
    byId('shareLabel').value = '';
    byId('shareSendBtn').hidden = typeof navigator.share !== 'function';
    byId('shareModal').classList.add('open');
    list();
  }

  function close() { byId('shareModal').classList.remove('open'); byId('shareUrl').value = ''; }

  async function create() {
    if (busy || !vin) return;
    busy = true;
    byId('shareCreateBtn').disabled = true;
    try {
      const duration = document.querySelector('input[name="shareDuration"]:checked')?.value || '1h';
      const label = byId('shareLabel').value.trim();
      const r = await api('POST', '', { duration, label: label || null });
      if (!r.ok) { showToast(r.data.detail || 'No se pudo crear el enlace.', 'error', 6000); return; }
      byId('shareUrl').value = r.data.url;
      byId('shareCreate').hidden = true;
      byId('shareResult').hidden = false;
      byId('shareUrl').select();
      list();
    } catch (e) {
      showToast('Sin conexión.', 'error', 4000);
    } finally {
      busy = false;
      byId('shareCreateBtn').disabled = false;
    }
  }

  async function copy() {
    const input = byId('shareUrl');
    try { await navigator.clipboard.writeText(input.value); } catch (e) { input.select(); document.execCommand && document.execCommand('copy'); }
    showToast('Enlace copiado.', 'success', 3000);
  }

  async function send() {
    try { await navigator.share({ title: t('Dónde está el coche'), url: byId('shareUrl').value }); } catch (e) { /* closed by the user */ }
  }

  async function cut(id) {
    if (!await confirmDialog('¿Cortar el enlace? Quien lo tenga dejará de ver el coche.', { confirmText: 'Cortar' })) return;
    const r = await api('DELETE', `/${Number(id)}`);
    showToast(r.ok ? 'Enlace cortado.' : (r.data.detail || 'No se pudo cortar el enlace.'), r.ok ? 'success' : 'error', 4000);
    list();
  }

  window.SharePosition = { open, close, create, copy, send, cut };
})();
