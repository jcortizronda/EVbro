/* EVbro — Telemetry rendering (home tab, car status, tyres).
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// Apply telemetry to the interface
function applyTelemetry(data) {
  if (!data) return;
  latestTelemetryData = data;
  if (data.vin && !currentVin) {
    currentVin = data.vin;
  }
  updateVehicleHeaderInfo();
  syncTargetTempFromCar(data);
  syncInsideTemp(data);

  // 1. Circular battery gauge
  const pct = data.battery_level !== undefined && data.battery_level !== null ? Math.round(data.battery_level) : null;
  const pctElem = document.getElementById('batteryPct');
  const circle = document.getElementById('batteryCircleBar');

  if (pct !== null) {
    pctElem.innerText = `${pct}%`;
    const totalLength = 427.25;
    const offset = totalLength - (pct / 100.0) * totalLength;
    circle.style.strokeDashoffset = offset;

    if (pct > 40) {
      circle.style.stroke = "var(--primary)";
    } else if (pct > 20) {
      circle.style.stroke = "var(--accent-amber)";
    } else {
      circle.style.stroke = "var(--accent-red)";
    }
  }

  // 2. Status (badge)
  const badge = document.getElementById('vehicleStatusBadge');
  // hidden until there is a reading: no state is made up. A car added by hand has no connection, so none either: it said
  // «Estacionado» without any data (QA audit of 27-11-2026, B6)
  const manualCar = (typeof currentVehicle === 'function') && (currentVehicle() || {}).is_manual;
  if (badge) badge.hidden = !data.state || !!manualCar;
  const state = (data.state || 'parked').toLowerCase();
  // A car whose manager has no Ebro account connected (or whose session the cloud no longer accepts) gets no new readings: say so
  // instead of showing a stale «Dormido» (api/routes_vehicles.py, `account_state`)
  const vehicle = currentVehicle();
  const accountState = vehicle ? vehicle.account_state : null;
  const unreadable = accountState === 'disconnected' || accountState === 'expired';
  badge.className = `status-badge ${unreadable ? 'asleep' : state}`;
  const stateLabels = {
    'driving': 'En marcha',
    'ready': 'Encendido',
    'charging': 'Cargando',
    'plugged': 'Enchufado',
    'parked': 'Estacionado',
    'asleep': 'Dormido'
  };
  badge.innerText = unreadable ? (accountState === 'expired' ? 'Sesión caducada' : 'Sin cuenta conectada') : (stateLabels[state] || state);
  if (!badge.hidden && !unreadable) announceChange('state', state, t('Estado del coche: {p0}', { p0: t(stateLabels[state] || state) }));

  // Honest freshness of the status
  const freshElem = document.getElementById('freshnessText');
  if (freshElem) {
    // The text comes from the server with a coloured circle in front (level); here it is drawn as a CSS dot, no emoji
    const fresh = data.freshness_text;
    if (unreadable) {
      freshElem.textContent = accountState === 'expired' ? 'La sesión de la cuenta del coche ha caducado: vuelve a conectarla' : 'Sin lecturas nuevas: conecta la cuenta del coche en Ajustes → Cuenta';
      freshElem.dataset.level = 'warn';
    } else {
      freshElem.textContent = fresh ? stripEmoji(fresh) : (data.online_status ? 'En directo' : 'En reposo · Nube');
      const lvl = fresh ? statusLevel(fresh) : 'neutral';
      freshElem.dataset.level = lvl !== 'neutral' ? lvl : (data.online_status ? 'ok' : 'warn');
    }
  }

  // Cable and active charging status bar
  const chargeBar = document.getElementById('chargeActiveBar');
  const chargeKw = document.getElementById('chargePowerKw');
  const chargeCableStatus = document.getElementById('chargeCableStatus');
  const chargeCableIcon = document.getElementById('chargeCableIcon');
  const chargeStateBadge = document.getElementById('chargeStateBadge');
  const chargeVoltCurr = document.getElementById('chargeVoltageCurrent');
  const chargeRemain = document.getElementById('chargeRemainTime');
  if (window.ChargeControl) ChargeControl.syncFastCharging(data);     // fast charging: Iniciar and Parar greyed out (features/charge-control.js)

  // A charge needs the cable: on the road the engine also charges the battery and the car reports it as charging
  const charging = !!data.is_charging && !!data.cable_connected;
  const isPluggedOrCharging = charging || state === 'charging' || data.cable_connected || state === 'plugged';
  if (isPluggedOrCharging) {
    if (chargeBar) chargeBar.style.display = 'flex';
    if (chargeCableStatus) {
      if (data.fast_charging) {
        chargeCableStatus.innerText = "Toma CCS2 DC rápida conectada";
      } else if (data.cable_connected) {
        chargeCableStatus.innerText = "Cable Mennekes (AC) conectado";
      } else {
        chargeCableStatus.innerText = "Cable conectado";
      }
    }
    if (chargeCableIcon) {
      chargeCableIcon.innerHTML = icon(data.fast_charging ? 'bolt' : 'plug', 22);
    }
    if (chargeStateBadge) {
      chargeStateBadge.innerText = data.charge_state_desc || (charging ? "Cargando" : "Enchufado");
      chargeStateBadge.style.color = charging ? "var(--accent-green)" : "var(--primary)";
      chargeStateBadge.style.background = charging ? "rgba(0,230,118,0.18)" : "rgba(0,229,255,0.18)";
    }
    if (chargeKw) {
      chargeKw.innerText = data.charge_power_kw ? `${historyNum(data.charge_power_kw)} kW` : (charging ? "Activa" : `${historyNum(0)} kW`);
    }
    if (chargeVoltCurr) {
      const v = data.battery_voltage ? `${Math.round(data.battery_voltage)} V` : null;
      const a = data.battery_current !== undefined && data.battery_current !== null ? `${data.battery_current} A` : null;
      if (v && a) {
        chargeVoltCurr.innerText = `${v} · ${a}`;
      } else if (v) {
        chargeVoltCurr.innerText = v;
      } else {
        chargeVoltCurr.innerText = "-- V · -- A";
      }
    }
    if (chargeRemain) {
      // the time left (to the battery target, when there is one below 100 %) and, so nobody has to add it up, the clock time
      const min = chargeEndMin(data);
      chargeRemain.innerText = min > 0 ? `${chargeDuration(min)} · ${chargeClock(min)}` : '-- min';
    }

    if (!window._lastChargeRefresh || Date.now() - window._lastChargeRefresh > 20000) {
      window._lastChargeRefresh = Date.now();
      if (typeof loadLatestCharge === 'function') loadLatestCharge(currentVin);
    }
  } else {
    if (chargeBar) chargeBar.style.display = 'none';
  }

  // 3. Ranges and odometers (full PHEV)
  if (data.electric_range_km !== null && data.electric_range_km !== undefined) {
    const el = document.getElementById('electricRange');
    if (el) el.innerText = `${Math.round(data.electric_range_km)}`;
  }
  if (data.fuel_range_km !== null && data.fuel_range_km !== undefined) {
    const el = document.getElementById('fuelRange');
    if (el) el.innerText = `${Math.round(data.fuel_range_km)}`;
  }
  if (data.total_range_km !== null && data.total_range_km !== undefined) {
    const el = document.getElementById('totalRange');
    if (el) el.innerText = `${Math.round(data.total_range_km)} km`;
  }
  if (data.odometer_km !== null && data.odometer_km !== undefined) {
    const el = document.getElementById('odometer');
    if (el) el.innerText = `${fmtNum(Math.round(data.odometer_km), 0)} km`;
  }
  if (data.ev_odometer_km !== null && data.ev_odometer_km !== undefined) {
    const el = document.getElementById('evOdometer');
    if (el) el.innerText = `${fmtNum(Math.round(data.ev_odometer_km), 0)} km`;
  }
  if (data.fuel_level !== null && data.fuel_level !== undefined) {
    const el = document.getElementById('fuelLevelPct');
    if (el) el.innerText = `${Math.round(data.fuel_level)}%`;
  }
  // The speed is only shown while the car moves: «0 km/h» with the car parked says nothing (widgets audit, section 4)
  const speedItem = document.getElementById('speedItem');
  if (speedItem) {
    const kmh = Math.round(Number(data.speed_kmh) || 0);
    speedItem.hidden = kmh < 1;
    if (kmh >= 1) document.getElementById('speed').innerText = `${kmh} km/h`;
  }

  // 4. Body & locks
  updateBodyItem('itemLock', data.is_locked, 'Bloqueado', 'Desbloqueado');   // null = no data
  updateBodyItem('itemEngine', !data.engine_state, 'Apagado', 'Encendido', data.engine_state);
  updateBodyItem('itemCable', data.cable_connected, 'Conectado', 'Desconectado');
  updateBodyItem('itemFastGun', data.fast_charging, 'CCS2 rápida', 'Libre');
  
  const unknown = (v) => v === null || v === undefined;
  const doors = data.doors || {};
  const anyDoorOpen = anyOpen([doors.fl, doors.fr, doors.rl, doors.rr]);
  updateBodyItem('itemDoors', unknown(anyDoorOpen) ? null : !anyDoorOpen, 'Cerradas', 'Abierta', anyDoorOpen);
  updateBodyItem('itemTrunk', unknown(doors.trunk) ? null : !doors.trunk, 'Cerrado', 'Abierto', doors.trunk);
  updateBodyItem('itemHood', unknown(doors.hood) ? null : !doors.hood, 'Cerrado', 'Abierto', doors.hood);

  const windows = data.windows || {};
  const anyWindowOpen = anyOpen([windows.fl, windows.fr, windows.rl, windows.rr]);
  updateBodyItem('itemWindows', unknown(anyWindowOpen) ? null : !anyWindowOpen, 'Cerradas', 'Abierta', anyWindowOpen);
  updateBodyItem('itemSunroof', unknown(windows.sunroof) ? null : !windows.sunroof, 'Cerrado', 'Abierto', windows.sunroof);

  // 5. TPMS (pressure and temperature of the 4 tyres)
  const tpms = data.tyre_pressures || {};
  setTyre('tpmsFL', tpms.fl);
  setTyre('tpmsFR', tpms.fr);
  setTyre('tpmsRL', tpms.rl);
  setTyre('tpmsRR', tpms.rr);

  const tpmsTemps = data.tyre_temps || {};
  setTyreTemp('tpmsTempFL', tpmsTemps.fl);
  setTyreTemp('tpmsTempFR', tpmsTemps.fr);
  setTyreTemp('tpmsTempRL', tpmsTemps.rl);
  setTyreTemp('tpmsTempRR', tpmsTemps.rr);
  // the tyres cool down with the car asleep: their card says how old its figures are
  setReadingAge('tpmsAge', Object.values(tpmsTemps).some((v) => v !== null && v !== undefined) ? data : null);

  // 6. Map
  if (data.latitude && data.longitude) {
    updateMapPosition(data.latitude, data.longitude, data.address, data);
  }
  syncLocateHint(data);

  // 7. Sync the native-style mobile UI (Inicio, Energía, Clima)
  const batteryPctPill = document.getElementById('batteryPctPill');
  const batteryTrackFill = document.getElementById('batteryTrackFill');
  const energyBatteryPct = document.getElementById('energyBatteryPct');
  const energyProgressBar = document.getElementById('energyProgressBar');
  if (pct !== null) {
    if (batteryPctPill) batteryPctPill.innerText = `${pct}%`;
    if (batteryTrackFill) batteryTrackFill.style.width = `${Math.min(100, Math.max(0, pct))}%`;
    if (energyBatteryPct) energyBatteryPct.innerText = `${pct}`;
    if (energyProgressBar) energyProgressBar.style.width = `${Math.min(100, Math.max(0, pct))}%`;
  }

  const fuelPctPill = document.getElementById('fuelPctPill');
  const fuelTrackFill = document.getElementById('fuelTrackFill');
  if (data.fuel_level !== null && data.fuel_level !== undefined) {
    const fPct = Math.round(data.fuel_level);
    if (fuelPctPill) fuelPctPill.innerText = `${fPct}%`;
    if (fuelTrackFill) fuelTrackFill.style.width = `${Math.min(100, Math.max(0, fPct))}%`;
  }

  // Home tab access tiles (lock, boot, windows, sunroof): home.js, with their icon by state
  if (typeof renderHome === 'function') renderHome(data);
  if (typeof renderCarFigure === 'function') renderCarFigure(data);

  // Energía KPIs
  renderChargeRemaining(data);
  const energyPower = document.getElementById('energyPowerKw');
  if (energyPower) {
    energyPower.innerText = data.charge_power_kw ? `${historyNum(data.charge_power_kw)} kW` : (charging ? 'Activa' : `${historyNum(0)} kW`);
  }
  refreshEvConsumptionKpi();
  const energyHeroBadge = document.getElementById('chargeHeroStateBadge');
  if (energyHeroBadge) {
    energyHeroBadge.innerText = charging ? "Cargando" : (data.cable_connected ? "Conectado" : "Desconectado");
    const tone = charging ? ['rgba(48,209,88,0.18)', 'var(--accent-green)']
      : (data.cable_connected ? ['rgba(41,151,255,0.18)', 'var(--primary)'] : ['rgba(128,128,128,0.18)', 'var(--text-secondary)']);
    energyHeroBadge.style.background = tone[0];
    energyHeroBadge.style.color = tone[1];
  }

  if (typeof renderComfort === 'function') renderComfort();
  if (window.CarTimers) CarTimers.onReading(data);       // «Aparcado sobre las…» / «Cargando desde las…» (features/car-timers.js)
}

/** «2 h 10 min», «45 min». */
function chargeDuration(min) {
  const m = Math.max(0, Math.round(min));
  if (m < 60) return `${m} min`;
  return m % 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${Math.floor(m / 60)} h`;
}

/** The clock time `min` minutes from now («18:45»), «mañana 06:10» when it is past midnight. */
function chargeClock(min) {
  const end = new Date(Date.now() + Math.round(min) * 60000);
  const hhmm = end.toLocaleTimeString((window.I18n && I18n.locale) || 'es-ES', { hour: '2-digit', minute: '2-digit' });
  const days = Math.round((new Date(end).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000);
  return days === 0 ? hhmm : days === 1 ? t('mañana {p0}', {p0: hhmm}) : end.toLocaleString((window.I18n && I18n.locale) || 'es-ES', { weekday: 'short', hour: '2-digit', minute: '2-digit' });
}

/** «hasta las 18:45», «hasta las 02:50 de mañana» («hasta las mañana 02:50» read badly: the owner, 13-12-2026), «hasta el mié, 02:50». */
function chargeUntil(min) {
  const end = new Date(Date.now() + Math.round(min) * 60000);
  const locale = (window.I18n && I18n.locale) || 'es-ES';
  const hhmm = end.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' });
  const days = Math.round((new Date(end).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000);
  if (days === 0) return t('hasta las {p0}', {p0: hhmm});
  if (days === 1) return t('hasta las {p0} de mañana', {p0: hhmm});
  return t('hasta el {p0}', {p0: end.toLocaleString(locale, { weekday: 'short', hour: '2-digit', minute: '2-digit' })});
}

/** The one line of the Carga page about how long the charge has left. With a battery target below 100 % in EVbro it is the time
 *  to THAT target («Tiempo restante al objetivo (80 %): ≈ 1 h 10 min, hasta las 23:40»): the time to a full charge is not what
 *  the user is waiting for, and the two lines together, with «(a la potencia de ahora)», were noise (the owner, 13-12-2026).
 *  Without a target, or when it cannot be worked out (no power reading), the car's own time to 100 %. The time to the target is
 *  an ESTIMATE, hence «≈»: the points left at the present power and the sheet's capacity, never more than the car's time to
 *  full (sharing the car's time out in proportion counted the slow end of the charge into the target: calculations audit A26).
 *  Drawn on every reading and as the target slider moves (charge-control.js): the target is EVbro's, so it does not wait for
 *  the car. */
function renderChargeRemaining(data = latestTelemetryData) {
  const line = document.getElementById('energyRemainLine');
  if (!line) return;
  const charging = !!(data && data.is_charging && data.cable_connected);
  const eta = charging ? chargeTargetEta(data) : null;
  const toFull = charging ? Number(data.remaining_charge_time_min) : 0;
  line.hidden = !(eta || toFull > 0);
  if (line.hidden) return;
  document.getElementById('energyRemainLabel').innerText = eta ? t('Tiempo restante al objetivo ({p0} %):', {p0: eta.target}) : t('Tiempo restante a carga completa:');
  document.getElementById('energyRemainTime').innerText = eta ? `≈ ${chargeDuration(eta.min)}, ${chargeUntil(eta.min)}` : `${chargeDuration(toFull)}, ${chargeUntil(toFull)}`;
}

/** Minutes the charge has left: to the battery target when there is one below 100 % and it can be worked out, else what the car
 *  says to 100 %. The home figure's hose and the charge line use it. */
function chargeEndMin(data) {
  const eta = data && data.is_charging && data.cable_connected ? chargeTargetEta(data) : null;
  return eta ? eta.min : Number(data && data.remaining_charge_time_min);
}

function chargeTargetEta(data) {
  // the one being chosen on the slider, else the one stored in EVbro; not known yet (the app opened on Inicio): read it, and the
  // figure is drawn when it arrives (charge-control.js)
  if (!window.ChargeControl) return null;
  const target = ChargeControl.target;
  if (target === null) { ChargeControl.ensureTarget(); return null; }
  const soc = Number(data.battery_level);
  if (!target || target >= 100 || !(soc >= 0) || soc >= target) return null;
  const v = currentVehicle();
  const kw = Number(data.charge_power_kw), kwh = Number(v && v.battery_capacity_kwh);
  if (!(kw > 0.3 && kwh > 0)) return null;
  const toFull = Number(data.remaining_charge_time_min);
  const min = ((target - soc) / 100) * kwh / kw * 60;
  return { target, min: toFull > 0 ? Math.min(min, toFull) : min };
}

/** Text of an open/closed state; with `null`/`undefined` (the car has not reported yet) it does NOT guess. */
/** «Consumo EV · 30 días» of the Energía tab: kWh/100 km of the last 30 days of drives (GET …/stats?period=30d, `totals.kwh_per_100km`:
 * the rules of services/fuel_consumption.py, «≈ » below 10 battery points, none below 5). Fetched at most every 10 minutes per car;
 * it is history, not live telemetry. */
let _evKpi = { vin: null, at: 0 };
async function refreshEvConsumptionKpi() {
  const box = document.getElementById('energyEvConsumption');
  // only while Carga is on screen (switchTab calls it there): it is the most expensive read of the start-up, for a figure of
  // that page, and every reading asked for it whatever page was shown (performance audit of 27-11-2026, A3)
  if (!box || !currentVin || featureOff('stats') || window.currentTabName !== 'charges') return;
  const stale = _evKpi.vin !== currentVin || Date.now() - _evKpi.at > 10 * 60 * 1000;
  if (!stale) return;
  _evKpi = { vin: currentVin, at: Date.now() };
  try {
    const vin = currentVin;
    const tot = (await apiJson('GET', `/api/vehicles/${vin}/stats?period=30d`)).totals || {};
    const v = tot.kwh_per_100km;
    if (vin !== currentVin) return;                  // the answer about a car that is no longer the one on screen is dropped (two cars, QA of 30-11-2026)
    box.innerText = v === null || v === undefined ? t('Sin datos') : `${tot.kwh_per_100km_approx ? '≈ ' : ''}${fmtNum(v, 1)} kWh/100 km`;
  } catch (e) {
    _evKpi.at = 0;                                   // try again on the next telemetry
  }
}

function openClosedText(value, openText, closedText) {
  return value === null || value === undefined ? 'Sin datos' : (value ? openText : closedText);
}

/** Is any open? `null` if none of the values is known. */
function anyOpen(values) {
  return values.every((v) => v === null || v === undefined) ? null : values.some(Boolean);
}

function updateBodyItem(id, isOk, okText, warnText, hasWarning = false) {
  const el = document.getElementById(id);
  if (!el) return;
  if (isOk === null || isOk === undefined) {
    el.className = 'body-item';
    el.title = 'Sin datos';
  } else if (isOk && !hasWarning) {
    el.className = 'body-item active';
    el.title = okText;
  } else {
    el.className = 'body-item warning';
    el.title = warnText;
  }
}

function setTyre(presId, val) {
  const pElem = document.getElementById(presId);
  if (pElem && val !== null && val !== undefined) {
    const num = Number(val);
    const bar = num > 50 ? historyNum(num / 100.0, 2) : historyNum(num, 2);
    pElem.innerText = `${bar} bar`;
  }
}

function setTyreTemp(tempId, tempC) {
  const tElem = document.getElementById(tempId);
  if (tElem) {
    if (tempC !== null && tempC !== undefined) {
      tElem.innerText = `${Math.round(tempC)} °C`;
    } else {
      tElem.innerText = `-- °C`;
    }
  }
}

// Climate control and native controls
/** The climate card starts at the temperature set in the car. Only a NEW value from the car replaces it, so a temperature the user
 *  has just chosen is not overwritten by the next reading. */
function syncTargetTempFromCar(data) {
  const temp = Number(data.target_temp_left || data.target_temp);
  if (!Number.isFinite(temp) || temp < 16 || temp > 30 || temp === lastCarTargetTemp) return;
  lastCarTargetTemp = temp;
  // The car works in whole degrees (the owner, 05-12-2026): a 23.5 asked for before reads back as 23.5 but the car keeps 23
  currentTargetTemp = Math.floor(temp);
  syncClimateUI();
}

/** The setpoint in whole degrees, as the car takes it. The slider went in half degrees and the dial rounded them, so two steps read
 *  «23» and two «24», and leaving it on «24» sent 23.5, which the car keeps as 23 (the owner, 05-12-2026). */
function setpointText(value) {
  return `${Math.round(value)} °C`;
}

/** The cabin temperature under the setpoint (Confort), only on a car that sends it: some models never do (the S900), and a reading
 *  without it hides the line rather than showing «--». */
function syncInsideTemp(data) {
  const row = document.getElementById('climateInside');
  if (!row) return;
  const raw = data ? data.inside_temp : null;
  const value = Number(raw);
  const show = raw !== null && raw !== undefined && raw !== '' && Number.isFinite(value) && carReports('inCarTemperature');
  row.hidden = !show;
  if (show) byId('climateInsideTemp').innerText = `${fmtNum(value, 1)} °C`;
  setReadingAge('climateInsideAge', show ? data : null, ' · ');
}

/** From how old a reading of a car that is not connected carries its age: the server's FROZEN_OFFLINE (services/poller.py). */
const OLD_READING_S = 10 * 60;

/** «hace 13 h» for a reading the cloud is repeating, or '' for a fresh one. A car asleep sends nothing: the cloud keeps giving
 *  back the last thing it said, so a car parked at 23 °C in the evening still read «23 °C» the next morning at 5 °C outside (a
 *  user, December 2026). `raw_data.time` is the car's own clock: it follows the time while the car is connected and stops when
 *  it sleeps. A temperature is the one figure that is wrong by then, so it is the one that says how old it is. */
function oldReadingText(data) {
  if (!data || data.online_status) return '';
  const ms = Number((data.raw_data || {}).time);
  if (!Number.isFinite(ms) || ms <= 0) return '';
  const ageS = (Date.now() - ms) / 1000;
  return ageS >= OLD_READING_S ? gpsAgeText(ageS) : '';
}

/** Writes the age of the reading (or hides it) in the element `id`, after `lead`. */
function setReadingAge(id, data, lead = '') {
  const el = document.getElementById(id);
  if (!el) return;
  const age = oldReadingText(data);
  el.hidden = !age;
  el.textContent = age ? lead + age : '';
}

function setDialTemp() {
  const dial = document.getElementById('climateDialTemp');
  if (dial) dial.innerText = setpointText(currentTargetTemp);
}

// onClimateSliderChange, toggleClimatePower and the presets live in features/comfort.js
function syncClimateUI() {
  const display = document.getElementById('targetTempDisplay');
  if (display) display.innerText = setpointText(currentTargetTemp);
  setDialTemp();
  const slider = document.getElementById('climateSlider');
  if (slider) slider.value = currentTargetTemp;
}

function onClimateSliderInput(val) {
  currentTargetTemp = Math.round(parseFloat(val));
  setDialTemp();
  const display = document.getElementById('targetTempDisplay');
  if (display) display.innerText = setpointText(currentTargetTemp);
}
