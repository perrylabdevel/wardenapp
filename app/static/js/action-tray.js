/**
 * The action tray — one button per action, and dry run as a mode.
 *
 * The audit bar carried eight buttons and the Jobs bar eleven, every one of
 * them half of a dry-run/live pair. Two problems came out of that shape:
 *
 * * a wall of similarly-sized buttons in which "Dry-run disable" and "Live
 *   disable" differ by one word, and one of them writes to production;
 * * the bar was mounted whether or not anything was selected, so eight controls
 *   that need a selection sat there offering to act on nothing.
 *
 * So: dry run becomes a **mode** the tray is in, stated once, and each action is
 * one button. Half as many controls, and the dangerous half is no longer a
 * near-identical twin of the safe half — it is the same button with the mode
 * turned off, which the tray says loudly.
 *
 * Actions are a registry rather than markup, which is the other half of the
 * point. The tray renders only the actions valid for the current mode, so cloud
 * rows are never offered AD disable; and a registry is something plan 07's
 * command palette can read, where sixteen button ids in `index.html` were not.
 *
 * What this deliberately does **not** do is plan 05's fourth bullet — staging
 * several different actions and executing them as one queued plan. That needs a
 * batching layer across the remediation services, on the paths that write to
 * Active Directory and Entra, and it is not worth building blind. The tray's
 * shape does not prevent it later: a queue is a list of the same entries this
 * registry already holds.
 */

const $ = (id) => document.getElementById(id);

const TONE_CLASS = {
  safe: "btn-secondary",
  primary: "btn-primary",
  danger: "btn-danger",
};

/**
 * @param {object} options
 * @param {string} options.trayId       container shown only while rows are selected
 * @param {string} options.actionsId    where the action buttons are rendered
 * @param {string} options.modeId       the dry-run checkbox
 */
export function createActionTray({ trayId, actionsId, modeId }) {
  const tray = $(trayId);
  const host = $(actionsId);
  const mode = $(modeId);
  if (!tray || !host) return null;

  let actions = [];
  let currentMode = "";
  let selectionCount = 0;

  // Every load starts in dry run, and that is deliberately *not* persisted.
  // Pane widths and collapsed rails are preferences worth remembering; "armed
  // to write to Active Directory" is not one. An operator who ran live
  // yesterday should still have to say so again today.
  let dryRun = true;
  if (mode) mode.checked = true;

  function applyModeStyling() {
    tray.dataset.mode = dryRun ? "dry" : "live";
    for (const button of host.querySelectorAll("[data-tray-action]")) {
      const action = actions.find((item) => item.id === button.dataset.trayAction);
      if (!action) continue;
      // In dry-run mode even a destructive action is a read: it plans and
      // reports. Colouring it danger there would spend the colour that has to
      // still mean something when the mode is live.
      const tone = dryRun ? "safe" : action.tone || "primary";
      button.className = `btn ${TONE_CLASS[tone] || TONE_CLASS.primary}`;
      // Not lower-cased: "Move OU" is an initialism, and "Dry-run move ou"
      // reads as a different action than the one the live button names.
      button.textContent = dryRun ? `Dry-run ${action.label}` : action.label;
    }
  }

  function render() {
    host.innerHTML = "";
    for (const action of actions) {
      if (action.modes && currentMode && !action.modes.includes(currentMode)) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.trayAction = action.id;
      if (action.title) button.title = action.title;
      button.addEventListener("click", () => action.run(dryRun, button));
      host.appendChild(button);
    }
    applyModeStyling();
    syncFields();
  }

  /** Extra controls an action needs — the move target OU, and nothing else yet. */
  function syncFields() {
    for (const el of tray.querySelectorAll("[data-tray-field-for]")) {
      const owner = el.dataset.trayFieldFor;
      el.classList.toggle("hidden", !host.querySelector(`[data-tray-action="${owner}"]`));
    }
  }

  mode?.addEventListener("change", () => {
    dryRun = mode.checked;
    applyModeStyling();
  });

  return {
    /** Replace the registry. Called once per workspace at wire-up. */
    setActions(list) {
      actions = list || [];
      render();
    },
    /** Which subset applies — the audit mode, the job's run type. */
    setMode(next) {
      if (next === currentMode) return;
      currentMode = next || "";
      render();
    },
    /**
     * Show the tray only while there is something for it to act on.
     * A bar of eight controls above an empty selection is eight controls
     * offering to do nothing.
     */
    setSelection(count) {
      selectionCount = Number(count) || 0;
      tray.classList.toggle("hidden", selectionCount === 0);
      tray.classList.toggle("flex", selectionCount > 0);
    },
    selectionCount: () => selectionCount,
    isDryRun: () => dryRun,
  };
}
