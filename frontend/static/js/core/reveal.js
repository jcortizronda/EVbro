/* EVbro — the eye beside a password field: shows what is being typed, and hides it again.
 *
 * A user typed his password by hand in two browsers and one of them kept refusing it (18-12-2026): behind the dots nobody could
 * see the capital letter the keyboard had put, or the old password the browser had filled in. Every
 * <input type="password" data-reveal> gets the button when the page loads. It goes back to dots when its form is sent and when its
 * window closes (core/modals.js removes `open`), so a browser saves the password as a password and nobody finds it shown later.
 * The PIN fields keep their dots: six digits are easy to type again.
 */
(function () {
  'use strict';

  function paint(input, button) {
    const shown = input.type === 'text';
    button.innerHTML = icon(shown ? 'eyeOff' : 'eye', 20);
    button.setAttribute('aria-pressed', String(shown));
    button.setAttribute('aria-label', shown ? t('Ocultar la contraseña') : t('Mostrar la contraseña'));
    button.title = button.getAttribute('aria-label');
  }

  function conceal(input) {
    if (input.type !== 'text') return;
    input.type = 'password';
    const button = input.parentNode.querySelector('.reveal-btn');
    if (button) paint(input, button);
  }

  function add(input) {
    if (input.dataset.revealReady) return;
    input.dataset.revealReady = '1';
    const wrap = document.createElement('span');
    wrap.className = 'reveal-wrap';
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'reveal-btn';
    button.addEventListener('click', (event) => {
      event.preventDefault();                    // inside a <label>: the click must not go on to the field as well
      const start = input.selectionStart, end = input.selectionEnd;
      input.type = input.type === 'password' ? 'text' : 'password';
      paint(input, button);
      input.focus({ preventScroll: true });
      try { input.setSelectionRange(start, end); } catch (e) { /* a field type without a caret */ }
    });
    wrap.appendChild(button);
    paint(input, button);
    if (input.form) input.form.addEventListener('submit', () => conceal(input), true);
    const modal = input.closest('.modal-overlay');
    if (modal) {
      new MutationObserver(() => { if (!modal.classList.contains('open')) conceal(input); })
        .observe(modal, { attributes: true, attributeFilter: ['class'] });
    }
  }

  function start() {
    document.querySelectorAll('input[type="password"][data-reveal]').forEach(add);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
