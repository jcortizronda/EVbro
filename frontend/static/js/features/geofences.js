/* EVbro — Geofences: map, list, create/edit and charging tariffs.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let geofencesOverviewMapInstance = null;

let geofencesOverviewLayer = null;

let geofenceModalMapInstance = null;

let geofenceModalMarker = null;

let geofenceModalCircle = null;

// Initialise the geofence overview map (Geocercas tab)
function initGeofencesOverviewMap() {
  const container = document.getElementById('geofencesOverviewMap');
  if (!container || geofencesOverviewMapInstance) return;

  geofencesOverviewMapInstance = L.map('geofencesOverviewMap', {
    zoomControl: true,
    attributionControl: false
  }).setView([40.4168, -3.7038], 13);

  createStandardTileLayer().addTo(geofencesOverviewMapInstance);
  addMapCredit(geofencesOverviewMapInstance);

  geofencesOverviewLayer = L.layerGroup().addTo(geofencesOverviewMapInstance);

  // Clicking anywhere on the overview map opens the modal to create a geofence there
  geofencesOverviewMapInstance.on('click', (e) => {
    openCreateGeofenceModal(e.latlng.lat, e.latlng.lng);
  });
}

// Update markers and circular zones on the geofence overview map
function updateGeofencesOverviewMap() {
  const container = document.getElementById('geofencesOverviewMap');
  if (!container) return;
  if (!geofencesOverviewMapInstance) {
    initGeofencesOverviewMap();
  }

  if (geofencesOverviewLayer) {
    geofencesOverviewLayer.clearLayers();
  }

  const bounds = [];

  // 1. Draw each geofence
  (cachedGeofencesList || []).forEach(gf => {
    const isCharging = gf.is_charging_spot !== false;
    const color = isCharging ? themeAccent() : themeColor('--accent-violet');   // a token, not a fixed purple (widgets audit M10)
    const latLng = [gf.latitude, gf.longitude];
    bounds.push(latLng);

    // Coverage circle
    const circle = L.circle(latLng, {
      radius: gf.radius_meters || 100,
      color: color,
      fillColor: color,
      fillOpacity: 0.18,
      weight: 2
    }).addTo(geofencesOverviewLayer);

    // Centre marker with a descriptive icon
    const iconHtml = icon(isCharging ? 'bolt' : 'pin', 14);
    const pin = L.divIcon({
      className: 'custom-geofence-pin',
      html: `<div class="gf-pin-dot" data-css="background:${color}; box-shadow:0 0 10px ${color}">${iconHtml}</div>`,
      iconSize: [26, 26],
      iconAnchor: [13, 13]
    });

    // named after the geofence: Leaflet makes the pin a focusable button that opens its popup (accessibility audit M2a)
    const marker = L.marker(latLng, { icon: pin, title: gf.name || '' }).addTo(geofencesOverviewLayer);
    applyDataStyles(marker.getElement());

    // popup in the theme's colours and with the app's button (widgets audit M10: it was a fixed cyan button)
    let popupContent = `
      <div class="map-popup">
        <div class="map-popup-title">${escapeHtml(gf.name)}</div>
        <div class="map-popup-sub">${escapeHtml(t('Radio:'))} <b>${fmtNum(gf.radius_meters, 0)} m</b>${isCharging ? ' · ' + escapeHtml(t('Punto de carga')) : ''}</div>
        <button class="btn-primary btn-sm" type="button" data-on-click="openEditGeofenceModal(${gf.id})">${escapeHtml(t('Editar geocerca'))}</button>
      </div>
    `;
    marker.bindPopup(popupContent);
    circle.bindPopup(popupContent);
  });

  // 2. Draw the car's current position on the map if available
  if (latestTelemetryData && latestTelemetryData.latitude && latestTelemetryData.longitude) {
    const carPos = [latestTelemetryData.latitude, latestTelemetryData.longitude];
    bounds.push(carPos);
    const carIcon = L.divIcon({
      className: 'custom-car-overview-pin',
      html: `<span class="map-dot is-car">${icon('car', 12)}</span>`,     // the car is the accent on every map (widgets audit M10)
      iconSize: [26, 26],
      iconAnchor: [13, 13]
    });
    L.marker(carPos, { icon: carIcon, title: t('Tu coche') })
      .bindPopup(`<b>${escapeHtml(document.getElementById('vehicleName').innerText || t('Tu coche'))}</b><br>${escapeHtml(t('Ubicación actual'))}`)
      .addTo(geofencesOverviewLayer);
  }

  if (bounds.length > 0 && geofencesOverviewMapInstance) {
    if (bounds.length === 1) {
      geofencesOverviewMapInstance.setView(bounds[0], 15);
    } else {
      geofencesOverviewMapInstance.fitBounds(bounds, { padding: [35, 35], maxZoom: 16 });
    }
  }

  setTimeout(() => {
    if (geofencesOverviewMapInstance) geofencesOverviewMapInstance.invalidateSize();
  }, 200);
}

// Centre and zoom on a geofence when "Ver" is tapped in the table or card
function zoomToGeofenceOnOverviewMap(id) {
  const gf = (cachedGeofencesList || []).find(item => item.id == id);
  if (!gf) return;
  const mapEl = document.getElementById('geofencesOverviewMap');
  if (mapEl) {
    mapEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
  if (geofencesOverviewMapInstance) {
    geofencesOverviewMapInstance.flyTo([gf.latitude, gf.longitude], 16, { duration: 1.2 });
  }
}


// Load and show the geofence list as touch cards (fully responsive, no sideways scroll)
/** Tariff of a charging spot in one short phrase («0,150 €/kWh», «2.0TD», «PVPC», «Gratis»); empty for a plain location. */
function geofenceTariffText(gf) {
  if (gf.is_charging_spot !== true) return '';
  const mode = (gf.cost_mode || 'fixed').toLowerCase();
  const eur = (v, d) => `${historyNum(v ?? d, 3)} €/kWh`;
  if (mode === 'free') return 'Carga gratis';
  if (mode === 'time_of_use') return `2.0TD ${eur(gf.cost_valle, 0.08)} / ${eur(gf.cost_llano, 0.14)} / ${eur(gf.cost_punta, 0.22)}`;
  if (mode === 'pvpc') return `PVPC ${gf.pvpc_zone || 'Península'}${gf.cost_margin ? ` +${eur(gf.cost_margin, 0)}` : ''}`;
  // a fixed price of 0 is free: «Carga gratis», not «0,000 €/kWh» (widgets audit M11)
  return Number(gf.cost_per_kwh ?? 0.15) === 0 ? 'Carga gratis' : eur(gf.cost_per_kwh, 0.15);
}

