/* EVbro — Reusable toasts and action sheets.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

// Helper for floating toast notifications (Dynamic Island / iOS style)
// Long enough to be read (accessibility audit, 27-11-2026: 115 calls used 3.5 s, 37 of them errors): at least 5 s, errors 8 s,
// and longer texts a little more. A tap still dismisses any of them at once.
function readableDuration(text, type, duration) {
  const floor = type === 'error' ? 8000 : type === 'warning' ? 6500 : 5000;
  return Math.max(duration || 0, floor, Math.min(12000, 2500 + (text || '').length * 60));
}

/** A failed API answer in words a person understands: the server's own text when it gives one (validation errors come already
 *  translated, api/errors.py), otherwise by status. Used by the forms (QA audit of 27-11-2026, M3: «No se pudo guardar: 500»,
 *  «Unexpected token…», pydantic's English). `data` is the parsed body, or {} when it was not JSON (a proxy's HTML page). */
function apiErrorText(res, data) {
  const detail = data && data.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) return detail.map((d) => d && d.msg).filter(Boolean).join(' · ') || t('Revisa los datos introducidos.');
  const status = res && res.status;
  if (status === 403) return t('No tienes permiso para hacer esto.');
  if (status === 404) return t('Ya no existe.');
  if (status === 413) return t('Es demasiado grande.');
  if (status === 429) return t('Demasiados intentos. Espera un momento.');
  if (status >= 500) return t('El servidor ha tenido un problema. Inténtalo de nuevo en un momento.');
  return t('No se pudo completar ({p0}).', { p0: status || '?' });
}

/** The body of a successful answer; a failed one throws its status (for `fetch(…).then(okJson)` in the loaders). */
function okJson(res) {
  if (!res.ok) throw new Error(res.status);
  return res.json();
}

/** A failed read (an Error thrown with «HTTP 500», a status, or the browser's own words) said for a person (QA audit M2). */
function readableError(err) {
  const text = String((err && err.message) || err || '');
  for (const [pattern, words] of TECHNICAL_ERRORS) if (pattern.test(text)) return words();
  const status = Number((/^(?:HTTP\s*)?(\d{3})$/.exec(text.trim()) || [])[1]);
  if (status) return apiErrorText({ status }, null);
  if (/TypeError|ReferenceError|is not a function|undefined/.test(text)) return t('el servidor no ha respondido bien');
  return text;
}

// What the browser says when a request never got an answer, or got one that was not JSON: not for a person to read
const TECHNICAL_ERRORS = [
  [/Failed to fetch|NetworkError|Load failed|network error/i, () => t('sin conexión con el servidor')],
  [/Unexpected token|is not valid JSON|JSON\.parse|SyntaxError/i, () => t('el servidor no ha respondido bien')],
  [/timed out|TimeoutError|signal is aborted|AbortError/i, () => t('el servidor tarda demasiado en contestar')],
];

/** Writes `text` in the open window's error box (created above its buttons the first time); false when there is no window to hold it.
 *  The box empties as soon as the person types again or the window opens anew (core/modals.js). */
function formError(modal, text) {
  if (!modal || !text) return false;
  let box = modal.querySelector('.form-error[data-auto]');
  if (!box) {
    box = document.createElement('div');
    box.className = 'auth-error form-error';
    box.dataset.auto = '1';
    box.setAttribute('role', 'alert');
    const actions = modal.querySelector('.modal-actions');
    if (actions) actions.before(box);
    else (modal.querySelector('.modal-content') || modal).append(box);
  }
  box.textContent = text;
  box.hidden = false;
  box.scrollIntoView({ block: 'nearest' });
  return true;
}

/** A form field that is wrong, tied to what is wrong (accessibility audit A3b: the forms said it in a notice that named no field).
 *  The field gets `aria-invalid`, the message goes right under it with an id its `aria-describedby` points to, and the focus moves to
 *  it (validations stop at the first wrong one). Typing in it clears it,
 *  and so does opening its window again (core/modals.js). `field` is an element or an id; returns false, so a validation can
 *  `return fieldError(…)`. A field in a folded section must be shown first by the caller (the car sheet: vpRevealField). */
