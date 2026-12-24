// Keep the drawer, touch gestures and room members in step with shell/layout.css and room-feed/room-feed.css.
export const PHONE = "(max-width: 44rem), (pointer: coarse) and (max-height: 30rem) and (max-width: 60rem)";
export const ROOM_PHONE = "(max-width: 49.99rem), (pointer: coarse) and (max-height: 30rem) and (max-width: 60rem)";

// A turn rewraps the rows. Remember the first row in view before the resize, since the
// keyboard can also move a focused chat to the end during the same resize.
export function keepPhonePlace(phone) {
  let width = window.innerWidth;
  let place;
  document.addEventListener("scroll", ({ target }) => {
    if (!phone.matches || width !== window.innerWidth || !target.matches?.(".history, .feed")) return;
    // Ignore the scroll event from restoring a row that became shorter than its old offset.
    if (place?.target === target && place.restored === target.scrollTop) return;
    const rows = (target.querySelector(".events") ?? target).children;
    const top = target.getBoundingClientRect().top;
    let low = 0, high = rows.length;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (rows[mid].getBoundingClientRect().bottom <= top) low = mid + 1;
      else high = mid;
    }
    const row = rows[low];
    place = row && { target, row, offset: row.getBoundingClientRect().top - top,
      end: target.scrollHeight - target.scrollTop - target.clientHeight < 4 };
  }, true);
  window.addEventListener("resize", () => {
    if (width === window.innerWidth) return;
    const saved = place;
    requestAnimationFrame(() => {
      width = window.innerWidth;
      if (!phone.matches || !saved?.row.isConnected || !saved.target.clientHeight) {
        place = null;
        return;
      }
      const { target, row, offset, end } = saved;
      if (end) target.scrollTop = target.scrollHeight;
      else {
        const box = row.getBoundingClientRect();
        target.scrollTop += box.top - target.getBoundingClientRect().top - Math.max(offset, 1 - box.height);
      }
      saved.restored = target.scrollTop;
    });
  });
}