/** Which alerts this geofence sends: «Avisa al entrar y al salir», «Avisa al entrar», «Avisa al salir» or «Sin avisos». */
function geofenceAlertsText(gf) {
  const enter = gf.notify_enter !== false;
  const exit = gf.notify_exit !== false;
  if (enter && exit) return 'Avisa al entrar y al salir';
  if (enter) return 'Avisa al entrar';
  if (exit) return 'Avisa al salir';
  return 'Sin avisos';
}

/** The second line of a geofence card: alerts and, for charging spots, the tariff (replaces the old «Info» modal). */
function geofenceMetaHtml(gf) {
  const alerts = geofenceAlertsText(gf);
  const silent = alerts === 'Sin avisos';
  const tariff = geofenceTariffText(gf);
  return `<span class="gf-meta-alerts${silent ? ' is-silent' : ''}">${escapeHtml(alerts)}</span>${tariff ? `<span class="gf-meta-tariff">${escapeHtml(tariff)}</span>` : ''}`;
}

async function loadGeofences() {
  const container = document.getElementById('geofencesCardsContainer');
  if (!container) return;

  if (container) {
    container.innerHTML = '<div class="u-text-align-center_padding-2rem_color-var-text-muted"><span class="spin"></span> Cargando geocercas…</div>';
  }

  const isNewest = takeTurn('geofences');            // a save or a delete loads again: only the newest answer paints
  try {
    const geofences = await apiJson('GET', '/api/geofences');
    if (!isNewest()) return;
    cachedGeofencesList = geofences || [];

    // Update the geofence overview map
    updateGeofencesOverviewMap();

    if (!geofences || geofences.length === 0) {
      const emptyMsg = 'Todavía no hay geocercas. Toca el mapa o «+ Nueva geocerca» para añadir una.';
      if (container) {
        container.innerHTML = `<div class="u-text-align-center_color-var-text-muted_padding-2rem_font-size-var-fs-lg">${emptyMsg}</div>`;
      }
      return;
    }

    if (container) {
      container.innerHTML = '';
      geofences.forEach(gf => {
        const isCharging = gf.is_charging_spot === true;
        const purposeBadge = isCharging
          ? `<span class="geofence-card-badge charging">${escapeHtml(t('Punto de carga'))}</span>`
          : '';

        const card = document.createElement('div');
        card.className = 'geofence-card-item';
        card.innerHTML = `
          <div class="geofence-card-top">
            <div class="geofence-card-info">
              <div class="geofence-card-name">${escapeHtml(gf.name)}</div>
              <div class="geofence-card-coords">
                <span>${escapeHtml(t('Radio:'))} <strong class="u-color-var-text-primary">${fmtNum(gf.radius_meters, 0)} m</strong></span>
              </div>
              <div class="geofence-card-meta">${geofenceMetaHtml(gf)}</div>
            </div>
            ${purposeBadge}
          </div>
          <div class="geofence-card-actions">
            <!-- the common buttons, as «Ver trazado / Editar» of a trip (widgets audit, f): they had a look of their own -->
            <button type="button" class="btn-secondary btn-sm" data-on-click="zoomToGeofenceOnOverviewMap(${gf.id})" title="Ver en el mapa">Ver</button>
            <button type="button" class="btn-secondary btn-sm" data-on-click="openEditGeofenceModal(${gf.id})" title="Editar geocerca">Editar</button>
            <button type="button" class="btn-secondary btn-sm is-danger" data-on-click="deleteGeofence(${gf.id})" aria-label="Borrar geocerca">Borrar</button>
          </div>
        `;
        container.appendChild(card);
      });
    }
  } catch (err) {
    if (!isNewest()) return;
    if (container) container.innerHTML = `<div class="u-color-var-accent-red_text-align-center_padding-1p5rem">${t('No se pudieron cargar las geocercas: {p0}', {p0: escapeHtml(readableError(err))})}</div>`;
  }
}

