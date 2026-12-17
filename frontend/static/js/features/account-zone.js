/* EVbro — Ajustes → Sistema → Zona horaria: the clock the account's months, days, tariff hours and schedules are counted with.
 *
 * The server keeps every time in UTC and works out months, days and tariff hours when they are asked for, on the clock of the
 * manager account (`GET/PUT /api/account/timezone`, services/zones.py). Empty = the server's own zone, which is what every
 * account had before it could choose. Only the manager changes it; a member account sees its manager's.
 *
 * It is never changed without being asked: when this browser's zone keeps another clock than the account's, the card offers it
 * («Tu navegador está en Atlantic/Canary. ¿Usarla?») and one tap chooses it. Two names with the same clock all year round
 * (Europe/Madrid and Europe/Paris) are not worth a question. Saving reloads the page, like the language: everything on screen
 * was counted with the old zone.
 */
(function () {
  'use strict';

  let state = null;        // the last answer of the server
  let asked = false;
  let shown = false;       // the card was already opened to show an offer: after that it is the user's to fold

  function browserZone() {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
    } catch (e) {
      return null;
    }
  }

  /** Minutes a zone is ahead of UTC at an instant; null when this browser does not know the zone. */
  function offsetAt(zone, date) {
    try {
      const parts = new Intl.DateTimeFormat('en-US', { timeZone: zone, hourCycle: 'h23', year: 'numeric', month: 'numeric',
        day: 'numeric', hour: 'numeric', minute: 'numeric' }).formatToParts(date);
      const v = {};
      parts.forEach((p) => { v[p.type] = Number(p.value); });
      return Math.round((Date.UTC(v.year, v.month - 1, v.day, v.hour, v.minute) - date.getTime()) / 60000);
    } catch (e) {
      return null;
    }
  }

  /** Whether two zones show the same hour in winter and in summer. */
  function sameClock(a, b) {
    if (a === b) return true;
    const year = new Date().getUTCFullYear();
    return [0, 6].every((month) => {
      const at = new Date(Date.UTC(year, month, 15, 12));
      const one = offsetAt(a, at);
      return one !== null && one === offsetAt(b, at);
    });
  }

  /** The zone to offer: this browser's, when the account's clock is another one and the server knows the name. «UTC» is not
   *  offered: it is what a browser says when it hides its zone (Firefox's fingerprinting protection, Tor), not where somebody
   *  lives; whoever wants it finds it in the list. */
  function suggestion() {
    const mine = browserZone();
    if (!state || !state.can_change || !mine || mine === 'UTC' || !state.zones.includes(mine)) return null;
    return sameClock(mine, state.effective) ? null : mine;
  }

  function option(value, text) {
    const o = document.createElement('option');
    o.value = value;
    o.textContent = text;
    return o;
  }

  function render() {
    const select = byId('timezoneSelect');
    if (!select || !state) return;
    const group = (label, names) => {
      const g = document.createElement('optgroup');
      g.label = label;
      g.append(...names.map((n) => option(n, n)));
      return g;
    };
    const common = state.common.filter((n) => state.zones.includes(n));
    select.replaceChildren(option('', t('La del servidor ({p0})', { p0: state.server })), group(t('Más habituales'), common),
      group(t('Todas'), state.zones.filter((n) => !common.includes(n))));
    select.value = state.timezone || '';
    select.disabled = !state.can_change;
    byId('timezoneMemberHint').hidden = state.can_change;
    const offered = suggestion();
    byId('timezoneSuggest').hidden = !offered;
    if (offered) byId('timezoneSuggestText').textContent = t('Tu navegador está en {p0}. ¿Usarla?', { p0: offered });
    if (offered && !shown) {
      shown = true;
      byId('timezoneCard').open = true;      // the card is folded: an offer nobody sees is no offer (like the «Versión» card's notice)
    }
  }

  async function load() {
    if (asked) return;
    asked = true;
    try {
      state = await apiJson('GET', '/api/account/timezone');
      render();
    } catch (e) {
      asked = false;                          // offline: ask again the next time the card shows
    }
  }

  /** Saves the zone (empty = the server's) and reloads the page. A charge schedule keeps its real hour in the car, so the hour
   *  shown for it changes: that is said before the reload, because the user did not touch the schedule. */
  async function choose(zone) {
    if (!state || !state.can_change || (zone || null) === (state.timezone || null)) return;
    let saved;
    try {
      saved = await apiJson('PUT', '/api/account/timezone', { timezone: zone || null });
    } catch (e) {
      render();                               // back to what the account has
      showToast(readableError(e) || t('No se pudo cambiar la zona horaria. Inténtalo de nuevo.'), 'error');
      return;
    }
    for (const moved of saved.schedules_moved || []) {
      await alertDialog(t('La carga programada de {p0} no se ha tocado: el coche sigue empezando a la misma hora real, que en la nueva zona son las {p1} (antes se mostraba como las {p2}). Si quieres otra hora, cámbiala en Carga.',
        { p0: moved.name, p1: moved.to, p2: moved.from }), { title: t('Zona horaria') });
    }
    window.location.reload();
  }

  function useBrowser() {
    const offered = suggestion();
    return offered ? choose(offered) : undefined;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const card = document.getElementById('timezoneCard');
    if (!card) return;
    if (typeof IntersectionObserver !== 'function') {
      card.addEventListener('toggle', load);
      return;
    }
    new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) load();
    }).observe(card);
  });

  window.AccountZone = { choose, useBrowser, sameClock };
})();
