/**
 * Preferences: localStorage is the cache, the server is the record.
 *
 * Theme, density, sidebar state, column widths, pane sizes and the recent-users
 * list all lived in `localStorage` and nowhere else. That means two things a
 * second operator notices immediately: your setup does not follow you to another
 * machine, and two people sharing a browser profile on the admin workstation
 * inherit each other's. Neither is a security problem. Both read as an
 * unfinished app.
 *
 * The obvious fix — fetch preferences before first paint — is the wrong trade.
 * `themes/boot.js` applies the palette from `localStorage` synchronously,
 * before anything renders, precisely so the console does not flash the wrong
 * colours; putting a network round-trip in front of that would swap a real
 * papercut for a worse one. So: **apply local, then reconcile.**
 *
 * The reconciliation rule, and the reason it is not simply "server wins":
 *
 * * A key the server knows about is authoritative — that is what makes a
 *   preference follow you to a new machine.
 * * A key only the browser knows about is pushed *up*, not discarded. The first
 *   sign-in after this ships would otherwise wipe the setup someone has been
 *   building for months, which is a bad first impression of a feature whose
 *   entire pitch is "your setup follows you".
 *
 * Existing modules are left alone. They keep calling `localStorage` exactly as
 * before, and this module patches `setItem`/`removeItem` to notice writes to
 * keys it recognises and push them up, debounced. Seven modules did not need to
 * learn about the network to get this, and a future one gets it by adding a line
 * to the map below rather than by remembering to call something.
 */

const ENDPOINT = "/api/preferences/me";

/**
 * Which `localStorage` key holds which preference.
 *
 * Values are either a path (a one-to-one key) or `{ prefix, path }` for the
 * families where the key is generated per grid or per pane — those collapse into
 * a single object-valued preference, because "the widths of every column in
 * every grid" is one thing an operator has, not forty.
 */
const SIMPLE_KEYS = new Map([
  ["warden-theme-v1", "ui.theme"],
  ["warden-theme-custom-v1", "ui.custom_palettes"],
  ["warden.density", "ui.density"],
  ["warden.sidebarCollapsed", "ui.sidebar_collapsed"],
  ["warden.users.recent.v1", "ui.recent_users"],
  ["warden.activityCollapsed", "ui.activity_collapsed"],
]);

const KEY_FAMILIES = [
  // Column order and width, keyed per grid — `jobs.cols.v1.<run_type>` and the
  // Users directory's own.
  { test: (key) => key.includes(".cols.v1."), path: "ui.grid_columns" },
  // Sidebar width and every workspace's split.
  { test: (key) => key.startsWith("warden.shell.") || key.startsWith("warden.sidebarWidth."), path: "ui.pane_sizes" },
];

/** Every key this module owns, for the sign-out sweep. */
function isManaged(key) {
  return SIMPLE_KEYS.has(key) || KEY_FAMILIES.some((family) => family.test(key));
}

function familyFor(key) {
  return KEY_FAMILIES.find((family) => family.test(key)) || null;
}

// ---------------------------------------------------------------------------
// raw storage access
// ---------------------------------------------------------------------------

// Captured before the patch below, so the write-through path can touch storage
// without re-entering itself.
const rawSetItem = localStorage.setItem.bind(localStorage);
const rawRemoveItem = localStorage.removeItem.bind(localStorage);

function readRaw(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeRaw(key, value) {
  try {
    rawSetItem(key, value);
  } catch {
    /* storage unavailable — preferences just do not persist locally */
  }
}

/** Snapshot every key in a family as { key: value }. */
function collectFamily(family) {
  const collected = {};
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && family.test(key)) collected[key] = localStorage.getItem(key);
    }
  } catch {
    /* ignore */
  }
  return collected;
}

// ---------------------------------------------------------------------------
// write-through
// ---------------------------------------------------------------------------

let pending = {};
let flushTimer = null;
let enabled = false;

/**
 * Coalesce writes. Dragging a column edge fires a write per pointer move, and
 * one PUT per pixel would be absurd; a short debounce turns a drag into one
 * request without making the save feel deferred.
 */
function schedule(path, value) {
  if (!enabled) return;
  pending[path] = value;
  if (flushTimer) clearTimeout(flushTimer);
  flushTimer = setTimeout(flush, 600);
}

async function flush() {
  flushTimer = null;
  const updates = pending;
  pending = {};
  if (!Object.keys(updates).length) return;
  try {
    await fetch(ENDPOINT, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ updates }),
    });
  } catch {
    // Preferences are chrome. A failed sync leaves the local value in place and
    // the next change tries again; surfacing a toast for a theme that did not
    // reach the server would be louder than the problem.
  }
}

