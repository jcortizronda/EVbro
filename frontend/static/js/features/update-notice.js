/* EVbro — Ajustes → Sistema: «Hay una versión más reciente: 2026.12.2» (release audit of 27-11-2026, A2).
 *
 * Unless the server's operator turned off UPDATE_CHECK, and only for managers (the route answers 403 to anybody else). The
 * server asks GitHub at most once a day (services/update_check.py); this page asks the server once per visit, when the «Versión»
 * card first comes into view. It only links to the release notes: updating is the operator's job (deploy/actualizar.sh).
 */
(function () {
  'use strict';

  let asked = false;

  async function check(card) {
    if (asked || !window.accountInfo || window.accountInfo.role !== 'manager') return;
    asked = true;
    let data;
    try {
      data = await apiJson('GET', '/api/update-check');
    } catch (e) {
      asked = false;                          // offline: ask again the next time the card shows
      return;
    }
    // the link is the release page the server built; anything else is ignored rather than followed
    if (!data || !data.newer || !data.latest || !/^https:\/\/github\.com\//.test(data.url || '')) return;
    byId('updateNoticeText').textContent = t('Hay una versión más reciente: {p0}', { p0: data.latest });
    byId('updateNoticeLink').href = data.url;
    byId('updateNotice').hidden = false;
    card.open = true;
  }

  document.addEventListener('DOMContentLoaded', () => {
    const card = document.getElementById('versionCard');
    if (!card || typeof IntersectionObserver !== 'function') return;
    new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) check(card);
    }).observe(card);
  });
})();
