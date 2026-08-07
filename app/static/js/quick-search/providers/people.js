/**
 * A person, from the directory snapshot.
 *
 * The lookup this replaced opened an LDAPS bind and then called Microsoft Graph
 * on every debounced keystroke. `/api/directory/find` reads the snapshot the
 * Users workspace already reads and answers in about five milliseconds.
 *
 * Three things are deliberate:
 *
 * * **the row shows the OU.** Almost every live account sits in one of two
 *   staging OUs, and the most common surname in this directory is shared by 247
 *   accounts — where someone is is what tells two Smiths apart;
 * * **the row does not say whether the account is enabled.** A snapshot is a
 *   dated observation. Opening a result re-reads the account live, and that is
 *   where its state comes from;
 * * **the footer says how old the answer is**, because a person hired this
 *   morning will not be in last night's snapshot, and the age is what tells
 *   someone to refresh rather than conclude the account does not exist.
 *
 * When there is no snapshot, or the endpoint cannot be reached at all, it falls
 * back to the live search and says so: a faster lookup that is unavailable has
 * to mean a slower search, never no search.
 */

import { findDirectoryUsers, searchAdUsers } from "../../api.js";
import { registerProvider } from "../registry.js";

const MIN_QUERY = 2;

/**
 * Whether this search reaches into the excluded OUs.
 *
 * Per search and not sticky, reset every time the palette opens — 63% of the
 * directory is in `OU=DISABLED`, and nobody should end up permanently searching
 * a directory that is two-thirds tombstones without remembering why they are.
 */
let includeExcluded = false;

window.addEventListener("warden:quick-search-opened", () => {
  includeExcluded = false;
});

function age(seconds) {
  const n = Number(seconds);
  if (!Number.isFinite(n)) return "";
  if (n < 90) return "just now";
  if (n < 5400) return `${Math.round(n / 60)}m old`;
  if (n < 172800) return `${Math.round(n / 3600)}h old`;
  return `${Math.round(n / 86400)}d old`;
}

function toItem(user) {
  return {
    label: user.label || user.display_name || user.sam_account_name || user.user_principal_name || "",
    hint: user.sam_account_name || "",
    detail: [user.user_principal_name, user.ou].filter(Boolean).join(" · "),
    data: {
      dn: user.distinguished_name || "",
      cloudId: user.cloud_id || "",
      upn: user.user_principal_name || "",
      sam: user.sam_account_name || "",
      campusId: user.extension_attribute3 || "",
    },
  };
}

async function lookup(query) {
  let quick = null;
  try {
    quick = await findDirectoryUsers(query, { includeExcludedOus: includeExcluded });
  } catch {
    quick = null;
  }

  if (!quick || !quick.snapshot) {
    const live = await searchAdUsers(query);
    return {
      items: (live.matches || []).slice(0, 8).map(toItem),
      note: "live directory — no snapshot",
    };
  }

  const items = (quick.matches || []).slice(0, 8).map(toItem);

  // Finding someone in DISABLED is how re-enabling them starts, so the ones
  // held back are offered rather than hidden — as a row, because a second
  // control for it would be a control nobody finds.
  const withheld = Number(quick.excluded_count) || 0;
  if (withheld && !includeExcluded) {
    items.push({
      label: `Show ${withheld} more in excluded OUs`,
      hint: "incl. DISABLED",
      keepOpen: true,
      data: { widen: true },
    });
  }

  const parts = [`snapshot ${age(quick.snapshot.age_seconds)}`];
  if (includeExcluded) parts.push("including excluded OUs");
  if (quick.truncated) parts.push(`${quick.total} matched`);
  return { items, note: parts.join(" · ") };
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // Clipboard permission is the browser's call, not ours to work around.
  }
}

registerProvider({
  id: "people",
  kind: "Account",
  prefix: "@",
  order: 30,
  minQuery: MIN_QUERY,
  search: (query) => lookup(query),
  // Hands off to the user editor, which fetches the account live. Nothing here
  // acts on the snapshot's copy of a record.
  run: (item) => {
    if (item.data?.widen) {
      includeExcluded = true;
      return;
    }
    window.dispatchEvent(new CustomEvent("warden:open-user", { detail: item.data }));
  },
  actions: (item) => {
    if (item.data?.widen) return [];
    const actions = [
      {
        label: "Open in the user editor",
        hint: "Enter",
        run: (target) =>
          window.dispatchEvent(new CustomEvent("warden:open-user", { detail: target.data })),
      },
    ];
    if (item.data.upn) actions.push({ label: `Copy ${item.data.upn}`, hint: "UPN", run: (t) => copy(t.data.upn) });
    if (item.data.sam) actions.push({ label: `Copy ${item.data.sam}`, hint: "Account", run: (t) => copy(t.data.sam) });
    if (item.data.campusId) {
      actions.push({ label: `Copy ${item.data.campusId}`, hint: "Campus ID", run: (t) => copy(t.data.campusId) });
    }
    return actions;
  },
});
