/* EVbro — Charges written down by the user (Carga → Historial de cargas): «Añadir carga» for one, «Importar» for a spreadsheet
 * (Excel or CSV). They are the charges from before EVbro, or one it missed: only the kWh are required, and they show in the
 * history with the «Manual» tag. Server side: services/manual_charges.py and services/charge_import.py.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  const OTHER = '__other__';                      // «Otro sitio…» in the list of places
  let places = { geofences: [], places: [] };
  let editing = null;                             // id of the manual charge being corrected, or null for a new one

  const num = (id) => parseNum(byId(id).value);
  const error = (id, text) => { const box = byId(id); box.textContent = text || ''; box.hidden = !text; };

  // ───────────────────────── one charge ─────────────────────────
  // kWh of the charger, price per kWh and total paid: any two give the third. `typed` keeps the ones the person wrote, the most
  // recent first; the third one (when two are typed) is worked out and shown as such. Only the typed ones are sent.
  const TRIO = { kwh: 'mcKwh', price: 'mcPrice', total: 'mcTotal' };
  let typed = [];
  const capacity = () => { const v = currentVehicle(); return v && v.battery_capacity_kwh ? Number(v.battery_capacity_kwh) : null; };
  const fmt = (v, d) => String(Math.round(v * 10 ** d) / 10 ** d);

  function fillPlaces(selected) {
    const select = byId('mcPlace');
    const option = (value, text) => Object.assign(document.createElement('option'), { value, textContent: text });
    const group = (label, items) => { const g = document.createElement('optgroup'); g.label = label; g.append(...items); return g; };
    const tariff = (g) => (g.free ? t('gratis') : (g.price_per_kwh !== null ? `${localNum(g.price_per_kwh)} €/kWh` : ''));
    select.replaceChildren(option('', t('Sin indicar')));
    if (places.geofences.length) {
      select.append(group(t('Tus geocercas'), places.geofences.map((g) => option(`g:${g.id}`, tariff(g) ? `${g.name} · ${tariff(g)}` : g.name))));
    }
    if (places.places.length) select.append(group(t('Sitios que ya has escrito'), places.places.map((p) => option(`p:${p.name}`, p.name))));
    select.append(option(OTHER, t('Otro lugar…')));
    select.value = [...select.options].some((o) => o.value === selected) ? selected : '';
    placeChanged(false);
  }

  /** A geofence with a fixed or a free tariff fills in the price, if none was typed; «Otro sitio…» opens the text field. The
   *  geofence's price is a suggestion: it goes last, so a total typed afterwards reworks the price, not the kWh. */
  function placeChanged(fillPrice = true) {
    const value = byId('mcPlace').value;
    byId('mcPlaceText').hidden = value !== OTHER;
    if (!fillPrice || !value.startsWith('g:') || typed.includes('price')) return;
    const g = places.geofences.find((x) => `g:${x.id}` === value);
    const price = g ? (g.free ? 0 : g.price_per_kwh) : null;
    if (price === null || price === undefined) return;
    byId('mcPrice').value = price;
    typed = typed.filter((k) => k !== 'price').concat('price');
    recompute();
  }

  /** The person wrote in one of the three: it becomes the most recent, and the third one is worked out again. */
  function edited(key) {
    typed = typed.filter((k) => k !== key);
    if (byId(TRIO[key]).value.trim() !== '') typed.unshift(key);
    recompute();
  }

  function recompute() {
    const [a, b] = typed;
    const third = a && b ? Object.keys(TRIO).find((k) => k !== a && k !== b) : null;
    Object.entries(TRIO).forEach(([k, id]) => {
      const input = byId(id);
      const auto = k === third;
      if (!auto && !typed.includes(k) && input.classList.contains('is-auto')) input.value = '';
      input.classList.toggle('is-auto', auto);
    });
    if (third) {
      const kwh = num('mcKwh'), price = num('mcPrice'), total = num('mcTotal');
      let value = null;
      if (third === 'total' && kwh !== null && price !== null) value = fmt(kwh * price, 2);
      if (third === 'price' && kwh && total !== null) value = fmt(total / kwh, 4);
      if (third === 'kwh' && price && total !== null) value = fmt(total / price, 2);
      byId(TRIO[third]).value = value === null ? '' : value;
    }
    explain();
  }

  /** How the charge will be counted, from what is filled in: the charger's side or the battery's (services/manual_charges.py). */
  function explain() {
    const kwh = num('mcKwh'), price = num('mcPrice'), total = num('mcTotal'), gain = num('mcBattery');
    const cap = capacity();
    let text = '';
    if (kwh) {
      text = t('Lado del cargador: el coste se calcula con estos kWh.');
      if (gain && cap) {
        const eff = (gain / 100 * cap) / kwh;
        text += ' ' + (eff >= 0.5 && eff <= 1
          ? t('Con el % de batería, la eficiencia sale ≈ {p0} %.', {p0: Math.round(eff * 100)})
          : t('El % de batería no cuadra con esos kWh: no se calcula la eficiencia.'));
      } else {
        text += ' ' + t('Si pones el % de batería, se estima la eficiencia.');
      }
    } else if (gain && cap) {
      const battery = gain / 100 * cap;
      text = t('Lado de la batería: ≈ {p0} kWh, estimados con el % y la capacidad del coche.', {p0: historyNum(battery)});
      if (price !== null) text += ' ' + t('Coste ≈ {p0} €. Sin los kWh del cargador no hay eficiencia.', {p0: historyNum(price * battery, 2)});
      else text += ' ' + t('Sin los kWh del cargador no hay eficiencia.');
    } else if (gain && !cap) {
      text = t('Sin los kWh del cargador hace falta la capacidad de la batería en la ficha del coche.');
    } else if (total !== null && !kwh) {
      text = t('Con el total hace falta también el precio por kWh, los kWh o el % de batería.');
    }
    byId('mcHow').textContent = text;
    byId('mcHow').hidden = !text;
  }

  async function loadPlaces() {
    try {
      places = await apiJson('GET', `/api/vehicles/${currentVin}/charges/places`);
    } catch (e) { /* offline: the list keeps «Sin indicar» and «Otro sitio…» */ }
  }

  async function open(id = null) {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    editing = id;
    let c = null;
    await loadPlaces();
    if (id !== null) {
      try {
        c = await apiJson('GET', `/api/charges/${id}/manual`);
      } catch (e) { showToast(t('No se pudo abrir la carga: {p0}', {p0: e.message || e}), 'error', 6000); return; }
    }
    byId('mcTitle').textContent = c ? t('Editar la carga') : t('Añadir una carga');
    byId('mcDay').value = (c && c.day) || '';
    byId('mcDay').max = new Date().toISOString().slice(0, 10);
    byId('mcHour').value = (c && c.hour) || '';
    byId('mcType').value = (c && c.charge_type) || 'ac';
    byId('mcBattery').value = c && c.battery_gain_pct !== null ? c.battery_gain_pct : '';
    // what the charge was saved with comes back as typed: the charger's kWh and the total, or the price (battery side)
    byId('mcKwh').value = c && c.kwh !== null ? c.kwh : '';
    byId('mcTotal').value = c && c.total_cost !== null && c.kwh !== null ? c.total_cost : (c && c.free ? 0 : '');
    byId('mcPrice').value = c && c.price_per_kwh !== null && c.kwh === null ? c.price_per_kwh : '';
    typed = c ? ['total', 'kwh', 'price'].filter((k) => byId(TRIO[k]).value !== '') : [];
    byId('mcPlaceText').value = (c && !c.geofence_id && c.place) || '';
    const known = c && c.place && places.places.some((p) => p.name === c.place);
    fillPlaces(c ? (c.geofence_id ? `g:${c.geofence_id}` : (c.place ? (known ? `p:${c.place}` : OTHER) : '')) : '');
    recompute();
    byId('mcDelete').hidden = !c;
    error('mcError', '');
    byId('chargeManualModal').classList.add('open');
    byId('chargeManualModal').querySelector('.modal-card').scrollTop = 0;
  }

  function close() {
    byId('chargeManualModal').classList.remove('open');
  }

  function body() {
    const place = byId('mcPlace').value;
    const sent = (k) => (typed.includes(k) ? num(TRIO[k]) : null);       // the worked-out one is the server's to work out
    return {
      kwh: sent('kwh'), price_per_kwh: sent('price'), total_cost: sent('total'),
      day: byId('mcDay').value || null, hour: byId('mcDay').value && byId('mcHour').value ? byId('mcHour').value : null,
      battery_gain_pct: num('mcBattery'), charge_type: byId('mcType').value,
      geofence_id: place.startsWith('g:') ? Number(place.slice(2)) : null,
      place: place === OTHER ? byId('mcPlaceText').value.trim() || null : (place.startsWith('p:') ? place.slice(2) : null),
    };
  }

  async function save() {
    const data = body();
    const energy = data.kwh || (data.total_cost && data.price_per_kwh) || data.battery_gain_pct;
    if (!energy) {
      error('mcError', t('Indica los kWh del cargador, el total y el precio por kWh, o la batería cargada (%).'));
      byId('mcKwh').focus();
      return;
    }
    const btn = byId('mcSave');
    btn.disabled = true;
    try {
      await apiJson(editing === null ? 'POST' : 'PUT', editing === null ? `/api/vehicles/${currentVin}/charges` : `/api/charges/${editing}`, data);
      close();
      showToast(editing === null ? t('Carga añadida.') : t('Carga corregida.'), 'success');
      if (typeof loadCharges === 'function') loadCharges();
    } catch (e) {
      error('mcError', e.message || String(e));
    } finally {
      btn.disabled = false;
    }
  }

  async function remove(id = editing) {
    if (id === null || !await confirmDialog(t('¿Borrar esta carga? No se puede deshacer.'), { confirmText: t('Borrar'), danger: true })) return;
    try {
      await apiJson('DELETE', `/api/charges/${id}`);
      close();
      showToast(t('Carga borrada.'), 'success');
      if (typeof loadCharges === 'function') loadCharges();
    } catch (e) {
      showToast(t('No se pudo borrar la carga: {p0}', {p0: e.message || e}), 'error', 6000);
    }
  }

  // Importing a spreadsheet of charges: features/data-import.js (DataImport.open('charges')), shared with the refuels.

  document.addEventListener('DOMContentLoaded', () => {
    if (!byId('chargeManualModal')) return;
    Object.entries(TRIO).forEach(([key, id]) => byId(id).addEventListener('input', () => edited(key)));
    byId('mcBattery').addEventListener('input', explain);
  });

  window.ManualCharges = {
    open, close, save, remove, placeChanged,
  };
})();
