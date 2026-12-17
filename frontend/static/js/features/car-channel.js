/* EVbro — Car MQTT channel (status in Ajustes → Conexiones).
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// t() here: single words without accents are not picked up by tools/i18n_extract.py as plain strings
const CAR_CHANNEL_BADGES = {
  disabled: ['asleep', t('Desactivado')],
  no_account: ['parked', t('Sin cuenta')],
  no_certs: ['parked', t('Sin certificados')],
  connecting: ['charging', t('Conectando')],
  connected: ['charging', t('Conectando')],
  subscribed: ['driving', t('Escuchando')],
  rejected: ['parked', t('Rechazado')],
  error: ['parked', t('Error')],
  conflict: ['parked', t('Parado')],
};

async function loadCarChannelStatus() {
  if (typeof currentRole === 'function' && currentRole() === 'member') return;      // the manager's: a member gets 403
  try {
    const res = await fetch('/api/car-events/status');
    if (!res.ok) return;
    const s = await res.json();
    const [cls, label] = CAR_CHANNEL_BADGES[s.state] || ['asleep', s.state];
    const badge = document.getElementById('carChannelBadge');
    if (badge) { badge.className = `status-badge ${cls}`; badge.innerText = label; }
    const set = (id, text) => { const el = document.getElementById(id); if (el) el.innerText = text; };
    set('carChannelDetail', s.detail || '--');
    // how long ago the car last said something, not a message counter and a full date (widgets audit M11)
    set('carChannelLast', s.last_message_at ? gpsAgeText((Date.now() - serverDate(s.last_message_at).getTime()) / 1000) : '--');
    set('carChannelAwake', s.state === 'subscribed' ? (s.moving ? t('En marcha') : (s.awake ? t('Despierto') : t('Dormido'))) : '--');
    const btn = document.getElementById('btnCarReconnect');
    if (btn) btn.hidden = s.state === 'disabled';
  } catch (e) {
    console.warn('Car channel status:', e);
  }
}

async function reconnectCarChannel() {
  const btn = document.getElementById('btnCarReconnect');
  if (btn) btn.disabled = true;
  try {
    await fetch('/api/car-events/reconnect', { method: 'POST' });
    await loadCarChannelStatus();
  } finally {
    if (btn) btn.disabled = false;
  }
}
