/* EVbro — Shared pieces of the trip and charge history lists: one compact row per item that unfolds its details,
 * month separators with totals from the server and a «Ver más» button that loads the next page.
 * (Classic script: shares the global scope; it must load before drives.js and charge-sessions.js.)
 */

const HISTORY_PAGE_SIZE = 30;
const HISTORY_MONTHS = ['Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio', 'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre'];

/** Number with a fixed number of decimals and the decimal separator of the chosen language («3,1» in Spanish, «3.1» in English);
 *  no value counts as 0. Kept for its many callers: it is `fmtNum` (core/helpers.js) without the «--» for a missing number. */
function historyNum(value, decimals = 1) {
  return fmtNum(Number(value || 0), decimals);
}

// Formatters kept per language: building one costs far more than using it, and a page of rows asked for one per figure and
// two per date (performance audit A8: 0.4 ms each on a slow phone)
const _historyFormats = {};
function historyFormat(kind, make) {
  const key = `${I18n.locale}|${kind}`;
  return _historyFormats[key] || (_historyFormats[key] = make(I18n.locale));
}

/** A number as stored (no fixed decimals) with the decimal separator of the chosen language: 8.4 → «8,4» in Spanish, «8.4» in English. */
function localNum(value) {
  return historyFormat('num', (locale) => new Intl.NumberFormat(locale, { maximumFractionDigits: 3 })).format(Number(value || 0));
}

/** «2026-10» of a timestamp, in the browser's local time (the server groups with the configured zone). */
function historyMonthKey(iso) {
  const d = serverDate(iso);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
}

function historyMonthLabel(key) {
  const [y, m] = key.split('-');
  return `${HISTORY_MONTHS[Number(m) - 1] || m} ${y}`;
}

/** «vie 24 oct · 18:05» */
function historyWhen(iso) {
  const d = serverDate(iso);
  const day = historyFormat('day', (locale) => new Intl.DateTimeFormat(locale, { weekday: 'short', day: 'numeric', month: 'short' })).format(d);
  const time = historyFormat('time', (locale) => new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit' })).format(d);
  return `${day} · ${time}`;
}

function historyDuration(seconds) {
  const mins = Math.round((seconds || 0) / 60);
  if (mins < 60) return `${mins} min`;
  return `${Math.floor(mins / 60)} h ${String(mins % 60).padStart(2, '0')} min`;
}

/** Appends a month separator if `iso` starts a month not shown yet. `monthText(key)` returns its totals line. */
function historyMaybeMonth(container, state, iso, monthText) {
  const key = historyMonthKey(iso);
  if (state.lastMonth === key) return;
  state.lastMonth = key;
  const head = document.createElement('div');
  head.className = 'hist-month';
  const name = document.createElement('strong');
  name.textContent = historyMonthLabel(key);
  head.appendChild(name);
  const totals = monthText(key);
  if (totals) {
    const span = document.createElement('span');
    span.textContent = totals;
    head.appendChild(span);
  }
  container.appendChild(head);
}

/** One row. `head` = {when, place, big, small} as HTML built by the caller with every server value escaped:
 * line 1 «when ……… big», line 2 «place ……… small». `detail` is the unfolded part. `id` names the row so a reload can leave it
 * unfolded (`historyReloadEnd`). */
function historyRow(head, detail, id) {
  const row = document.createElement('details');
  row.className = 'hist-row';
  if (id !== undefined && id !== null) row.dataset.rowId = String(id);
  row.innerHTML = `<summary>
      <span class="hist-when">${head.when}</span><strong class="hist-big">${head.big}</strong>
      <span class="hist-place">${head.place}</span><span class="hist-small">${head.small}</span>
      <span class="hist-chevron" aria-hidden="true"></span>
    </summary><div class="hist-detail">${detail}</div>`;
  return row;
}

/** Label/value pairs of the unfolded part; pairs whose value is empty are left out. */
function historyFacts(pairs) {
  const items = pairs.filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`).join('');
  return `<dl class="hist-facts">${items}</dl>`;
}

/** Reloading a list (performance audit A8). Coming back to a tab used to blank its list, show «Cargando…» and fold every row the
 *  user had open, each time. When the list already shows this same query (`key`: car and filters), its rows now stay until the
 *  new ones arrive; otherwise `loadingHtml` is shown as before. Returns the ids of the unfolded rows, for `historyReloadEnd`. */
function historyReloadStart(list, key, loadingHtml) {
  const same = list.dataset.loaded === key && !!list.querySelector('.hist-row');
  list.dataset.loaded = key;
  if (!same) { list.innerHTML = loadingHtml; return []; }
  list.setAttribute('aria-busy', 'true');
  return [...list.querySelectorAll('.hist-row[open]')].map((row) => row.dataset.rowId).filter(Boolean);
}

/** After the new rows are in (or the load failed): the rows that were unfolded and are still there are unfolded again. */
function historyReloadEnd(list, open) {
  list.removeAttribute('aria-busy');
  if (!open || !open.length) return;
  const wanted = new Set(open);
  list.querySelectorAll('.hist-row').forEach((row) => { if (wanted.has(row.dataset.rowId)) row.open = true; });
}

/** Shows or hides the «Ver más» button below a list. */
function historyMore(button, hasMore) {
  if (!button) return;
  button.hidden = !hasMore;
  button.disabled = false;
}

/** The histories that live in a fold (`details.hist-fold`, with the key of its choice in `data-fold-key`): closed by default,
 *  and as the owner last left each one on this device. */
function historyFolds() {
  document.querySelectorAll('details.hist-fold[data-fold-key]').forEach((card) => {
    const key = card.dataset.foldKey;
    try { card.open = localStorage.getItem(key) === '1'; } catch (e) { /* closed */ }
    card.addEventListener('toggle', () => {
      try { localStorage.setItem(key, card.open ? '1' : '0'); } catch (e) { /* not remembered */ }
    });
  });
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', historyFolds);
else historyFolds();
