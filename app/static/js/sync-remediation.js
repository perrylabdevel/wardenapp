/**
 * Guided sync remediation wizard — questions, plan, and step execution.
 */

import { escapeHtml } from "./format.js";
import { CONFIRMED, DRY_RUN, confirmAction } from "./confirm-dialog.js";
import { confirmHeaders } from "./security.js";
import { runWithActivity } from "./ui.js";

async function parseJson(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data?.detail;
    throw new Error(
      typeof detail === "string" ? detail : detail?.message || response.statusText,
    );
  }
  return data;
}

async function analyzeSyncRemediation(row, objectLookup = "") {
  const response = await fetch("/api/ad/sync/remediation/analyze", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ row, object_lookup: objectLookup }),
  });
  return parseJson(response);
}

async function planSyncRemediation(row, answers = {}, objectLookup = "") {
  const response = await fetch("/api/ad/sync/remediation/plan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ row, answers, object_lookup: objectLookup }),
  });
  return parseJson(response);
}

async function executeSyncRemediation({
  row,
  stepId = "",
  oneClick = false,
  answers = {},
  dryRun = false,
  confirmation = "",
}) {
  const response = await fetch("/api/ad/sync/remediation/execute", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirmation) },
    body: JSON.stringify({
      row,
      step_id: stepId,
      one_click: oneClick,
      answers,
      dry_run: dryRun,
    }),
  });
  return parseJson(response);
}

let activeRow = null;
let state = null;

export function resetSyncRemediation() {
  activeRow = null;
  state = null;
}

export function mountSyncRemediation(container, row) {
  if (!container) return;
  activeRow = row;
  container.replaceChildren();
  // theme-border rather than an arbitrary-value border utility: a bracket class
  // that was not in the source when vendor/tailwind.css was built has no rule at
  // all, so the border silently did nothing. styles.css maps this one onto the
  // theme token. (The check that catches this reads comments too, so the class
  // it rejects cannot be named here either.)
  container.className = "mt-3 flex flex-col gap-3 border-t theme-border pt-3";

  const heading = document.createElement("p");
  heading.className = "section-label";
  heading.textContent = "Guide repair";
  container.appendChild(heading);

  const intro = document.createElement("p");
  intro.className = "text-xs theme-text-dim";
  intro.textContent =
    "Answer a few questions — Warden will build the repair sequence and run automatic steps when you confirm.";
  container.appendChild(intro);

  const status = document.createElement("p");
  status.className = "text-xs theme-text-dim";
  status.dataset.syncRemediationStatus = "1";
  status.textContent = "Loading context…";
  container.appendChild(status);

  const questionsEl = document.createElement("div");
  questionsEl.className = "flex flex-col gap-2";
  questionsEl.dataset.syncRemediationQuestions = "1";
  container.appendChild(questionsEl);

  const planEl = document.createElement("div");
  planEl.className = "flex flex-col gap-2";
  planEl.dataset.syncRemediationPlan = "1";
  container.appendChild(planEl);

  const actions = document.createElement("div");
  actions.className = "flex flex-wrap gap-2";
  actions.dataset.syncRemediationActions = "1";
  container.appendChild(actions);

  void refresh(container);
}

async function refresh(container) {
  const status = container.querySelector("[data-sync-remediation-status]");
  const questionsEl = container.querySelector("[data-sync-remediation-questions]");
  const planEl = container.querySelector("[data-sync-remediation-plan]");
  const actionsEl = container.querySelector("[data-sync-remediation-actions]");
  if (!activeRow || !status) return;

  try {
    const answers = state?.answers || {};
    const payload = Object.keys(answers).length
      ? await planSyncRemediation(activeRow, answers)
      : await analyzeSyncRemediation(activeRow);
    state = { ...payload, answers: { ...answers, ...(payload.answers || {}) } };
    renderContext(status, payload.context || {});
    renderQuestions(questionsEl, payload, () => refresh(container));
    renderPlan(planEl, actionsEl, payload, container);
  } catch (err) {
    status.textContent = err?.message || String(err);
  }
}

