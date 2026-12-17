/* EVbro — Theme before the first paint: avoids the light/dark flash. It used to be an inline <script> in index.html; the
 * Content-Security-Policy no longer allows inline code, so it lives here and loads synchronously in the <head>. */
(function () {
  try {
    var savedTheme = localStorage.getItem('evbro_theme') || 'dark';
    var activeTheme = savedTheme;
    if (savedTheme === 'auto') {
      activeTheme = window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
    }
    document.documentElement.setAttribute('data-theme', activeTheme);
    // «Ocultar matrícula y bastidor» (features/theme.js): set before the first paint, so a screenshot never catches them
    if (localStorage.getItem('evbro_private_ids') === '1') document.documentElement.setAttribute('data-private-ids', 'on');
    var accent = localStorage.getItem('evbro_accent');
    if (accent && accent !== 'blue' && /^[a-z]+$/.test(accent)) document.documentElement.setAttribute('data-accent', accent);
    var metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) {
      metaTheme.setAttribute('content', activeTheme === 'light' ? '#f5f5f7' : '#000000');
    }
  } catch (e) { /* no storage (private browsing): default theme */ }
})();

/* Large text (accessibility audit item 41): every font size is in rem, so the person's own text size (browser or system setting)
 * reaches the whole page. From 140 % of the usual 16 px on, <html data-text="large"> lets layout/large-text.css give crowded rows
 * room: one column on a phone, texts on two lines instead of cut. At the normal size nothing changes. Checked again once the page
 * is built and when the window changes (the browser's text setting may change while the page is open). */
(function () {
  var root = document.documentElement;
  function mark() {             // 22.4 px = 140 %: at 125 % the usual layout still fits (checked at 390 px)
    var px = parseFloat(window.getComputedStyle(root).fontSize) || 16;
    if (px >= 22.4) root.setAttribute('data-text', 'large'); else root.removeAttribute('data-text');
  }
  mark();
  document.addEventListener('DOMContentLoaded', mark);
  window.addEventListener('resize', mark);
})();
