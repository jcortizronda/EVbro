/* EVbro — Maintenance: attached invoices and receipts.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let targetLogIdForInvoiceUpload = null;

async function uploadMaintenanceInvoiceFile(logId, file) {
  const formData = new FormData();
  const data = await readUploadFile(file);                 // features/vehicle-documents.js: a clear message for files that cannot be read (cloud)
  if (!data) return null;
  formData.append('file', data, file.name);

  const res = await fetch(`/api/maintenance/logs/${logId}/invoice`, {
    method: 'POST',
    body: formData
  });

  if (!res.ok) {
    const err = await res.json();
    throw new Error(err.detail || 'No se pudo subir la factura.');
  }
  return await res.json();
}

function triggerAttachInvoice(logId) {
  targetLogIdForInvoiceUpload = logId;
  const fileInput = document.getElementById('directInvoiceUploadInput');
  if (fileInput) {
    fileInput.value = '';
    fileInput.click();
  }
}

async function handleDirectInvoiceSelected(event) {
  const file = event.target.files && event.target.files[0];
  if (!file || !targetLogIdForInvoiceUpload) return;

  const logId = targetLogIdForInvoiceUpload;
  try {
    if (await uploadMaintenanceInvoiceFile(logId, file)) {
      showToast('Factura guardada.', 'success');
      loadMaintenanceLogs();
    }
  } catch (err) {
    showToast(t('No se pudo subir la factura: {p0}', {p0: err.message}), 'error', 7000);
  } finally {
    targetLogIdForInvoiceUpload = null;
    event.target.value = '';
  }
}

async function deleteMaintenanceInvoice(logId) {
  if (!await confirmDialog("¿Borrar la factura?", { confirmText: 'Borrar', danger: true })) return;

  try {
    await apiJson('DELETE', `/api/maintenance/logs/${logId}/invoice`);
    showToast('Factura borrada.', 'success');
    loadMaintenanceLogs();
  } catch (e) {
    // an answer with an error status (e.status) or no answer at all
    showToast(e.status ? 'No se pudo borrar la factura.' : 'Sin conexión.', 'error');
  }
}

function openInvoiceViewer(logId, filename, contentType, itemName) {
  openFileViewer(`/api/maintenance/logs/${logId}/invoice?t=${Date.now()}`, filename || 'Factura de mantenimiento', contentType,
    itemName ? t('Intervención: {p0}', {p0: itemName}) : '');
}

/**
 * Whether this browser draws a PDF inside a page. Browsers on Android cannot (Chrome there opens a PDF only as a whole page, never
 * inside a frame): the frame stays grey, so the viewer offers the download instead.
 */
function canShowPdfInline() {
  if (navigator.pdfViewerEnabled === false) return false;
  return !/Android/i.test(navigator.userAgent || '');
}

/**
 * Shows a PDF or an image of the app (invoice, car document) inside the app, with a download button. It registers a history entry so
 * that «atrás» on the phone closes the viewer instead of leaving (and restarting) the application.
 */
function openFileViewer(url, filename, contentType, subtitle) {
  const titleElem = document.getElementById('invoiceViewerTitle');
  const subElem = document.getElementById('invoiceViewerSubtitle');
  const dlBtn = document.getElementById('invoiceViewerDownloadBtn');
  const contentBox = document.getElementById('invoiceViewerContent');

  if (titleElem) titleElem.innerText = filename || 'Documento';
  if (subElem) subElem.innerText = subtitle || '';
  if (dlBtn) {
    dlBtn.href = url;
    dlBtn.download = filename || 'documento';
  }

  const isPdf = (contentType || '').includes('pdf') || (filename || '').toLowerCase().endsWith('.pdf');
  const noInline = isPdf && !canShowPdfInline();
  if (dlBtn) dlBtn.hidden = noInline;                 // the card below carries the download, as the main action

  if (contentBox) {
    contentBox.innerHTML = '';
    if (noInline) {
      const card = document.createElement('div');
      card.className = 'file-viewer-nopdf';
      const text = document.createElement('p');
      text.textContent = t('Este móvil no enseña los PDF dentro de la app. Descárgalo para verlo con el lector de PDF del móvil.');
      const link = document.createElement('a');
      link.className = 'btn-primary';
      link.href = url;
      link.download = /\.pdf$/i.test(filename || '') ? filename : `${filename || 'documento'}.pdf`;
      link.textContent = t('Descargar el PDF');
      card.append(text, link);
      contentBox.appendChild(card);
    } else if (isPdf) {
      const iframe = document.createElement('iframe');
      iframe.src = url;
      iframe.style.width = '100%';
      iframe.style.height = '72vh';
      iframe.style.border = 'none';
      iframe.style.borderRadius = '6px';
      contentBox.appendChild(iframe);
    } else {
      const img = document.createElement('img');
      img.src = url;
      img.alt = filename;
      img.style.maxWidth = '100%';
      img.style.maxHeight = '72vh';
      img.style.objectFit = 'contain';
      img.style.borderRadius = '6px';
      img.style.boxShadow = '0 6px 20px rgba(0,0,0,0.6)';
      contentBox.appendChild(img);
    }
  }

  document.getElementById('invoiceViewerModal').classList.add('open');     // «back» and Escape close it (core/modals.js)
}

function closeInvoiceViewerModal() {
  const modal = document.getElementById('invoiceViewerModal');
  if (!modal.classList.contains('open')) return;
  const contentBox = document.getElementById('invoiceViewerContent');
  if (contentBox) contentBox.innerHTML = '';
  modal.classList.remove('open');
}
