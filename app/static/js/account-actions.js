/**
 * The account action rail — one account's verbs, as icons in its header.
 *
 * The card carried 26 action buttons across five tabs, and the two a help desk
 * reaches for hourly — reset a password, resend the SSO handout — were the
 * third and fourth panels down the *fifth* tab. Nothing on screen said so. This
 * puts them in the header, visible from every tab.
 *
 * Two rules hold the safety story together, and both are structural rather than
 * remembered:
 *
 * **An icon clicks the control that owns the action; it never reimplements it.**
 * Every write in Warden has exactly one path, and that path carries a permission
 * gate, a dry-run sibling and a typed confirmation. Firing `owner.click()` runs
 * all three — the consent dialog opens, the phrase is typed, and its "Dry-run
 * instead" choice is still on offer. The rail cannot become a second way in
 * because it has no way of its own; this module imports nothing from `api.js`,
 * and `test_frontend_wiring.py` asserts that it never will.
 *
 * **A rail button mirrors its owner's gate rather than deriving one.** Whether
 * an action is available is already decided, per record, by the `apply*Gate`
 * calls in `renderLifecyclePanel`. Reading `owner.disabled` and `owner.title`
 * back off the button means the rail is right by construction and stays right
 * when a gate changes — a second copy of that logic would be a second thing to
 * get wrong, and it would drift silently.
 *
 * **An icon fires only when the action means exactly one thing.** Where the
 * panel carries choices, firing would silently pick one — and the choice is
 * usually the reason someone opened the panel at all. A reset is typed as often
 * as it is generated from the formula; an SSO handout says "your password has
 * not changed" unless told otherwise, which is wrong in the very case that
 * follows a reset; an enable has to be told which OU to restore into. So those
 * open their panel, scroll it in, and put the cursor on the first choice.
 *
 * That leaves three that fire, and they fire because there is nothing to
 * decide: disable always disables and moves to the DISABLED OU, delete takes no
 * options at all, and the cloud check only reads.
 *
 * Rename and the auth phone would have to open regardless — their handlers
 * refuse an empty form before any dialog appears, so there is no action to fire
 * until somebody types.
 */

import { paintGate } from "./ui.js";
import { showUserTab } from "./user-inspector.js";

const $ = (id) => document.getElementById(id);

