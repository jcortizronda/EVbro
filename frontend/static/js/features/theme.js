/* EVbro — Light/dark/automatic theme.
 * (Classic script: shares the global scope with the other files; see the load order in templates/index.html.)
 */

function getSavedThemePreference() {
  return localStorage.getItem('evbro_theme') || 'dark';
}

// ───────────────────────── Colour accent (Ajustes → Sistema → Apariencia) ─────────────────────────
const THEME_ACCENTS = { blue: 'Azul', rose: 'Rosa', violet: 'Violeta', green: 'Verde', amber: 'Ámbar', red: 'Rojo' };

function getSavedAccent() {
  const a = localStorage.getItem('evbro_accent') || 'blue';
  return THEME_ACCENTS[a] ? a : 'blue';
}

/** Sets `data-accent` on <html> («blue» = no attribute: the default tokens) and marks the chosen swatch in Ajustes. */
function applyAccent(name) {
  if (name === 'blue') document.documentElement.removeAttribute('data-accent');
  else document.documentElement.setAttribute('data-accent', name);
  document.querySelectorAll('.accent-dot').forEach((b) => {
    const on = b.dataset.accent === name;
    b.classList.toggle('selected', on);
    b.setAttribute('aria-checked', String(on));
  });
  const label = document.getElementById('accentCurrentLabel');
  if (label) label.textContent = THEME_ACCENTS[name] || name;
  document.dispatchEvent(new CustomEvent('evbro:accent', { detail: { accent: name } }));
}

function setAccent(name) {
  if (!THEME_ACCENTS[name]) return;
  localStorage.setItem('evbro_accent', name);
  applyAccent(name);
}

/** «Ocultar matrícula y bastidor» (Ajustes → Sistema → Apariencia): for screenshots. Saved on this device only; the data stay as
 *  they are, only how they are shown changes (core/vehicles.js asks `privateId`). The fields of the car sheet are hidden by CSS
 *  (`[data-private-ids] .is-private-id`) and shown again while one is being edited. */
function privateIdsOn() {
  return document.documentElement.getAttribute('data-private-ids') === 'on';
}

/** The text of a plate or a VIN as it may be shown: with the switch on, every letter and digit becomes «•»; a VIN keeps its first
 *  three characters (the maker's code, the same for every Ebro). `kind`: 'plate' or 'vin'. */
function privateId(text, kind) {
  const value = String(text ?? '');
  if (!value || !privateIdsOn()) return value;
  const keep = kind === 'vin' ? 3 : 0;
  return value.slice(0, keep) + value.slice(keep).replace(/[0-9A-Za-zÀ-ÿ]/g, '•');
}

function setPrivateIds(on) {
  try { localStorage.setItem('evbro_private_ids', on ? '1' : '0'); } catch (e) { /* not kept: off next time */ }
  if (on) document.documentElement.setAttribute('data-private-ids', 'on');
  else document.documentElement.removeAttribute('data-private-ids');
  const box = document.getElementById('privateIdsToggle');
  if (box) box.checked = !!on;
  if (typeof updateVehicleHeaderInfo === 'function') updateVehicleHeaderInfo();   // redraws the plate and the VIN of the header
}

document.addEventListener('DOMContentLoaded', () => {
  const box = document.getElementById('privateIdsToggle');
  if (box) box.checked = privateIdsOn();
});

/** The accent colour as CSS text, for canvas and Leaflet drawings that cannot read a CSS variable: `themeAccent()` → "rgb(…)",
 *  `themeAccent(0.25)` → "rgba(…, 0.25)". */
function themeAccent(alpha) {
  const rgb = getComputedStyle(document.documentElement).getPropertyValue('--accent-rgb').trim() || '41, 151, 255';
  return alpha === undefined ? `rgb(${rgb})` : `rgba(${rgb}, ${alpha})`;
}

/** Any colour token of the theme for a canvas (`--accent-green`, `--chart-neutral`…): `themeColor('--accent-green', 0.25)` →
 *  "rgba(…, 0.25)". Hex values only, which is what tokens.css uses; anything else is returned as it is (widgets audit M8). */
