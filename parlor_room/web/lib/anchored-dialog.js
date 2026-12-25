// Keep a modal panel beside its opener, including when the viewport or its contents change.
export function anchorDialog(dialog, opener) {
  const wide = window.matchMedia('(min-width: 44.0625rem)');
  const position = () => {
    if (!wide.matches) {
      dialog.style.removeProperty('left'); dialog.style.removeProperty('top');
      return;
    }
    const anchor = opener.getBoundingClientRect();
    const box = dialog.getBoundingClientRect();
    const gap = 8, edge = 8;
    const left = Math.max(edge, Math.min(anchor.left, window.innerWidth - box.width - edge));
    const below = anchor.bottom + gap;
    const top = below + box.height <= window.innerHeight - edge ? below :
      Math.max(edge, Math.min(anchor.top - box.height - gap, window.innerHeight - box.height - edge));
    dialog.style.left = `${left}px`;
    dialog.style.top = `${top}px`;
  };
  const outside = event => {
    if (event.target !== dialog) return;
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
  };
  const observer = new ResizeObserver(position);
  dialog.addEventListener('click', outside);
  window.addEventListener('resize', position);
  window.addEventListener('scroll', position, true);
  observer.observe(dialog);
  position();
  dialog.addEventListener('close', () => {
    observer.disconnect();
    dialog.removeEventListener('click', outside);
    window.removeEventListener('resize', position);
    window.removeEventListener('scroll', position, true);
  }, { once: true });
}