// Set up the interactive map inside the geofence modal
function setupGeofenceModalMap(initialLat, initialLon, radius = 100) {
  const container = document.getElementById('geofenceModalMap');
  if (!container) return;

  // Without valid coordinates, use the car's or fall back to Madrid
  let lat = parseFloat(initialLat);
  let lon = parseFloat(initialLon);
  if (isNaN(lat) || isNaN(lon)) {
    if (latestTelemetryData && !isNaN(parseFloat(latestTelemetryData.latitude)) && !isNaN(parseFloat(latestTelemetryData.longitude))) {
      lat = parseFloat(latestTelemetryData.latitude);
      lon = parseFloat(latestTelemetryData.longitude);
    } else {
      lat = 40.4168;
      lon = -3.7038;
    }
  }

  // Initialise Leaflet in the modal if it does not exist
  if (!geofenceModalMapInstance) {
    geofenceModalMapInstance = L.map('geofenceModalMap', {
      zoomControl: true,
      attributionControl: false
    }).setView([lat, lon], 16);

    createStandardTileLayer().addTo(geofenceModalMapInstance);
    addMapCredit(geofenceModalMapInstance);

    // Clicking the map moves the marker and the circle
    geofenceModalMapInstance.on('click', (e) => {
      setGeofencePosition(e.latlng.lat, e.latlng.lng);
    });
  } else {
    geofenceModalMapInstance.setView([lat, lon], 16);
  }

  // Draggable interactive pin
  const pinIcon = L.divIcon({
    className: 'geofence-pin-marker',
    html: '<span class="map-dot is-drag">' + icon('pin', 16) + '</span>',     // the accent, not a fixed cyan (widgets audit M10)
    iconSize: [32, 32],
    iconAnchor: [16, 16]
  });

  if (!geofenceModalMarker) {
    // moved with the finger or the mouse; with the keyboard the address search places it, so it is not a stop (accessibility audit M2a)
    geofenceModalMarker = L.marker([lat, lon], {
      icon: pinIcon,
      draggable: true,
      keyboard: false,
      title: t('Centro de la geocerca')
    }).addTo(geofenceModalMapInstance);

    geofenceModalMarker.on('dragend', (e) => {
      const pos = e.target.getLatLng();
      setGeofencePosition(pos.lat, pos.lng);
    });
  } else {
    geofenceModalMarker.setLatLng([lat, lon]);
  }

  // Visual radius circle
  if (!geofenceModalCircle) {
    geofenceModalCircle = L.circle([lat, lon], {
      radius: radius,
      color: themeAccent(),
      fillColor: themeAccent(),
      fillOpacity: 0.22,
      weight: 2
    }).addTo(geofenceModalMapInstance);
  } else {
    geofenceModalCircle.setLatLng([lat, lon]);
    geofenceModalCircle.setRadius(radius);
  }

  // Update the field values and the slider
  document.getElementById('gfRadius').value = radius;
  document.getElementById('gfRadiusSlider').value = radius;
  document.getElementById('gfRadiusDisplay').innerText = radius;
  // A new geofence looks its starting point up (the address suggests its name). One being edited has its name and has not
  // moved: opening it asked the geocoder for nothing new, and each lookup counts against the account's share
  setGeofencePosition(lat, lon, !document.getElementById('gfId').value);

  // Make sure it renders correctly when the modal opens
  setTimeout(() => {
    if (geofenceModalMapInstance) {
      geofenceModalMapInstance.invalidateSize();
      geofenceModalMapInstance.setView([lat, lon], 16);
    }
  }, 200);
}

