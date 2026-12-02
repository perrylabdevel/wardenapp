/**
 * "Send SSO document" — the one dispatch path, wired into three screens.
 *
 * The handout used to leave Warden exactly once: attached to the notice that
 * fires the moment a live create finishes. Every request after that — a student
 * who deleted it, an account made before the notice was switched on, a list a
 * dean sends over — had no path at all.
 *
 * Three screens legitimately need it, and they are the three places an operator
 * already has the people in front of them:
 *
 * * the **account card**, for the person on the phone;
 * * the **directory selection**, for a filtered set;
 * * a **job report**, for the run that created them — and only there does
 *   Warden know a personal address, because `finaid` came off the source row.
 *
 * Rather than three copies of a select, an address box and a pair of buttons,
 * this module owns the controls' behaviour and the send itself. Each screen
 * supplies ids and the accounts; the confirmation, the phrase, the toast and
 * the deep link into the job report are the same everywhere, because a mailing
 * of one and a mailing of four hundred deserve the same account of themselves.
 */

import { sendSsoDocument } from "./api.js";
import { CONFIRMED, DRY_RUN, confirmAction } from "./confirm-dialog.js";
import { $, logJobSummary, runWithActivity, ssoSendFromAddress, withLoading } from "./ui.js";

export const ADDRESS_CAMPUS = "campus";
export const ADDRESS_PERSONAL = "personal";
export const ADDRESS_CUSTOM = "custom";

/** How each mode reads in a confirmation, given what the run will do. */
function destinationSentence(addressMode, toAddress, count) {
  if (addressMode === ADDRESS_CUSTOM) {
    if (!toAddress) return "Each document goes to the address on its row.";
    const typed = rowAddresses({ to_address: toAddress });
    // A typed list means a copy each — say so, because "every document goes to
    // a@x.com, b@y.com" reads like one message to a strange address.
    return typed.length > 1
      ? `Every document goes to all ${typed.length}: ${typed.map((t) => t.address).join(", ")}. `
        + "Each address receives its own copy."
      : `Every document goes to ${toAddress}.`;
  }
  if (addressMode === ADDRESS_PERSONAL) {
    return "Each document goes to the student's personal address in Banner — HOM1, then HOM2. "
      + "Only where Banner has neither does it use the address recorded at import. "
      + "Accounts without either are reported, not sent.";
  }
  return count === 1
    ? "The document goes to the account's own campus mailbox."
    : "Each document goes to that account's own campus mailbox.";
}

/**
 * Every address a row actually carries, and which column it came from.
 *
 * The confirmation used to list each person's campus UPN — the one address the
 * mail is *not* going to in personal mode. Before mailing four hundred
 * students, what an operator needs to read is where each message will land.
 *
 * Cells are split rather than taken whole: a source export can put more than
 * one address in `FINAID`, and showing `a@x.com, b@y.com` as a single
 * unusable-looking value hides that. Splitting here is display only — which
 * of them a message is *sent* to is `app/notifications/addresses.py`, and that
 * still takes one.
 */
const ADDRESS_COLUMNS = [
  ["finaid", "personal"],
  ["work1", "work"],
  ["to_address", "override"],
];

const EMAIL_LIKE = /^[^@\s,;<>]+@[^@\s,;<>]+\.[A-Za-z]{2,}$/;

export function rowAddresses(row = {}) {
  const found = [];
  const seen = new Set();
  for (const [field, source] of ADDRESS_COLUMNS) {
    for (const part of String(row[field] || "").split(/[,;\s]+/)) {
      const value = part.trim();
      if (!value || !EMAIL_LIKE.test(value)) continue;
      const key = value.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      found.push({ address: value, source });
    }
  }
  return found;
}

/**
 * The confirmation's recipient list.
 *
 * Campus mode is the one case where the account's own mailbox is the
 * destination, so that is what it shows. Every other mode shows the addresses
 * on the row, labelled by the column they came from, and says plainly when
 * there are none — a row with no personal address is reported rather than sent,
 * and finding that out afterwards is finding it out too late.
 */
