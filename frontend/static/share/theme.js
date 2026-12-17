/* EVbro — shared position page: the system's light or dark theme (the page has no account to remember a choice). */
document.documentElement.dataset.theme = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
