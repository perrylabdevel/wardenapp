/**
 * A person, from the directory snapshot.
 *
 * The lookup this replaced opened an LDAPS bind and then called Microsoft Graph
 * on every debounced keystroke. `/api/directory/find` reads the snapshot the
 * Users workspace already reads and answers in about five milliseconds.
 *
 * Two things are deliberate:
 *
 * * **the row shows the OU.** Almost every live account sits in one of two
 *   staging OUs, and the most common surname in this directory is shared by 247
 *   accounts — where someone is is what tells two Smiths apart;
 * * **the row does not say whether the account is enabled.** A snapshot is a
 *   dated observation. Opening a result re-reads the account live, and that is
 *   where its state comes from.
 *
 * When there is no snapshot, or the endpoint cannot be reached at all, it falls
 * back to the live search: a faster lookup that is unavailable has to mean a
 * slower search, never no search.
 */

import { findDirectoryUsers, searchAdUsers } from "../../api.js";
import { registerProvider } from "../registry.js";

const MIN_QUERY = 2;

function toItem(user) {
  return {
    label: user.label || user.display_name || user.sam_account_name || user.user_principal_name || "",
    hint: user.sam_account_name || "",
    detail: [user.user_principal_name, user.ou].filter(Boolean).join(" · "),
    data: { dn: user.distinguished_name || "", cloudId: user.cloud_id || "" },
  };
}

async function lookup(query) {
  let quick = null;
  try {
    quick = await findDirectoryUsers(query);
  } catch {
    quick = null;
  }
  if (quick && quick.snapshot) return (quick.matches || []).slice(0, 8).map(toItem);

  const live = await searchAdUsers(query);
  return (live.matches || []).slice(0, 8).map(toItem);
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
  run: (item) =>
    window.dispatchEvent(new CustomEvent("warden:open-user", { detail: item.data })),
});
