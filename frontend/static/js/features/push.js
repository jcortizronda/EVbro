/* Web Push notifications of this device (on Android, Chrome delivers them through Google FCM).
   The server stores the encrypted subscription and sends the alerts; here they are only turned on/off. */
(function () {
  const api = (path, opts) => fetch('/api/notifications' + path, opts);
  const post = (path, body) => api(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
  });
  const toast = (msg, type) => (typeof showToast === 'function' ? showToast(msg, type || 'info') : console.log(msg));

  const supported = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

  function keyToBytes(b64) {
    const pad = '='.repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }

  function deviceLabel() {
    const ua = navigator.userAgent;
    const os = /Android/i.test(ua) ? 'Android' : /iPhone|iPad/i.test(ua) ? 'iOS' : /Windows/i.test(ua) ? 'Windows'
      : /Mac/i.test(ua) ? 'macOS' : /Linux/i.test(ua) ? 'Linux' : 'Dispositivo';
    const br = /Edg\//.test(ua) ? 'Edge' : /Firefox/i.test(ua) ? 'Firefox' : /Chrome/i.test(ua) ? 'Chrome'
      : /Safari/i.test(ua) ? 'Safari' : 'Navegador';
    const pwa = window.matchMedia && matchMedia('(display-mode: standalone)').matches ? ' (app instalada)' : '';
    return `${br} en ${os}${pwa}`;
  }

  async function currentSub() {
    const reg = await navigator.serviceWorker.ready;
    return reg.pushManager.getSubscription();
  }

  /* State of this device: unsupported | insecure | denied | on | off */
  async function state() {
    if (!window.isSecureContext) return 'insecure';
    if (!supported()) return 'unsupported';
    if (Notification.permission === 'denied') return 'denied';
    try {
      const sub = await currentSub();
      if (!sub) return 'off';
      return (await apiJson('POST', '/api/notifications/push/status', { endpoint: sub.endpoint })).subscribed ? 'on' : 'off';
    } catch (e) { return 'off'; }
  }

  const TEXT = {
    insecure: ['Necesita una dirección segura (https)', 'Los navegadores solo permiten notificaciones en páginas seguras (https:// o localhost). Abre EVbro detrás de tu proxy con HTTPS.'],
    unsupported: ['No disponible en este navegador', 'En iPhone/iPad hay que añadir EVbro a la pantalla de inicio (Compartir → Añadir a pantalla de inicio) y abrirla desde ahí.'],
    denied: ['Bloqueadas en el navegador', 'Permite las notificaciones de este sitio en los ajustes del navegador y vuelve aquí.'],
    off: ['Desactivadas en este dispositivo', 'Actívalas para recibir los avisos como notificaciones del sistema, también con la app cerrada.'],
    on: ['Activas en este dispositivo', 'Recibirás los avisos como notificaciones del sistema, también con la app cerrada.'],
  };

  async function refresh() {
    const box = byId('pushStatus');
    if (!box) return;
    const st = await state();
    box.dataset.state = st;
    byId('pushStatusTitle').textContent = TEXT[st][0];
    byId('pushStatusHint').textContent = TEXT[st][1];
    const toggle = byId('btnPushToggle');
    toggle.disabled = !['on', 'off'].includes(st);
    toggle.textContent = st === 'on' ? 'Desactivar en este dispositivo' : 'Activar en este dispositivo';
    toggle.classList.toggle('btn-primary', st !== 'on');
    toggle.classList.toggle('btn-secondary', st === 'on');
    byId('btnPushTest').disabled = st !== 'on';
    if (panelShown()) loadDevices();
  }

  /* The list of the account's devices is only asked for when its panel (Ajustes → Avisos → «Este dispositivo») is on screen: it
     went out on every start-up for a list nobody was looking at (performance audit A3). */
  function panelShown() {
    const box = byId('pushStatus');
    return !!box && box.offsetParent !== null && !document.hidden;
  }

  function watchPanel() {
    const box = byId('pushStatus');
    if (!box) return;
    let shown = panelShown();
    const check = () => {
      const now = panelShown();
      if (now && !shown) loadDevices();
      shown = now;
    };
    // the tab, the sub-tab and the folding section are what make it visible: a class or an `open` that changes on any of them
    const watched = [byId('tabSettings'), byId('settingsSubTabNotifs'), box.closest('details')].filter(Boolean);
    const observer = new MutationObserver(check);
    watched.forEach((el) => observer.observe(el, { attributes: true, attributeFilter: ['class', 'open'] }));
  }

  async function enable() {
    const btn = byId('btnPushToggle');                  // absent when it is called from the bell or after connecting the account
    if (btn) btn.disabled = true;
    try {
      if ((await Notification.requestPermission()) !== 'granted') {
        toast('No has permitido las notificaciones.', 'error');
        return;
      }
      const { public_key } = await apiJson('GET', '/api/notifications/push/public-key');
      const reg = await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      const wanted = keyToBytes(public_key);
      const same = sub && sub.options && sub.options.applicationServerKey
        && new Uint8Array(sub.options.applicationServerKey).join() === wanted.join();
      if (sub && !same) { await sub.unsubscribe(); sub = null; }   // different VAPID key: the subscription is useless
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: wanted });
      const json = sub.toJSON();
      await apiJson('POST', '/api/notifications/push/subscribe', { endpoint: json.endpoint, keys: json.keys, label: deviceLabel() });
      toast('Notificaciones activadas en este dispositivo.', 'success');
    } catch (e) {
      toast(t('No se pudieron activar: {p0}', {p0: e.message || e}), 'error');
    } finally {
      refresh();
    }
  }

  async function disable() {
    try {
      const sub = await currentSub();
      if (sub) {
        await post('/push/unsubscribe', { endpoint: sub.endpoint });
        await sub.unsubscribe();
      }
      toast('Notificaciones desactivadas en este dispositivo.', 'info');
    } catch (e) {
      toast(t('No se pudieron desactivar: {p0}', {p0: e.message || e}), 'error');
    }
    refresh();
  }

  async function toggle() {
    return (await state()) === 'on' ? disable() : enable();
  }

  /* After connecting the Ebro account: offer push once on this device when no device of the account receives it yet. An account
     without any channel used to lose every notice (09-11-2026: five of seven accounts of a server had none). */
  async function suggest() {
    try { if (localStorage.getItem('evbro_push_suggested')) return; } catch (e) { /* private mode: it may ask again */ }
    if ((await state()) !== 'off') return;
    try {
      const devices = await (await api('/push/devices')).json();
      if (Array.isArray(devices) && devices.length) return;
    } catch (e) { return; }
    try { localStorage.setItem('evbro_push_suggested', '1'); } catch (e) { /* private mode */ }
    const yes = await confirmDialog(t('¿Activar los avisos en este dispositivo?\n\nTe llegarán aunque la app esté cerrada: cargas y alertas del coche.'),
      { confirmText: t('Activar') });
    if (yes) await enable();
  }

  async function test() {
    try {
      await apiJson('POST', '/api/notifications/test', { channel: 'webpush' });
      toast('Notificación de prueba enviada.', 'success');
    } catch (e) {
      toast(e.status ? e.message : 'No se pudo enviar la prueba.', 'error');
    }
    loadDevices();
  }

  async function removeDevice(id) {
    await api('/push/devices/' + id, { method: 'DELETE' });
    refresh();
  }

  async function loadDevices() {
    const list = byId('pushDevices');
    if (!list) return;
    try {
      const rows = await apiJson('GET', '/api/notifications/push/devices');
      list.replaceChildren();
      for (const d of rows) {
        const li = document.createElement('li');
        li.className = 'push-device';
        const info = document.createElement('div');
        const name = document.createElement('strong');
        name.textContent = d.label;
        const meta = document.createElement('small');
        const when = d.last_success ? t('último aviso {p0}', {p0: serverDate(d.last_success + 'Z').toLocaleString(I18n.locale)}) : t('sin avisos aún');
        meta.textContent = d.last_error ? t('Error: {p0}', {p0: d.last_error}) : when;
        if (d.last_error) meta.className = 'push-device-error';
        info.append(name, meta);
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'btn-sm btn-secondary';
        del.textContent = 'Quitar';
        del.addEventListener('click', () => removeDevice(d.id));
        li.append(info, del);
        list.append(li);
      }
      byId('pushDevicesWrap').hidden = rows.length === 0;
    } catch (e) { /* no session or no network: the list stays as it was */ }
  }

  window.EbroPush = { refresh, toggle, test, state, enable, suggest };
  document.addEventListener('DOMContentLoaded', () => {
    const btn = byId('btnPushToggle');
    if (btn) { btn.addEventListener('click', toggle); byId('btnPushTest').addEventListener('click', test); }
    const go = () => { refresh(); watchPanel(); };
    if (window.EbroAuth && EbroAuth.ready) EbroAuth.ready().then(go); else go();
  });
})();
