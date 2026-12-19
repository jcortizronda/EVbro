/* EVbro — Alibaba Cloud's captcha, for resetting the password or the PIN of an Omoda/Jaecoo, Chery or Lepas account
 * (core/ebro_reset.py, «v3»). This page is served by `GET /captcha/aliyun` with its own policy: SANDBOXED (an origin of its own,
 * so Alibaba's script cannot reach EVbro's session or its API) and allowed to load Alibaba's script and talk to its servers, which
 * the app's own pages never are. It reads what the account's cloud gave (`getSceneId`) from its address, starts the captcha the
 * way the brands' apps do, and hands the proof (`captchaVerifyParam`) to the window that opened it with `postMessage`. */
(function () {
  'use strict';
  const params = new URLSearchParams(location.search);
  const SDK = 'https://o.alicdn.com/captcha-frontend/aliyunCaptcha/AliyunCaptcha.js';

  function send(message) {
    try { parent.postMessage(Object.assign({ source: 'evbro-aliyun-captcha' }, message), location.origin); } catch (e) { /* no parent */ }
  }

  window.AliyunCaptchaConfig = { region: params.get('region') || 'sgp', prefix: params.get('prefix') || '' };

  function start() {
    if (typeof window.initAliyunCaptcha !== 'function') { send({ type: 'error' }); return; }
    try {
      window.initAliyunCaptcha({
        SceneId: params.get('sceneId') || '',
        EncryptedSceneId: params.get('encryptedSceneId') || '',
        mode: 'popup',
        element: '#captcha-element',
        button: '#captcha-button',
        success: (proof) => send({ type: 'success', proof: String(proof) }),
        fail: () => send({ type: 'fail' }),
        onError: () => send({ type: 'error' }),
        onClose: () => send({ type: 'close' }),
        // as the apps do: shown at once, no button to press first
        getInstance: (instance) => { try { instance.show(); } catch (e) { setTimeout(() => instance.show(), 500); } },
        slideStyle: { width: 300, height: 40 },
        language: params.get('lang') || 'es',
      });
      send({ type: 'ready' });
    } catch (e) {
      send({ type: 'error' });
    }
  }

  const script = document.createElement('script');
  script.src = SDK;
  script.onload = start;
  script.onerror = () => send({ type: 'error' });
  document.head.appendChild(script);
})();