function renderContext(el, context) {
  const parts = [];
  if (context.display_name) parts.push(context.display_name);
  if (context.user_principal_name) parts.push(context.user_principal_name);
  if (context.distinguished_name) parts.push(`DN: ${context.distinguished_name}`);
  if (context.cloud_id) parts.push(`Entra: ${context.cloud_id}`);
  const onPrem = context.on_premises || {};
  if (onPrem.in_disabled_ou) parts.push("on-prem: DISABLED OU");
  if (onPrem.enabled === false) parts.push("on-prem: disabled");
  const cloud = context.cloud || {};
  if (cloud.on_premises_sync_enabled === false) parts.push("Entra: not sync-linked");
  el.textContent = parts.length ? parts.join(" · ") : "No object identified yet — answer the questions below.";
}

function renderQuestions(el, payload, onChange) {
  if (!el) return;
  el.replaceChildren();
  const answers = { ...(payload.answers || {}) };
  for (const question of payload.questions || []) {
    if (question.show_when) {
      const visible = Object.entries(question.show_when).every(
        ([key, value]) => String(answers[key]) === String(value),
      );
      if (!visible) continue;
    }
    const block = document.createElement("div");
    block.className = "flex flex-col gap-1";
    const label = document.createElement("label");
    label.className = "text-xs font-semibold";
    label.textContent = question.prompt;
    block.appendChild(label);
    if (question.help_text) {
      const help = document.createElement("p");
      help.className = "text-xs theme-text-dim";
      help.textContent = question.help_text;
      block.appendChild(help);
    }
    if (question.type === "choice") {
      const select = document.createElement("select");
      select.className = "input text-xs";
      const empty = document.createElement("option");
      empty.value = "";
      empty.textContent = "Choose…";
      select.appendChild(empty);
      for (const choice of question.choices || []) {
        const opt = document.createElement("option");
        opt.value = choice.value;
        opt.textContent = choice.label;
        select.appendChild(opt);
      }
      select.value = answers[question.id] ?? "";
      select.addEventListener("change", () => {
        answers[question.id] = select.value;
        state = { ...payload, answers };
        onChange();
      });
      block.appendChild(select);
    } else if (question.type === "confirm") {
      const row = document.createElement("label");
      row.className = "flex items-center gap-2 text-xs";
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = Boolean(answers[question.id]);
      box.addEventListener("change", () => {
        answers[question.id] = box.checked;
        state = { ...payload, answers };
        onChange();
      });
      row.append(box, document.createTextNode("Yes"));
      block.appendChild(row);
    } else {
      const input = document.createElement("input");
      input.type = "text";
      input.className = "input text-xs font-mono";
      input.value = answers[question.id] ?? "";
      input.placeholder = "Entra object ID or distinguished name";
      input.addEventListener("change", () => {
        answers[question.id] = input.value.trim();
        state = { ...payload, answers };
        onChange();
      });
      block.appendChild(input);
    }
    el.appendChild(block);
  }
}

