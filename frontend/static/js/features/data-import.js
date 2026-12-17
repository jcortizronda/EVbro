/* EVbro — Importing a spreadsheet of charges (Carga → Historial de cargas → «Importar») or of refuels (Repostajes → «Importar»).
 * One window and one engine for both (dialogs audit, step 8, 28-11-2026): there were two copies of the same 50 lines of HTML and of
 * the same logic in charge-manual.js and refuels.js. Each kind gives its fields, texts and how one of its rows reads. Three steps:
 * the file (the server reads its columns and nothing is stored), the review (columns can be reassigned) and the result, with «Deshacer».
 * Server side: services/charge_import.py and services/refuel_import.py.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
const DataImport = (function () {
  const has = (v) => v !== null && v !== undefined;
  const day = (iso) => (iso ? new Date(`${iso}T12:00:00`).toLocaleDateString(I18n.locale, { day: 'numeric', month: 'short', year: 'numeric' }) : t('Sin fecha'));
  const span = (done) => (done.from === done.to ? day(done.from) : t('del {p0} al {p1}', { p0: day(done.from), p1: day(done.to) }));

  // The texts are the ones each window had: their translations stay as they were
  const KINDS = {
    charges: {
      path: 'charges/import',
      title: () => t('Importar cargas'),
      lead: () => t('Un Excel o CSV con una carga por fila. Lo revisas antes de guardar.'),
      max: () => t('Hasta 1.000 cargas'),
      help: () => t('Cada fila necesita los kWh (o el total y el precio, o el % de batería). El orden y el nombre de las columnas dan igual.'),
      doneLabel: () => t('Cargas importadas'),
      fields: { date: 'Fecha', time: 'Hora', kwh: 'kWh del cargador', price: 'Precio por kWh', total: 'Total pagado', place: 'Lugar', battery: 'Batería cargada (%)', type: 'Tipo (AC o DC)' },
      order: ['kwh', 'date', 'time', 'total', 'price', 'place', 'battery', 'type'],
      wide: 'kwh',
      ready: (n) => t('Listas: {p0}', { p0: n }),
      okLabel: 'Lista',
      // why a row is not brought in (the codes of services/charge_import.py)
      problems: {
        no_energy: 'faltan los kWh (o el total y el precio, o el % de batería)', energy: 'faltan los kWh (o el total y el precio, o el % de batería)', bad_date: 'la fecha no se entiende', kwh: 'los kWh no son válidos', battery: 'la batería cargada no es válida',
        cost: 'el coste no es válido', future: 'la fecha es futura', already: 'ya hay una carga igual ese día', repeated: 'está repetida en el fichero',
      },
      invalid: 'no es una carga válida',
      row(r) {
        const cost = r.free ? t('Gratis') : (has(r.total_cost) ? fmtMoney(r.total_cost) : (has(r.price_per_kwh) ? `${fmtNum(r.price_per_kwh, 3)} €/kWh` : ''));
        const energy = has(r.kwh) ? `${fmtNum(r.kwh)} kWh` : (r.battery_gain_pct ? `+${Math.round(r.battery_gain_pct)} %` : '');
        const main = r.status !== 'error' || r.day !== undefined ? `<strong>${escapeHtml(day(r.day))}</strong>${energy ? ` · ${energy}` : ''}` : `<strong>${t('Fila {p0}', { p0: r.line })}</strong>`;
        return { main, rest: [cost, r.place] };
      },
      note: () => t('Las que ya estaban y las que hay que revisar no se importan.'),
      button: (n) => (n === 1 ? t('Importar 1 carga') : (n ? t('Importar {p0} cargas', { p0: n }) : t('Nada que importar'))),
      missing: () => t('Indica qué columna tiene los kWh, o las del total y el precio por kWh, o la de la batería cargada.'),
      done: (d) => [
        t('{p0} kWh y {p1} € más en tu historial', { p0: fmtNum(d.kwh || 0), p1: fmtNum(d.cost || 0, 2) }) + (d.from ? `, ${span(d)}` : '') + '.',
        d.undated ? t('Sin fecha, apuntadas como anteriores a EVbro: {p0}.', { p0: d.undated }) : '',
      ],
      undoQuestion: () => t('¿Deshacer la importación? Se borran las cargas importadas.'),
      reload: () => { if (typeof loadCharges === 'function') loadCharges(); },
    },
    refuels: {
      path: 'refuels/import',
      title: () => t('Importar repostajes'),
      lead: () => t('Un Excel o CSV con un repostaje por fila. Lo revisas antes de guardar.'),
      max: () => t('Hasta 1.000 repostajes'),
      help: () => t('Cada fila necesita la fecha y los litros (o el total y el precio). El orden y el nombre de las columnas dan igual.'),
      doneLabel: () => t('Repostajes importados'),
      fields: { date: 'Fecha', time: 'Hora', liters: 'Litros', price: 'Precio por litro', total: 'Total pagado', odometer: 'Cuentakilómetros (km)', station: 'Gasolinera', full: 'Depósito lleno', notes: 'Notas' },
      order: ['date', 'liters', 'time', 'total', 'price', 'odometer', 'full', 'station', 'notes'],
      wide: null,
      ready: (n) => t('Listos: {p0}', { p0: n }),
      okLabel: 'Listo',
      // why a row is not brought in (the codes of services/refuel_import.py)
      problems: {
        no_date: 'falta la fecha', bad_date: 'la fecha no se entiende', future: 'la fecha es futura', no_liters: 'faltan los litros (o el total y el precio por litro)',
        liters: 'los litros no son válidos', cost: 'el coste no es válido', odometer: 'el cuentakilómetros no es válido',
        already: 'ya hay un repostaje parecido ese día', repeated: 'está repetido en el fichero',
      },
      invalid: 'no es un repostaje válido',
      row(r) {
        const main = r.day !== undefined
          ? `<strong>${escapeHtml(day(r.day))}</strong>${has(r.liters) ? ` · ${fmtNum(r.liters, 2)} l` : ''}${r.full_tank ? ` <span class="rf-tag rf-tag-full">${t('Lleno')}</span>` : ''}`
          : `<strong>${t('Fila {p0}', { p0: r.line })}</strong>`;
        return { main, rest: [has(r.total_cost) ? fmtMoney(r.total_cost) : '', has(r.price_per_liter) ? `${fmtNum(r.price_per_liter, 3)} €/l` : '',
          has(r.odometer) ? `${fmtNum(r.odometer, 0)} km` : '', r.station] };
      },
      note: () => t('Los que ya estaban y los que hay que revisar no se importan.'),
      button: (n) => (n === 1 ? t('Importar 1 repostaje') : (n ? t('Importar {p0} repostajes', { p0: n }) : t('Nada que importar'))),
      missing: () => t('Indica qué columna tiene la fecha y cuál los litros (o el total y el precio por litro).'),
      done: (d) => [
        t('{p0} litros y {p1} más en tu historial, {p2}.', { p0: fmtNum(d.liters), p1: fmtMoney(d.cost), p2: span(d) }),
        d.unpriced ? t('Sin precio: {p0}. Puedes añadírselo tocándolos en la lista.', { p0: d.unpriced }) : '',
      ],
      undoQuestion: () => t('¿Deshacer la importación? Se borran los repostajes importados.'),
      reload: () => { if (typeof loadRefuels === 'function') loadRefuels(); },
    },
  };
  const STATUS = { duplicate: ['dup', 'Ya estaba'], error: ['bad', 'Revisar'] };

  let kind = null;
  let file = null;
  let review = null;
  let lastBatch = null;
  const error = (id, text) => { const box = byId(id); box.textContent = text || ''; box.hidden = !text; };

  function step(n) {
    [1, 2, 3].forEach((i) => {
      byId(`impStep${i}`).hidden = i !== n;
      const tab = byId(`impTab${i}`);
      tab.classList.toggle('is-on', i === n);
      tab.classList.toggle('is-done', i < n || n === 3);
    });
  }

  function open(name) {
    if (typeof currentVin === 'undefined' || !currentVin || !KINDS[name]) return;
    kind = KINDS[name];
    file = null; review = null; lastBatch = null;
    byId('impTitle').textContent = kind.title();
    byId('impLead').textContent = kind.lead();
    byId('impMax').textContent = kind.max();
    byId('impHelp').textContent = kind.help();
    byId('impDoneLabel').textContent = kind.doneLabel();
    byId('impFile').value = '';
    byId('impTemplate').href = `/api/vehicles/${currentVin}/${kind.path}/template`;
    error('impError1', ''); error('impError2', '');
    step(1);
    byId('dataImportModal').classList.add('open');
  }

  function close() {
    byId('dataImportModal').classList.remove('open');
    if (lastBatch !== null && kind) kind.reload();
  }

  /** The file goes as multipart (not JSON): the answer's errors are read the same way as everywhere (apiErrorText). */
  async function send(path, mapping) {
    const form = new FormData();
    form.append('file', file);
    if (mapping) form.append('mapping', JSON.stringify(mapping));
    const res = await fetch(`/api/vehicles/${currentVin}/${kind.path}${path}`, { method: 'POST', body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(apiErrorText(res, data));
    return data;
  }

  /** A file was chosen (or a column was reassigned): ask the server how it understands it. Nothing is stored. */
  async function preview(mapping = null) {
    error('impError1', ''); error('impError2', '');
    try {
      review = await send('/preview', mapping);
    } catch (e) {
      error(review ? 'impError2' : 'impError1', e.message || String(e));
      return;
    }
    draw();
    step(2);
  }

  function fileChosen(input) {
    file = input.files && input.files[0] ? input.files[0] : null;
    review = null;
    if (file) preview();
  }

  function mappingNow() {
    const mapping = {};
    kind.order.forEach((f) => { const v = byId(`impMap-${f}`).value; mapping[f] = v === '' ? null : Number(v); });
    return mapping;
  }

  function draw() {
    byId('impFileName').textContent = t('{p0} · {p1} filas. Así ha entendido EVbro las columnas:', { p0: review.filename || file.name, p1: review.total });
    byId('impMap').innerHTML = kind.order.map((f) => {
      const options = [`<option value="">${t('No está')}</option>`]
        .concat(review.columns.map((title, i) => `<option value="${i}" ${review.mapping[f] === i ? 'selected' : ''}>«${escapeHtml(title)}»</option>`));
      return `<div class="${f === kind.wide ? 'is-wide' : ''}"><label for="impMap-${f}">${t(kind.fields[f])}</label><select id="impMap-${f}" class="form-control" data-on-change="DataImport.remap()">${options.join('')}</select></div>`;
    }).join('');
    const c = review.counts;
    byId('impCounts').innerHTML = [
      `<span class="ci-chip is-ok">${kind.ready(c.ok)}</span>`,
      c.duplicate ? `<span class="ci-chip is-dup">${t('Ya estaban: {p0}', { p0: c.duplicate })}</span>` : '',
      c.error ? `<span class="ci-chip is-bad">${t('Para revisar: {p0}', { p0: c.error })}</span>` : '',
    ].join('');
    byId('impRows').innerHTML = review.rows.map((r) => {
      const [cls, label] = r.status === 'ok' ? ['ok', kind.okLabel] : STATUS[r.status];
      const { main, rest } = kind.row(r);
      const words = [...rest, r.problem ? t(kind.problems[r.problem] || kind.invalid) : ''].filter(Boolean).map(escapeHtml).join(' · ');
      return `<div class="ci-row ${r.status === 'ok' ? '' : 'is-out'}"><span>${main}</span><span class="ci-chip is-${cls}">${t(label)}</span>${words ? `<small>${words}</small>` : ''}</div>`;
    }).join('');
    const more = review.total > review.rows.length ? t('Se enseñan {p0} de {p1}.', { p0: review.rows.length, p1: review.total }) + ' ' : '';
    byId('impNote').textContent = more + (c.duplicate || c.error ? kind.note() : '');
    const btn = byId('impImport');
    btn.disabled = !c.ok || review.missing.length > 0;
    btn.textContent = kind.button(c.ok);
    error('impError2', review.missing.length ? kind.missing() : '');
  }

  async function run() {
    const btn = byId('impImport');
    btn.disabled = true;
    try {
      const done = await send('', mappingNow());
      lastBatch = done.batch;
      byId('impDoneCount').textContent = done.imported;
      byId('impDoneText').textContent = kind.done(done).filter(Boolean).join(' ');
      step(3);
    } catch (e) {
      error('impError2', e.message || String(e));
      btn.disabled = false;
    }
  }

  async function undo() {
    if (lastBatch === null || !await confirmDialog(kind.undoQuestion(), { confirmText: t('Deshacer'), danger: true })) return;
    try {
      await apiJson('DELETE', `/api/vehicles/${currentVin}/${kind.path}?batch=${encodeURIComponent(lastBatch)}`);
      showToast(t('Importación deshecha.'), 'success');
      close();
    } catch (e) {
      showToast(t('No se pudo deshacer: {p0}', { p0: e.message || e }), 'error', 6000);
    }
  }

  return { open, close, pickFile: () => byId('impFile').click(), fileChosen, remap: () => preview(mappingNow()), back: () => step(1), run, undo };
})();
window.DataImport = DataImport;
