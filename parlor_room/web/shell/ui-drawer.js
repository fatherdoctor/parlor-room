// The menu button of the header, with what it opens: the drawer on a phone, the rail on a desktop.
import { PHONE } from "../lib/phone.js";
import { drawer, rail, sessionsButton, upcalls } from "../core/legacy-dom.js";

// A call into the module above this one (see core/legacy-dom.js). The name is bound through a pattern because the
// function has one plain declaration, in the module that owns it.
const { refreshSessionSummaries } = upcalls("refreshSessionSummaries");

export function initSessionDrawer() {
  const mobile = window.matchMedia(PHONE);
  // Share the foot, including the live usage button, with the list that is visible.
  const foot = document.querySelector(".rail-foot");
  const usage = document.querySelector("#usage");
  const bar = usage?.parentNode;
  const next = usage?.nextElementSibling;
  let pointerDownInside = false;

  const syncToggle = () => {
    const isMobile = mobile.matches;
    const expanded = isMobile ? Boolean(drawer.open) : !rail.hidden;
    sessionsButton.setAttribute("aria-expanded", String(expanded));
    sessionsButton.setAttribute("aria-controls", isMobile ? "session-drawer" : "session-rail");
    if (isMobile) sessionsButton.setAttribute("aria-haspopup", "dialog");
    else sessionsButton.removeAttribute("aria-haspopup");
  };

  const closeDesktopRail = () => {
    if (rail.hidden) return;
    rail.hidden = true;
    syncToggle();
    sessionsButton.focus();
  };

  sessionsButton.addEventListener("click", () => {
    if (mobile.matches) {
      if (drawer.open) {
        drawer.close();
      } else {
        if (foot) {
          drawer.append(foot);
          if (usage) foot.insertBefore(usage, foot.lastElementChild);
        }
        sessionsButton.focus();
        drawer.showModal();
        syncToggle();
        void refreshSessionSummaries();
      }
      return;
    }
    if (rail.hidden) {
      rail.hidden = false;
      syncToggle();
      void refreshSessionSummaries();
    } else {
      closeDesktopRail();
    }
  });

  drawer.addEventListener("pointerdown", event => {
    pointerDownInside = event.target !== drawer;
  });

  drawer.addEventListener("click", event => {
    const startedInside = pointerDownInside;
    pointerDownInside = false;
    if (!startedInside && event.target === drawer && drawer.open) drawer.close();
  });

  drawer.addEventListener("close", () => {
    if (drawer.open) return;
    if (foot) {
      rail.append(foot);
      if (bar) bar.insertBefore(usage, next);
    }
    pointerDownInside = false;
    syncToggle();
    // A new view may already have taken focus by the time the close event arrives.
    if (document.activeElement === document.body || drawer.contains(document.activeElement)) sessionsButton.focus();
  });

  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (mobile.matches || rail.hidden) return;
    if (document.querySelector?.("dialog[open]")) return;
    event.preventDefault();
    closeDesktopRail();
  });

  mobile.addEventListener("change", event => {
    if (!event.matches && drawer.open) drawer.close();
    syncToggle();
  });

  syncToggle();
}
