// Keep the drawer, touch gestures, and room members in step with the phone styles.
export const PHONE = "(max-width: 44rem), (pointer: coarse) and (max-height: 30rem) and (max-width: 60rem)";

// A turn rewraps messages. Remember the first row in view while the width is stable.
export function keepPhonePlace(phone) {
  let width = window.innerWidth;
  let place;
  let frame;
  document.addEventListener("scroll", ({ target }) => {
    if (!phone.matches || width !== window.innerWidth || !target.matches?.(".history, .feed")) return;
    if (place?.target === target && place.restored === target.scrollTop) return;
    const rows = (target.querySelector(".events") ?? target).children;
    const top = target.getBoundingClientRect().top;
    let low = 0;
    let high = rows.length;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (rows[mid].getBoundingClientRect().bottom <= top) low = mid + 1;
      else high = mid;
    }
    while (rows[low]?.classList.contains("date-line")) low++;
    const row = rows[low];
    place = row && {
      target, row, offset: row.getBoundingClientRect().top - top,
      end: target.scrollHeight - target.scrollTop - target.clientHeight < 4,
    };
  }, true);
  window.addEventListener("resize", () => {
    if (width === window.innerWidth || frame !== undefined) return;
    frame = requestAnimationFrame(() => {
      frame = undefined;
      if (width === window.innerWidth) return;
      width = window.innerWidth;
      if (!phone.matches || !place?.row.isConnected || !place.target.clientHeight) {
        place = null;
        return;
      }
      const { target, row, offset, end } = place;
      if (end) target.scrollTop = target.scrollHeight;
      else {
        const box = row.getBoundingClientRect();
        target.scrollTop += box.top - target.getBoundingClientRect().top - Math.max(offset, 1 - box.height);
      }
      place.restored = target.scrollTop;
    });
  });
}
