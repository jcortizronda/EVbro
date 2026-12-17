/* EVbro — PWA: Service Worker registration and installation as an app.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

let deferredInstallPrompt = null;

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').then((reg) => {
      console.log('[PWA] Service Worker registered:', reg.scope);
    }).catch((err) => {
      console.warn('[PWA] Service Worker registration failed:', err);
    });
  });
}

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  deferredInstallPrompt = e;
  const btn = document.getElementById('btnInstallApp');
  if (btn) btn.style.display = 'inline-flex';
});

// Safari on iPhone/iPad never fires `beforeinstallprompt`: without this the button (and its instructions below) never showed there
// (dialogs audit 5.4). Shown while the page is not already running as the installed app.
(function showInstallOnIos() {
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const installed = navigator.standalone === true || window.matchMedia('(display-mode: standalone)').matches;
  if (!ios || installed) return;
  const show = () => { const btn = document.getElementById('btnInstallApp'); if (btn) btn.style.display = 'inline-flex'; };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', show); else show();
})();

function installPWA() {
  if (!deferredInstallPrompt) {
    alertDialog("En iPhone o iPad: toca el botón Compartir de Safari y elige «Añadir a la pantalla de inicio».", { title: 'Instalar EVbro' });
    return;
  }
  deferredInstallPrompt.prompt();
  deferredInstallPrompt.userChoice.then((choiceResult) => {
    if (choiceResult.outcome === 'accepted') {
      console.log('The user installed the EVbro PWA');
    }
    deferredInstallPrompt = null;
    const btn = document.getElementById('btnInstallApp');
    if (btn) btn.style.display = 'none';
  });
}
