// The OUs an account can be restored into, shared by the Directory selection bar
// and the Jobs action bar.
//
// Both screens ask the same question — "this account is coming back, where does
// it go?" — and an operator who learns the list in one place should not meet a
// different one in the other. The list is assembled from two sources that arrive
// at different times: config (the process OUs, and which OU is the DISABLED one)
// and whatever the directory scan actually saw. Selects register themselves and
// are re-rendered whenever either lands, because a deep link can open a screen
// before /api/config answers.

import { escapeHtml } from "./ui.js?v=50";

let processOus = {};
let disabledOu = "";
let discoveredOus = {};
const registered = new Set();

/** From the server config summary. */
export function configureRestoreOus(config) {
  processOus = config?.ous || {};
  disabledOu = (config?.ad_audit?.disabled_ou || "").trim();
  renderAll();
}

/** OU name -> DN, as the directory scan reported it. */
export function setDiscoveredOus(ouDns) {
  discoveredOus = ouDns || {};
  renderAll();
}

/**
 * Render this select now, and again whenever the list changes.
 *
 * Safe to call more than once for the same element — a Set keeps re-wiring on a
 * re-render from stacking duplicates.
 */
export function registerRestoreOuSelect(select) {
  if (!select) return;
  registered.add(select);
  render(select);
}

function renderAll() {
  for (const select of registered) {
    // A select can be removed from the DOM by a re-render elsewhere; drop it
    // rather than keep writing into a detached node forever.
    if (!select.isConnected) registered.delete(select);
    else render(select);
  }
}

/**
 * Configured process OUs first — that is where a returning account almost
 * always belongs — then everything the scan saw, so an install with its own
 * layout is not stuck. The DISABLED OU is never offered: "restore" into the OU
 * the account is being rescued from is not a destination.
 */
function render(select) {
  const previous = select.value;
  const seen = new Set();
  const option = (dn, label) => {
    const key = (dn || "").trim().toLowerCase();
    if (!key || seen.has(key)) return "";
    if (disabledOu && key === disabledOu.toLowerCase()) return "";
    seen.add(key);
    return `<option value="${escapeHtml(dn)}">${escapeHtml(label)}</option>`;
  };

  const configured = [
    option(processOus.student || "", `Student process OU — ${processOus.student || ""}`),
    option(processOus.staff || "", `Staff process OU — ${processOus.staff || ""}`),
  ].filter(Boolean).join("");
  const discovered = Object.entries(discoveredOus)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, dn]) => option(dn, name))
    .filter(Boolean)
    .join("");

  select.innerHTML = `<option value="">Leave in current OU</option>`
    + (configured ? `<optgroup label="Configured">${configured}</optgroup>` : "")
    + (discovered ? `<optgroup label="Seen in the directory">${discovered}</optgroup>` : "");
  if (previous && select.querySelector(`option[value="${CSS.escape(previous)}"]`)) {
    select.value = previous;
  }
}