/** Called by the storage patch when a managed key changes. */
function onLocalWrite(key) {
  const simple = SIMPLE_KEYS.get(key);
  if (simple) {
    schedule(simple, parseMaybeJson(readRaw(key)));
    return;
  }
  const family = familyFor(key);
  if (family) schedule(family.path, collectFamily(family));
}

/**
 * Some keys hold JSON and some hold a bare string. Storing the parsed form
 * server-side keeps the payload readable and means a future non-browser client
 * is not parsing strings-in-strings.
 */
function parseMaybeJson(raw) {
  if (raw === null) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return raw;
  }
}

function serialize(value) {
  return typeof value === "string" ? value : JSON.stringify(value);
}

// ---------------------------------------------------------------------------
// load and reconcile
// ---------------------------------------------------------------------------

/**
 * Reconcile this browser against the server, then start writing through.
 *
 * Runs after first paint, so the local theme has already been applied and the
 * only visible effect of a difference is a single correction rather than a
 * flash of unstyled console.
 */
export async function initPreferences() {
  let body = null;
  try {
    const response = await fetch(ENDPOINT, { headers: { Accept: "application/json" } });
    if (response.ok) body = await response.json();
  } catch {
    /* offline or signed out — keep using the local cache */
  }

  // Patch storage before the first push so the adoption writes below are the
  // only ones that bypass it.
  patchStorage();
  enabled = true;

  if (!body) return null;
  const stored = body.preferences || {};

  const adopt = {};
  for (const [key, path] of SIMPLE_KEYS) {
    if (Object.prototype.hasOwnProperty.call(stored, path)) {
      applySimple(key, stored[path]);
    } else {
      const local = readRaw(key);
      // Only push a value that exists. Sending null for every unset preference
      // would be a write on every load and would look like churn in the file.
      if (local !== null) adopt[path] = parseMaybeJson(local);
    }
  }

  for (const family of KEY_FAMILIES) {
    if (Object.prototype.hasOwnProperty.call(stored, family.path)) {
      applyFamily(family, stored[family.path]);
    } else {
      const local = collectFamily(family);
      if (Object.keys(local).length) adopt[family.path] = local;
    }
  }

  if (Object.keys(adopt).length) {
    pending = { ...adopt, ...pending };
    await flush();
  }
  return body;
}

function applySimple(key, value) {
  if (value === null || value === undefined) {
    try {
      rawRemoveItem(key);
    } catch {
      /* ignore */
    }
    return;
  }
  writeRaw(key, serialize(value));
}

function applyFamily(family, value) {
  if (!value || typeof value !== "object") return;
  for (const [key, entry] of Object.entries(value)) {
    // Guard the key as well as the value: the family's own test is what decides
    // which keys this module may write, and a stored object is data from a file.
    if (family.test(key) && typeof entry === "string") writeRaw(key, entry);
  }
}

/**
 * Notice writes from the seven modules that already own these keys.
 *
 * Patching a browser API is not free, and it is the right call here anyway: the
 * alternative is threading a callback through density, sidebar, grid, resize,
 * shell, themes and the recent-users list, and then relying on every future
 * module remembering to call it. This way the map above is the single statement
 * of what syncs.
 */
let patched = false;

function patchStorage() {
  if (patched) return;
  patched = true;
  localStorage.setItem = function setItem(key, value) {
    rawSetItem(key, value);
    if (isManaged(key)) onLocalWrite(key);
  };
  localStorage.removeItem = function removeItem(key) {
    rawRemoveItem(key);
    if (isManaged(key)) onLocalWrite(key);
  };
}

/**
 * Drop this browser's copy on the way out.
 *
 * The whole reason category 2 was a papercut is two people sharing a profile on
 * the admin workstation. Syncing to the server without clearing on sign-out
 * would make that worse, not better: the next person to sign in would see the
 * previous one's setup applied before their own arrived.
 */
export function clearLocalPreferences() {
  enabled = false;
  if (flushTimer) clearTimeout(flushTimer);
  flushTimer = null;
  pending = {};
  const doomed = [];
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && isManaged(key)) doomed.push(key);
    }
    // Legacy theme keys boot.js still reads as a fallback. Left behind, they
    // would repaint the previous operator's palette on the next sign-in.
    doomed.push("argos-theme-v1");
    for (const key of doomed) rawRemoveItem(key);
  } catch {
    /* ignore */
  }
  return doomed.length;
}
