/* EVbro — GPS position from a Traccar server (Ajustes → Conexiones → «Posición por GPS (Traccar)», for the chosen car).
 * The car has its own tracker that reports to Traccar; EVbro connects with the API token and receives each
 * position live. For a car without an Ebro account, those positions build the trips.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  let link = null;
  let devices = [];

  function form() {
    return { host: byId('trHost').value.trim(), port: byId('trPort').value ? parseInt(byId('trPort').value, 10) : null,
             use_ssl: byId('trSsl').checked, verify_ssl: !byId('trNoVerify').checked, api_token: byId('trToken').value.trim() || null };
  }

  let pickedVin = null;
  const carVin = () => pickedVin || (typeof currentVin !== 'undefined' ? currentVin : null);

  /** The card lists every car of the account (the header's is preselected): a tracker can be linked to a car that is not the one shown. */
  function renderCarPicker() {
    const sel = byId('trCar');
    if (!sel) return;
    const cars = (typeof allVehiclesList !== 'undefined' && Array.isArray(allVehiclesList)) ? allVehiclesList : [];
    const vin = carVin();
    sel.innerHTML = cars.map((c) => `<option value="${escapeHtml(c.vin)}"${c.vin === vin ? ' selected' : ''}>${escapeHtml(c.name || privateId(c.vin, 'vin'))}</option>`).join('')
      || `<option value="${escapeHtml(vin || '')}">${escapeHtml(privateId(vin, 'vin') || '--')}</option>`;      // «Ocultar matrícula y bastidor»
  }

  function pickCar(vin) {
    pickedVin = vin || null;
    link = null;
    load();
  }

  async function load() {
    renderCarPicker();
    if (!carVin() || !byId('trHost') || featureOff('integrations')) return;
    try {
      const res = await fetch(`/api/vehicles/${carVin()}/traccar`);
      if (res.status === 403) { byId('vpTraccarSection').hidden = true; return; }     // not the owner
      byId('vpTraccarSection').hidden = false;
      link = res.ok ? (await res.json()).link : null;
    } catch (e) { link = null; }
    render();
    if (link && link.has_token) test(true);        // a saved link: list every device so another can be picked
  }

  function render() {
    byId('trHost').value = link ? link.host : '';
    byId('trPort').value = link && link.port ? link.port : '';
    byId('trSsl').checked = link ? !!link.use_ssl : false;
    byId('trNoVerify').checked = link ? !link.verify_ssl : false;
    byId('trToken').value = '';
    byId('trToken').placeholder = link && link.has_token ? 'Guardado (déjalo vacío para no cambiarlo)' : 'Token de la API de Traccar';
    byId('trBuildTrips').checked = link ? !!link.build_trips : false;
    byId('trStopMinutes').value = link ? link.stop_minutes : 5;
    byId('trEnabled').checked = link ? !!link.enabled : true;
    const sel = byId('trDevice');
    sel.innerHTML = link ? `<option value="${link.device_id}">${escapeHtml(link.device_name || t('Dispositivo {p0}', {p0: link.device_id}))}</option>` : '<option value="">Prueba la conexión para elegirlo</option>';
    byId('trDelete').hidden = !link;
    const st = byId('trStatus');
    if (!link) { st.textContent = 'Sin configurar. Este coche no recibe posiciones por GPS.'; st.dataset.tone = 'neutral'; return; }
    if (!link.enabled) { st.textContent = 'En pausa: no se reciben posiciones.'; st.dataset.tone = 'neutral'; return; }
    // The server's sentence as it comes: one generic text for every failure (the reason stays in the server log)
    if (link.error || link.last_error) { st.textContent = link.error || link.last_error; st.dataset.tone = 'bad'; return; }
    const when = link.last_position_at ? serverDate(link.last_position_at).toLocaleString(I18n.locale, { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : 'todavía ninguna';
    st.textContent = t('{p0} · última posición: {p1}.', {p0: link.connected ? 'Conectado a Traccar' : 'Conectando con Traccar…', p1: when});
    st.dataset.tone = link.connected ? 'ok' : 'neutral';
  }

  /** Asks Traccar for its devices and fills the picker. `silent` = no toasts (used when the card opens with a saved link). */
  async function test(silent = false) {
    const body = form();
    if (!body.host) { if (!silent) showToast('Indica el servidor de Traccar.', 'warning'); return false; }
    if (!body.api_token && !(link && link.has_token)) { if (!silent) showToast('Pega el token de la API de Traccar.', 'warning'); return false; }
    byId('trTest').disabled = true;
    try {
      const data = await apiJson('POST', `/api/vehicles/${carVin()}/traccar/test`, body);
      devices = data.devices || [];
      const sel = byId('trDevice');
      sel.innerHTML = devices.length ? devices.map((d) => `<option value="${escapeHtml(String(d.id))}">${escapeHtml(d.name || d.unique_id || t('Dispositivo {p0}', {p0: d.id}))}${d.status ? ` (${escapeHtml(d.status)})` : ''}</option>`).join('') : '<option value="">Traccar no tiene dispositivos</option>';
      if (link && devices.some((d) => d.id === link.device_id)) sel.value = String(link.device_id);
      if (!silent) showToast(t('Traccar responde. Elige el dispositivo del coche y guarda.'), 'success', 6000);
      return devices.length > 0;
    } catch (e) {
      if (!silent) showToast(e.message || 'No se pudo conectar con Traccar. Revisa el servidor, el puerto y el token.', 'error', 7000);
      return false;
    } finally {
      byId('trTest').disabled = false;
    }
  }

  /** Host or token typed: refresh the device list on its own, so «Guardar» has something to pick from. */
  function onCredentialsChange() {
    const body = form();
    if (body.host && (body.api_token || (link && link.has_token))) test(true);
  }

  async function save() {
    const body = form();
    const deviceId = parseInt(byId('trDevice').value, 10);
    if (!body.host) { showToast('Indica el servidor de Traccar.', 'warning'); return; }
    if (!deviceId) {
      // Saving without having tested: ask Traccar now; with a single device there is nothing to choose
      if (!await test(true)) { showToast('No se pudo conectar con Traccar: revisa el servidor y el token.', 'error', 7000); return; }
      if (devices.length === 1) { byId('trDevice').value = String(devices[0].id); return save(); }
      showToast('Elige el dispositivo del coche en la lista y vuelve a guardar.', 'warning', 6000);
      return;
    }
    const dev = devices.find((d) => d.id === deviceId);
    Object.assign(body, { device_id: deviceId, device_name: dev ? dev.name : (link && link.device_id === deviceId ? link.device_name : null),
      enabled: byId('trEnabled').checked, build_trips: byId('trBuildTrips').checked, stop_minutes: parseInt(byId('trStopMinutes').value, 10) || 5 });
    try {
      const data = await apiJson('PUT', `/api/vehicles/${carVin()}/traccar`, body);
      link = data.link;
      render();
      if (typeof applyVehicleCapabilities === 'function') applyVehicleCapabilities();
      showToast('Traccar guardado. Las posiciones llegarán en cuanto el coche se mueva.', 'success');
    } catch (e) {
      showToast(t('No se pudo guardar: {p0}', {p0: e.message || e}), 'error', 7000);
    }
  }

  async function remove() {
    if (!await confirmDialog('¿Quitar la conexión con Traccar? Dejan de llegar posiciones. Los viajes guardados se conservan.', { confirmText: 'Quitar', danger: true })) return;
    try {
      await apiJson('DELETE', `/api/vehicles/${carVin()}/traccar`);
    } catch (e) {
      showToast(t('No se pudo quitar: {p0}', {p0: e.message || e}), 'error');
      return;
    }
    link = null; devices = []; render();
    if (typeof applyVehicleCapabilities === 'function') applyVehicleCapabilities();
    showToast('Conexión con Traccar quitada', 'success');
  }

  window.Traccar = { load, test, save, remove, onCredentialsChange, pickCar };
})();
