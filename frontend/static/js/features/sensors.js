/* EVbro — Modal «Sensores».
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

function filterSensorsList() {
  const query = (document.getElementById('sensorSearchInput')?.value || '').toLowerCase().trim();
  const cat = document.getElementById('sensorCategoryFilter')?.value || 'all';
  renderAllSensorsList(query, cat);
}

function renderAllSensorsList(filterQuery = '', filterCategory = 'all') {
  const container = document.getElementById('allSensorsListContainer');
  const countBadge = document.getElementById('sensorsCountBadge');
  if (!container) return;

  const data = latestTelemetryData || {};
  const raw = data.raw_data || data.raw || {};
  const doors = data.doors || {};
  const windows = data.windows || {};
  const tpms = data.tyre_pressures || {};
  const tpmsKpa = data.tyre_pressures_kpa || {};
  const tpmsTemp = data.tyre_temps || data.tyre_temperatures || {};
  const tpmsWarn = data.tyre_warnings || {};
  const seats = data.seat_heating || {};
  const seatsVent = data.seat_ventilation || {};

  // A two-state reading. «Sin datos» when the car did not send it: never shown as closed or off (docs/frontend.md).
  // Tones: '' plain, 'on' something working (charging, heating), 'warn' something open, 'alert' a warning from the car.
  const flag = (v, yes, no, yesTone = '', noTone = '') => (v === null || v === undefined
    ? { value: 'Sin datos', tone: 'unknown' } : { value: v ? yes : no, tone: v ? yesTone : noTone });

  // `sunroofMoveState` as read off the stored readings (see its card below)
  const SUNROOF_MOVE = { 1: t('Entreabierto'), 2: t('Cerrado, parado'), 3: t('Abriéndose'), 4: t('Cerrándose'), 8: t('Abierto del todo') };
  const sunroofMove = raw.sunroofMoveState === undefined || raw.sunroofMoveState === null || raw.sunroofMoveState === '' ? null : String(raw.sunroofMoveState);

  let items = [
    // 1. Cables and charging
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Estado del cable de carga',
      key: 'chargeGunState',
      haEntity: 'binary_sensor.ebro_cable_conectado',
      ...flag(data.cable_connected, 'Conectado', 'Desconectado', 'on', ''),
      details: data.charge_gun_state_desc || (data.cable_connected ? 'Cable enchufado al coche' : 'Sin cable conectado')
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Toma de carga rápida',
      key: 'fastChargingGunStatus',
      haEntity: 'sensor.ebro_toma_carga_rapida',
      value: data.fast_charging_gun_desc || (data.fast_charging ? 'CCS2 conectada' : 'Desconectada'),
      tone: data.fast_charging ? 'on' : '',
      technical: true, details: t('Valor crudo: {p0} (0=Libre, 1 y 2=carga rápida)', {p0: raw.fastChargingGunStatus ?? (data.fast_charging ? 2 : 0)})
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Estado del proceso de carga',
      key: 'chargeState',
      haEntity: 'sensor.ebro_estado_de_carga',
      value: data.charge_state_desc || (data.is_charging ? 'Cargando activamente' : 'Reposo'),
      tone: data.is_charging ? 'on' : '',
      technical: true, details: t('Valor crudo: {p0} (0=Reposo, 1=Cargando, 2=Completada)', {p0: raw.chargeState ?? (data.is_charging ? 1 : 0)})
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Potencia de carga en directo (kW)',
      key: 'charge_power_kw',
      haEntity: 'sensor.ebro_potencia_carga',
      value: data.charge_power_kw ? `${historyNum(data.charge_power_kw)} kW` : (data.is_charging ? 'Activa' : `${historyNum(0)} kW`),
      tone: data.charge_power_kw > 0 ? 'on' : '',
      details: 'Cálculo dinámico: (Tensión × Intensidad) / 1000'
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Tensión de la batería de alta tensión (V)',
      key: 'totalVoltage',
      haEntity: 'sensor.ebro_voltaje_bateria_hv',
      value: data.battery_voltage ? `${Math.round(data.battery_voltage)} V` : (raw.totalVoltage ? `${raw.totalVoltage} V` : 'Sin datos'),
      statusClass: 'parked',
      details: 'Tensión del pack de tracción PHEV'
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Intensidad de la batería de alta tensión (A)',
      key: 'totalCurrent',
      haEntity: 'sensor.ebro_intensidad_bateria_hv',
      value: data.battery_current !== undefined && data.battery_current !== null ? `${data.battery_current} A` : (raw.totalCurrent !== undefined ? `${raw.totalCurrent} A` : 'Sin datos'),
      statusClass: 'parked',
      details: 'Corriente continua de tracción/recarga'
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Tiempo restante para carga completa',
      key: 'remainChargeTime',
      haEntity: 'sensor.ebro_tiempo_restante_carga',
      value: data.remaining_charge_time_min ? `${data.remaining_charge_time_min} min` : 'No cargando',
      tone: data.remaining_charge_time_min ? 'on' : '',
      details: 'Estimación del propio coche'
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Carga programada (appointment charge)',
      key: 'appointmentChargeState',
      haEntity: 'sensor.ebro_carga_programada',
      value: data.appointment_charge_desc || 'Desactivada',
      statusClass: 'parked',
      technical: true, details: t('Valor crudo: {p0}', {p0: raw.appointmentChargeState ?? 0})
    },
    {
      category: 'charging',
      catName: 'Cables y carga',
      name: 'Batería casi vacía',
      key: 'socLowCall',
      haEntity: 'binary_sensor.ebro_bateria_baja',
      value: data.soc_low_alert || raw.socLowCall == 1 ? 'BATERÍA BAJA' : 'Normal',
      statusClass: (data.soc_low_alert || raw.socLowCall == 1) ? 'danger' : 'active',
      details: 'Aviso del coche cuando la batería está casi vacía'
    },

    // 2. Battery and PHEV ranges
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Nivel de batería',
      key: 'dumpEnergy / soc',
      haEntity: 'sensor.ebro_bateria',
      value: data.battery_level !== null && data.battery_level !== undefined ? `${Math.round(data.battery_level)}%` : 'Sin datos',
      statusClass: (data.battery_level || 0) > 20 ? 'active' : 'danger',
      details: 'Capacidad útil restante de la batería de tracción'
    },
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Autonomía eléctrica',
      key: 'pureElectricRange',
      haEntity: 'sensor.ebro_autonomia_electrica',
      value: data.electric_range_km !== null && data.electric_range_km !== undefined ? `${Math.round(data.electric_range_km)} km` : 'Sin datos',
      statusClass: 'active',
      details: 'Alcance estimado en modo puro eléctrico EV'
    },
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Autonomía Gasolina / Térmica',
      petrol: true,
      key: 'mileageSurplus',
      haEntity: 'sensor.ebro_autonomia_gasolina',
      value: data.fuel_range_km !== null && data.fuel_range_km !== undefined ? `${Math.round(data.fuel_range_km)} km` : 'Sin datos',
      statusClass: 'parked',
      details: 'Alcance restante del depósito de gasolina'
    },
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Autonomía total',
      petrol: true,
      key: 'pureElectricRange + mileageSurplus',
      haEntity: 'sensor.ebro_autonomia_total',
      value: data.total_range_km !== null && data.total_range_km !== undefined ? `${Math.round(data.total_range_km)} km` : 'Sin datos',
      statusClass: 'active',
      details: 'Suma de autonomía eléctrica + gasolina'
    },
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Nivel del depósito de gasolina (%)',
      petrol: true,
      key: 'oilSurplus',
      haEntity: 'sensor.ebro_nivel_deposito_gasolina',
      value: data.fuel_level !== null && data.fuel_level !== undefined ? `${Math.round(data.fuel_level)}%` : (raw.oilSurplus !== undefined ? `${raw.oilSurplus}%` : 'Sin datos'),
      statusClass: 'parked',
      details: 'Porcentaje de volumen de combustible restante en el depósito'
    },
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Cuentakilómetros total del coche',
      key: 'odometer',
      haEntity: 'sensor.ebro_odometro_total',
      value: data.odometer_km ? `${Math.round(data.odometer_km).toLocaleString()} km` : 'Sin datos',
      statusClass: 'parked',
      details: 'Kilómetros totales acumulados por el coche'
    },
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Kilómetros en modo eléctrico',
      key: 'electricRange',
      haEntity: 'sensor.ebro_odometro_electrico',
      value: data.ev_odometer_km ? `${Math.round(data.ev_odometer_km).toLocaleString()} km` : (raw.electricRange ? `${Math.round(raw.electricRange).toLocaleString()} km` : 'Sin datos'),
      statusClass: 'active',
      details: 'Kilómetros circulados exclusivamente con el motor eléctrico'
    },
    // No «Odómetro Modo Híbrido» (`hybridMileage`): the cloud sends 0 for every car (eight cars, some 15,800 readings, 21-11-2026)
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      // like the electric one, the car's average over its last 50 km, not since new (it was labelled «histórico», 25-11-2026)
      name: 'Consumo medio de gasolina reciente (50 km)',
      petrol: true,
      key: 'averageFuel',
      haEntity: 'sensor.ebro_consumo_medio_combustible',
      value: data.average_fuel_l100km !== null && data.average_fuel_l100km !== undefined ? `${data.average_fuel_l100km} L/100km` : (raw.averageFuel ? `${raw.averageFuel} L/100km` : 'Sin datos'),
      statusClass: 'parked',
      details: 'Consumo de combustible en los últimos 50 km'
    },
    {
      category: 'battery',
      catName: 'Batería y autonomía',
      name: 'Consumo eléctrico medio reciente (50 km)',
      key: 'avgHkPowerKwh50km',
      haEntity: 'sensor.ebro_consumo_electrico_50km',
      value: data.average_power_kwh100km !== null && data.average_power_kwh100km !== undefined ? `${data.average_power_kwh100km} kWh/100km` : (raw.avgHkPowerKwh50km ? `${raw.avgHkPowerKwh50km} kWh/100km` : 'Sin datos'),
      statusClass: 'parked',
      details: 'Eficiencia eléctrica en los últimos 50 km'
    },

    // 3. TPMS tyres
    {
      category: 'tpms',
      catName: 'Neumáticos (TPMS)',
      name: 'Neumático delantero izquierdo (FL)',
      key: 'lFrontTyreKpa / lFrontTyreTemp',
      haEntity: 'sensor.ebro_rueda_delantera_izquierda',
      value: t('{p0} bar · {p1} °C', {p0: tpms.fl || '--', p1: tpmsTemp.fl || '--'}),
      statusClass: tpmsWarn.fl ? 'danger' : 'active',
      details: t('Presión: {p0} kPa | Alerta: {p1}', {p0: tpmsKpa.fl || '--', p1: tpmsWarn.fl ? 'PRESIÓN BAJA' : 'Correcto'})
    },
    {
      category: 'tpms',
      catName: 'Neumáticos (TPMS)',
      name: 'Neumático delantero derecho (FR)',
      key: 'rFrontTyreKpa / rFrontTyreTemp',
      haEntity: 'sensor.ebro_rueda_delantera_derecha',
      value: t('{p0} bar · {p1} °C', {p0: tpms.fr || '--', p1: tpmsTemp.fr || '--'}),
      statusClass: tpmsWarn.fr ? 'danger' : 'active',
      details: t('Presión: {p0} kPa | Alerta: {p1}', {p0: tpmsKpa.fr || '--', p1: tpmsWarn.fr ? 'PRESIÓN BAJA' : 'Correcto'})
    },
    {
      category: 'tpms',
      catName: 'Neumáticos (TPMS)',
      name: 'Neumático trasero izquierdo (RL)',
      key: 'lRearTyreKpa / lRearTyreTemp',
      haEntity: 'sensor.ebro_rueda_trasera_izquierda',
      value: t('{p0} bar · {p1} °C', {p0: tpms.rl || '--', p1: tpmsTemp.rl || '--'}),
      statusClass: tpmsWarn.rl ? 'danger' : 'active',
      details: t('Presión: {p0} kPa | Alerta: {p1}', {p0: tpmsKpa.rl || '--', p1: tpmsWarn.rl ? 'PRESIÓN BAJA' : 'Correcto'})
    },
    {
      category: 'tpms',
      catName: 'Neumáticos (TPMS)',
      name: 'Neumático trasero derecho (RR)',
      key: 'rRearTyreKpa / rRearTyreTemp',
      haEntity: 'sensor.ebro_rueda_trasera_derecha',
      value: t('{p0} bar · {p1} °C', {p0: tpms.rr || '--', p1: tpmsTemp.rr || '--'}),
      statusClass: tpmsWarn.rr ? 'danger' : 'active',
      details: t('Presión: {p0} kPa | Alerta: {p1}', {p0: tpmsKpa.rr || '--', p1: tpmsWarn.rr ? 'PRESIÓN BAJA' : 'Correcto'})
    },

    // 4. Body & locks
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Cierre centralizado de puertas',
      key: 'doorLock',
      haEntity: 'lock.ebro_cierre_centralizado',
      ...flag(data.is_locked, 'Bloqueado', 'Desbloqueado', '', 'warn'),
      technical: true, details: t('Valor crudo: {p0} (0=Bloqueado, 1=Desbloqueado)', {p0: raw.doorLock ?? (data.is_locked ? 0 : 1)})
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Puerta delantera izquierda (conductor)',
      key: 'frontLeftDoor',
      haEntity: 'binary_sensor.ebro_puerta_conductor',
      ...flag(doors.fl, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Sensor magnético de puerta conductor'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Puerta delantera derecha (acompañante)',
      key: 'frontRightDoor',
      haEntity: 'binary_sensor.ebro_puerta_pasajero',
      ...flag(doors.fr, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Sensor magnético de puerta copiloto'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Puerta trasera izquierda',
      key: 'backLeftDoor',
      haEntity: 'binary_sensor.ebro_puerta_trasera_izquierda',
      ...flag(doors.rl, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Sensor de puerta trasera izquierda'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Puerta trasera derecha',
      key: 'backRightDoor',
      haEntity: 'binary_sensor.ebro_puerta_trasera_derecha',
      ...flag(doors.rr, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Sensor de puerta trasera derecha'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Maletero',
      key: 'trunkDoor',
      haEntity: 'binary_sensor.ebro_maletero',
      ...flag(doors.trunk, 'Abierto', 'Cerrado', 'warn', ''),
      details: 'Estado de apertura del maletero'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Movimiento del maletero eléctrico',
      key: 'liftgateOperateState',
      haEntity: 'sensor.ebro_operacion_porton',
      value: data.liftgate_operate ? t('En movimiento ({p0})', {p0: data.liftgate_operate}) : 'En reposo',
      statusClass: 'parked',
      details: 'Estado dinámico del mecanismo del maletero'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Capó del motor (hood)',
      key: 'hood',
      haEntity: 'binary_sensor.ebro_capo',
      ...flag(doors.hood, 'Abierto', 'Cerrado', 'warn', ''),
      details: 'Estado de apertura del capó delantero'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Ventanilla delantera izquierda',
      key: 'frontLeftWindowState',
      haEntity: 'cover.ebro_ventanilla_conductor',
      ...flag(windows.fl, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Estado de la ventanilla del conductor'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Ventanilla delantera derecha',
      key: 'frontRightWindowState',
      haEntity: 'cover.ebro_ventanilla_pasajero',
      ...flag(windows.fr, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Estado de la ventanilla del pasajero'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Ventanilla trasera izquierda',
      key: 'backLeftWindowState',
      haEntity: 'cover.ebro_ventanilla_trasera_izquierda',
      ...flag(windows.rl, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Estado de la ventanilla trasera izquierda'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Ventanilla trasera derecha',
      key: 'backRightWindowState',
      haEntity: 'cover.ebro_ventanilla_trasera_derecha',
      ...flag(windows.rr, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Estado de la ventanilla trasera derecha'
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Techo solar panorámico',
      key: 'sunroofState',
      haEntity: 'cover.ebro_techo_solar',
      ...flag(windows.sunroof, windows.sunroof === 2 ? 'Entreabierto' : 'Abierto', 'Cerrado', 'warn', ''),   // 0 closed, 2 tilted, 3 open
      details: 'Estado del cristal del techo solar'
    },
    {
      // Position or movement of the roof, next to `sunroofState`. Meanings read off the stored readings of S800 and S900
      // (2026-11-21): 2 with the roof closed (some 15,000 readings), 1 tilted, 8 fully open, 3 and 4 while it opens and closes.
      // 7 was seen twice with the roof open and is not identified: any other value is shown as the car sends it.
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Movimiento del techo solar',
      key: 'sunroofMoveState',
      value: sunroofMove === null ? 'Sin datos' : (SUNROOF_MOVE[sunroofMove] || t('Valor {p0}', {p0: sunroofMove})),
      tone: sunroofMove === null ? 'unknown' : (sunroofMove === '2' ? '' : 'warn'),
      details: t('Posición o movimiento del techo según el coche (valor {p0}). Significados deducidos de las lecturas, sin confirmar.', {p0: sunroofMove ?? '—'})
    },
    {
      category: 'body',
      catName: 'Carrocería y cierres',
      name: 'Cortinilla parasol del techo solar',
      key: 'sunshadeState',
      haEntity: 'cover.ebro_cortinilla_techo',
      ...flag(windows.sunshade, 'Abierta', 'Cerrada', 'warn', ''),
      details: 'Persiana / parasol eléctrico del techo'
    },

    // 5. Climate & comfort
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Clima',
      key: 'frontHVACState',
      haEntity: 'climate.ebro_climatizador',
      ...flag(data.climate_on, 'Encendido', 'Apagado', 'on', ''),
      details: 'Sistema de climatización del habitáculo'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Temperatura de consigna del conductor (izq.)',
      key: 'frontSetTempLeft',
      haEntity: 'sensor.ebro_temperatura_objetivo_izq',
      value: data.target_temp_left ? `${data.target_temp_left}°C` : (data.target_temp ? `${data.target_temp}°C` : 'Sin datos'),
      statusClass: 'active',
      details: 'Temperatura seleccionada zona conductor'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Temperatura de consigna del pasajero (der.)',
      key: 'frontSetTempRight',
      haEntity: 'sensor.ebro_temperatura_objetivo_der',
      value: data.target_temp_right ? `${data.target_temp_right}°C` : (data.target_temp ? `${data.target_temp}°C` : 'Sin datos'),
      statusClass: 'active',
      details: 'Temperatura seleccionada zona copiloto'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Calefacción del volante',
      key: 'steerWheelHeating',
      haEntity: 'switch.ebro_calefaccion_volante',
      ...flag(data.steer_wheel_heat, 'Activa', 'Apagada', 'on', ''),
      details: 'Calefactor eléctrico integrado en el aro del volante'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Desempañado del parabrisas',
      key: 'fWinHeatingState',
      ...flag(data.front_defrost, 'Activo', 'Apagado', 'on', ''),
      details: 'Aire del clima dirigido al parabrisas'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Parabrisas térmico',
      key: 'frontWindshieldHeat',
      haEntity: 'switch.ebro_desempanado_delantero',
      ...flag(data.front_windshield_heat, 'Activo', 'Apagado', 'on', ''),
      details: 'Resistencias del cristal delantero'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Luneta térmica trasera',
      key: 'rWinHeatingState',
      haEntity: 'switch.ebro_luneta_termica_trasera',
      ...flag(data.rear_windshield_heat, 'Activa', 'Apagada', 'on', ''),
      details: 'Resistencias térmicas de la luneta posterior'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Purificador de aire (ionizador)',
      key: 'airPurification',
      haEntity: 'switch.ebro_purificador_aire',
      ...flag(data.air_purification, 'Activo', 'Apagado', 'on', ''),
      details: 'Sistema de filtrado y purificación de aire'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Calefacción asiento conductor',
      key: 'dSeatHeatingState',
      haEntity: 'sensor.ebro_asiento_calefactado_conductor',
      ...flag(seats.driver, 'Activa', 'Apagada', 'on', ''),
      details: 'Resistencias térmicas asiento conductor'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Calefacción asiento pasajero',
      key: 'pSeatHeatingState',
      haEntity: 'sensor.ebro_asiento_calefactado_pasajero',
      ...flag(seats.passenger, 'Activa', 'Apagada', 'on', ''),
      details: 'Resistencias térmicas asiento pasajero'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Calefacción asientos traseros',
      key: 'lSeatHeatingState2 / rSeatHeatingState2',
      haEntity: 'sensor.ebro_asientos_traseros_calefactados',
      value: (seats.rear_left || seats.rear_right) ? t('Izq: {p0} · Der: {p1}', {p0: seats.rear_left, p1: seats.rear_right}) : 'Apagados',
      tone: (seats.rear_left || seats.rear_right) ? 'on' : '',
      details: 'Resistencias térmicas plazas traseras'
    },
    {
      category: 'climate',
      catName: 'Clima y confort',
      name: 'Ventilación asientos delanteros',
      key: 'dSeatVentilateState / pSeatVentilateState',
      haEntity: 'sensor.ebro_asientos_ventilados',
      value: (seatsVent.driver || seatsVent.passenger) ? t('Conductor: {p0} · Copiloto: {p1}', {p0: seatsVent.driver ? 'ON' : 'OFF', p1: seatsVent.passenger ? 'ON' : 'OFF'}) : 'Apagada',
      tone: (seatsVent.driver || seatsVent.passenger) ? 'on' : '',
      details: 'Ventiladores de aire en tapicería'
    },

    // 6. Combustion engine & diagnostics
    {
      category: 'engine',
      catName: 'Motor y diagnóstico',
      name: 'Motor térmico de gasolina',
      petrol: true,
      key: 'engineState',
      haEntity: 'binary_sensor.ebro_motor_termico',
      ...flag(data.engine_state, 'En marcha', 'Apagado', 'on', ''),
      details: 'Estado del motor de combustión interna (ICE)'
    },
    {
      category: 'engine',
      catName: 'Motor y diagnóstico',
      name: 'Conectividad Nube Oficial (Awake / Asleep)',
      key: 'onlineStatus',
      haEntity: 'binary_sensor.ebro_en_linea',
      ...flag(data.online_status, 'Coche conectado y despierto', 'Reposo / Datos en Nube', 'on', ''),
      details: 'Estado de comunicación del módem 4G / T-Box'
    },
    {
      category: 'engine',
      catName: 'Motor y diagnóstico',
      name: 'Frescura de la telemetría (freshness)',
      key: 'freshness',
      haEntity: 'sensor.ebro_frescura_datos',
      value: data.freshness_text || 'Desconocido',
      tone: data.online_status ? 'on' : '',
      details: 'Indica si los datos son en directo o el coche está en reposo'
    },
    {
      category: 'engine',
      catName: 'Motor y diagnóstico',
      name: 'Velocidad de circulación',
      key: 'vehicleSpeed',
      haEntity: 'sensor.ebro_velocidad',
      value: `${Math.round(data.speed_kmh || 0)} km/h`,
      tone: (data.speed_kmh || 0) > 0 ? 'on' : '',
      details: 'Velocidad que comunica el coche'
    },
    {
      category: 'engine',
      catName: 'Motor y diagnóstico',
      name: 'Coordenadas GPS',
      key: 'latitude / longitude',
      haEntity: 'device_tracker.ebro_posicion',
      value: (data.latitude && data.longitude) ? `${data.latitude.toFixed(5)}, ${data.longitude.toFixed(5)}` : '--',
      statusClass: 'parked',
      details: t('Altitud: {p0} m | Rumbo: {p1}°', {p0: data.altitude || '--', p1: data.heading || '--'})
    }
  ];

  // Rows whose car keys this car has never sent (the models differ: docs/ebro-protocol.md, «Qué manda cada modelo»). Only rows named
  // after raw keys of the car take part; computed values (power, freshness, position) always stay.
  const rawKey = /^[a-z]+[A-Z][A-Za-z0-9]*$/;
  // An electric car has no tank nor petrol engine: those rows are not listed at all, not even as «not sent» (`petrol`)
  if (carIsElectric()) items = items.filter((item) => !item.petrol);
  const unreported = (item) => {
    const tokens = String(item.key).split(/ \/ | \+ /).map((k) => k.trim());
    return tokens.length > 0 && tokens.every((k) => rawKey.test(k)) && !carReports(...tokens);
  };
  const missing = items.filter(unreported);
  const present = items.filter((item) => !unreported(item));

  // Filtering
  const filtered = present.filter(item => {
    if (filterCategory !== 'all' && item.category !== filterCategory) return false;
    if (filterQuery) {
      const matchName = item.name.toLowerCase().includes(filterQuery);
      const matchKey = item.key.toLowerCase().includes(filterQuery);
      const matchVal = String(item.value).toLowerCase().includes(filterQuery);
      const matchEntity = false;   // it used to search by the Home Assistant entity name: no longer shown
      const matchCat = item.catName.toLowerCase().includes(filterQuery);
      return matchName || matchKey || matchVal || matchEntity || matchCat;
    }
    return true;
  });

  if (countBadge) {
    countBadge.innerText = t('Mostrando {p0} de {p1} sensores', {p0: filtered.length, p1: present.length});
  }
  const unreportedHtml = missing.length && !filterQuery && filterCategory === 'all'
    ? `<details class="sensor-unreported"><summary>${escapeHtml(t('{p0} datos que este coche no envía', { p0: missing.length }))}</summary>
        <p>${escapeHtml(t('Ebro no incluye estas claves en las lecturas de este coche; otros modelos sí las mandan.'))}</p>
        <ul>${missing.map((m) => `<li>${escapeHtml(t(m.name))} <span class="sensor-key">${escapeHtml(m.key)}</span></li>`).join('')}</ul></details>`
    : '';

  if (filtered.length === 0) {
    container.innerHTML = `
      <div class="u-text-align-center_padding-2p5rem-1rem_color-var-text-muted">
        
        No se han encontrado sensores que coincidan con la búsqueda.
      </div>
    ` + unreportedHtml;
    return;
  }

  // Grouped by category for a clean layout
  const grouped = {};
  filtered.forEach(it => {
    if (!grouped[it.catName]) grouped[it.catName] = [];
    grouped[it.catName].push(it);
  });

  let html = '';
  for (const [catTitle, list] of Object.entries(grouped)) {
    html += `
      <div class="sensor-group">
        <div class="sensor-group-head">
          <span>${escapeHtml(t(catTitle))}</span>
          <span class="sensor-group-count">${escapeHtml(t('{p0} sensores', { p0: list.length }))}</span>
        </div>
        <div class="sensor-list">
    `;

    list.forEach(s => {
      const tone = sensorTone(s);
      html += `
        <div class="sensor-row">
          <div class="sensor-main">
            <div class="sensor-name">${escapeHtml(t(s.name))}</div>
            <div class="sensor-key">${escapeHtml(s.key)}</div>
            ${s.details ? `<div class="sensor-details${s.technical ? ' is-technical' : ''}">${escapeHtml(t(String(s.details)))}</div>` : ''}
          </div>
          <span class="sensor-value" data-tone="${tone}">${escapeHtml(t(String(s.value)))}</span>
        </div>
      `;
    });

    html += `
        </div>
      </div>
    `;
  }

  container.innerHTML = html + unreportedHtml;
}

/** The tone of a row: «Sin datos» is always muted; otherwise the reading's own tone or, for the rows that still give an old badge
 *  class, its meaning (warning = something open, danger = a warning from the car; any other = plain). */