function themeColor(token, alpha) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(token).trim();
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(value);
  if (!hex) return value || '#888888';
  const h = hex[1].length === 3 ? hex[1].split('').map((c) => c + c).join('') : hex[1];
  const rgb = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)).join(', ');
  return alpha === undefined ? `rgb(${rgb})` : `rgba(${rgb}, ${alpha})`;
}

function resolveEffectiveTheme(preference) {
  if (preference === 'auto') {
    return window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  return preference === 'light' ? 'light' : 'dark';
}

function applyTheme(preference) {
  const effective = resolveEffectiveTheme(preference);
  document.documentElement.setAttribute('data-theme', effective);

  // Update the theme-color meta for mobile browsers (Apple HIG). On an installed iPhone app it paints the status bar, which
  // sits right above the header: it takes the page background of the theme and accent in force (core/theme-boot.js sets a
  // first value before the stylesheets load).
  const metaTheme = document.querySelector('meta[name="theme-color"]');
  if (metaTheme) {
    const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
    metaTheme.setAttribute('content', bg || (effective === 'light' ? '#f5f5f7' : '#000000'));
  }

  // Update the icon of the quick button in the navbar
  const iconSpan = document.getElementById('quickThemeIcon');
  if (iconSpan) {
    iconSpan.innerHTML = icon(effective === 'light' ? 'sun' : 'moon', 20);
  }
  const btnToggle = document.getElementById('btnQuickThemeToggle');
  if (btnToggle) {
    btnToggle.title = effective === 'light' ? 'Cambiar a modo oscuro' : 'Cambiar a modo claro';
  }

  // Update the UI in the Ajustes tab
  updateThemeSettingsUI(preference, effective);
  // Canvas charts read their colours when drawn: they are told to draw again (they kept the old theme's until the tab changed)
  document.dispatchEvent(new CustomEvent('evbro:theme', { detail: { theme: effective } }));
}

function setThemeMode(preference) {
  localStorage.setItem('evbro_theme', preference);
  applyTheme(preference);
}

function updateThemeSettingsUI(pref, eff) {
  const preference = pref || getSavedThemePreference();
  const effective = eff || resolveEffectiveTheme(preference);

  // Active cards
  const cardDark = document.getElementById('themeCardDark');
  const cardLight = document.getElementById('themeCardLight');
  const cardAuto = document.getElementById('themeCardAuto');

  const radioDark = document.getElementById('radioThemeDark');
  const radioLight = document.getElementById('radioThemeLight');
  const radioAuto = document.getElementById('radioThemeAuto');

  for (const [el, key] of [[cardDark, 'dark'], [cardLight, 'light'], [cardAuto, 'auto']]) if (el) el.setAttribute('aria-checked', String(preference === key));
  if (cardDark) cardDark.classList.toggle('selected', preference === 'dark');
  if (cardLight) cardLight.classList.toggle('selected', preference === 'light');
  if (cardAuto) cardAuto.classList.toggle('selected', preference === 'auto');

  if (radioDark) radioDark.checked = (preference === 'dark');
  if (radioLight) radioLight.checked = (preference === 'light');
  if (radioAuto) radioAuto.checked = (preference === 'auto');

  const badge = document.getElementById('themeCurrentBadge');
  if (badge) {
    if (preference === 'auto') {
      badge.innerText = t('Automático ({p0})', {p0: effective === 'light' ? 'Claro' : 'Oscuro'});
      badge.className = 'status-badge parked';
    } else if (preference === 'light') {
      badge.innerText = 'Modo claro';
      badge.className = 'status-badge driving';
    } else {
      badge.innerText = 'Modo oscuro';
      badge.className = 'status-badge parked';
    }
  }
}

function initTheme() {
  const pref = getSavedThemePreference();
  applyTheme(pref);
  applyAccent(getSavedAccent());

  // Listen for system preference changes when set to 'auto'
  if (window.matchMedia) {
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
      if (getSavedThemePreference() === 'auto') {
        applyTheme('auto');
      }
    });
  }
}
