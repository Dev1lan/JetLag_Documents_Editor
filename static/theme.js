/* Native controls, 4px rhythm, quiet surfaces; one blue action accent and explicit semantic states. */
(() => {
  const key = 'sborshchik.theme';
  const allowed = ['light', 'dark', 'system'];
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  let selected = 'system';
  let toggle;
  try { const saved = localStorage.getItem(key); if (allowed.includes(saved)) selected = saved; } catch (_) {}
  const apply = () => {
    const resolved = selected === 'system' ? (media.matches ? 'dark' : 'light') : selected;
    document.documentElement.dataset.theme = resolved;
    document.documentElement.style.colorScheme = resolved;
    if (toggle) {
      toggle.setAttribute('aria-pressed', String(resolved === 'dark'));
      toggle.title = resolved === 'dark' ? 'Переключить на светлую тему' : 'Переключить на тёмную тему';
      toggle.setAttribute('aria-label', toggle.title);
    }
  };
  apply();
  media.addEventListener('change', apply);
  document.addEventListener('DOMContentLoaded', () => {
    toggle = document.getElementById('themeToggle');
    apply();
    toggle.addEventListener('click', () => {
      selected = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem(key, selected); } catch (_) {}
      apply();
    });
  });
})();