function fieldError(field, message) {
  const el = typeof field === 'string' ? document.getElementById(field) : field;
  if (!el) { showToast(message, 'warning'); return false; }
  if (!el.id) el.id = `fld${Math.random().toString(36).slice(2, 8)}`;
  const msgId = `${el.id}Error`;
  let msg = document.getElementById(msgId);
  if (!msg) {
    msg = document.createElement('span');
    msg.className = 'field-error';
    msg.id = msgId;
    // after the field, or after its wrapping label (inside it the message would become part of the field's name) or the row it
    // shares with its «Mostrar» button (inside it the message became a third column and squeezed the field)
    (el.closest('label, .acc-password-row') || el).after(msg);
  }
  msg.textContent = endSentence(message);
  msg.hidden = false;
  el.setAttribute('aria-invalid', 'true');
  const described = (el.getAttribute('aria-describedby') || '').split(/\s+/).filter((x) => x && x !== msgId);
  el.setAttribute('aria-describedby', [...described, msgId].join(' '));
  if (!el._fieldErrorWatch) {
    el._fieldErrorWatch = true;
    const clear = () => clearFieldError(el);
    el.addEventListener('input', clear);
    el.addEventListener('change', clear);
  }
  el.focus({ preventScroll: true });          // validations stop at the first wrong field, so this is it
  el.scrollIntoView({ block: 'center', behavior: 'smooth' });
  return false;
}

/** Undoes fieldError() on one field. */
function clearFieldError(el) {
  if (!el || el.getAttribute('aria-invalid') !== 'true') return;
  el.removeAttribute('aria-invalid');
  const msgId = `${el.id}Error`;
  const rest = (el.getAttribute('aria-describedby') || '').split(/\s+/).filter((x) => x && x !== msgId);
  if (rest.length) el.setAttribute('aria-describedby', rest.join(' ')); else el.removeAttribute('aria-describedby');
  const msg = document.getElementById(msgId);
  if (msg) { msg.hidden = true; msg.textContent = ''; }
}

/** Every wrong field of a form back to normal (a window opened again, a form reset). */
function clearFieldErrors(root) {
  if (root) root.querySelectorAll('[aria-invalid="true"]').forEach(clearFieldError);
}

/** Every notice is a sentence that ends with a full stop (dialogs audit D-H10: 18 had none). Nothing is added after a text that
 *  already ends in punctuation, also inside closing quotes («…hecho.»), so it never doubles. */
