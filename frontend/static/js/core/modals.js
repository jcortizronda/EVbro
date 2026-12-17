/* EVbro — One behaviour for every window (`.modal-overlay`) and for the action sheet (`.action-sheet-overlay`), whichever feature
 * opens it.
 *
 * Each window keeps its own open and close functions; this file only watches when one gains or loses the `open` class and adds
 * what a window must do (accessibility and dialogs audits, 27-11-2026: Escape closed 0 of 34 windows, the phone's «back» left the
 * page instead of closing them, the focus stayed behind the window and Tab went out of it, and 30 had no dialog role):
 *   - it is announced as a dialog (`role`, `aria-modal`, `aria-labelledby` from its first heading);
 *   - the focus goes into it (the field marked `autofocus`, else the first field, else the first button) and back to what had it
 *     when it closes; Tab and Shift+Tab stay inside;
 *   - Escape and the phone's «back» close the top window with its own close button (the one whose `data-on-click` closes it), so
 *     whatever that function tidies up is still done;
 *   - Enter in a single-line field presses the window's main button (dialogs audit 2.3c: only the three forms and the PIN did);
 *   - the page behind is `inert` while a window is open (2.3a): Tab, a screen reader's reading and a stray tap stay in the window;
 *   - a tap outside the card closes a window that is only looked at (dialogs audit 2.3b), never one with fields: each window says
 *     which it is with `data-outside="close"` or `data-outside="keep"` on its overlay, and a window that says nothing is kept open.
 * The app dialog (`#appDialog`, core/feedback.js) already handles its keys and focus: it is only kept in the stack.
 * The action sheet (`#nativeActionSheetModal`, the menu that slides up with the orders for the car) gets the same since the dialogs
 * audit D-H2/D-S2 (accessibility B2): it was outside all of this, so Escape and «back» did not close it and the focus stayed behind.
 * Its focus goes to the sheet itself, not to its first order: a held Enter must not open the boot.
 * A panel that is not an overlay but covers the whole screen while open (an extension's chat on a phone) joins the same stack with
 * `EbroModals.opened(el, close)` and `EbroModals.closed(el)`: «back», Escape, the focus, Tab and `inert` as for a window; `close` is
 * its own close function, which Escape and «back» call (it must end in `EbroModals.closed`). It is open while it is not `hidden`.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  'use strict';

  const stack = [];                     // open windows, the top one last: { el, opener, pushed }
  let closingFromHistory = false;
  const OVERLAYS = '.modal-overlay, .action-sheet-overlay';
  const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  const visible = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length) && !el.closest('[hidden]');
  const focusables = (modal) => [...modal.querySelectorAll(FOCUSABLE)].filter(visible);
  const isAppDialog = (modal) => modal.id === 'appDialog';
  const ownClose = new WeakMap();       // panels that joined the stack through EbroModals.opened(): their own close function
  const isOpen = (modal) => (ownClose.has(modal) ? !modal.hidden : modal.classList.contains('open'));

  function label(modal) {
    if (!modal.getAttribute('role')) modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    if (!modal.getAttribute('aria-labelledby')) {
      const heading = modal.querySelector('h1, h2, h3, h4');
      if (heading) {
        if (!heading.id) heading.id = `${modal.id || 'modal'}Title`;
        modal.setAttribute('aria-labelledby', heading.id);
      }
    }
  }

  /** The button that closes this window with its own function (Cancelar, Cerrar…): the one marked `data-dismiss`, else one whose
   *  handler is a single close call. A handler that does something and then closes («executeCommandDirect(…); closeActionSheet();»,
   *  every order of the action sheet) is never taken for it: Escape would send that order. */
  function closeButton(modal) {
    const marked = [...modal.querySelectorAll('[data-dismiss]')];
    const candidates = marked.length ? marked : [...modal.querySelectorAll('[data-on-click]')]
      .filter((b) => /^\s*[\w.]*(close|cancel|hide)[\w.]*\([^()]*\)\s*;?\s*$/i.test(b.getAttribute('data-on-click')));
    return candidates.find(visible) || candidates[0] || null;
  }

  function requestClose(modal) {
    if (isAppDialog(modal)) {
      if (typeof appDialogAnswer === 'function') appDialogAnswer(false);
      return;
    }
    if (ownClose.has(modal)) { ownClose.get(modal)(); return; }
    const button = closeButton(modal);
    if (button) button.click();
    else modal.classList.remove('open');
  }

  /** The page behind the top window, made `inert`: every sibling of the window and of each of its ancestors up to <body>, except the
   *  live regions that must still be heard and seen (toasts, the server's banners, the screen-reader line) and the sign-in screen,
   *  which a lapsed session puts over everything, open window or not. Only what this file made inert is released, so an element
   *  inert for another reason stays so. */
  const NEVER_INERT = new Set(['appToastContainer', 'srStatus', 'authOverlay']);
  let madeInert = [];
  function syncInert() {
    madeInert.forEach((el) => { el.inert = false; });
    madeInert = [];
    for (let i = stack.length - 1; i >= 0; i--) {            // windows removed from the page while open do not count
      if (!stack[i].el.isConnected) stack.splice(i, 1);
    }
    const top = stack[stack.length - 1];
    if (!top) return;
    for (let node = top.el; node && node !== document.body && node.parentElement; node = node.parentElement) {
      for (const sibling of node.parentElement.children) {
        if (sibling === node || sibling.inert || NEVER_INERT.has(sibling.id) || /^(SCRIPT|STYLE|TEMPLATE)$/.test(sibling.tagName)) continue;
        sibling.inert = true;
        madeInert.push(sibling);
      }
    }
  }

  /** The window's own error box (core/feedback.js, formError) starts empty each time it opens and empties when the person types. */
  function clearFormError(modal) {
    const box = modal && modal.querySelector('.form-error[data-auto]');
    if (box) { box.hidden = true; box.textContent = ''; }
  }
  // …and its wrong fields (fieldError, accessibility audit A3b) too, when it opens again
  const clearFields = (modal) => { if (modal && typeof clearFieldErrors === 'function') clearFieldErrors(modal); };
  document.addEventListener('input', (e) => clearFormError(e.target.closest && e.target.closest('.modal-overlay')));

  function opened(modal) {
    if (stack.some((s) => s.el === modal)) return;
    clearFormError(modal);
    clearFields(modal);
    const entry = { el: modal, opener: document.activeElement, pushed: false, at: Date.now() };
    stack.push(entry);
    syncInert();
    if (isAppDialog(modal)) return;
    label(modal);
    // The phone's «back» closes the window instead of leaving the page (as the expanded map does, core/map.js)
    try { history.pushState({ evbroModal: modal.id || true }, ''); entry.pushed = true; } catch (e) { /* not available */ }
    // The window is visible once the class has applied: then the focus goes in
    requestAnimationFrame(() => setTimeout(() => {
      if (!isOpen(modal) || modal.contains(document.activeElement)) return;
      const target = modal.querySelector('[data-initial-focus]') || modal.querySelector('[autofocus]:not([disabled])') || focusables(modal).find((el) => /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName))
        || focusables(modal)[0];
      if (target) target.focus({ preventScroll: true });
    }, 30));
  }

  function closed(modal) {
    const i = stack.findIndex((s) => s.el === modal);
    if (i < 0) return;
    const [entry] = stack.splice(i, 1);
    syncInert();
    if (entry.pushed && !closingFromHistory && history.state && history.state.evbroModal) {
      // Closed with its own button: the entry «back» would have used goes too, quietly
      ignoreNextPop = true;
      history.back();
    }
    // A window opened from inside this one (an order of the action sheet that asks for the PIN) gives the focus back to what opened
    // this one: its own opener is now hidden
    stack.forEach((s) => { if (s.opener && modal.contains(s.opener)) s.opener = entry.opener; });
    const opener = entry.opener;
    if (opener && document.contains(opener) && typeof opener.focus === 'function' && !stack.length) {
      setTimeout(() => opener.focus({ preventScroll: true }), 0);
    }
  }

  /** The window on top, for core/feedback.js: none when it is the app dialog (a confirmation has no form) or a panel that joined
   *  through EbroModals.opened() (it has no form error box: its errors stay toasts). */
  window.EvbroModals = { top: () => { const t = stack[stack.length - 1]; return t && !isAppDialog(t.el) && t.el.classList.contains('open') ? t.el : null; } };

  let ignoreNextPop = false;
  window.addEventListener('popstate', () => {
    if (ignoreNextPop) { ignoreNextPop = false; return; }
    const top = stack[stack.length - 1];
    if (!top || !top.pushed) return;
    closingFromHistory = true;
    try { requestClose(top.el); } finally { closingFromHistory = false; }
  });

  /** The window's main button: the primary one of its footer, unless that only closes it (a window that is only looked at). */
  function primaryButton(modal) {
    const button = [...modal.querySelectorAll('.modal-actions .btn-primary')].filter(visible).pop();
    if (!button || button.disabled || button === closeButton(modal)) return null;
    return button;
  }

  // Enter in a single-line field of a window presses its main button, as in a form (dialogs audit 2.3c). Not in a text area, a
  // search box, a field that says what Enter does (`data-on-enter`), a real <form> (it submits by itself) or while composing text.
  const SINGLE_LINE = /^(text|number|email|tel|url|password|date|time|datetime-local|month|week)$/;
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.defaultPrevented || e.isComposing || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
    const field = e.target;
    if (!field || field.tagName !== 'INPUT' || !SINGLE_LINE.test(field.type) || field.closest('form, [data-on-enter]')) return;
    const top = stack[stack.length - 1];
    if (!top || isAppDialog(top.el) || !top.el.contains(field)) return;
    const button = primaryButton(top.el);
    if (!button) return;
    e.preventDefault();
    button.click();
  });

  document.addEventListener('keydown', (e) => {
    const top = stack[stack.length - 1];
    if (!top || isAppDialog(top.el)) return;              // the app dialog answers its own keys (core/feedback.js)
    if (e.key === 'Escape') {
      e.preventDefault();
      requestClose(top.el);
    } else if (e.key === 'Tab') {
      const items = focusables(top.el);
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      // Outside the list (behind the window, or on the action sheet itself, which takes the focus first): into the list
      if (!items.includes(document.activeElement)) { e.preventDefault(); (e.shiftKey ? last : first).focus(); }
      else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });

  // A tap outside the card (on the dimmed overlay itself) closes the top window when it is marked `data-outside="close"`: the
  // windows that are only looked at (fuses, a route, a document, the notices…) and the action sheet. A window with fields is marked
  // `keep` and stays: what was typed must not be lost to a stray tap (dialogs audit 2.3b). It closes with the window's own close
  // button, like Escape and «back». The press must both start and end on the overlay (selecting text inside the card and letting go
  // outside is not a tap outside), and not within a moment of opening: the second tap of a double tap on what opened the window
  // lands on the overlay.
  const OUTSIDE_GRACE_MS = 400;
  let pressedOn = null;
  document.addEventListener('pointerdown', (e) => { pressedOn = e.target; }, true);
  document.addEventListener('click', (e) => {
    const started = pressedOn;
    pressedOn = null;
    const top = stack[stack.length - 1];
    if (!top || e.target !== top.el || started !== top.el) return;
    if (top.el.dataset.outside !== 'close' || Date.now() - top.at < OUTSIDE_GRACE_MS) return;
    requestClose(top.el);
  });

  function watch(modal) {
    if (modal.dataset.modalWatched) return;
    modal.dataset.modalWatched = '1';
    new MutationObserver(() => (modal.classList.contains('open') ? opened(modal) : closed(modal)))
      .observe(modal, { attributes: true, attributeFilter: ['class'] });
    if (modal.classList.contains('open')) opened(modal);
  }

  function watchAll(root) {
    (root.querySelectorAll ? root.querySelectorAll(OVERLAYS) : []).forEach(watch);
  }

  document.addEventListener('DOMContentLoaded', () => {
    watchAll(document);
    // Windows that JavaScript adds later
    new MutationObserver((records) => records.forEach((r) => r.addedNodes.forEach((n) => {
      if (n.nodeType !== 1) return;
      if (n.matches && n.matches(OVERLAYS)) watch(n);
      watchAll(n);
    }))).observe(document.body, { childList: true, subtree: true });
  });

  window.EbroModals = {
    requestClose, stack: () => stack.map((s) => s.el.id), syncInert,
    /** A full-screen panel that is not an overlay has opened (see the head of this file); `close` closes it with its own function. */
    opened: (el, close) => { ownClose.set(el, close); opened(el); },
    /** …and has closed (with its own button, Escape or «back»): the page behind is released and the focus goes back. */
    closed: (el) => closed(el),
  };
})();
