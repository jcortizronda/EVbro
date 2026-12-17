/* EVbro — Repostajes → «Gasolineras cercanas»: the stations around the car (or around the part of the map the user moved to) with
 * the price of one fuel, on a map (each station a pill with its price, green the cheapest, red the dearest) and as a list, cheapest
 * first. Data: GET /api/vehicles/{vin}/fuel-stations — the Ministry's list (backend services/fuel_stations.py). The prices are the
 * ones the account pays: the space's brand discounts («Mis descuentos», features/fuel-discounts.js) are already applied.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
/** «Ampliar» of «Gasolineras cercanas» and «Cargadores cercanos» (features/charge-stations.js uses it too): the card full screen,
 *  above the header and the dock and below the dialogs, with a taller map and a longer list. The button in the map's corner, the
 *  phone's «back» and Escape bring it back; folding the card too. `onChange(on)` draws the list again for its new length. */
function StationsBig(cardId, getMap, onChange) {
  const state = { on: false };
  function set(on, fromHistory = false) {
    const card = byId(cardId);
    if (!card || state.on === on) return;
    state.on = on;
    card.classList.toggle('fs-big', on);
    document.body.classList.toggle('fs-big-open', on);
    const btn = card.querySelector('.fs-big-btn');
    if (btn) {
      btn.setAttribute('aria-pressed', String(on));
      btn.setAttribute('aria-label', on ? t('Reducir') : t('Ampliar'));
      btn.title = on ? t('Reducir') : t('Ampliar');
    }
    if (on) { card.scrollTop = 0; history.pushState({ evbroBig: cardId }, ''); }
    else if (!fromHistory && history.state && history.state.evbroBig === cardId) history.back();
    onChange(on);
    setTimeout(() => { const m = getMap(); if (m) m.invalidateSize(); }, 60);
  }
  window.addEventListener('popstate', () => { if (state.on) set(false, true); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && state.on && !document.querySelector('.app-dialog.open')) set(false); });
  const wire = () => { const card = byId(cardId); if (card) card.addEventListener('toggle', () => { if (!card.open) set(false); }); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire); else wire();
  return { toggle: () => set(!state.on), set, get on() { return state.on; } };
}

