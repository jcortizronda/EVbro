/* EVbro — «Mis descuentos» (Repostajes → «Gasolineras cercanas»): the space's brand discounts, in cents per litre or a percentage.
 * The station list and the price of a detected refuel use the price they leave (backend services/fuel_discounts.py). Every account
 * of the space sees them; only the manager adds or removes them (`needs-root`).
 * Data: GET/POST /api/fuel-discounts, DELETE /api/fuel-discounts/{id}.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  'use strict';

  let changed = false;

  function setError(text) {
    const box = byId('fdError');
    box.textContent = text || '';
    box.hidden = !text;
  }

  function render(data) {
    const list = byId('fdList');
    list.replaceChildren();
    const found = data.discounts || [];
    byId('fdEmpty').hidden = found.length > 0;
    found.forEach((d) => {
      const li = document.createElement('li');
      li.className = 'fd-row';
      const text = document.createElement('span');
      text.className = 'fd-row-text';
      const brand = document.createElement('strong');
      brand.textContent = d.brand;
      const sub = document.createElement('span');
      sub.className = 'fd-row-sub';
      sub.textContent = [d.text, d.label].filter(Boolean).join(' · ');
      text.append(brand, sub);
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'fd-del needs-root';
      del.setAttribute('aria-label', t('Quitar el descuento de {p0}', { p0: d.brand }));
      del.textContent = '×';
      del.addEventListener('click', () => remove(d.id));
      li.append(text, del);
      list.appendChild(li);
    });
    const brands = byId('fdBrands');
    brands.replaceChildren(...(data.brands || []).map((b) => { const o = document.createElement('option'); o.value = b; return o; }));
  }

  async function load() {
    setError('');
    try {
      render(await apiJson('GET', '/api/fuel-discounts'));
    } catch (e) {
      setError(t('No se pudieron cargar los descuentos.'));
    }
  }

  function open() {
    changed = false;
    byId('fuelDiscountsModal').classList.add('open');
    load();
  }

  function close() {
    byId('fuelDiscountsModal').classList.remove('open');
    if (changed && window.FuelStations) FuelStations.load();       // the list with the new prices
  }

  async function add() {
    setError('');
    const kind = (document.querySelector('input[name="fdKind"]:checked') || {}).value || 'cents';
    const amount = parseFloat(String(byId('fdAmount').value).replace(',', '.'));
    const body = { brand: byId('fdBrand').value.trim(), kind, amount: Number.isFinite(amount) ? amount : 0, label: byId('fdLabel').value.trim() || null };
    if (!body.brand) { setError(t('Escribe la marca de la gasolinera.')); return; }
    try {
      await apiJson('POST', '/api/fuel-discounts', body);
    } catch (e) {
      setError(e.data && typeof e.data.detail === 'string' ? e.data.detail : t('No se pudo guardar el descuento.'));
      return;
    }
    changed = true;
    byId('fdBrand').value = '';
    byId('fdAmount').value = '';
    byId('fdLabel').value = '';
    load();
  }

  async function remove(id) {
    setError('');
    try {
      await apiJson('DELETE', `/api/fuel-discounts/${encodeURIComponent(id)}`);
    } catch (e) {
      setError(t('No se pudo quitar el descuento.'));
      return;
    }
    changed = true;
    load();
  }

  // the amount is a text field: «2,5» with a comma is what a Spanish keyboard writes (the server checks the limits)

  window.FuelDiscounts = { open, close, add };
})();