const icon = (paths) =>
  `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" `
  + `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;

const ICONS = {
  key: icon('<circle cx="7.5" cy="15.5" r="4.5"/><path d="m10.5 12.5 8-8"/><path d="m16 5 3 3"/><path d="m19 2 3 3"/>'),
  envelope: icon('<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m2 7 10 6 10-6"/>'),
  power: icon('<path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/>'),
  wrench: icon('<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>'),
  cloud: icon('<path d="M17.5 19a4.5 4.5 0 0 0 .5-8.97A6 6 0 0 0 6.2 9.2 4.5 4.5 0 0 0 6.5 19z"/>'),
  phone: icon('<rect x="6" y="2" width="12" height="20" rx="2"/><line x1="11" y1="18" x2="13" y2="18"/>'),
  tag: icon('<path d="M20.6 13.4 12 22l-9-9V3h10z"/><circle cx="7.5" cy="7.5" r="1.2"/>'),
  trash: icon('<path d="M3 6h18"/><path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/><path d="M19 6v14a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V6"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/>'),
};

/** An on-prem record. A cloud-only one has no AD object to act on at all. */
const onPrem = (user) => !user?.cloud_only;

/**
 * The rail, in reading order: the account's own lifecycle, then repairs and
 * reads, then the one that ends it.
 *
 * `owns` is the id of the control that performs the action. `mode` is `jump`
 * wherever the owning panel carries a choice, and `fire` only where it does not.
 */
export const ACCOUNT_ACTIONS = [
  {
    id: "password",
    label: "Reset password",
    verb: "Reset this account's password — opens the panel",
    icon: ICONS.key,
    owns: "ue-password-btn",
    mode: "jump",
    tab: "lifecycle",
    focus: "ue-password-mode",
    applies: onPrem,
  },
  {
    id: "sso",
    label: "Send SSO document",
    verb: "Email this account's login handout — opens the panel",
    icon: ICONS.envelope,
    owns: "ue-sso-send-btn",
    mode: "jump",
    tab: "lifecycle",
    focus: "ue-sso-mode",
    applies: onPrem,
  },
  {
    // One icon, not two. The card already knows which state the account is in,
    // so the rail offers the move that applies and never the one that does not
    // — which is one fewer thing to read and no chance of aiming at the wrong
    // one.
    id: "disable",
    label: "Disable account",
    verb: "Disable this account and move it to the DISABLED OU",
    icon: ICONS.power,
    owns: "ue-disable-btn",
    mode: "fire",
    tab: "lifecycle",
    applies: (user) => onPrem(user) && user?.enabled !== false,
  },
  {
    id: "enable",
    label: "Enable account",
    verb: "Put this account back into service — opens the panel",
    icon: ICONS.power,
    owns: "ue-enable-btn",
    mode: "jump",
    tab: "lifecycle",
    focus: "ue-enable-ou",
    applies: (user) => onPrem(user) && user?.enabled === false,
  },
  {
    id: "heal",
    label: "Heal proxy addresses",
    verb: "Rewrite proxyAddresses to the expected set — opens the panel",
    icon: ICONS.wrench,
    owns: "ue-heal-btn",
    mode: "jump",
    tab: "mail",
    focus: "ue-keep-stale-aliases",
    applies: onPrem,
  },
  {
    id: "cloudCheck",
    label: "Check the cloud object",
    verb: "Compare this account against Entra — reads only",
    icon: ICONS.cloud,
    owns: "ue-cloud-check-btn",
    mode: "fire",
    tab: "cloud",
    applies: () => true,
  },
  {
    id: "authPhone",
    label: "Authentication phone",
    verb: "Set the Entra MFA phone — opens the panel",
    icon: ICONS.phone,
    owns: "ue-auth-phone-btn",
    mode: "jump",
    tab: "auth",
    focus: "ue-auth-phone-input",
    applies: () => true,
  },
  {
    id: "rename",
    label: "Rename account",
    verb: "Rename this account — opens the panel",
    icon: ICONS.tag,
    owns: "ue-rename-btn",
    mode: "jump",
    tab: "lifecycle",
    focus: "ue-given-name",
    applies: onPrem,
  },
  {
    // Last, behind a separator, and the only one that reads as dangerous. It is
    // here because it was asked for; what keeps it honest is that it is the
    // same button as ever — `ad.delete`, `remediation.allow_account_delete`, and
    // a typed DELETE, none of which the rail can skip.
    id: "delete",
    label: "Delete account",
    verb: "Delete this account from Active Directory — cannot be undone",
    icon: ICONS.trash,
    owns: "ue-delete-btn",
    mode: "fire",
    tab: "lifecycle",
    tone: "danger",
    separated: true,
    applies: onPrem,
  },
];

/**
 * Perform an action, or take the operator to where it is performed.
 *
 * Refuses a disabled owner rather than clicking it. A disabled button ignores a
 * synthetic click anyway, so this changes nothing functionally — it is here so
 * the intent is stated where someone reads it, rather than resting on a DOM
 * detail.
 */
function runAction(action) {
  const owner = $(action.owns);
  if (!owner || owner.disabled) return;

  if (action.mode === "jump") {
    showUserTab(action.tab);
    // The first control the operator has to answer, not the button at the
    // bottom of the panel — and never the live button itself, which would put
    // a destructive write one Enter away from a navigation.
    const target = $(action.focus) || owner;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({ block: "center", behavior: reduced ? "auto" : "smooth" });
    target.focus();
    return;
  }

  owner.click();
}

/**
 * Render the rail for the account now on screen.
 *
 * Called from `populateForm` *after* `renderLifecyclePanel`, because the gates
 * this reads are applied there. Re-rendering per record rather than wiring once
 * is the same argument the lifecycle panel makes: a control carrying the last
 * account's answer is a control aimed at the wrong person.
 */
export function renderAccountRail(user) {
  const rail = $("ue-action-rail");
  if (!rail) return;
  rail.replaceChildren();
  if (!user) return;

  for (const action of ACCOUNT_ACTIONS) {
    if (!action.applies(user)) continue;
    const owner = $(action.owns);
    if (!owner) continue;

    if (action.separated && rail.childElementCount) {
      const separator = document.createElement("span");
      separator.className = "action-rail-sep";
      separator.setAttribute("aria-hidden", "true");
      rail.append(separator);
    }

    const button = document.createElement("button");
    button.type = "button";
    button.className = "action-rail-btn";
    if (action.tone === "danger") button.classList.add("action-rail-btn-danger");
    button.dataset.railAction = action.id;
    button.innerHTML = `${action.icon}<span class="sr-only">${action.label}</span>`;
    // The owner's gate, not a second opinion about it. `paintGate` is the one
    // painter in the app; borrowing the owner's reason keeps the tooltip the
    // same sentence the panel would have shown.
    paintGate(button, owner.disabled ? owner.title : "", action.verb);
    button.addEventListener("click", () => runAction(action));
    rail.append(button);
  }
}

/**
 * The same entries, in the shape the command palette registers.
 *
 * One definition, two surfaces. `available` is what keeps a command for an
 * account that is not open — or an action that does not apply to the one that
 * is — out of the palette's list.
 */
export function accountRailCommands() {
  return ACCOUNT_ACTIONS.map((action) => ({
    label: action.label,
    hint: "Open account",
    available: () => {
      const button = document.querySelector(`[data-rail-action="${action.id}"]`);
      return Boolean(button) && !button.disabled;
    },
    run: () => runAction(action),
  }));
}
