/* EVbro — Immediate cloud poll (refresh button). The poll intervals belong to the server and are set in the admin
 * console, not here.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// Force an immediate poll of the current car
async function pollCurrentVehicle() {
  if (!currentVin) {
    showToast('Elige un coche primero.', 'warning');
    return;
  }
  try {
    const data = await apiJson('POST', `/api/vehicles/${currentVin}/poll`);
    showToast('Datos del coche actualizados.', 'success');
    if (data.telemetry) applyTelemetry(data.telemetry);
  } catch (e) {
    if (e.status) { showToast(e.message, 'error', 6000); return; }     // the server's answer, in words
    console.error("Error forcing a poll:", e);
    showToast('Error de conexión al actualizar.', 'error');
  }
}