// Set the selected position on the map and geocode the address. `updateAddress` false: only the position (no lookup; the pill
// keeps its hint and shows the coordinates). The parameter was there but ignored until 01-12-2026.
async function setGeofencePosition(lat, lon, updateAddress = true) {
  document.getElementById('gfLat').value = lat;
  document.getElementById('gfLon').value = lon;

  if (geofenceModalMarker) geofenceModalMarker.setLatLng([lat, lon]);
  if (geofenceModalCircle) geofenceModalCircle.setLatLng([lat, lon]);

  const coordsBadge = document.getElementById('gfCoordsBadge');
  if (coordsBadge) {
    coordsBadge.innerText = `${lat.toFixed(4)}°, ${lon.toFixed(4)}°`;
  }

  const addrText = document.getElementById('gfAddressText');
  if (!updateAddress) {
    if (addrText) addrText.innerText = t('Toca el mapa para ubicar');
    return;
  }
  if (addrText) {
    addrText.innerText = 'Consultando dirección…';
  }

  try {
    const res = await fetch(`/api/geofences/reverse?lat=${lat}&lon=${lon}`);
    if (res.ok) {
      const data = await res.json();
      const addr = data.address || `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
      if (addrText) addrText.innerText = `${addr}`;
      
      // If the name is empty, suggest the street/area automatically
      const nameInput = document.getElementById('gfName');
      if (nameInput && nameInput.value.trim() === '') {
        nameInput.value = addr.split(',')[0].trim();
      }
    } else {
      // refused (too many lookups in a row, 429) or failed: the coordinates, not «Consultando dirección…» for ever
      if (addrText) addrText.innerText = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
      // the server says how long to wait: shown in the window (the pin has moved all the same)
      if (res.status === 429) showToast(apiErrorText(res, await res.json().catch(() => ({}))), 'warning', 6000);
    }
  } catch (e) {
    if (addrText) addrText.innerText = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
  }
}

// Change of the interactive radius slider
function onGeofenceRadiusSlider(val) {
  const r = parseInt(val) || 100;
  document.getElementById('gfRadius').value = r;
  document.getElementById('gfRadiusDisplay').innerText = r;
  if (geofenceModalCircle) {
    geofenceModalCircle.setRadius(r);
  }
}

// Address search in the modal to position the map
async function searchGeofenceLocation() {
  const input = document.getElementById('gfAddressSearchInput');
  const resultsDropdown = document.getElementById('gfSearchResultsList');
  if (!input || !resultsDropdown) return;

  const q = input.value.trim();
  if (q.length < 2) return;

  resultsDropdown.innerHTML = '<div class="u-padding-0p6rem_color-var-text-muted_font-size-var-fs-md">Buscando en mapa…</div>';
  resultsDropdown.style.display = 'block';

  try {
    const res = await fetch(`/api/geofences/search-address?q=${encodeURIComponent(q)}`);
    if (res.ok) {
      const results = await res.json();
      if (!results || results.length === 0) {
        resultsDropdown.innerHTML = '<div class="u-padding-0p6rem_color-var-text-muted_font-size-var-fs-md">No se encontraron resultados</div>';
        return;
      }

      resultsDropdown.innerHTML = '';
      results.forEach(it => {
        const item = document.createElement('div');
        item.className = 'geofence-search-item';
        item.innerHTML = `${icon('pin', 15)} <span>${escapeHtml(it.name)}</span>`;      // text from OpenStreetMap: never trusted as HTML
        item.onclick = () => {
          resultsDropdown.style.display = 'none';
          input.value = it.name.split(',')[0];
          setGeofencePosition(it.lat, it.lon);
          if (geofenceModalMapInstance) {
            geofenceModalMapInstance.flyTo([it.lat, it.lon], 17, { duration: 1.2 });
          }
        };
        resultsDropdown.appendChild(item);
      });
    } else if (res.status === 429) {
      // too many lookups: the server's own text, which says how long to wait
      const wait = apiErrorText(res, await res.json().catch(() => ({})));
      resultsDropdown.innerHTML = `<div class="u-padding-0p6rem_color-var-accent-red_font-size-var-fs-md">${escapeHtml(wait)}</div>`;
    } else {
      // A refused search (the map service down, too many searches) left «Buscando en mapa…» for ever (exploratory QA, 29-11-2026)
      resultsDropdown.innerHTML = '<div class="u-padding-0p6rem_color-var-accent-red_font-size-var-fs-md">No se pudo buscar la dirección. Prueba en un momento o toca el mapa.</div>';
    }
  } catch (err) {
    resultsDropdown.innerHTML = '<div class="u-padding-0p6rem_color-var-accent-red_font-size-var-fs-md">No se pudo buscar</div>';
  }
}

// Centre the geofence on the car
async function centerGeofenceOnCar() {
  let lat = latestTelemetryData ? latestTelemetryData.latitude : null;
  let lon = latestTelemetryData ? latestTelemetryData.longitude : null;

  if (!lat || !lon) {
    if (currentVin) {
      try {
        const res = await fetch(`/api/vehicles/${currentVin}/latest`);
        if (res.ok) {
          const d = await res.json();
          latestTelemetryData = d;
          lat = d.latitude;
          lon = d.longitude;
        }
      } catch (e) {}
    }
  }

  if (lat && lon) {
    setGeofencePosition(lat, lon);
    if (geofenceModalMapInstance) {
      geofenceModalMapInstance.flyTo([lat, lon], 16);
    }
  } else {
    showToast('No hay posición GPS registrada del coche.', 'warning');
  }
}

// Centre the geofence on my GPS location (browser)
function centerGeofenceOnUserLocation() {
  if (!navigator.geolocation) {
    showToast('Tu navegador no soporta geolocalización.', 'warning');
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      const lat = pos.coords.latitude;
      const lon = pos.coords.longitude;
      setGeofencePosition(lat, lon);
      if (geofenceModalMapInstance) {
        geofenceModalMapInstance.flyTo([lat, lon], 16);
      }
    },
    (err) => {
      showToast(t('No se pudo obtener tu ubicación GPS: {p0}', {p0: err.message}), 'error', 5000);
    },
    { enableHighAccuracy: true, timeout: 8000 }
  );
}

// Open the modal to create a new geofence
function openCreateGeofenceModal(customLat = null, customLon = null) {
  const setVal = (id, val) => { const el = document.getElementById(id); if (el) el.value = val; };
  const setCheck = (id, val) => { const el = document.getElementById(id); if (el) el.checked = val; };

  const titleEl = document.getElementById('geofenceModalTitle');
  if (titleEl) titleEl.innerText = 'Nueva geocerca';

  setVal('gfId', '');
  setVal('gfName', '');
  setVal('gfAddressSearchInput', '');
  const searchDrop = document.getElementById('gfSearchResultsList');
  if (searchDrop) searchDrop.style.display = 'none';

  setCheck('gfNotifyEnter', true);
  setCheck('gfNotifyExit', true);
  setCheck('gfIsCharging', false);

  setVal('gfCostMode', 'fixed');
  setVal('gfCostPerKwh', '0.150');
  setVal('gfCostValle', '0.080');
  setVal('gfCostLlano', '0.140');
  setVal('gfCostPunta', '0.220');
  setVal('gfPvpcZone', 'Peninsula');
  setVal('gfCostMargin', '0.000');
  setVal('gfCostFallback', '0.150');

  toggleGeofenceChargingOptions();
  onGeofenceCostModeChange();

  // Initial position: if the overview map was clicked, use those coordinates; otherwise the car's or Madrid
  let lat = customLat;
  let lon = customLon;
  if (!lat || !lon) {
    if (latestTelemetryData && latestTelemetryData.latitude && latestTelemetryData.longitude) {
      lat = latestTelemetryData.latitude;
      lon = latestTelemetryData.longitude;
    } else {
      lat = 40.4168;
      lon = -3.7038;
    }
  }

  const modal = document.getElementById('geofenceModal');
  if (modal) modal.classList.add('open');
  setupGeofenceModalMap(lat, lon, 100);
}

// Open the modal to edit an existing geofence
async function openEditGeofenceModal(id) {
  let gf = (cachedGeofencesList || []).find(item => String(item.id) === String(id));
  if (!gf) {
    try {
      gf = await apiJson('GET', `/api/geofences/${id}`);
    } catch (e) {
      console.warn("Could not fetch the geofence from the API:", e);
    }
  }
  if (!gf) {
    showToast('Geocerca no encontrada.', 'error');
    return;
  }

  const setVal = (id, val) => { const el = document.getElementById(id); if (el) el.value = val; };
  const setCheck = (id, val) => { const el = document.getElementById(id); if (el) el.checked = val; };

  const titleEl = document.getElementById('geofenceModalTitle');
  if (titleEl) titleEl.innerText = 'Editar geocerca';

  setVal('gfId', gf.id);
  setVal('gfName', gf.name || '');
  setVal('gfAddressSearchInput', '');
  const searchDrop = document.getElementById('gfSearchResultsList');
  if (searchDrop) searchDrop.style.display = 'none';

  setCheck('gfNotifyEnter', gf.notify_enter !== false);
  setCheck('gfNotifyExit', gf.notify_exit !== false);
  setCheck('gfIsCharging', gf.is_charging_spot === true);

  setVal('gfCostMode', gf.cost_mode || 'fixed');
  setVal('gfCostPerKwh', (gf.cost_per_kwh !== undefined && gf.cost_per_kwh !== null) ? gf.cost_per_kwh : '0.150');
  setVal('gfCostValle', (gf.cost_valle !== undefined && gf.cost_valle !== null) ? gf.cost_valle : '0.080');
  setVal('gfCostLlano', (gf.cost_llano !== undefined && gf.cost_llano !== null) ? gf.cost_llano : '0.140');
  setVal('gfCostPunta', (gf.cost_punta !== undefined && gf.cost_punta !== null) ? gf.cost_punta : '0.220');
  setVal('gfPvpcZone', gf.pvpc_zone || 'Peninsula');
  setVal('gfCostMargin', (gf.cost_margin !== undefined && gf.cost_margin !== null) ? gf.cost_margin : '0.000');
  setVal('gfCostFallback', (gf.cost_fallback !== undefined && gf.cost_fallback !== null) ? gf.cost_fallback : '0.150');

  toggleGeofenceChargingOptions();
  onGeofenceCostModeChange();

  const modal = document.getElementById('geofenceModal');
  if (modal) modal.classList.add('open');
  setupGeofenceModalMap(gf.latitude, gf.longitude, gf.radius_meters || 100);
}

function closeGeofenceModal() {
  const m = document.getElementById('geofenceModal');
  if (m) m.classList.remove('open');
  const searchDrop = document.getElementById('gfSearchResultsList');
  if (searchDrop) searchDrop.style.display = 'none';
}

// Toggle the cost section depending on the charging-point checkbox
function toggleGeofenceChargingOptions() {
  const chk = document.getElementById('gfIsCharging');
  const isCharging = chk ? chk.checked : false;
  const section = document.getElementById('gfChargingOptionsSection');
  if (section) {
    section.style.display = isCharging ? 'block' : 'none';
  }
}

// Toggle the tariff panels by the selected mode (fixed, free, time_of_use, pvpc)
function onGeofenceCostModeChange() {
  const modeEl = document.getElementById('gfCostMode');
  const mode = modeEl ? modeEl.value : 'fixed';
  const fixedP = document.getElementById('gfModeFixedPanel');
  const freeP = document.getElementById('gfModeFreePanel');
  const touP = document.getElementById('gfModeTouPanel');
  const pvpcP = document.getElementById('gfModePvpcPanel');

  if (fixedP) fixedP.style.display = (mode === 'fixed') ? 'block' : 'none';
  if (freeP) freeP.style.display = (mode === 'free') ? 'block' : 'none';
  if (touP) touP.style.display = (mode === 'time_of_use') ? 'block' : 'none';
  if (pvpcP) pvpcP.style.display = (mode === 'pvpc') ? 'block' : 'none';
}

// Save geofence (create or update)
async function submitGeofenceModal() {
  const getVal = (id, def = '') => { const el = document.getElementById(id); return el ? el.value : def; };
  const getFloat = (id, def = 0.0) => { const el = byId(id); return el && el.value !== '' ? parseNum(el.value) || def : def; };
  const getChecked = (id, def = false) => { const el = document.getElementById(id); return el ? el.checked : def; };

  const id = getVal('gfId').trim();
  const name = getVal('gfName').trim();
  const latStr = getVal('gfLat').trim();
  const lonStr = getVal('gfLon').trim();
  const radius = getFloat('gfRadius', 100.0);

  if (!name) return fieldError('gfName', 'Ponle un nombre a la geocerca (Casa, Trabajo…).');      // under the field (accessibility audit A3b)
  if (!latStr || !lonStr) {
    showToast('Toca el mapa para situar la geocerca.', 'warning');
    return;
  }

  const isCharging = getChecked('gfIsCharging', false);

  const payload = {
    name: name,
    latitude: parseFloat(latStr),
    longitude: parseFloat(lonStr),
    radius_meters: radius || 100.0,
    notify_enter: getChecked('gfNotifyEnter', true),
    notify_exit: getChecked('gfNotifyExit', true),
    is_charging_spot: isCharging,
    cost_mode: getVal('gfCostMode', 'fixed'),
    cost_per_kwh: getFloat('gfCostPerKwh', 0.15),
    cost_valle: getFloat('gfCostValle', 0.08),
    cost_llano: getFloat('gfCostLlano', 0.14),
    cost_punta: getFloat('gfCostPunta', 0.22),
    pvpc_zone: getVal('gfPvpcZone', 'Peninsula'),
    cost_margin: getFloat('gfCostMargin', 0.0),
    cost_fallback: getFloat('gfCostFallback', 0.15),
  };

  try {
    const saved = id
      ? await apiJson('PUT', `/api/geofences/${id}`, payload)
      : await apiJson('POST', '/api/geofences', payload);
    closeGeofenceModal();
    await loadGeofences();
    notifyGeofenceHistory(saved.name, saved.applied);
  } catch (err) {
    showToast(t('No se pudo guardar la geocerca: {p0}', {p0: err.message}), 'error', 6000);
  }
}

/** After saving: the past charges and drives that now carry this geofence's name (their prices never change), so the owner knows. */
function notifyGeofenceHistory(name, applied) {
  if (!applied || !(applied.charges || applied.drives)) return;
  const parts = [];
  if (applied.charges) parts.push(applied.charges === 1 ? t('1 carga') : t('{p0} cargas', { p0: applied.charges }));
  if (applied.drives) parts.push(applied.drives === 1 ? t('1 viaje') : t('{p0} viajes', { p0: applied.drives }));
  const text = t('«{p0}» se ha aplicado también a lo anterior: {p1}. Sus precios no cambian.', { p0: name, p1: parts.join(` ${t('y')} `) });
  showToast(text, 'success', 7000);
  if (typeof loadCharges === 'function' && window.currentTabName === 'charges') loadCharges();
}

// Delete geofence
async function deleteGeofence(id) {
  const gf = (cachedGeofencesList || []).find(item => item.id == id);
  const name = gf ? gf.name : 'esta geocerca';
  if (!await confirmDialog(t('¿Borrar la geocerca «{p0}»?', {p0: name}), { confirmText: 'Borrar', danger: true })) return;

  try {
    await apiJson('DELETE', `/api/geofences/${id}`);
    await loadGeofences();
  } catch (err) {
    showToast(t('No se pudo borrar la geocerca: {p0}', {p0: err.message}), 'error', 6000);
  }
}


// ───────────────────────── Entries and exits ─────────────────────────
async function loadGeofenceEvents() {
  const box = document.getElementById('gfEventsList');
  if (!box || !currentVin) return;
  const isNewest = takeTurn('geofence-events');
  const vin = currentVin;
  try {
    const events = await apiJson('GET', `/api/geofences/events/${vin}?limit=30`);
    if (!isNewest() || vin !== currentVin) return;
    if (!events.length) { box.innerHTML = '<div class="costs-empty">Todavía no hay entradas ni salidas registradas.</div>'; return; }
    box.innerHTML = events.map((e) => `
      <div class="gf-event ${e.kind === 'enter' ? 'is-enter' : 'is-exit'}">
        <span class="gf-event-kind">${e.kind === 'enter' ? 'Entra' : 'Sale'}</span>
        <div class="gf-event-main">
          <strong>${escapeHtml(e.geofence_name)}</strong>
          <small>${escapeHtml(serverDate(e.timestamp).toLocaleString(I18n.locale, { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }))}${e.battery_pct !== null && e.battery_pct !== undefined ? ` · ${Math.round(e.battery_pct)} %` : ''}${e.odometer_km ? ` · ${Math.round(e.odometer_km).toLocaleString(I18n.locale)} km` : ''}</small>
        </div>
      </div>`).join('');
  } catch (err) {
    if (isNewest()) box.innerHTML = '<div class="costs-empty">No se pudieron cargar las entradas y salidas.</div>';
  }
}

// Moved from charge-sessions.js (structure audit M8): the live price banner belongs to Geocercas, which shows it.
// Query the live PVPC electricity price and the 2.0TD period
async function loadPvpcLiveBanner() {
  const badge = document.getElementById('geofenceLivePeriodBadge');
  const desc = document.getElementById('geofenceLivePvpcDesc');
  const priceElem = document.getElementById('geofenceLivePvpcPrice');
  if (!badge || !desc || !priceElem) return;

  try {
    const data = await apiJson('GET', '/api/geofences/pvpc/current');
    const period = data.period || 'valle';
    
    // the common badge with its tone (widgets audit M3/M10): it had fixed greens, yellows and reds of its own
    badge.classList.add('badge');
    badge.dataset.tone = period === 'punta' ? 'bad' : period === 'llano' ? 'warn' : 'ok';
    badge.textContent = t('Tramo {p0}', { p0: period.toUpperCase() });
    desc.innerText = `${data.period_description} • ${t('Operador ESIOS / Red Eléctrica de España')}`;
    priceElem.innerText = `${historyNum(data.pvpc_price_kwh, 4)} €/kWh`;
  } catch (err) {
    console.warn("Live PVPC query failed:", err);
  }
}

registerTab('geofences', () => { // what its tab loads when shown (core/navigation.js)
  loadGeofences();
  loadGeofenceEvents();
  loadPvpcLiveBanner();
  setTimeout(() => {
    if (!geofencesOverviewMapInstance) {
      initGeofencesOverviewMap();
    } else {
      geofencesOverviewMapInstance.invalidateSize();
    }
  }, 200);
});