function sensorTone(s) {
  const v = String(s.value);
  if (v === 'Sin datos' || v.startsWith('--')) return 'unknown';
  if (s.tone !== undefined) return s.tone;
  return { warning: 'warn', danger: 'alert' }[s.statusClass] || '';
}

/** «Actualizar» in the sensors modal: a fresh read, then the list. */
function refreshSensorsList() {
  return loadLatestTelemetry(currentVin).then(() => filterSensorsList());     // the reading, with the search and category still applied
}

registerTab('sensors', () => filterSensorsList());     // on show, with the search and category already chosen (core/navigation.js)
/** «Ver datos técnicos»: the car's field names and its raw values (widgets audit M11: they were always on view, in blue monospace).
 *  Off by default; remembered on this device. */
function showSensorsTechnical(on) {
  const tab = byId('tabSensors');
  if (tab) tab.classList.toggle('show-technical', !!on);
  try { localStorage.setItem('evbro_sensors_technical', on ? '1' : '0'); } catch (e) { /* not kept: off next time */ }
}
(function restoreSensorsTechnical() {
  let on = false;
  try { on = localStorage.getItem('evbro_sensors_technical') === '1'; } catch (e) { /* storage blocked: off */ }
  const apply = () => { const box = byId('sensorTechToggle'); if (box) box.checked = on; showSensorsTechnical(on); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', apply); else apply();
})();
