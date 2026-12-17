/* EVbro — «Parte amistoso» (Coche → Seguro): the accident statement on the phone, step by step (services/accident_reports.py).
 * Side A comes filled in from the car sheet and the saved profile; side B is filled in either here («Lo relleno yo») or by the other
 * driver on their phone with a QR (`/p/<token>`, features/accident-form.js → publicPage). Both sign on the screen; the signed PDF goes
 * to the car's documents. The form's pieces (fields, box 12, impact point, drawing pads, summary) are in features/accident-form.js.
 */
(function () {
  'use strict';

  const F = () => window.AccidentForm;
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const STEPS = [
    ['accident', 'El accidente'], ['a', 'Tu vehículo (A)'], ['b', 'El otro vehículo (B)'], ['circ', 'Circunstancias'],
    ['impact', 'Golpe y daños'], ['sketch', 'Croquis'], ['photos', 'Fotos'], ['sign', 'Revisar y firmar'],
  ];
  let vin = null;
  let report = null;          // the statement as the server returned it (detail)
  let model = {};             // the form being edited
  let step = 0;
  let bHere = false;          // side B is being filled in on this phone
  let qr = null;              // {url, qr} of the link made in this session (the server keeps only its hash)
  let pads = {};
  let impacts = {};
  let remember = true;
  let timer = null;
  let busy = false;
  let pdfFile = null;         // the signed PDF, fetched as soon as the last screen shows: sharing must follow the tap at once
  let listed = {};            // id → row of the list (its document)

  const base = () => `/api/vehicles/${vin}/accident-reports`;
  async function api(method, path, body, isForm) {
    const res = await fetch(base() + (path || ''), {
      method, headers: body && !isForm ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data };
  }
  const inviteAlive = () => !!(report && report.invite && report.invite.alive);

  // ───────────────────────── the list in Coche → Seguro ─────────────────────────
  function dayText(iso) {
    if (!iso) return t('Sin fecha');
    const d = new Date(iso + 'T00:00:00');
    return isNaN(d) ? iso : d.toLocaleDateString(document.documentElement.lang || undefined);
  }
  async function loadList() {
    const box = byId('accidentList');
    if (!box || typeof currentVin === 'undefined' || !currentVin) return;
    // the statements hold a third party's data: the server gives them only to whoever may edit the car (security/access.py)
    if (typeof currentLevel === 'function' && !(LEVEL_GRANTS[currentLevel()] || []).includes('edit')) { box.innerHTML = ''; return; }
    vin = currentVin;
    const res = await fetch(`/api/vehicles/${vin}/accident-reports`);
    if (!res.ok) { box.innerHTML = ''; return; }
    const rows = await res.json();
    listed = Object.fromEntries(rows.map((r) => [r.id, r]));
    box.innerHTML = rows.map((r) => {
      const title = `${esc(dayText(r.date))}${r.other_plate ? ' · ' + esc(r.other_plate) : ''}`;
      const state = r.status === 'done' ? t('Firmado') : r.status === 'signing' ? t('Para firmar') : t('Sin terminar');
      const open = r.status === 'done' && r.document_url
        ? `<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.viewSigned(${Number(r.id)})">${esc(t('PDF'))}</button>`
        : `<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.open(${Number(r.id)})">${esc(t('Seguir'))}</button>`;
      return `<li class="acc-list-row"><div class="acc-list-main"><strong>${title}</strong><small>${esc(state)}</small></div>${open}`
        + `<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.remove(${Number(r.id)})" aria-label="${esc(t('Borrar el parte'))}">✕</button></li>`;
    }).join('');
  }

  // ───────────────────────── opening and closing ─────────────────────────
  async function start() {
    if (typeof currentVin === 'undefined' || !currentVin) return;
    vin = currentVin;
    const r = await api('POST');
    if (!r.ok) { showToast(r.data.detail || 'No se pudo empezar el parte.', 'error', 6000); return; }
    report = r.data;
    model = F().clone(report.data);
    // the date, time and place of now: it is usually filled in at the scene
    const now = new Date();
    const pad2 = (n) => String(n).padStart(2, '0');
    F().set(model, 'accident.date', `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`);
    F().set(model, 'accident.time', `${pad2(now.getHours())}:${pad2(now.getMinutes())}`);
    const tel = typeof latestTelemetryData !== 'undefined' ? latestTelemetryData : null;
    if (tel && tel.address) F().set(model, 'accident.place', tel.address);
    if (!F().get(model, 'accident.country')) F().set(model, 'accident.country', t('España'));
    if (!F().get(model, 'a.vehicle.plate_country')) F().set(model, 'a.vehicle.plate_country', t('España'));
    show(0);
    loadList();
  }

  async function open(id) {
    vin = currentVin;
    const r = await api('GET', `/${Number(id)}`);
    if (!r.ok) { showToast(r.data.detail || 'No se pudo abrir el parte.', 'error', 5000); return; }
    report = r.data;
    model = F().clone(report.data);
    bHere = !!(report.invite && report.invite.ended) || hasSide(model.b);
    show(report.status === 'draft' ? 0 : STEPS.length - 1);
  }

  function hasSide(side) {
    return !!(side && ((side.driver && (side.driver.name || side.driver.surname)) || (side.vehicle && side.vehicle.plate)));
  }

  function show(n) {
    step = n;
    byId('accidentModal').classList.add('open');
    render();
    clearInterval(timer);
    timer = setInterval(poll, 4000);
  }

  async function close() {
    if (report && report.status === 'draft') await save();
    clearInterval(timer);
    byId('accidentModal').classList.remove('open');
    report = null; qr = null;
    loadList();
  }

  async function remove(id) {
    if (!await confirmDialog('¿Borrar este parte? Si ya estaba firmado, el PDF sigue en los documentos del coche.', { confirmText: 'Borrar', danger: true })) return;
    vin = currentVin;
    const r = await api('DELETE', `/${Number(id)}`);
    showToast(r.ok ? 'Parte borrado.' : (r.data.detail || 'No se pudo borrar el parte.'), r.ok ? 'success' : 'error', 4000);
    loadList();
  }

  // ───────────────────────── saving ─────────────────────────
  function collect() {
    const body = byId('accBody');
    if (!body || !report || report.status !== 'draft') return;
    model = F().read(body, model);
    for (const side of Object.keys(impacts)) F().set(model, `${side}.impact`, impacts[side].value());
    if (pads.sketch) F().set(model, 'sketch.strokes', pads.sketch.strokes());
  }

  async function save() {
    collect();
    if (!report || report.status !== 'draft') return true;
    const r = await api('PUT', `/${report.id}`, model);
    if (!r.ok) { showToast(r.data.detail || 'No se pudo guardar el parte.', 'error', 6000); return false; }
    report = r.data;
    if (inviteAlive()) model.b = F().clone(report.data.b);      // side B is the other driver's while their link is alive
    if (STEPS[step][0] === 'a' && remember) {
      const a = model.a || {};
      await fetch(`/api/vehicles/${vin}/accident-profile`, { method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ policyholder: a.policyholder || {}, vehicle: a.vehicle || {}, insurer: a.insurer || {}, driver: a.driver || {} }) });
    }
    return true;
  }

  // the other driver's progress (side B, signature) while the window is open
  async function poll() {
    if (!report || busy || !byId('accidentModal').classList.contains('open')) return;
    const watching = inviteAlive() || (report.status === 'signing');
    if (!watching) return;
    const r = await api('GET', `/${report.id}`);
    if (!r.ok) return;
    const before = JSON.stringify([report.invite, report.signed, report.status, report.data.b]);
    report = r.data;
    if (inviteAlive() || report.status !== 'draft') model.b = F().clone(report.data.b);
    if (JSON.stringify([report.invite, report.signed, report.status, report.data.b]) === before) return;
    const key = STEPS[step][0];
    if (key === 'b' || key === 'sign' || (key === 'circ' && inviteAlive())) { collect(); render(); }
  }

  // ───────────────────────── steps ─────────────────────────
  function render() {
    const [key, title] = STEPS[step];
    byId('accStep').textContent = t('Paso {n} de {total}: {title}', { n: step + 1, total: STEPS.length, title: t(title) });
    pads = {}; impacts = {};
    const body = byId('accBody');
    const frozen = report.status !== 'draft';
    let html = '';
    if (key === 'accident') html = F().accidentHtml(model);
    if (key === 'a') {
      html = '<p class="acc-hint">Sale de la ficha del coche y de lo que guardaste la última vez. Revísalo: el conductor puede ser otro.</p>'
        + F().sideHtml('a', model)
        + `<label class="acc-check"><input type="checkbox" id="accRemember"${remember ? ' checked' : ''}> Recordar estos datos para el próximo parte</label>`;
    }
    if (key === 'b') html = sideBHtml();
    if (key === 'circ') {
      html = '<p class="acc-hint">Marca, para cada vehículo, las casillas que describen lo que hacía. Casi siempre basta con una o dos.</p>'
        + F().circumstancesHtml(model, ['a', 'b'], { a: true, b: !inviteAlive() });
      if (inviteAlive()) html += '<p class="acc-hint">La columna B la marca el otro conductor en su móvil.</p>';
    }
    if (key === 'impact') {
      html = '<div class="acc-two"><fieldset class="acc-block acc-side-a"><legend><span class="acc-num">10</span>Vehículo A: punto del primer golpe</legend>'
        + '<div id="accImpactA"></div>' + F().damageHtml('a', model) + '</fieldset>';
      if (!inviteAlive()) {
        html += '<fieldset class="acc-block acc-side-b"><legend><span class="acc-num">10</span>Vehículo B: punto del primer golpe</legend>'
          + '<div id="accImpactB"></div>' + F().damageHtml('b', model) + '</fieldset>';
      }
      html += '</div>';
    }
    if (key === 'sketch') {
      html = '<p class="acc-hint">Dibuja con el dedo la calle, la posición de los dos vehículos en el momento del choque, su sentido con flechas, y las señales. Escribe A y B junto a cada uno.</p>'
        + '<canvas id="accSketch" class="acc-sketch"></canvas>'
        + '<div class="acc-pad-actions"><button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.undoSketch()">Deshacer</button>'
        + '<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.clearSketch()">Borrar todo</button></div>';
    }
    if (key === 'photos') html = photosHtml();
    if (key === 'sign') html = signHtml();
    body.innerHTML = html;
    body.scrollTop = 0;

    if (key === 'circ') F().wireCircumstances(body);
    if (key === 'impact') {
      impacts.a = F().impactPicker(byId('accImpactA'), F().get(model, 'a.impact'), !frozen);
      if (!inviteAlive()) impacts.b = F().impactPicker(byId('accImpactB'), F().get(model, 'b.impact'), !frozen);
    }
    if (key === 'sketch') pads.sketch = F().pad(byId('accSketch'), { strokes: F().get(model, 'sketch.strokes') || [], grid: true });
    if (key === 'sign') wireSign();
    if (key === 'sign' && report.status === 'done' && canShareFiles()) fetchPdf().catch(() => {});
    if (key === 'a') byId('accRemember').addEventListener('change', (e) => { remember = e.target.checked; });

    byId('accBack').hidden = step === 0;
    const next = byId('accNext');
    next.hidden = key === 'sign';
    next.textContent = t('Siguiente');
  }

  function sideBHtml() {
    if (inviteAlive()) {
      const inv = report.invite;
      const status = inv.ready ? t('El otro conductor ha terminado su parte. Sigue con los pasos siguientes.')
        : hasSide(model.b) ? t('El otro conductor está rellenando su parte…') : t('Esperando a que el otro conductor abra el enlace…');
      const code = qr ? `<img class="acc-qr" src="${esc(qr.qr)}" alt="${esc(t('Código QR del enlace para el otro conductor'))}">`
        + `<div class="acc-qr-actions"><button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.copyLink()">Copiar el enlace</button>`
        + (typeof navigator.share === 'function' ? '<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.sendLink()">Enviar el enlace</button>' : '') + '</div>'
        : '<p class="acc-hint">El enlace ya se enseñó. Si el otro conductor no lo tiene, haz uno nuevo.</p>'
          + '<button type="button" class="btn-secondary" data-on-click="AccidentReport.invite()">Hacer otro QR</button>';
      return '<div class="acc-remote">'
        + '<p>Que el otro conductor escanee este código con la cámara de su móvil. Se le abrirá una página para rellenar sus datos sin instalar nada.</p>' + code
        + `<p class="acc-status${inv.ready ? ' acc-ok' : ''}" role="status">${esc(status)}</p>`
        + '<button type="button" class="btn-secondary acc-takeover" data-on-click="AccidentReport.takeOver()">Lo relleno yo en este móvil</button></div>';
    }
    if (!bHere && !hasSide(model.b)) {
      return '<p>¿Quién rellena los datos del otro vehículo?</p><div class="acc-choice">'
        + '<button type="button" class="acc-choice-btn" data-on-click="AccidentReport.invite()"><strong>El otro conductor, en su móvil</strong>'
        + '<small>Le enseñas un QR y rellena sus datos sin instalar nada. Necesita conexión.</small></button>'
        + '<button type="button" class="acc-choice-btn" data-on-click="AccidentReport.fillHere()"><strong>Yo, en este móvil</strong>'
        + '<small>Copia sus datos mientras te enseña el permiso de circulación, el de conducir y el seguro.</small></button></div>';
    }
    return F().sideHtml('b', model);
  }

  function photosHtml() {
    const list = (report.photos || []).map((p) => `<figure class="acc-photo"><img src="${esc(p.url)}" alt="${esc(t('Foto del accidente'))}" loading="lazy">`
      + (report.status === 'draft' ? `<button type="button" class="acc-photo-del" data-on-click="AccidentReport.deletePhoto(${Number(p.id)})" aria-label="${esc(t('Borrar la foto'))}">✕</button>` : '')
      + '</figure>').join('');
    return '<p class="acc-hint">Fotos de los daños, de la posición de los vehículos y de la matrícula del otro. Van al final del PDF (8 como mucho).</p>'
      + `<div class="acc-photos">${list}</div>`
      + (report.status === 'draft' && (report.photos || []).length < 8
        ? '<input type="file" id="accPhotoFile" accept="image/*" multiple hidden data-on-change="AccidentReport.addPhotos()">'
          + '<button type="button" class="btn-secondary" data-on-click="AccidentReport.pickPhotos()">Añadir fotos</button>' : '');
  }

  function signHtml() {
    const signed = report.signed || {};
    const preview = '<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.viewDraft()">Ver el PDF</button>';
    if (report.status === 'done') {
      // where the browser cannot draw a PDF inside the app (Android), «Abrir» would only lead to the download: the download leads
      const inline = typeof canShowPdfInline !== 'function' || canShowPdfInline();
      return '<div class="acc-done"><h4>Parte firmado por los dos</h4>'
        + '<p>El PDF está en los documentos del coche. Envíaselo también al otro conductor si ha firmado en este móvil, y a tu compañía de seguros cuando des el parte.</p>'
        + '<div class="acc-qr-actions">'
        + (inline ? '<button type="button" class="btn-primary" data-on-click="AccidentReport.viewDone()">Abrir el PDF</button>' : '')
        + (canShareFiles() ? '<button type="button" class="btn-secondary" data-on-click="AccidentReport.sharePdf()">Compartir el PDF</button>' : '')
        + `<a class="${inline ? 'btn-secondary' : 'btn-primary'}" href="${esc(report.document_url)}" download="${esc(pdfName())}">${esc(t('Descargar el PDF'))}</a>`
        + '</div></div>';
    }
    if (report.status === 'draft') {
      const warn = inviteAlive() && !report.invite.ready ? '<p class="acc-warn">El otro conductor aún no ha dicho que ha terminado su parte.</p>' : '';
      return '<p class="acc-hint">Revisad el parte entre los dos. Cuando esté bien, pasadlo a firmar: desde entonces ya no se puede cambiar sin volver a firmar.</p>'
        + warn + F().summaryHtml(model, 'accSketchView') + '<div class="acc-qr-actions">' + preview
        + '<button type="button" class="btn-primary" data-on-click="AccidentReport.toSigning()">Pasar a firmar</button></div>';
    }
    const padFor = (side, label) => {
      if (signed[side]) return `<p class="acc-status acc-ok">${esc(t('{who} ha firmado.', { who: label }))}</p>`;
      if (side === 'b' && inviteAlive()) return `<p class="acc-status" role="status">${esc(t('El conductor B firma en su móvil. Esperando su firma…'))}</p>`;
      return `<canvas class="acc-sign" id="accSign_${side}"></canvas><div class="acc-pad-actions">`
        + `<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.clearSign('${side}')">Borrar</button>`
        + `<button type="button" class="btn-sm btn-primary" data-on-click="AccidentReport.sign('${side}')">Firmar</button></div>`;
    };
    return '<p class="acc-hint">Cada conductor lee el parte y firma en su recuadro. Firmar no es admitir la culpa: es confirmar lo que dice el parte.</p>'
      + F().summaryHtml(model, 'accSketchView')
      + `<fieldset class="acc-block acc-side-a"><legend><span class="acc-num">15</span>Firma del conductor A</legend>${padFor('a', t('El conductor A'))}</fieldset>`
      + `<fieldset class="acc-block acc-side-b"><legend><span class="acc-num">15</span>Firma del conductor B</legend>${padFor('b', t('El conductor B'))}</fieldset>`
      + '<div class="acc-qr-actions">' + preview
      + '<button type="button" class="btn-sm btn-secondary" data-on-click="AccidentReport.backToEdit()">Volver a editar</button></div>';
  }

  function wireSign() {
    F().drawSketch(byId('accSketchView'), F().get(model, 'sketch.strokes'));
    for (const side of ['a', 'b']) {
      const c = byId('accSign_' + side);
      if (c) pads[side] = F().pad(c, { width: 2.4 });
    }
  }

  // ───────────────────────── buttons ─────────────────────────
  async function guarded(fn) {
    if (busy) return;
    busy = true;
    try { await fn(); } catch (e) { showToast('Sin conexión.', 'error', 4000); } finally { busy = false; }
  }

  function next() {
    guarded(async () => {
      if (report.status === 'draft' && !await save()) return;
      if (step < STEPS.length - 1) { step += 1; render(); }
    });
  }
  function back() {
    guarded(async () => {
      if (report.status === 'draft') await save();
      if (step > 0) { step -= 1; render(); }
    });
  }

  function invite() {
    guarded(async () => {
      collect();
      await save();
      const r = await api('POST', `/${report.id}/invite`);
      if (!r.ok) { showToast(r.data.detail || 'No se pudo hacer el enlace.', 'error', 5000); return; }
      qr = r.data;
      const d = await api('GET', `/${report.id}`);
      if (d.ok) report = d.data;
      render();
    });
  }
  function takeOver() {
    guarded(async () => {
      const r = await api('DELETE', `/${report.id}/invite`);
      if (!r.ok) return;
      report = r.data;
      model.b = F().clone(report.data.b);
      bHere = true; qr = null;
      render();
    });
  }
  function fillHere() { bHere = true; render(); }
  async function copyLink() {
    try { await navigator.clipboard.writeText(qr.url); showToast('Enlace copiado.', 'success', 3000); } catch (e) { showToast(qr.url, 'info', 8000); }
  }
  async function sendLink() {
    try { await navigator.share({ title: t('Parte amistoso'), url: qr.url }); } catch (e) { /* closed by the user */ }
  }

  function undoSketch() { if (pads.sketch) pads.sketch.undo(); }
  function clearSketch() { if (pads.sketch) pads.sketch.clear(); }

  function pickPhotos() { byId('accPhotoFile').click(); }
  // the photo is made smaller on the phone (1600 px, JPEG): faster to send at the scene and a lighter PDF
  function shrink(file) {
    return new Promise((resolve) => {
      const img = new Image();
      const url = URL.createObjectURL(file);
      img.onload = () => {
        const k = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight));
        const c = document.createElement('canvas');
        c.width = Math.round(img.naturalWidth * k); c.height = Math.round(img.naturalHeight * k);
        c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        c.toBlob((b) => resolve(b || file), 'image/jpeg', 0.82);
      };
      img.onerror = () => { URL.revokeObjectURL(url); resolve(file); };
      img.src = url;
    });
  }
  function addPhotos() {
    guarded(async () => {
      const files = Array.from(byId('accPhotoFile').files || []);
      for (const file of files) {
        const form = new FormData();
        form.append('file', await shrink(file), 'foto.jpg');
        const r = await api('POST', `/${report.id}/photos`, form, true);
        if (!r.ok) { showToast(r.data.detail || 'No se pudo subir la foto.', 'error', 5000); break; }
        report = r.data;
      }
      render();
    });
  }
  function deletePhoto(id) {
    guarded(async () => {
      const r = await api('DELETE', `/${report.id}/photos/${Number(id)}`);
      if (r.ok) { report = r.data; render(); }
    });
  }

  function toSigning() {
    guarded(async () => {
      if (!await save()) return;
      const r = await api('POST', `/${report.id}/signing`);
      if (!r.ok) { showToast(r.data.detail || 'No se pudo pasar a firmar.', 'error', 5000); return; }
      report = r.data;
      render();
    });
  }
  function backToEdit() {
    guarded(async () => {
      if (!await confirmDialog('¿Volver a editar el parte? Las firmas que haya se borran y habrá que firmar otra vez.', { confirmText: 'Volver a editar' })) return;
      const r = await api('DELETE', `/${report.id}/signing`);
      if (r.ok) { report = r.data; model = F().clone(report.data); render(); }
    });
  }
  function clearSign(side) { if (pads[side]) pads[side].clear(); }
  function sign(side) {
    guarded(async () => {
      const p = pads[side];
      if (!p || p.empty()) { showToast('Firma en el recuadro antes de seguir.', 'error', 4000); return; }
      const r = await api('POST', `/${report.id}/sign`, { side, png: p.png(), hash: report.hash });
      if (!r.ok) {
        showToast(r.data.detail || 'No se pudo guardar la firma.', 'error', 6000);
        const d = await api('GET', `/${report.id}`);
        if (d.ok) { report = d.data; render(); }
        return;
      }
      report = r.data;
      if (report.status === 'done') { showToast('Parte firmado. El PDF está en los documentos del coche.', 'success', 6000); loadList(); }
      render();
    });
  }
  // ── the signed PDF: shown in the app's own viewer (a new tab does nothing visible in an installed app on some phones), shared
  // as a file where the browser can (not Firefox for Android), and always downloadable ──
  const pdfName = () => `parte-amistoso-${(model.accident && model.accident.date) || 'accidente'}.pdf`;   // i18n-ok: a file name
  function canShareFiles() {
    try {
      return typeof navigator.canShare === 'function'
        && navigator.canShare({ files: [new File(['%PDF'], 'parte.pdf', { type: 'application/pdf' })] });
    } catch (e) { return false; }
  }
  async function fetchPdf() {
    if (!report || report.status !== 'done' || !report.document_url) return null;
    if (pdfFile && pdfFile.url === report.document_url) return pdfFile.file;
    const res = await fetch(report.document_url);
    if (!res.ok) return null;
    pdfFile = { url: report.document_url, file: new File([await res.blob()], pdfName(), { type: 'application/pdf' }) };
    return pdfFile.file;
  }
  function viewer(url, subtitle) {
    if (typeof openFileViewer === 'function') openFileViewer(url, t('Parte amistoso'), 'application/pdf', subtitle || '');
    else window.location.href = url;
  }
  function viewDone() { viewer(report.document_url, t('Firmado')); }
  function viewDraft() { viewer(`${base()}/${report.id}/pdf?t=${Date.now()}`, t('Borrador')); }
  function viewSigned(id) {
    const row = listed[id];
    if (row && row.document_url) viewer(row.document_url, t('Firmado'));
  }
  async function sharePdf() {
    let file = pdfFile && pdfFile.url === report.document_url ? pdfFile.file : null;
    try {
      if (!file) file = await fetchPdf();
      if (!file) { showToast('No se pudo leer el PDF.', 'error', 5000); return; }
      await navigator.share({ files: [file], title: t('Parte amistoso') });
    } catch (e) {
      if (e && e.name === 'AbortError') return;                    // closed by the user
      // the tap went stale while the PDF was downloading, or the browser refused: say so, and the download button stays
      showToast('No se pudo compartir el PDF. Usa «Descargar el PDF» y envíalo desde tus archivos.', 'error', 7000);
    }
  }

  window.AccidentReport = {
    loadList, start, open, close, remove, next, back, invite, takeOver, fillHere, copyLink, sendLink, undoSketch, clearSketch,
    pickPhotos, addPhotos, deletePhoto, toSigning, backToEdit, clearSign, sign, sharePdf, viewDone, viewDraft, viewSigned,
  };
})();
