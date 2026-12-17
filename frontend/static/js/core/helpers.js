/* EVbro — The shared helpers every screen uses: find an element, write a number or an amount, read a number typed by a person and
 * talk JSON to the server (structure audit M7, 28-11-2026). Before, each file had its own: seven names for getElementById, fourteen
 * money and number formatters (in English the Inicio widget wrote «€12.50» and Costes «12.50 €») and 154 fetch calls each reading
 * errors its own way.
 * (Classic script: shares the global scope with the other files; loaded in the <head>, before every other script but the first three.)
 */

/** The element with this id (null if there is none). */
const byId = (id) => document.getElementById(id);

/** The person's text size against the usual 16 px (1 = the usual one, 2 = 200 %). The sheets follow it by themselves (rem); what
 *  is laid out in pixels (the canvas charts, the drawing of the fuse box) multiplies by it (accessibility audit item 41b). */
function textScale() {
  return (parseFloat(getComputedStyle(document.documentElement).fontSize) || 16) / 16;
}

const _numberFormats = {};

/** A number in the page's language with exactly `decimals` decimals («1.234,5»); `empty` when there is no number. */
function fmtNum(value, decimals = 1, empty = '--') {
  if (value === null || value === undefined || value === '' || !Number.isFinite(Number(value))) return empty;
  const key = `${I18n.locale}|${decimals}`;
  const fmt = _numberFormats[key] || (_numberFormats[key] = new Intl.NumberFormat(I18n.locale, { minimumFractionDigits: decimals, maximumFractionDigits: decimals }));
  return fmt.format(Number(value));
}

/** An amount in euros, the same in every screen and language: «12,50 €» / «12.50 €». No amount counts as 0, as before. */
function fmtMoney(value) {
  return `${fmtNum(Number(value || 0), 2)} €`;
}

const _dateFormats = {};
function _dateFormat(name, options) {
  const key = `${I18n.locale}|${name}`;
  return _dateFormats[key] || (_dateFormats[key] = new Intl.DateTimeFormat(I18n.locale, options));
}

/** A day in the page's language, one format for every screen (widgets audit B2: «21/12/2026», «mié, 25 nov · 23:26» and «25 nov, 23:26»
 *  lived side by side): «25 nov 2026». Takes what the server sends (through serverDate(), so UTC hours become local) or a Date;
 *  `empty` when there is no date. */
function fmtDate(value, empty = '--') {
  if (value === null || value === undefined || value === '') return empty;
  const d = serverDate(value);
  return Number.isNaN(d.getTime()) ? empty : _dateFormat('date', { day: 'numeric', month: 'short', year: 'numeric' }).format(d).replace(/\./g, '');
}

/** A day and its time: «25 nov, 23:26» this year, «25 nov 2025, 23:26» another one. */
function fmtDateTime(value, empty = '--') {
  if (value === null || value === undefined || value === '') return empty;
  const d = serverDate(value);
  if (Number.isNaN(d.getTime())) return empty;
  const sameYear = d.getFullYear() === new Date().getFullYear();
  const fmt = sameYear ? _dateFormat('dt', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
    : _dateFormat('dty', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  return fmt.format(d).replace(/\./g, '');
}

/** A number typed by a person: a comma or a point as decimal separator, blanks around; null when it is not a number. */
function parseNum(text) {
  const value = parseFloat(String(text ?? '').trim().replace(',', '.'));
  return Number.isFinite(value) ? value : null;
}

/** Sends `body` as JSON (none for a GET or a DELETE without one) and returns the parsed answer ({} when it came empty). A failed answer
 *  throws an Error whose message is already in words for a person (`apiErrorText`, core/feedback.js), with `.status` and `.data`.
 *  A good answer that cannot be read (cut off on the way: iOS suspends the app in the middle of a download) throws as well: it used
 *  to become {}, and a list became an object («list.filter is not a function» in the admin console, 01-12-2026). */
async function apiJson(method, url, body) {
  const options = { method, credentials: 'same-origin' };
  if (body !== undefined) {
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(body);
  }
  const res = await fetch(url, options);
  const text = await res.text().catch((e) => { if (res.ok) throw e; return ''; });
  let data = {};
  if (text) {
    try { data = JSON.parse(text); } catch (e) { if (res.ok) throw e; }     // a failed answer's page: its status says enough
  }
  if (!res.ok) {
    const err = new Error(apiErrorText(res, data));
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

const _loadTurns = {};

/** For a list or a panel that loads again (after a save, a filter, another car…): starts a new turn of `key` and returns a function
 *  that says whether that turn is still the newest. Two loads can overlap (the one of opening the page and the one after saving), and
 *  the older answer may arrive last: it must not paint over the newer one.
 *      const isNewest = takeTurn('parts');  const data = await apiJson(…);  if (!isNewest()) return;  …paint… */
function takeTurn(key) {
  const turn = (_loadTurns[key] || 0) + 1;
  _loadTurns[key] = turn;
  return () => _loadTurns[key] === turn;
}