export function recipientRows(accounts, addressMode, toAddress) {
  return accounts.map((row) => {
    const name = row.display_name || row.sam_account_name || row.user_principal_name || "(unnamed account)";
    if (addressMode === ADDRESS_CAMPUS) {
      return { label: name, detail: row.user_principal_name || row.mail || "", tone: "warn" };
    }
    if (addressMode === ADDRESS_CUSTOM && toAddress) {
      const typed = rowAddresses({ to_address: toAddress }).map((t) => t.address);
      return { label: name, detail: typed.join(", ") || toAddress, tone: "warn" };
    }
    const found = rowAddresses(row);
    // The first is the one that will be used; the rest are shown because they
    // exist and an operator may want the other one.
    const [first, ...rest] = found;
    const extra = rest.map((entry) => `${entry.address} (${entry.source})`).join(", ");
    const listed = first ? (extra ? `${first.address} — also ${extra}` : first.address) : "";
    if (addressMode === ADDRESS_PERSONAL) {
      // Banner is read at send time and wins over anything on this row, so the
      // row's FINAID is only the fallback — naming it as the destination would
      // name an address the mail may not go to. The dry run reports the real one.
      const fallback = listed ? `, else ${listed}` : ", else the address recorded at import";
      return { label: name, detail: `Banner HOM1 / HOM2${fallback}`, tone: "warn" };
    }
    if (!listed) {
      return { label: name, detail: "no address on this row — will be reported, not sent", tone: "warn" };
    }
    return { label: name, detail: listed, tone: "warn" };
  });
}

/**
 * Show the address box only for the mode that uses it.
 *
 * Called on change and once at wiring time, so a reloaded page with a
 * remembered select value does not hide the box its mode depends on.
 */
export function wireSsoAddressMode({ selectId, addressWrapId }) {
  const select = $(selectId);
  const wrap = $(addressWrapId);
  if (!select || !wrap) return;
  const sync = () => {
    const custom = select.value === ADDRESS_CUSTOM;
    wrap.classList.toggle("hidden", !custom);
    wrap.classList.toggle("flex", custom);
  };
  select.addEventListener("change", sync);
  sync();
}

/**
 * Put the dispatch controls back to their defaults.
 *
 * These controls describe *this* mailing — who it goes to, whether the account
 * is new — and none of that survives the subject changing. An address typed for
 * one student stayed in the box when the next account was loaded into the
 * inspector, so the next send offered to mail that person's handout to the
 * previous person's inbox, with nothing on screen saying so. The confirmation
 * does name the address, which is the only reason this was survivable; it is
 * still the wrong default, and the fix is that switching subject clears the
 * form rather than that the operator reads harder.
 *
 * Call it wherever the subject changes: a new account in the inspector, a
 * different job report, a cleared directory selection. The mode goes back to
 * campus because that is the one destination that is always correct for
 * whoever is now on screen — it is read off the account itself.
 */
export function resetSsoControls({
  selectId,
  addressId,
  addressWrapId,
  newAccountId,
  attachPdfId,
} = {}) {
  const select = selectId ? $(selectId) : null;
  if (select) select.value = ADDRESS_CAMPUS;
  const address = addressId ? $(addressId) : null;
  if (address) address.value = "";
  const newAccount = newAccountId ? $(newAccountId) : null;
  if (newAccount) newAccount.checked = false;
  // The one control whose default is on: the printable copy is what someone
  // asking for the handout a second time usually wants.
  const attachPdf = attachPdfId ? $(attachPdfId) : null;
  if (attachPdf) attachPdf.checked = true;
  // The wrap follows the select, and `change` does not fire on a programmatic
  // assignment — dispatch it so the box hides itself rather than sitting there
  // empty under a mode that no longer uses it.
  const wrap = addressWrapId ? $(addressWrapId) : null;
  if (wrap) {
    wrap.classList.add("hidden");
    wrap.classList.remove("flex");
  } else if (select) {
    select.dispatchEvent(new Event("change"));
  }
}

