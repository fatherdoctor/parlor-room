// Keep a modal panel beside its opener on a wide page.
import { PHONE } from "./phone.js";

export function anchorDialog(dialog, opener, { phoneBackdrop = false } = {}) {
  const phone = window.matchMedia?.(PHONE) ?? { matches: true };
  const position = () => {
    if (phone.matches || !opener) {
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
    if (event.target !== dialog || (phone.matches && !phoneBackdrop)) return;
    // A press on the padding of the dialog also lands on the dialog element, so its place decides.
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
  };
  const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(position) : null;
  const cleanup = () => {
    observer?.disconnect();
    dialog.removeEventListener('click', outside);
    dialog.removeEventListener('close', cleanup);
    window.removeEventListener('resize', position);
    window.removeEventListener('scroll', position, true);
  };
  dialog.addEventListener('click', outside);
  dialog.addEventListener('close', cleanup);
  window.addEventListener('resize', position);
  window.addEventListener('scroll', position, true);
  observer?.observe(dialog);
  position();
  return cleanup;
}
