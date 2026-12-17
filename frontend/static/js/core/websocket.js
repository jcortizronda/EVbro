/* EVbro — Live telemetry WebSocket.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// WebSocket connection for live telemetry
function initWebSocket() {
  if (window.EbroAuth && EbroAuth.locked) return;     // no session means no telemetry: do not insist
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${protocol}//${window.location.host}/api/ws`;

  clearTimeout(wsRetryTimer);
  ws = new WebSocket(wsUrl);

  ws.onopen = () => {
    console.log("WebSocket connected.");
    wsRetryDelay = WS_RETRY_MIN_MS;                  // the server sends the last reading on connecting
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === 'telemetry' && msg.vin === currentVin) {
        applyTelemetry(msg.data);
        if (typeof readingArrived === 'function') readingArrived();     // clears «No se pudo leer el estado del coche» (QA audit M2)
      } else if (msg.type === 'command_result') {
        // The car answers an order over MQTT: the notice of the order this page sent says how it ended (core/commands.js)
        if (typeof applyCommandResult === 'function') applyCommandResult(msg);
      } else if (msg.type === 'cloud_status') {
        showCloudStatus(msg);
      } else if (msg.type === 'notification') {
        showAppNotificationBanner(msg.title, msg.message, msg.category);
      }
    } catch (e) {
      console.debug("WS parse:", e);
    }
  };

  ws.onclose = async () => {
    console.log("WebSocket closed.");
    // If the server closed it for lack of a session, do not reconnect: show the sign-in screen.
    if (window.EbroAuth && !(await EbroAuth.verify())) return;
    // Waits a little longer after each failure (5, 10, 20… up to 60 s): without network it used to ask every 5 s for ever
    console.log(`Reconnecting in ${wsRetryDelay / 1000}s...`);
    clearTimeout(wsRetryTimer);
    wsRetryTimer = setTimeout(initWebSocket, wsRetryDelay);
    wsRetryDelay = Math.min(wsRetryDelay * 2, WS_RETRY_MAX_MS);
  };
}

const WS_RETRY_MIN_MS = 5000, WS_RETRY_MAX_MS = 60000;
let wsRetryDelay = WS_RETRY_MIN_MS, wsRetryTimer = null;

/** Back on screen, or the network is back: reconnect now if the socket is not open, instead of showing the old state for the
 *  rest of the wait (a phone that freezes the page loses the socket; performance audit of 27-11-2026, A6). */
function wsWakeUp() {
  if (document.hidden || (window.EbroAuth && EbroAuth.locked)) return;
  if (typeof ws !== 'undefined' && ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  wsRetryDelay = WS_RETRY_MIN_MS;
  initWebSocket();
}
document.addEventListener('visibilitychange', wsWakeUp);
window.addEventListener('online', wsWakeUp);


/** The strip «Ebro no responde» (services/cloud_health.py): the server says when every read has been failing for a while
 *  and when one gets through again. Nothing is asked for it; a page that opens during an outage is told on connecting. */
function showCloudStatus(msg) {
  const strip = document.getElementById('cloudBanner');
  if (!strip) return;
  const wasDown = !strip.hidden;
  strip.hidden = !msg.down;
  const since = document.getElementById('cloudSince');
  if (since) {
    const at = msg.down && msg.since ? new Date(msg.since) : null;
    since.textContent = at && !isNaN(at) ? ' ' + t('desde las {p0}', { p0: at.toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit' }) }) : '';
  }
  if (wasDown && !msg.down && typeof showToast === 'function') showToast(t('La nube del coche vuelve a responder.'), 'success', 5000);
}