export function readSsoOptions({ selectId, addressId, newAccountId, attachPdfId } = {}) {
  const attach = attachPdfId ? $(attachPdfId) : null;
  return {
    addressMode: $(selectId)?.value || ADDRESS_CAMPUS,
    toAddress: ($(addressId)?.value || "").trim(),
    newAccount: Boolean($(newAccountId)?.checked),
    // Absent control means the screen does not offer the choice — the bulk
    // paths don't — and the default stands.
    attachPdf: attach ? Boolean(attach.checked) : true,
  };
}

/**
 * Run one dispatch, dry or live.
 *
 * The live path always asks. There is no selection size at which mailing people
 * is routine, and unlike a disable there is no second click that undoes it —
 * so the typed phrase applies to a single account as much as to a batch.
 */
export async function runSsoDispatch({
  accounts,
  options = {},
  dryRun,
  button,
} = {}) {
  if (!accounts?.length) throw new Error("Select at least one account.");
  const {
    addressMode = ADDRESS_CAMPUS,
    toAddress = "",
    newAccount = false,
    attachPdf = true,
  } = options;
  const count = accounts.length;

  if (addressMode === ADDRESS_CUSTOM && !toAddress && !accounts.every((row) => row.to_address)) {
    throw new Error("Enter the address to send to.");
  }

  if (!dryRun) {
    const from = ssoSendFromAddress();
    const choice = await confirmAction({
      title: `Email the SSO document to ${count} account${count === 1 ? "" : "s"}`,
      tier: "high",
      intent: destinationSentence(addressMode, toAddress, count),
      rows: recipientRows(accounts, addressMode, toAddress),
      notes: [
        ...(from
          ? [attachPdf
            ? `Sent from ${from}. The message carries the login instructions, with the PDF attached too.`
            : `Sent from ${from}. The message carries the login instructions; no PDF is attached.`]
          : []),
        newAccount
          ? "The message states the temporary-password formula, so only send it for accounts that really are new."
          : "The message does not mention a password — it says the existing one is unchanged.",
        "Mail cannot be recalled. Dry-run first if you are unsure who is in this selection.",
      ],
      phrase: "SEND",
      confirmLabel: `Send ${count}`,
      dryRunLabel: "Dry-run instead",
    });
    if (choice !== CONFIRMED) {
      // A dry run from inside the dialog is the safe answer to the same
      // question, so take it rather than making the operator find the button.
      if (choice === DRY_RUN) {
        return runSsoDispatch({ accounts, options, dryRun: true, button });
      }
      return null;
    }
  }

  return withLoading(button, async () => runWithActivity(
    dryRun ? "SSO document (dry run)" : "Send SSO document",
    dryRun
      ? [
          { id: "check", label: "Check addresses" },
          { id: "report", label: "Report" },
        ]
      : [
          { id: "send", label: "Send mail" },
          { id: "report", label: "Report" },
        ],
    async ({ setPhase, log }) => {
      const phaseId = dryRun ? "check" : "send";
      setPhase(phaseId, "active", dryRun ? "Checking eligibility…" : "Sending…");
      const data = await sendSsoDocument({
        accounts,
        addressMode,
        toAddress,
        newAccount,
        attachPdf,
        dryRun,
      });
      const summary = data.notification_summary || {};
      const sent = Number(summary.sent || 0);
      const failed = Number(summary.failed || 0);
      const noAddress = Number(summary.no_address || 0);
      const skipped = Number(summary.skipped || 0);
      if (dryRun) {
        const planned = count - noAddress - skipped;
        setPhase(
          "check",
          noAddress || skipped ? "warn" : "done",
          `${planned} of ${count} would be emailed`,
        );
      } else {
        setPhase("send", failed ? "warn" : "done", `Sent ${sent} of ${count}`);
      }
      if (noAddress) log(`${noAddress} with no address`);
      if (skipped) log(`${skipped} not eligible`);
      if (failed) log(`${failed} failed`);
      logJobSummary(data, log);
      setPhase("report", "done", "Report ready");
      if (data.job_id) {
        window.dispatchEvent(new CustomEvent("warden:open-job", { detail: { jobId: data.job_id } }));
      }
      return data;
    },
  ), { loadingLabel: dryRun ? "Checking…" : "Sending…" });
}
