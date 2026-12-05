/* Native controls, 4px rhythm, quiet surfaces; one blue action accent and explicit semantic states. */
(() => {
  const key = 'sborshchik.theme';
  const allowed = ['light', 'dark', 'system'];
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  let selected = 'system';
  try { const saved = localStorage.getItem(key); if (allowed.includes(saved)) selected = saved; } catch (_) {}
  const apply = () => {
    const resolved = selected === 'system' ? (media.matches ? 'dark' : 'light') : selected;
    document.documentElement.dataset.theme = resolved;
    document.documentElement.style.colorScheme = resolved;
  };
  apply();
  media.addEventListener('change', apply);
  document.addEventListener('DOMContentLoaded', () => {
    const select = document.getElementById('themeSelect');
    select.value = selected;
    select.addEventListener('change', () => {
      if (!allowed.includes(select.value)) return;
      selected = select.value;
      try { localStorage.setItem(key, selected); } catch (_) {}
      apply();
    });
  });
})();