(function () {
  'use strict';

  const STORE = 'evbro_fuels';         // the ticked petrols (JSON list); `evbro_fuel` held the one chosen before 07-12-2026
  const OLD_STORE = 'evbro_fuel';
  const ORDER = ['g95e5', 'g95e10', 'g95e5p', 'g98e5'];
  const DEFAULT = ['g95e5', 'g95e10'];      // 95 E5 in Spain, 95 E10 in France: together, every station of both
  const SHORT = { g95e5: '95 E5', g95e10: '95 E10', g95e5p: 'Premium', g98e5: '98' };
  const RADIUS_KM = 5;
  const LIST_MAX = 8;
  const BIG_MAX = 40;           // rows with the card enlarged («Ampliar»)
  const PILLS_MAX = 10;
  let map = null;
  let layer = null;
  let markers = {};
  let centre = null;            // {lat, lon} chosen with «Buscar en esta zona»; null = around the car
  let lastVin = null;
  let busy = false;
  let lastData = null;          // the last answer drawn: the list is drawn again from it when the card is enlarged or reduced

  /** The petrols ticked on this device, in ORDER; 95 E5 and 95 E10 when nothing was ticked yet (a single choice of before is kept). */
  function fuels() {
    let kept = null;
    try {
      kept = JSON.parse(localStorage.getItem(STORE) || 'null');
      if (!Array.isArray(kept)) { const old = localStorage.getItem(OLD_STORE); kept = old ? [old] : null; }
    } catch (e) { kept = null; }
    const valid = ORDER.filter((f) => Array.isArray(kept) && kept.includes(f));
    return valid.length ? valid : DEFAULT.slice();
  }

  /** The first ticked one: the price history's line. */
  const fuel = () => fuels()[0];

  function setFuels(list) {
    const valid = ORDER.filter((f) => list.includes(f));
    try { localStorage.setItem(STORE, JSON.stringify(valid.length ? valid : DEFAULT)); } catch (e) { /* not kept: the default next time */ }
    syncBoxes();
    load();
  }

  /** A box ticked or unticked; the last one stays ticked (a list of nothing shows nothing). */
  function toggleFuel(box) {
    const now = new Set(fuels());
    if (box.checked) now.add(box.value); else now.delete(box.value);
    if (!now.size) { box.checked = true; return; }
    setFuels([...now]);
  }

  function syncBoxes() {
    const mine = fuels();
    document.querySelectorAll('#fsFuels input[type="checkbox"]').forEach((b) => { b.checked = mine.includes(b.value); });
  }

  /** Kept for the earlier one-petrol choice (a shortcut or an old page). */
  const setFuel = (value) => setFuels([value]);

  const km = (d) => (d < 1 ? `${Math.round(d * 1000)} m` : `${d.toLocaleString((window.I18n && I18n.locale) || 'es-ES', { maximumFractionDigits: 1 })} km`);

  /** Green for the cheapest of the area, red for the dearest, through amber: the price scale of tokens.css (--price-cheap,
   *  --price-mid, --price-dear; widgets audit B11), dark enough for the white price on the pin (≥ 4.9:1). */
  function colour(p, cheapest, dearest) {
    const r = dearest > cheapest ? (p - cheapest) / (dearest - cheapest) : 0;
    const [from, to, k] = r < 0.5 ? ['--price-cheap', '--price-mid', r * 2] : ['--price-mid', '--price-dear', r * 2 - 1];
    const [a, b] = [from, to].map((token) => (themeColor(token).match(/\d+/g) || [128, 128, 128]).slice(0, 3).map(Number));
    return `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * k)).join(', ')})`;
  }

  function status(text) {
    const box = byId('fsStatus');
    if (!box) return;
    box.textContent = text || '';
    box.hidden = !text;
  }

  function ensureMap() {
    if (map || !byId('fsMap') || typeof L === 'undefined') return;
    map = L.map('fsMap', { zoomControl: true, attributionControl: true, scrollWheelZoom: false }).setView([40.4168, -3.7038], 13);
    createStandardTileLayer().addTo(map);
    layer = L.layerGroup().addTo(map);
    // after moving the map by hand, offer to search there
    map.on('dragend', () => { const b = byId('fsHere'); if (b) b.hidden = false; });
  }

  function popupFor(s) {
    const box = document.createElement('div');
    box.className = 'fs-popup';
    const title = document.createElement('strong');
    title.textContent = s.name;
    const where = document.createElement('div');
    where.textContent = [s.address, s.town].filter(Boolean).join(', ');
    const hours = document.createElement('div');
    hours.className = 'fs-popup-hours';
    hours.textContent = s.hours || '';
    const cost = document.createElement('div');
    cost.className = 'fs-popup-price';
    cost.textContent = `${fmtNum(s.price, 3)} €/l · ${km(s.distance_km)}`;
    const go = document.createElement('a');
    go.href = `https://www.google.com/maps/dir/?api=1&destination=${s.lat},${s.lon}`;
    go.target = '_blank';
    go.rel = 'noopener';
    go.textContent = t('Cómo llegar');
    box.append(title, where, hours, cost);
    if (s.list_price) {                                    // the space's discount (features/fuel-discounts.js)
      const was = document.createElement('div');
      was.className = 'fs-popup-was';
      was.textContent = t('{p0} €/l en el cartel · tu descuento {p1}', { p0: fmtNum(s.list_price, 3), p1: s.discount });
      box.append(was);
    }
    box.append(go);
    return box;
  }

  function pin(s, data) {
    const el = document.createElement('span');
    el.className = 'fs-pin';
    el.textContent = fmtNum(s.price, 3);
    el.style.backgroundColor = colour(s.price, data.cheapest, data.dearest);       // CSSOM: allowed by the CSP (no style attribute)
    return L.divIcon({ html: el, className: 'fs-pin-wrap', iconSize: null, iconAnchor: [24, 14] });
  }

  /** The list under the map, cheapest first: 8 rows, or 40 with the card enlarged. */
  function paintList() {
    const data = lastData;
    const list = byId('fsList');
    if (!list) return;
    list.replaceChildren();
    if (!data) return;
    const stations = data.stations || [];
    // cheapest first (the nearest when two cost the same)
    [...stations].sort((a, b) => a.price - b.price || a.distance_km - b.distance_km).slice(0, big.on ? BIG_MAX : LIST_MAX).forEach((s, i) => {
      const li = document.createElement('li');
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'fs-row';
      btn.addEventListener('click', () => {
        loadHistory(s.id);
        const m = markers[s.id];
        if (map && m) { map.setView(m.getLatLng(), Math.max(map.getZoom(), 15)); m.openPopup(); }
        byId('fsMap').scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
      const name = document.createElement('span');
      name.className = 'fs-row-name';
      name.textContent = s.name;
      const sub = document.createElement('span');
      sub.className = 'fs-row-sub';
      sub.textContent = [s.town, km(s.distance_km)].filter(Boolean).join(' · ');
      const cost = document.createElement('strong');
      cost.className = 'fs-row-price';
      cost.textContent = `${fmtNum(s.price, 3)} €/l`;
      if (s.fuel && fuels().length > 1) {                     // several ticked: say which one this price is
        const which = document.createElement('span');
        which.className = 'fs-row-fuel';
        which.textContent = SHORT[s.fuel] || s.fuel;
        cost.prepend(which, ' ');
      }
      cost.style.color = colour(s.price, data.cheapest, data.dearest);
      if (s.list_price) {                                  // the sign's price struck out, and the discount that left this one
        const was = document.createElement('s');
        was.className = 'fs-row-was';
        was.textContent = `${fmtNum(s.list_price, 3)} €/l`;
        const tag = document.createElement('span');
        tag.className = 'fs-row-discount';
        tag.textContent = s.discount;
        cost.append(' ', was, ' ', tag);
      }
      const text = document.createElement('span');
      text.className = 'fs-row-text';
      text.append(name, sub);
      btn.append(text, cost);
      if (i === 0 && stations.length > 1) btn.classList.add('is-cheapest');
      li.appendChild(btn);
      list.appendChild(li);
    });
  }

  function render(data) {
    ensureMap();
    markers = {};
    if (layer) layer.clearLayers();
    lastData = data;
    const stations = data.stations || [];
    if (map) {
      const c = [data.center.lat, data.center.lon];
      if (data.center.from === 'car') {
        L.circleMarker(c, { radius: 8, color: '#fff', weight: 2, fillColor: themeAccent(), fillOpacity: 1 }).bindTooltip(t('Tu coche')).addTo(layer);
      }
      // the cheapest ones carry their price; the rest are a dot of their colour (a city has dozens and the pills piled up)
      const withPrice = new Set([...stations].sort((a, b) => a.price - b.price).slice(0, PILLS_MAX).map((s) => s.id));
      stations.forEach((s) => {
        markers[s.id] = withPrice.has(s.id)
          ? L.marker([s.lat, s.lon], { icon: pin(s, data), riseOnHover: true, zIndexOffset: 500 }).bindPopup(popupFor(s)).addTo(layer)
          : L.circleMarker([s.lat, s.lon], { radius: 6, color: '#fff', weight: 1.5, fillColor: colour(s.price, data.cheapest, data.dearest), fillOpacity: 0.95 })
            .bindPopup(popupFor(s)).addTo(layer);
      });
      if (stations.length) {
        map.fitBounds(L.latLngBounds([c, ...stations.slice(0, 12).map((s) => [s.lat, s.lon])]), { padding: [24, 24], maxZoom: 15 });
      } else {
        map.setView(c, 13);
      }
      setTimeout(() => map.invalidateSize(), 50);
    }
    const here = byId('fsHere');
    if (here) here.hidden = true;
    // a list its source could not renew for a day (the Ministry down from 02 to 07-12-2026): said above the list, not only in the footnote
    const old = (Array.isArray(data.sources) ? data.sources : []).filter((x) => x && x.stale);
    const warn = byId('fsStale');
    if (warn) {
      warn.hidden = !old.length;
      warn.textContent = old.length
        ? t('Precios del {p0}: {p1} no ha publicado unos más nuevos desde entonces.', { p0: old[0].source_time || '--', p1: old[0].source })
        : '';
    }
    if (data.covered === false) {
      status(t('Aquí no hay precios de gasolineras: EVbro los tiene de España, Francia, Italia y Portugal.'));
    } else if (!stations.length) {
      status(t('No hay gasolineras con ese combustible a menos de {p0} km.', { p0: data.radius_km }));
    } else {
      status('');
    }
    paintList();
    // who publishes each list in use (Italy's licence asks for it); a server before 07-12-2026 only gave Spain's time
    const source = byId('fsSource');
    if (source) {
      const sources = Array.isArray(data.sources) ? data.sources.filter((x) => x && x.source) : [];
      if (sources.length > 1 || (sources.length === 1 && sources[0].country !== 'es')) {
        const list = sources.map((x) => (x.source_time ? `${x.source} (${x.source_time})` : x.source)).join(' · ');
        source.textContent = t('Precios: {p0}. Pueden no coincidir con el surtidor.', { p0: list });
      } else {
        source.textContent = data.source_time
          ? t('Precios del Ministerio para la Transición Ecológica ({p0}). Pueden no coincidir con el surtidor.', { p0: data.source_time })
          : '';
      }
    }
  }

  async function load() {
    const card = byId('fsCard');
    if (!card || !card.open || typeof currentVin === 'undefined' || !currentVin || busy) return;      // folded: nothing is asked
    if (currentVin !== lastVin) { centre = null; lastVin = currentVin; }
    syncBoxes();
    busy = true;
    ensureMap();
    status(t('Buscando gasolineras…'));
    try {
      const params = new URLSearchParams({ fuel: fuels().join(','), radius_km: String(RADIUS_KM) });
      if (centre) { params.set('lat', centre.lat.toFixed(5)); params.set('lon', centre.lon.toFixed(5)); }
      const res = await fetch(`/api/vehicles/${encodeURIComponent(currentVin)}/fuel-stations?${params}`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (layer) layer.clearLayers();
        byId('fsList').replaceChildren();
        status(data.detail || t('No se pudieron cargar las gasolineras.'));
        return;
      }
      render(data);
      loadHistory(null);
    } catch (e) {
      status(t('No se pudieron cargar las gasolineras.'));
    } finally {
      busy = false;
    }
  }

  // ───────── the price history (GET /api/vehicles/{vin}/fuel-history) ─────────
  const SVG = 'http://www.w3.org/2000/svg';
  let historyTurn = 0;

  function svg(tag, attrs) {
    const el = document.createElementNS(SVG, tag);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
    return el;
  }

  /** A small line chart: the zone's median, its cheapest station and, if there is one, the chosen station. */
  function drawHistory(box, series) {
    const W = 340, H = 140, pad = { l: 40, r: 8, t: 8, b: 22 };
    const all = series.flatMap((x) => x.points);
    const days = [...new Set(all.map((p) => p.day))].sort();
    const values = all.map((p) => p.value);
    let lo = Math.min(...values), hi = Math.max(...values);
    if (hi - lo < 0.02) { lo -= 0.01; hi += 0.01; }
    const x = (day) => pad.l + (days.length > 1 ? (W - pad.l - pad.r) * days.indexOf(day) / (days.length - 1) : (W - pad.l - pad.r) / 2);
    const y = (v) => pad.t + (H - pad.t - pad.b) * (1 - (v - lo) / (hi - lo));
    const chart = svg('svg', { viewBox: `0 0 ${W} ${H}`, class: 'fs-h-svg', role: 'img' });
    [hi, (hi + lo) / 2, lo].forEach((v) => {
      chart.append(svg('line', { x1: pad.l, x2: W - pad.r, y1: y(v), y2: y(v), class: 'fs-h-grid' }));
      const label = svg('text', { x: pad.l - 4, y: y(v) + 3, class: 'fs-h-axis', 'text-anchor': 'end' });
      label.textContent = fmtNum(v, 3);
      chart.append(label);
    });
    [days[0], days[days.length - 1]].filter((d, i, a) => d && a.indexOf(d) === i).forEach((d, i, a) => {
      const label = svg('text', { x: x(d), y: H - 6, class: 'fs-h-axis', 'text-anchor': a.length === 1 ? 'middle' : (i === 0 ? 'start' : 'end') });
      label.textContent = new Date(`${d}T12:00:00`).toLocaleDateString(I18n.locale, { day: 'numeric', month: 'short' });
      chart.append(label);
    });
    series.forEach((ser) => {
      if (!ser.points.length) return;
      const path = ser.points.map((p, i) => `${i ? 'L' : 'M'}${x(p.day).toFixed(1)},${y(p.value).toFixed(1)}`).join(' ');
      chart.append(svg('path', { d: path, class: `fs-h-line ${ser.cls}` }));
      ser.points.forEach((p) => chart.append(svg('circle', { cx: x(p.day), cy: y(p.value), r: ser.points.length > 14 ? 0 : 2.5, class: `fs-h-dot ${ser.cls}` })));
    });
    const last = (ser) => ser.points.length ? fmtNum(ser.points[ser.points.length - 1].value, 3) : '--';
    chart.setAttribute('aria-label', series.map((ser) => `${ser.name}: ${last(ser)} €/l`).join('; '));
    box.replaceChildren(chart);
  }

  async function loadHistory(stationId) {
    const box = byId('fsHistory');
    if (!box || typeof currentVin === 'undefined' || !currentVin) return;
    const turn = ++historyTurn;
    const params = new URLSearchParams({ fuel: fuel(), days: '90' });
    if (stationId) params.set('station', stationId);
    else if (centre) { params.set('lat', centre.lat.toFixed(5)); params.set('lon', centre.lon.toFixed(5)); }
    let data;
    try {
      data = await apiJson('GET', `/api/vehicles/${encodeURIComponent(currentVin)}/fuel-history?${params}`);
    } catch (e) {
      if (turn === historyTurn) box.hidden = true;
      return;
    }
    if (turn !== historyTurn) return;                         // a newer request won
    if (!data.zone) { box.hidden = true; return; }
    const zoneDays = data.zone.days || [];
    const series = [
      { name: t('Mediana de la zona'), cls: 'is-median', points: zoneDays.map((d) => ({ day: d.day, value: d.median })) },
      { name: t('La más barata de la zona'), cls: 'is-low', points: zoneDays.map((d) => ({ day: d.day, value: d.low })) },
    ];
    if (data.station && data.station.days && data.station.days.length) {
      series.push({ name: data.station.name, cls: 'is-station', points: data.station.days.map((d) => ({ day: d.day, value: d.price })) });
    }
    box.hidden = false;
    byId('fsHistoryTitle').textContent = t('Precio en {p0}', { p0: data.zone.name });
    const note = byId('fsHistoryNote');
    const daysSaved = new Set(series.flatMap((x) => x.points.map((p) => p.day))).size;
    if (!daysSaved) {
      byId('fsHistoryChart').replaceChildren();
      byId('fsHistoryLegend').textContent = '';
      note.hidden = false;
      note.textContent = t('Todavía no hay histórico de esta zona: EVbro guarda los precios una vez al día desde hoy.');
      return;
    }
    drawHistory(byId('fsHistoryChart'), series);
    const legend = byId('fsHistoryLegend');
    legend.replaceChildren(...series.filter((x) => x.points.length).map((ser) => {
      const item = document.createElement('span');
      item.className = `fs-h-key ${ser.cls}`;
      item.textContent = ser.name;
      return item;
    }));
    note.hidden = daysSaved > 1;
    note.textContent = daysSaved > 1 ? '' : t('El histórico acaba de empezar: cada día se añade el precio del día.');
    if (stationId && !(data.station && data.station.days && data.station.days.length)) {
      note.hidden = false;
      note.textContent = t('De esta gasolinera no se guarda su precio: solo de las que están cerca de donde suele estar el coche.');
    }
  }

  /** Around the car again. */
  function nearCar() {
    centre = null;
    load();
  }

  /** Around the middle of the map, after moving it. */
  function searchHere() {
    if (!map) return;
    const c = map.getCenter();
    centre = { lat: c.lat, lon: c.lng };
    load();
  }

  // the fold: closed by default, remembered on this device; opening it loads the stations (and the map gets its real size)
  const OPEN_STORE = 'evbro_fuel_open';
  function wireFold() {
    const card = byId('fsCard');
    if (!card) return;
    try { card.open = localStorage.getItem(OPEN_STORE) === '1'; } catch (e) { /* closed */ }
    card.addEventListener('toggle', () => {
      try { localStorage.setItem(OPEN_STORE, card.open ? '1' : '0'); } catch (e) { /* not remembered */ }
      if (!card.open) return;
      if (map) setTimeout(() => map.invalidateSize(), 50);
      load();
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wireFold); else wireFold();

  // «Ampliar»: the card full screen, with a bigger map and a longer list (owner, 16-12-2026)
  const big = StationsBig('fsCard', () => map, paintList);

  window.FuelStations = { load, setFuel, setFuels, toggleFuel, nearCar, searchHere, toggleBig: big.toggle };
})();
