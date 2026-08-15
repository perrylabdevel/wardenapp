/**
 * The status chips on the top bar, as menus.
 *
 * `AD: error` and `Sync: —` were labels. They reported a state and then left the
 * operator to find the buttons that do something about it in a sidebar section
 * two groups down — a column that was also the navigation. Reading the chip and
 * acting on it were in different places, so the chip is now the button: it says
 * what the state is and opens the verbs for that state.
 *
 * Generic over `[data-menu-toggle="<panel id>"]` rather than written twice,
 * because a third chip (Exchange Online, say) should be markup and nothing else.
 *
 * Deliberately not a reimplementation of js/report-menu.js: that menu carries
 * an unseen count, a refresh and a list it owns, and folding the two together
 * would give this one three fields it has no use for. What they do share —
 * outside click closes, Escape closes and restores focus — is small enough to
 * say twice and read once.
 */

const toggles = () => document.querySelectorAll("[data-menu-toggle]");

function panelFor(toggle) {
  return document.getElementById(toggle.dataset.menuToggle);
}

function isOpen(toggle) {
  return panelFor(toggle)?.hidden === false;
}

export function closeStatusMenus({ except = null, restoreFocus = false } = {}) {
  for (const toggle of toggles()) {
    if (toggle === except) continue;
    const panel = panelFor(toggle);
    if (!panel || panel.hidden) continue;
    panel.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    if (restoreFocus) toggle.focus();
  }
}

function open(toggle) {
  const panel = panelFor(toggle);
  if (!panel) return;
  // One menu at a time. Two open chips would overlap on a narrow header and
  // neither would look like the one you clicked.
  closeStatusMenus({ except: toggle });
  panel.hidden = false;
  toggle.setAttribute("aria-expanded", "true");
  panel.querySelector("button, a")?.focus();
}

export function initStatusMenus() {
  for (const toggle of toggles()) {
    const panel = panelFor(toggle);
    if (!panel) continue;

    toggle.addEventListener("click", (event) => {
      event.stopPropagation();
      if (isOpen(toggle)) closeStatusMenus({ restoreFocus: true });
      else open(toggle);
    });

    // Choosing an action closes the menu. Every one of these starts a job that
    // reports through the Activity bar or a toast, so leaving the panel open
    // over the thing it just started is only in the way.
    panel.addEventListener("click", (event) => {
      if (event.target.closest("button, a")) closeStatusMenus();
      else event.stopPropagation();
    });
  }

  document.addEventListener("click", () => closeStatusMenus());
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (![...toggles()].some((toggle) => isOpen(toggle))) return;
    event.preventDefault();
    closeStatusMenus({ restoreFocus: true });
  });
}
