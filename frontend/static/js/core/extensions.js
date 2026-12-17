/* EVbro — Loader of this installation's own extensions (backend/src/app/extensions; the public repository has none).
 * The server lists, in `<body data-extensions>`, the script and sheet each extension brings to the app (`/ext/<module>.js|.css`,
 * with the hash of the file in `?v=`). They are added after every script of the page, so they can use its helpers. With an empty
 * list (the usual case) this does nothing. Only same-origin `/ext/` addresses are taken: the page's policy allows nothing else.
 * `window.extensionScripts` is a promise that resolves when every one of those scripts has run, or failed to load (at once with an
 * empty list): core/auth.js waits for it before painting the sign-in page, which a script may add to.
 * (Classic script: shares the global scope with the other files.)
 */
(function () {
  const SAFE = /^\/ext\/[a-z][a-z0-9_]*\.(js|css)\?v=[0-9a-f]{1,40}$/;
  let list = [];
  try { list = JSON.parse(document.body.dataset.extensions || '[]'); } catch (e) { list = []; }
  if (!Array.isArray(list)) list = [];
  const run = [];
  for (const ext of list) {
    if (!ext || typeof ext !== 'object') continue;
    if (typeof ext.style === 'string' && SAFE.test(ext.style) && ext.style.includes('.css?')) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = ext.style;
      document.head.appendChild(link);
    }
    if (typeof ext.script === 'string' && SAFE.test(ext.script) && ext.script.includes('.js?')) {
      const script = document.createElement('script');
      script.src = ext.script;
      script.async = false;           // in the order the server lists them
      run.push(new Promise((done) => { script.addEventListener('load', done); script.addEventListener('error', done); }));
      document.body.appendChild(script);
    }
  }
  window.extensionScripts = Promise.all(run);
})();
