/* EVbro — «Novedades» (Ajustes → Sistema), and a notice on Inicio once something new arrives. The list is GET /api/news
 * (services/news.py), in the account's language, newest first. What was seen is kept per device: the newest entry's id. */
(function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const SEEN = 'evbro_news_seen';
  const day = (iso) => new Date(`${iso}T12:00:00`).toLocaleDateString((window.I18n && I18n.locale) || undefined, { day: 'numeric', month: 'long', year: 'numeric' });
  let entries = null;
  let loading = false;

  function seenId() { try { return localStorage.getItem(SEEN); } catch (e) { return null; } }
  function markSeen() { if (entries && entries.length) { try { localStorage.setItem(SEEN, entries[0].id); } catch (e) { /* shown again next time */ } } }

  /** The entries newer than the last one seen (all of them the first time). */
  function unseen() {
    if (!entries) return [];
    const i = entries.findIndex((e) => e.id === seenId());
    return i < 0 ? entries : entries.slice(0, i);
  }

  function renderList() {
    const list = byId('newsList');
    if (!list || !entries) return;
    list.innerHTML = entries.length ? entries.map((e) => `<li class="news-item"><small>${esc(day(e.date))}</small>`
      + `<p><strong>${esc(e.title)}:</strong> ${esc(e.text)}</p></li>`).join('') : `<li class="news-empty">${esc(t('Aún no hay novedades.'))}</li>`;
  }

  function renderBanner() {
    const banner = byId('newsBanner');
    if (!banner) return;
    const fresh = unseen();
    banner.hidden = !fresh.length;
    if (!fresh.length) return;
    byId('newsBannerText').textContent = fresh.length === 1
      ? t('Novedades: {p0}.', { p0: fresh[0].title })
      : t('Novedades: {p0} y {p1} más.', { p0: fresh[0].title, p1: fresh.length - 1 });
  }

  async function load() {
    if (entries || loading) { renderList(); renderBanner(); return; }
    loading = true;
    try {
      const res = await fetch('/api/news');
      if (!res.ok) return;
      entries = await res.json();
      renderList();
      renderBanner();
    } catch (e) { /* asked again at the next car change */ } finally { loading = false; }
  }

  function dismiss() { markSeen(); renderBanner(); }

  function open() {
    dismiss();
    if (typeof switchTab === 'function') switchTab('settings');
    if (typeof switchSettingsSubTab === 'function') switchSettingsSubTab('system');
    const card = byId('newsCard');
    if (card) { card.open = true; setTimeout(() => card.scrollIntoView({ block: 'start', behavior: 'smooth' }), 80); }
  }

  window.News = { load, open, dismiss };
})();