function endSentence(text) {
  const value = String(text ?? '').trimEnd();
  if (!value || /[.!?…:;,]["'»”)\]]*$/.test(value)) return value;
  return `${value}.`;
}

function showToast(message, type = 'info', duration = 3500) {
  if (typeof message === 'string') {
    for (const [pattern, words] of TECHNICAL_ERRORS) {
      if (pattern.test(message)) { message = message.replace(/(:\s*)?(TypeError|SyntaxError|Error)?:?\s*[^:]*$/, (m, sep) => `${sep || ': '}${words()}`); break; }
    }
  }
  // A window is open: its error or warning goes inside it, above its buttons, where the person is looking (dialogs audit, step 5:
  // 14 windows told their errors in a notice at the top of the screen, behind the window)
  if ((type === 'error' || type === 'warning') && window.EvbroModals && formError(window.EvbroModals.top(), endSentence(stripEmoji(message)))) return null;
  let container = document.getElementById('appToastContainer');
  if (!container) {
    container = document.createElement('div');
    container.id = 'appToastContainer';
    container.className = 'app-toast-container';
    document.body.appendChild(container);
  }
  // Read out by screen readers: errors at once, the rest when the reader is free
  container.setAttribute('role', 'status');
  container.setAttribute('aria-live', 'polite');

  const icons = {
    'success': icon('check', 20),
    'error': icon('x', 20),
    'loading': '<span class="toast-spinner"></span>',
    'info': icon('info', 20),
    'warning': icon('alert', 20)
  };

  // The same text twice in a row is one notice: the existing toast is kept (its timer restarts below) instead of a second one
  const text = endSentence(stripEmoji(message));
  if (type !== 'loading') duration = readableDuration(text, type, duration);
  const twin = [...container.querySelectorAll('.app-toast')].find((t) => t.dataset.text === text && t.dataset.live === '1');
  if (twin && type !== 'loading') {
    twin.className = `app-toast toast-${type}`;
    twin.querySelector('.toast-icon').innerHTML = icons[type] || icons.info;
    if (twin._dismiss) twin._dismiss.renew(duration);
    return twin._dismiss;
  }
  // At most three notices on screen: the oldest goes
  const live = [...container.querySelectorAll('.app-toast')].filter((t) => t.dataset.live === '1');
  while (live.length >= 3) live.shift().remove();

  const toast = document.createElement('div');
  toast.className = `app-toast toast-${type}`;
  if (type === 'error') toast.setAttribute('role', 'alert');
  toast.dataset.text = text;
  toast.dataset.live = '1';
  toast.innerHTML = `
    <span class="toast-icon">${icons[type] || icons.info}</span>
    <span class="u-flex-1_line-height-1p4">${escapeHtml(text)}</span>
  `;
  toast.addEventListener('click', () => { toast.dataset.live = '0'; toast.remove(); });   // a tap dismisses it

  container.appendChild(toast);

  if (navigator.vibrate) {
    try {
      navigator.vibrate(type === 'error' ? [40, 50, 40] : [25]);
    } catch(e) {}
  }

  // The timer stops while the pointer or the focus is on the toast, so it can be read to the end (accessibility audit B3, WCAG 2.2.1)
  let timer = null;
  let deadline = 0;
  let hovered = false;
  let focused = false;
  const driftAway = () => {
    toast.dataset.live = '0';
    toast.style.opacity = '0';
    toast.style.transform = 'translateY(-12px) scale(0.95)';
    setTimeout(() => toast.remove(), 262);
  };
  const start = (ms) => {
    if (timer) clearTimeout(timer);
    timer = null;
    if (!deadline || hovered || focused) return;
    timer = setTimeout(driftAway, ms);
  };
  const arm = (ms, kind) => {
    deadline = kind !== 'loading' && ms > 0 ? Date.now() + ms : 0;
    start(ms);
  };
  const hold = (on, which) => {
    if (which === 'pointer') hovered = on; else focused = on;
    if (hovered || focused) { if (timer) clearTimeout(timer); timer = null; return; }
    if (!deadline) return;
    const left = Math.max(2000, deadline - Date.now());       // a little time to move away before it goes
    deadline = Date.now() + left;
    start(left);
  };
  toast.addEventListener('mouseenter', () => hold(true, 'pointer'));
  toast.addEventListener('mouseleave', () => hold(false, 'pointer'));
  toast.addEventListener('focusin', () => hold(true, 'focus'));
  toast.addEventListener('focusout', () => hold(false, 'focus'));
  arm(duration, type);

  const handle = {
    update: (newMsg, newType = 'info', newDuration = 3500) => {
      const newText = endSentence(stripEmoji(newMsg));
      toast.className = `app-toast toast-${newType}`;
      toast.dataset.text = newText;
      toast.innerHTML = `
        <span class="toast-icon">${icons[newType] || icons.info}</span>
        <span class="u-flex-1_line-height-1p4">${escapeHtml(newText)}</span>
      `;
      arm(newDuration, newType);
    },
    renew: (ms) => arm(ms, 'info'),
    remove: () => {
      if (timer) clearTimeout(timer);
      toast.dataset.live = '0';
      toast.remove();
    },
    get alive() { return toast.isConnected && toast.dataset.live === '1'; },
  };
  toast._dismiss = handle;
  return handle;
}

// ───────────────────────── App dialogs (instead of the browser's alert / confirm / prompt) ─────────────────────────
let appDialogResolver = null;

/** Opens the app's own dialog and resolves with the button pressed (true/false) or, with an input, the text or null. */
function openAppDialog({ title = '', message = '', confirmText = 'Aceptar', cancelText = 'Cancelar', danger = false, input = null }) {
  const modal = document.getElementById('appDialog');
  if (!modal) return Promise.resolve(input ? null : false);
  if (appDialogResolver) appDialogResolver(input ? null : false);          // a dialog on top of a dialog: the first one is cancelled
  document.getElementById('appDialogTitle').textContent = title;
  document.getElementById('appDialogTitle').hidden = !title;
  const messageEl = document.getElementById('appDialogMessage');
  messageEl.textContent = message;
  messageEl.hidden = !message;
  const field = document.getElementById('appDialogInput');
  field.hidden = !input;
  if (input) {
    field.type = input.type || 'text';
    field.value = input.value || '';
    field.placeholder = input.placeholder || '';
    field.setAttribute('inputmode', input.inputmode || 'text');
    field.setAttribute('autocomplete', input.autocomplete || 'off');
    field.maxLength = input.maxLength || 200;
  }
  const ok = document.getElementById('appDialogOk');
  ok.textContent = confirmText;
  ok.className = danger ? 'btn-danger' : 'btn-primary';
  const cancel = document.getElementById('appDialogCancel');
  cancel.textContent = cancelText;
  cancel.hidden = cancelText === null;
  modal.classList.add('open');
  // With a red button the focus starts on «Cancelar»: Enter, or a key held from the click that opened it, must not delete (dialogs
  // audit 2.4b). A field still takes it first (typing is the answer).
  const first = input ? field : (danger && !cancel.hidden ? cancel : ok);
  setTimeout(() => first.focus(), 50);
  return new Promise((resolve) => {
    appDialogResolver = (value) => {
      appDialogResolver = null;
      modal.classList.remove('open');
      field.value = '';                  // what was typed (the stored PIN, in three places) is not left in a hidden field (QA of 30-11-2026)
      resolve(value);
    };
  });
}

function appDialogAnswer(accepted) {
  if (!appDialogResolver) return;
  const field = document.getElementById('appDialogInput');
  const withInput = field && !field.hidden;
  appDialogResolver(withInput ? (accepted ? field.value : null) : Boolean(accepted));
}

/** Splits «¿Borrar este gasto? No se puede deshacer.» into the question, which becomes the title, and the rest (dialogs audit 2.4a:
 *  24 confirmations had no title and showed the question as plain text). A message without «?» is left whole. */
function splitQuestion(message) {
  const text = String(message ?? '').trim();
  const end = text.indexOf('?');
  if (end < 0) return { title: '', message: text };
  return { title: text.slice(0, end + 1).trim(), message: text.slice(end + 1).trim() };
}

/** «¿Seguro?» → true/false. Without a `title`, the question at the start of the message becomes the title. */
function confirmDialog(message, { title = '', confirmText = 'Aceptar', cancelText = 'Cancelar', danger = false } = {}) {
  // Translated whole before it is split: the page translates a text by its full Spanish sentence (core/i18n.js), not by halves
  if (!title) ({ title, message } = splitQuestion(typeof t === 'function' ? t(message) : message));
  return openAppDialog({ title, message, confirmText, cancelText, danger });
}

/** A short piece of text (or null when cancelled). `type` can be 'password'. */
function promptDialog(message, { title = '', confirmText = 'Aceptar', cancelText = 'Cancelar', type = 'text', inputmode = 'text', placeholder = '', value = '', maxLength = 200, autocomplete = 'off', danger = false } = {}) {
  return openAppDialog({ title, message, confirmText, cancelText, danger, input: { type, inputmode, placeholder, value, maxLength, autocomplete } });
}

/** Something to read and close; prefer a toast for short transient notices. */
function alertDialog(message, { title = '', confirmText = 'Entendido' } = {}) {
  return openAppDialog({ title, message, confirmText, cancelText: null });
}

document.addEventListener('keydown', (e) => {
  if (!appDialogResolver) return;
  if (e.key === 'Escape') { e.preventDefault(); appDialogAnswer(false); }
  else if (e.key === 'Enter' && e.target && e.target.id === 'appDialogInput') { e.preventDefault(); appDialogAnswer(true); }
});

// Native-style action sheets for direct commands on a phone
function openActionSheet(title, subtitle, actions) {
  const modal = document.getElementById('nativeActionSheetModal');
  const titleEl = document.getElementById('actionSheetTitle');
  const subEl = document.getElementById('actionSheetSubtitle');
  const cont = document.getElementById('actionSheetButtonsContainer');
  if (!modal || !cont) return;

  if (titleEl) titleEl.innerText = title;
  if (subEl) subEl.innerText = subtitle || '';

  cont.innerHTML = actions.map(act => `
    <button type="button" class="action-sheet-btn ${act.type || ''}" data-on-click="${act.action}">
      <div class="u-flex-1">
        <div class="u-font-weight-700">${act.label}</div>
        ${act.desc ? `<div class="u-font-size-var-fs-sm_opacity-0p75_font-weight-normal_margin-top-1px">${act.desc}</div>` : ''}
      </div>
    </button>
  `).join('');

  modal.classList.add('open');
  if (navigator.vibrate) try { navigator.vibrate([20]); } catch(e) {}
}

function closeActionSheet() {
  const modal = document.getElementById('nativeActionSheetModal');
  if (modal) modal.classList.remove('open');
}

/** Escapes server text before putting it in a toast (which uses innerHTML). */
/**
 * A Date from a value the server sent. The server stores and serialises times in UTC WITHOUT a zone ("2026-10-29T20:49:45"), and a
 * browser reads such a string as local time, which showed every history in UTC. A date-only value ("2026-10-29") stays a calendar day,
 * a value with a zone (Z or ±hh:mm) and a number (epoch ms) are used as they are.
 */
function serverDate(value) {
  if (value instanceof Date || typeof value === 'number') return new Date(value);
  const text = String(value ?? '');
  const naiveDateTime = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(text) && !/(Z|[+-]\d{2}:?\d{2})$/.test(text);
  return new Date(naiveDateTime ? `${text.replace(' ', 'T')}Z` : text);
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}


/**
 * Dynamic inline styles without `style="…"` (the page's CSP has no 'unsafe-inline' for styles): a template writes
 * `data-css="width:37%; height:4px"` and, once in the DOM, this sets each declaration through the CSSOM, which the policy allows.
 * Values come from numbers we compute, never from user text. Call it on the container right after setting innerHTML.
 */
function applyDataStyles(root) {
  if (!root) return;
  const nodes = root.matches && root.matches('[data-css]') ? [root] : [];
  root.querySelectorAll('[data-css]').forEach((n) => nodes.push(n));
  nodes.forEach((el) => {
    el.dataset.css.split(';').forEach((decl) => {
      const i = decl.indexOf(':');
      if (i > 0) el.style.setProperty(decl.slice(0, i).trim(), decl.slice(i + 1).trim());
    });
  });
}

/** Tells a screen reader that something about the car changed by itself (accessibility audit of 27-11-2026, M4): locked, unlocked,
 *  charging… The figures are not live regions (every reading would be read out); this says one sentence, only when the value of
 *  `key` changes for the same car. The first value seen for a car is only remembered: opening the app or switching cars says nothing. */
const lastAnnounced = {};
function announceChange(key, value, text) {
  if (value === null || value === undefined || value === '') return;
  const slot = `${typeof currentVin !== 'undefined' ? currentVin : ''}:${key}`;
  const before = lastAnnounced[slot];
  lastAnnounced[slot] = value;
  if (before === undefined || before === value) return;
  const region = document.getElementById('srStatus');
  if (!region) return;
  region.textContent = '';
  setTimeout(() => { region.textContent = text; }, 50);        // emptied first: the same sentence twice is still read
}