function renderPlan(planEl, actionsEl, payload, container) {
  if (!planEl || !actionsEl) return;
  planEl.replaceChildren();
  actionsEl.replaceChildren();
  const plan = payload.plan;
  if (!plan) {
    const note = document.createElement("p");
    note.className = "text-xs theme-text-dim";
    if (payload.effective_scenario && payload.effective_scenario !== payload.scenario) {
      note.textContent =
        "Object identified — answer the follow-up questions below to build the repair plan.";
    } else {
      note.textContent = payload.ready
        ? "No plan generated."
        : "Answer the questions above to build a repair plan.";
    }
    planEl.appendChild(note);
    return;
  }

  const summary = document.createElement("p");
  summary.className = "text-xs";
  summary.innerHTML = `<span class="font-semibold">Plan:</span> ${escapeHtml(plan.summary || "")}`;
  planEl.appendChild(summary);

  const list = document.createElement("ol");
  list.className = "ml-4 flex list-decimal flex-col gap-2 text-xs";
  for (const step of plan.steps || []) {
    const li = document.createElement("li");
    const title = document.createElement("span");
    title.className = "font-semibold";
    title.textContent = step.title;
    const detail = document.createElement("p");
    detail.className = "theme-text-dim";
    detail.textContent = step.detail || "";
    li.append(title, detail);
    if (step.automatic) {
      const run = document.createElement("button");
      run.type = "button";
      run.className = "btn btn-secondary btn-xs mt-1";
      run.textContent = "Run step";
      run.addEventListener("click", () => runStep(step.id, false, container));
      const dry = document.createElement("button");
      dry.type = "button";
      dry.className = "btn btn-secondary btn-xs mt-1 ml-1";
      dry.textContent = "Dry run";
      dry.addEventListener("click", () => runStep(step.id, true, container));
      li.append(run, dry);
    }
    list.appendChild(li);
  }
  planEl.appendChild(list);

  if (plan.one_click) {
    const all = document.createElement("button");
    all.type = "button";
    all.className = "btn btn-primary btn-sm";
    all.textContent = "Run all automatic steps";
    all.addEventListener("click", () => runOneClick(false, container));
    const dryAll = document.createElement("button");
    dryAll.type = "button";
    dryAll.className = "btn btn-secondary btn-sm";
    dryAll.textContent = "Dry run all";
    dryAll.addEventListener("click", () => runOneClick(true, container));
    actionsEl.append(all, dryAll);
  }
}

function runStep(stepId, dryRun, container) {
  const title = dryRun ? "Dry-run sync repair step" : "Run sync repair step";
  return (async () => {
    if (!dryRun) {
      const choice = await confirmAction({
        title,
        tier: "high",
        intent: `Run guided repair step: ${stepId}`,
        rows: [{
          label: activeRow?.display_name || activeRow?.category || "Sync finding",
          detail: activeRow?.details || "",
          tone: "warn",
        }],
        phrase: "HEAL",
        confirmLabel: "Run step",
        dryRunLabel: "Dry-run instead",
      });
      if (choice === DRY_RUN) return runStep(stepId, true, container);
      if (choice !== CONFIRMED) return;
      dryRun = false;
    }
    return runWithActivity(
    title,
    [
      { id: "apply", label: dryRun ? "Simulate" : "Apply" },
      { id: "report", label: "Report" },
    ],
    async ({ setPhase, log }) => {
      setPhase("apply", "active", stepId);
      const result = await executeSyncRemediation({
        row: activeRow,
        stepId,
        answers: state?.answers || {},
        dryRun,
        confirmation: dryRun ? "" : "HEAL",
      });
      log(JSON.stringify(result));
      setPhase("apply", "done");
      setPhase("report", "done");
      await refresh(container);
      return result;
    },
    );
  })();
}

function runOneClick(dryRun, container) {
  const title = dryRun ? "Dry-run guided sync repair" : "Run guided sync repair";
  return (async () => {
    if (!dryRun) {
      const choice = await confirmAction({
        title,
        tier: "high",
        intent: "Run every automatic step in the guided repair plan.",
        rows: [{
          label: activeRow?.display_name || activeRow?.category || "Sync finding",
          detail: state?.plan?.summary || activeRow?.details || "",
          tone: "warn",
        }],
        phrase: "HEAL",
        confirmLabel: "Run all steps",
        dryRunLabel: "Dry-run instead",
      });
      if (choice === DRY_RUN) return runOneClick(true, container);
      if (choice !== CONFIRMED) return;
      dryRun = false;
    }
    return runWithActivity(
    title,
    [
      { id: "apply", label: dryRun ? "Simulate" : "Apply" },
      { id: "report", label: "Report" },
    ],
    async ({ setPhase, log }) => {
      setPhase("apply", "active", "Running automatic steps…");
      const result = await executeSyncRemediation({
        row: activeRow,
        oneClick: true,
        answers: state?.answers || {},
        dryRun,
        confirmation: dryRun ? "" : "HEAL",
      });
      log(JSON.stringify(result));
      setPhase("apply", "done");
      setPhase("report", "done");
      await refresh(container);
      return result;
    },
    );
  })();
}
