/* EVbro — Declarative event handlers, with no inline code.
 *
 * The app's Content-Security-Policy allows neither `onclick="…"` nor inline `<script>` (so text slipped into the HTML can never
 * run anything). Instead, elements declare which function to call:
 *
 *   <button data-on-click="switchTab('settings'); switchSettingsSubTab('notifs')">
 *   <select data-on-change="setMemberLevel('VIN', 7, this.value)">
 *   <input data-on-input="onGeofenceRadiusSlider(this.value)" data-on-enter="searchGeofenceLocation()">
 *   <div data-on-click="closeActionSheet()" data-self-only>      ← only when the element itself is touched, not a child (no window
 *                                                                   uses it now: a tap outside one is core/modals.js, `data-outside`)
 *
 * The value is a list of calls separated by «;». Each call is `name(args)`; `name` is one of the names declared in
 * core/action-names.js (a global function or `Object.method`; anything else is refused) and the arguments can only be literals
 * ('text', "text", numbers, true, false, null) or the placeholders `this`, `this.value`, `this.checked` and `event`. Nothing else
 * is evaluated: there is no `eval` and no `new Function`.
 *
 * A NEW HANDLER needs its name in core/action-names.js: until then this file refuses it, says so once in the console and the
 * button does nothing (a test, tests/test_action_names.py, fails first and gives the line to add).
 *
 * A single listener per event type on `document` also serves the elements that JavaScript creates later.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */
(function () {
  'use strict';

  const EVENTS = { click: 'data-on-click', change: 'data-on-change', input: 'data-on-input' };

  /** Splits `a('x;y'); b()` into calls, respecting quotes. */
  function splitCalls(text) {
    const out = [];
    let depth = 0, quote = null, start = 0;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (quote) { if (ch === '\\') i++; else if (ch === quote) quote = null; continue; }
      if (ch === "'" || ch === '"') quote = ch;
      else if (ch === '(') depth++;
      else if (ch === ')') depth--;
      else if (ch === ';' && depth === 0) { out.push(text.slice(start, i)); start = i + 1; }
    }
    out.push(text.slice(start));
    return out.map((s) => s.trim()).filter(Boolean);
  }

  /** `name(arg, arg)` → { name, args: [raw tokens] } or null when it is not a plain call. */
  function parseCall(call) {
    const m = /^([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s*\(([\s\S]*)\)\s*$/.exec(call);
    if (!m) return null;
    const tokens = [];
    let quote = null, cur = '', seen = false;
    const body = m[2];
    for (let i = 0; i < body.length; i++) {
      const ch = body[i];
      if (quote) {
        if (ch === '\\' && i + 1 < body.length) { cur += ch + body[++i]; continue; }
        cur += ch;
        if (ch === quote) quote = null;
        continue;
      }
      if (ch === "'" || ch === '"') { quote = ch; cur += ch; seen = true; continue; }
      if (ch === ',') { tokens.push(cur.trim()); cur = ''; seen = false; continue; }
      cur += ch; if (ch.trim()) seen = true;
    }
    if (seen || cur.trim()) tokens.push(cur.trim());
    return { name: m[1], args: tokens };
  }

  function argValue(token, el, event) {
    if (token === 'this') return el;
    if (token === 'this.value') return el.value;
    if (token === 'this.checked') return el.checked;
    if (token === 'event') return event;
    if (token === 'true') return true;
    if (token === 'false') return false;
    if (token === 'null') return null;
    if (/^-?\d+(\.\d+)?$/.test(token)) return Number(token);
    // A text is one whole literal, from its first quote to its last: `'a' + document.cookie` or `'a').then(x` used to pass as
    // whatever lay between the first and the last character (still data, never code, but not what was written).
    if (/^"(?:[^"\\]|\\.)*"$/.test(token)) return JSON.parse(token);
    if (/^'(?:[^'\\]|\\.)*'$/.test(token)) return JSON.parse('"' + token.slice(1, -1).replace(/\\'/g, "'").replace(/"/g, '\\"') + '"');
    throw new Error(`argumento no permitido: ${token}`);    // i18n-ok: for the developer, never shown
  }

  // Only what the app has DECLARED can be called from markup (security audit of 27-11-2026, B12). The CSP stops inline script, but
  // a text that slipped into the page unescaped could still carry a `data-on-click` and, on a click, call any global function with
  // literal arguments: the browser's (`location.assign`), a library's (`L.*`) or one of the app's that no button was meant to
  // reach. From 28-11-2026 a deny-list refused the browser's; since 29-11-2026 the list is closed: the names of
  // core/action-names.js, compared as whole texts (`window.switchTab` or `Other.switchTab` are not `switchTab`) and copied here
  // once, when this file loads, so that nothing can add to it later.
  const DECLARED = new Set(window.EbroActionNames || []);
  // Second line of defence, in case the list itself is ever wrong: never a browser object, never a native function.
  const BROWSER_ROOTS = new Set(['window', 'self', 'globalThis', 'top', 'parent', 'frames', 'document', 'location', 'history', 'navigator',
    'localStorage', 'sessionStorage', 'indexedDB', 'caches', 'console', 'crypto', 'opener', 'eval', 'Function', 'Reflect', 'Object',
    // the app wraps some browser functions with its own (fetch: core/auth.js), which would not look native
    'fetch', 'XMLHttpRequest', 'open', 'close', 'alert', 'confirm', 'prompt', 'print', 'postMessage', 'setTimeout', 'setInterval']);
  const nativeSource = /\{\s*\[native code\]\s*\}\s*$/;
  const sourceOf = Function.prototype.toString;

  const said = new Set();
  /** Each refusal is said once: a refused button tapped ten times is one line in the console, not ten. */
  function refuse(message, what) {
    const key = `${message}:${what}`;
    if (said.has(key)) return;
    if (said.size < 200) said.add(key);
    console.error(`[actions] ${message}:`, what);
  }

  /** The declared function `name` and the object it is called on, or null. */
  function resolve(name) {
    if (!DECLARED.has(name)) { refuse('refused, not declared in core/action-names.js', name); return null; }
    const path = name.split('.');
    let owner = window, fn = window;
    for (const part of path) { owner = fn; fn = fn == null ? undefined : fn[part]; }
    let own = !BROWSER_ROOTS.has(path[0]) && !path.some((p) => p === '__proto__' || p === 'prototype' || p === 'constructor');
    if (typeof fn !== 'function') own = false;
    try { own = own && !nativeSource.test(sourceOf.call(fn)); } catch (e) { own = false; }
    if (!own) { refuse('declared, but the page has no such function', name); return null; }
    return { fn, owner };
  }

  /** Runs the calls declared in `text` for element `el`. Returns the value of the last call. */
  function run(text, el, event) {
    let result;
    for (const call of splitCalls(String(text == null ? '' : text))) {
      const parsed = parseCall(call);
      if (!parsed) { refuse('unsupported expression', call.slice(0, 120)); continue; }
      const target = resolve(parsed.name);
      if (!target) continue;
      result = target.fn.apply(target.owner, parsed.args.map((t) => argValue(t, el, event)));
    }
    return result;
  }

  function handle(event, attr) {
    const el = event.target && event.target.closest ? event.target.closest(`[${attr}]`) : null;
    if (!el) return;
    if (el.hasAttribute('data-self-only') && event.target !== el) return;
    if (attr === 'data-on-click' && el.dataset.busy) return;       // its previous call has not finished
    // The second tap of a double tap that lands on ANOTHER button of the same window, because the first tap moved them: sending
    // hides the window's error box and «Cancelar» comes up to where «Conectar» was, so the window closed while Ebro was being asked
    // and its answer was never seen (QA of 30-11-2026). While the button just pressed is still working, a tap on another one of
    // its window within a moment is not a decision.
    const win = attr === 'data-on-click' ? el.closest('.modal-overlay') : null;
    if (win && pressed && pressed.win === win && pressed.el !== el && pressed.el.dataset.busy && Date.now() - pressed.at < DOUBLE_TAP_MS) return;
    const result = run(el.getAttribute(attr), el, event);
    if (attr === 'data-on-click' && el.tagName === 'BUTTON' && result && typeof result.then === 'function') {
      holdWhile(el, result);
      pressed = { win, el, at: Date.now() };
    }
  }
  const DOUBLE_TAP_MS = 500;
  let pressed = null;              // the last button whose action is asynchronous: { win, el, at }

  /** A button whose action is still running (a save, a delete, an order) stays disabled and marked busy until it ends. A double
   *  tap on «Guardar» created every record twice (nine forms, QA audit 27-11-2026), and on a slow phone nothing said that it was
   *  saving, so tapping again was the natural thing to do. */
  function holdWhile(button, promise) {
    const wasDisabled = button.disabled;
    button.dataset.busy = '1';
    button.disabled = true;
    button.classList.add('is-busy');
    button.setAttribute('aria-busy', 'true');
    const release = () => {
      delete button.dataset.busy;
      if (!wasDisabled) button.disabled = false;
      button.classList.remove('is-busy');
      button.removeAttribute('aria-busy');
    };
    promise.then(release, release);
  }

  for (const [type, attr] of Object.entries(EVENTS)) {
    document.addEventListener(type, (event) => handle(event, attr));
  }
  // Enter in a field: `data-on-enter` (the default form submission is cancelled)
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    const el = event.target && event.target.closest ? event.target.closest('[data-on-enter]') : null;
    if (!el) return;
    event.preventDefault();
    // Its previous call has not finished: a second Enter sent the order of the PIN dialog twice, and each wrong PIN counts towards
    // the lock (the buttons are held the same way, holdWhile; QA of 30-11-2026)
    if (el.dataset.busy) return;
    const result = run(el.getAttribute('data-on-enter'), el, event);
    if (result && typeof result.then === 'function') {
      el.dataset.busy = '1';
      const release = () => { delete el.dataset.busy; };
      result.then(release, release);
    }
  });

  /** Helper for the few handlers that removed an ancestor: `data-on-click="removeClosest(this, '.toast')"`. */
  window.removeClosest = function (el, selector) {
    const target = el && el.closest ? el.closest(selector) : null;
    if (target) target.remove();
  };
  window.EbroActions = { run, parseCall };
})();
