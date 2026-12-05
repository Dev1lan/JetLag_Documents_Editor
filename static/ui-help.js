// One floating help panel, including for controls inserted during a re-render.
(() => {
  const bubble = document.createElement('div');
  bubble.className = 'ui-help-bubble';
  bubble.setAttribute('aria-hidden', 'true');
  document.body.append(bubble);
  const triggerAt = (element) => element instanceof Element ? element.closest('.ui-help') : null;
  let active;
  let closeTimer;

  function close() {
    clearTimeout(closeTimer);
    bubble.classList.remove('is-visible');
    active = null;
  }

  function position() {
    if (!active?.isConnected || !active.getClientRects().length) {
      close();
      return;
    }

    const gap = 7;
    const padding = 10;
    const anchor = active.getBoundingClientRect();
    const { width, height } = bubble.getBoundingClientRect();
    const viewportWidth = document.documentElement.clientWidth;
    const viewportHeight = window.innerHeight;
    const centered = anchor.left + (anchor.width - width) / 2;
    const below = anchor.bottom + gap;
    const top = below + height <= viewportHeight - padding ? below : anchor.top - height - gap;
    bubble.style.left = `${Math.max(padding, Math.min(centered, viewportWidth - width - padding))}px`;
    bubble.style.top = `${Math.max(padding, top)}px`;
  }

  function show(trigger) {
    const text = document.getElementById(trigger.getAttribute('aria-describedby'))?.textContent.trim();
    if (!text) return;
    clearTimeout(closeTimer);
    active = trigger;
    bubble.textContent = text;
    position();
    bubble.classList.add('is-visible');
  }

  function closeSoon() {
    clearTimeout(closeTimer);
    closeTimer = setTimeout(() => {
      if (!active?.matches(':hover, :focus-visible') && !bubble.matches(':hover')) close();
    }, 140);
  }

  document.addEventListener('pointerover', (event) => {
    const trigger = triggerAt(event.target);
    if (trigger && event.pointerType !== 'touch') show(trigger);
  });
  document.addEventListener('pointerout', (event) => {
    if (active && triggerAt(event.target) === active && !active.contains(event.relatedTarget)) closeSoon();
  });
  bubble.addEventListener('pointerenter', () => clearTimeout(closeTimer));
  bubble.addEventListener('pointerleave', closeSoon);

  document.addEventListener('focusin', (event) => {
    const trigger = triggerAt(event.target);
    if (trigger?.matches(':focus-visible')) show(trigger);
  });
  document.addEventListener('focusout', (event) => {
    if (active && event.target === active) closeSoon();
  });
  document.addEventListener('click', (event) => {
    const trigger = triggerAt(event.target);
    if (trigger && (trigger !== active || event.pointerType !== 'touch')) show(trigger);
    else if (!bubble.contains(event.target)) close();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && active) close();
  });

  window.addEventListener('resize', position);
  window.addEventListener('scroll', position, true);
})();
