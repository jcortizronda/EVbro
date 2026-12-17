/* EVbro — shared position page (/c/<token>): the car on a map and when its position was read, asked again every 30 s.
 * `/c/<token>/pos` reads EVbro's database only (never the Ebro cloud). A link that is cut or over answers 404: the map goes away. */
(function () {
  'use strict';
  const root = document.getElementById('share');
  const when = document.getElementById('shareWhen');
  const until = document.getElementById('shareUntil');
  const mapBox = document.getElementById('shareMap');
  const T = root.dataset;
  const EVERY_MS = 30000;
  const fill = (text, values) => text.replace(/\{(\w+)\}/g, (m, k) => (k in values ? values[k] : m));
  const clock = (iso) => new Date(iso).toLocaleTimeString(document.documentElement.lang || undefined, { hour: '2-digit', minute: '2-digit' });
  let map = null, marker = null, timer = null, last = null;

  function ended() {
    root.dataset.state = 'ended';
    when.textContent = T.tEnded;
    until.textContent = '';
    mapBox.hidden = true;
    clearInterval(timer);
  }

  function age() {
    if (!last || !last.at) return;
    const min = Math.floor((Date.now() - new Date(last.at).getTime()) / 60000);
    when.textContent = min < 1 ? T.tNow : (min < 60 ? fill(T.tMin, { n: min }) : fill(T.tAt, { t: clock(last.at) }));
  }

  function draw(data) {
    until.textContent = fill(data.until_stop ? T.tStop : T.tUntil, { t: clock(data.expires_at) });
    if (!data.position) { when.textContent = T.tNone; return; }
    last = data.position;
    const here = [last.lat, last.lon];
    if (!map) {
      map = L.map(mapBox, { zoomControl: true, attributionControl: true }).setView(here, 15);
      // the same credit as the app's map (core/map.js): OpenStreetMap's unless the server names other tiles
      const credit = T.attribution ? T.attribution.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
        : '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors';
      L.tileLayer(T.tiles || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: credit, crossOrigin: true }).addTo(map);
      marker = L.circleMarker(here, { radius: 10, weight: 3, color: '#fff', fillColor: '#0a84ff', fillOpacity: 1 }).addTo(map);
    } else {
      marker.setLatLng(here);
      if (!map.getBounds().pad(-0.2).contains(here)) map.panTo(here);
    }
    age();
  }

  async function load() {
    try {
      const res = await fetch(location.pathname.replace(/\/+$/, '') + '/pos', { cache: 'no-store', credentials: 'omit' });
      if (res.status === 404) { ended(); return; }
      if (!res.ok) throw new Error(String(res.status));
      draw(await res.json());
    } catch (e) {
      when.textContent = T.tOffline;
    }
  }

  if (root.dataset.state === 'on') {
    load();
    timer = setInterval(() => { if (!document.hidden) load(); }, EVERY_MS);
    setInterval(age, 15000);
  }
})();
