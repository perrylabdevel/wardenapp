/**
 * The account record as a tabbed inspector.
 *
 * The detail card renders nine panels in one scrolling column: attributes,
 * read-only facts, proxy addresses, cloud check, auth phone, rename, pilot
 * migration, and two action rows. Six carry their own dry-run/live pair, so by
 * the time you reached "Apply changes" it was several screens from the fields it
 * applies to — and on the shell's 420px pane, further still.
 *
 * Five tabs — Identity, Mail & proxies, Cloud, Authentication, Lifecycle — over
 * the panels that already exist. Like `settings-console.js` this reads the
 * markup rather than replacing it: each group carries `data-ue-tab`, the strip
 * is built from what it finds, and a panel added to index.html joins a tab
 * without this file knowing what any particular setting means.
 *
 * Two things it adds beyond hiding and showing:
 *
 * * a **dirty count** in the action bar, which is why the bar sits outside the
 *   tabs. Tabs create a new way to lose track of an edit — change a surname,
 *   switch to Cloud, and the pending change is off screen. The count is visible
 *   from every tab and says how many fields differ from what was loaded.
 * * **tab hints**: a tab whose panels are all hidden is not rendered at all, so
 *   a cloud-only account does not offer an on-prem Rename tab that would do
 *   nothing. `.ue-onprem-only` is toggled by `populateForm`, and the strip is
 *   rebuilt after it.
 */

const TAB_ORDER = ["identity", "mail", "cloud", "auth", "lifecycle"];

const $ = (id) => document.getElementById(id);

let activeTab = "identity";
/** What the fields held when the record was loaded — the dirty count's baseline. */
let baseline = new Map();

function panels() {
  return Array.from(document.querySelectorAll("#user-editor-form [data-ue-tab]"));
}

/** A panel hidden for this account — cloud-only, or a pilot that does not apply.

`populateForm` adds Tailwind's `hidden` to `.ue-onprem-only` for cloud-only
records. Tab switching uses `ue-panel-hidden` instead; treating any
`display:none` on-prem panel as unavailable made Mail & proxies and Lifecycle
vanish from the strip whenever the operator had been on another tab and the
record was reloaded.
*/
function isUnavailable(panel) {
  return panel.classList.contains("hidden");
}

function tabsPresent() {
  const seen = new Map();
  for (const panel of panels()) {
    const name = panel.dataset.ueTab;
    if (!name) continue;
    const available = !isUnavailable(panel);
    // A tab survives if any one of its panels does.
    seen.set(name, (seen.get(name) || false) || available);
    if (panel.dataset.ueTabLabel && !seen.has(`label:${name}`)) {
      seen.set(`label:${name}`, panel.dataset.ueTabLabel);
    }
  }
  return TAB_ORDER
    .filter((name) => seen.get(name))
    .map((name) => ({ name, label: seen.get(`label:${name}`) || name }));
}

/**
 * Make one tab the visible one.
 *
 * Exported for the account action rail: two of its icons open a panel rather
 * than firing, and a panel on a hidden tab is not opened by scrolling to it.
 */
export function showUserTab(name) {
  showTab(name);
}

function showTab(name) {
  activeTab = name;
  for (const panel of panels()) {
    panel.classList.toggle("ue-panel-hidden", panel.dataset.ueTab !== name);
  }
  for (const button of document.querySelectorAll("#ue-tabs .ue-tab")) {
    const on = button.dataset.ueTabTarget === name;
    button.classList.toggle("ue-tab-active", on);
    button.setAttribute("aria-selected", String(on));
    button.tabIndex = on ? 0 : -1;
  }
}

/**
 * Rebuild the strip for the account now on screen.
 *
 * Called after every `populateForm`, because which tabs apply is a property of
 * the account: a cloud-only record has no on-prem panels at all.
 */
export function renderUserTabs() {
  const strip = $("ue-tabs");
  if (!strip) return;

  const available = tabsPresent();
  strip.innerHTML = "";
  for (const { name, label } of available) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ue-tab";
    button.dataset.ueTabTarget = name;
    button.setAttribute("role", "tab");
    button.textContent = label;
    button.addEventListener("click", () => showTab(name));
    strip.appendChild(button);
  }

  // Keep the operator where they were if that tab still applies; otherwise the
  // first one. Jumping back to Identity on every record would undo the reason
  // someone opened Cloud in the first place.
  const names = available.map((tab) => tab.name);
  showTab(names.includes(activeTab) ? activeTab : names[0] || "identity");

  strip.addEventListener("keydown", onStripKeydown);
}

function onStripKeydown(event) {
  if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
  const buttons = Array.from(document.querySelectorAll("#ue-tabs .ue-tab"));
  const index = buttons.findIndex((b) => b.dataset.ueTabTarget === activeTab);
  if (index < 0) return;
  event.preventDefault();
  const next = buttons[(index + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length];
  showTab(next.dataset.ueTabTarget);
  next.focus();
}

function editableFields() {
  return Array.from(document.querySelectorAll("#user-editor-form [data-user-field]"));
}

function valueOf(field) {
  return field.type === "checkbox" ? String(field.checked) : field.value;
}

/** Snapshot the loaded record. Anything differing from this is a pending edit. */
export function resetUserDirtyBaseline() {
  baseline = new Map(editableFields().map((field) => [field.id, valueOf(field)]));
  renderUserDirtyCount();
}

export function renderUserDirtyCount() {
  const el = $("ue-dirty-count");
  if (!el) return;
  const dirty = editableFields().filter(
    (field) => baseline.has(field.id) && baseline.get(field.id) !== valueOf(field),
  );
  el.textContent = dirty.length
    ? `${dirty.length} unsaved ${dirty.length === 1 ? "change" : "changes"}`
    : "No changes";
  el.classList.toggle("is-dirty", dirty.length > 0);

  // Mark the tabs holding them, so a pending edit is never invisible from the
  // tab you happen to be on.
  const tabsWithEdits = new Set(
    dirty.map((field) => field.closest("[data-ue-tab]")?.dataset.ueTab).filter(Boolean),
  );
  for (const button of document.querySelectorAll("#ue-tabs .ue-tab")) {
    button.classList.toggle("ue-tab-dirty", tabsWithEdits.has(button.dataset.ueTabTarget));
  }
}

export function initUserInspector() {
  const form = $("user-editor-form");
  if (!form) return;
  // Delegated: the count has to follow typing in any field, and the fields are
  // markup rather than something this module renders.
  form.addEventListener("input", renderUserDirtyCount);
  form.addEventListener("change", renderUserDirtyCount);
}
