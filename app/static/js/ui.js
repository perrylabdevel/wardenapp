/**
 * UI helpers — toasts, loading states, rendering.
 * Option B: these become React components (Toast, StatusPill, ResultsTable, etc.).
 */

const STATUS_COLORS = {
  READY: "text-emerald-400",
  CREATED: "text-emerald-400",
  UPDATED: "text-emerald-400",
  LINKED: "text-emerald-400",
  NEEDS_REVIEW: "text-amber-400",
  DUPLICATE_ID: "text-amber-400",
  DUPLICATE_MAIL: "text-amber-400",
  SKIPPED: "text-slate-400",
  SAM_SUFFIXED: "text-sky-400",
  EMAIL_SUFFIXED: "text-sky-400",
  FAILED: "text-red-400",
};

const ROW_ACTIONS = ["CREATE", "SKIP", "UPDATE", "LINK"];

export function $(id) {
  return document.getElementById(id);
}

export function showToast(message, type = "info", durationMs = 4500) {
  const container = $("toast-container");
  const toast = document.createElement("div");
  const styles = {
    success: "border-emerald-500/40 bg-emerald-950/90 text-emerald-100",
    error: "border-red-500/40 bg-red-950/90 text-red-100",
    info: "border-sky-500/40 bg-slate-900/95 text-slate-100",
    warning: "border-amber-500/40 bg-amber-950/90 text-amber-100",
  };
  toast.className = `toast pointer-events-auto rounded-lg border px-4 py-2.5 text-sm shadow-lg backdrop-blur ${styles[type] || styles.info}`;
  toast.textContent = message;
  container.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("toast-visible"));
  setTimeout(() => {
    toast.classList.remove("toast-visible");
    setTimeout(() => toast.remove(), 200);
  }, durationMs);
}

export async function withLoading(button, asyncFn, { loadingLabel } = {}) {
  if (!button || button.disabled) return;
  const original = button.textContent;
  button.disabled = true;
  button.classList.add("btn-loading");
  if (loadingLabel) button.textContent = loadingLabel;
  try {
    return await asyncFn();
  } finally {
    button.disabled = false;
    button.classList.remove("btn-loading");
    button.textContent = original;
  }
}

export function setDebugOutput(data) {
  const panel = $("debug-panel");
  const output = $("connection-output");
  if (!output) return;
  output.textContent = JSON.stringify(data, null, 2);
  if (data && panel && !panel.open) {
    panel.dataset.hasContent = "true";
  }
}

export function setAdStatus(state, detail = "") {
  const pill = $("ad-status-pill");
  if (!pill) return;
  pill.className = `status-pill status-pill-${state}`;
  const labels = {
    ok: "AD: connected",
    error: "AD: error",
    unknown: "AD: unknown",
    checking: "AD: checking…",
  };
  pill.textContent = labels[state] || labels.unknown;
  if (detail) pill.title = detail;
}

export function setAdSyncStatus(state, detail = "") {
  const pill = $("adsync-status-pill");
  if (!pill) return;
  pill.className = `status-pill status-pill-${state}`;
  const labels = {
    ok: "Sync: ready",
    error: "Sync: error",
    unknown: "Sync: —",
    checking: "Sync: checking…",
    running: "Sync: running…",
  };
  pill.textContent = labels[state] || labels.unknown;
  if (detail) pill.title = detail;
}

export function renderSummary(summary) {
  const el = $("summary");
  if (!el) return;
  el.innerHTML = "";
  if (!summary || !Object.keys(summary).length) return;
  for (const [key, value] of Object.entries(summary)) {
    const badge = document.createElement("span");
    badge.className = `summary-badge status-${key.replace("DRY_", "")}`;
    badge.textContent = `${key}: ${value}`;
    el.appendChild(badge);
  }
  updateStatusFilterOptions(summary);
}

function updateStatusFilterOptions(summary) {
  const select = $("status-filter");
  if (!select) return;
  const current = select.value;
  const statuses = Object.keys(summary || {}).sort();
  select.innerHTML = '<option value="">All statuses</option>';
  for (const status of statuses) {
    const opt = document.createElement("option");
    opt.value = status;
    opt.textContent = status;
    select.appendChild(opt);
  }
  if (statuses.includes(current)) select.value = current;
}

export function renderReportLinks(data) {
  const el = $("report-links");
  if (!el) return;
  el.innerHTML = "";
  if (!data?.report_urls) return;

  for (const [key, url] of Object.entries(data.report_urls)) {
    const link = document.createElement("a");
    link.href = url;
    link.className = "report-link";
    link.textContent = key.replace("_csv", "");
    link.setAttribute("download", "");
    el.appendChild(link);
  }
}

let allRows = [];

function rowKey(row) {
  return `${row.source_file}:${row.line_number}`;
}

function findRowIndex(row) {
  const key = rowKey(row);
  return allRows.findIndex((item) => rowKey(item) === key);
}

export function getRowsForImport() {
  return allRows.map((row) => ({ ...row }));
}

export function renderRows(rows) {
  allRows = (rows || []).map((row) => ({
    ...row,
    action: row.action || row.suggested_action || "CREATE",
    given_name: row.given_name || "",
    surname: row.surname || "",
  }));
  applyFilters();
}

function bindRowEditor(tr, row) {
  const index = findRowIndex(row);
  if (index < 0) return;

  const sync = (field, value) => {
    allRows[index][field] = value;
    if (field === "given_name" || field === "surname") {
      allRows[index].display_name = `${allRows[index].given_name || ""} ${allRows[index].surname || ""}`.trim();
    }
    if (field === "mail") {
      allRows[index].user_principal_name = value;
    }
    if (field === "student_id") {
      allRows[index].extension_attribute3 = value;
    }
  };

  tr.querySelector('[data-field="action"]')?.addEventListener("change", (e) => {
    sync("action", e.target.value);
  });
  for (const field of ["student_id", "given_name", "surname", "sam_account_name", "mail"]) {
    tr.querySelector(`[data-field="${field}"]`)?.addEventListener("input", (e) => {
      sync(field, e.target.value);
    });
  }
}

export function applyFilters() {
  const statusFilter = $("status-filter")?.value ?? "";
  const search = $("search-filter")?.value.trim().toLowerCase() ?? "";
  const reviewOnly = $("filter-review")?.checked ?? false;
  const tbody = document.querySelector("#results-table tbody");
  if (!tbody) return;
  tbody.innerHTML = "";

  const filtered = allRows.filter((row) => {
    if (reviewOnly && row.status !== "NEEDS_REVIEW") return false;
    if (statusFilter && row.status !== statusFilter) return false;
    if (!search) return true;
    const haystack = [
      row.student_id,
      row.given_name,
      row.surname,
      row.display_name,
      row.sam_account_name,
      row.mail,
      row.action,
      (row.ad_existing || {}).extension_attribute3,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(search);
  });

  if (!filtered.length) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td colspan="9" class="px-3 py-8 text-center text-slate-500">${
      allRows.length ? "No rows match the current filters." : "No results yet."
    }</td>`;
    tbody.appendChild(tr);
    return;
  }

  for (const row of filtered) {
    const tr = document.createElement("tr");
    tr.className = row.status === "NEEDS_REVIEW" ? "hover:bg-slate-800/40 bg-amber-950/10" : "hover:bg-slate-800/40";
    const statusClass = STATUS_COLORS[row.status] || "text-slate-300";
    const ad = row.ad_existing || {};
    const adLabel = ad.extension_attribute3 || ad.mail || ad.sam_account_name || "—";
    const messages = (row.messages || []).join("; ");
    const action = row.action || row.suggested_action || "CREATE";

    tr.innerHTML = `
      <td class="px-2 py-1">
        <select data-field="action" class="field-input field-input-compact reconcile-input">${actionOptions(action)}</select>
      </td>
      <td class="px-2 py-2 font-medium text-xs ${statusClass}">${escapeHtml(row.status || "")}</td>
      <td class="px-2 py-1"><input data-field="student_id" class="reconcile-input" value="${escapeAttr(row.student_id || "")}" /></td>
      <td class="px-2 py-1"><input data-field="given_name" class="reconcile-input" value="${escapeAttr(row.given_name || "")}" /></td>
      <td class="px-2 py-1"><input data-field="surname" class="reconcile-input" value="${escapeAttr(row.surname || "")}" /></td>
      <td class="px-2 py-1"><input data-field="sam_account_name" class="reconcile-input font-mono" value="${escapeAttr(row.sam_account_name || "")}" /></td>
      <td class="px-2 py-1"><input data-field="mail" class="reconcile-input" value="${escapeAttr(row.mail || row.user_principal_name || "")}" /></td>
      <td class="px-2 py-2 text-xs text-slate-500" title="${escapeAttr(JSON.stringify(ad))}">${escapeHtml(adLabel)}</td>
      <td class="px-2 py-2 text-center">
        ${
          messages
            ? `<button type="button" class="row-expand text-slate-500 hover:text-sky-400" aria-label="Show messages">▸</button>`
            : ""
        }
      </td>
    `;

    bindRowEditor(tr, row);

    if (messages) {
      const expandBtn = tr.querySelector(".row-expand");
      expandBtn.addEventListener("click", () => {
        const detail = tr.nextElementSibling;
        if (detail?.classList.contains("row-detail")) {
          detail.remove();
          expandBtn.textContent = "▸";
          return;
        }
        const detailTr = document.createElement("tr");
        detailTr.className = "row-detail bg-slate-950/60";
        detailTr.innerHTML = `<td colspan="9" class="px-3 py-2 text-xs text-slate-400">${escapeHtml(messages)}</td>`;
        tr.after(detailTr);
        expandBtn.textContent = "▾";
      });
    }

    tbody.appendChild(tr);
  }
}

function actionOptions(selected) {
  return ROW_ACTIONS.map(
    (action) => `<option value="${action}"${action === selected ? " selected" : ""}>${action}</option>`,
  ).join("");
}

function escapeHtml(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function escapeAttr(value) {
  return escapeHtml(value).replace(/'/g, "&#39;");
}

export function updateFileList(files) {
  const el = $("file-list");
  if (!files?.length) {
    el.textContent = "No files selected";
    return;
  }
  el.textContent = Array.from(files)
    .map((f) => f.name)
    .join(", ");
}

export function countStatuses(rows) {
  return rows.reduce((acc, row) => {
    acc[row.status] = (acc[row.status] || 0) + 1;
    return acc;
  }, {});
}

export function displayJobResult(data) {
  const rows = data.rows || data.planned_rows || [];
  renderRows(rows);
  renderSummary(data.summary || countStatuses(rows));
  renderReportLinks(data);
  setDebugOutput(data);
}

function formatJobWhen(createdAt) {
  if (!createdAt) return "Unknown time";
  return new Date(createdAt).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function formatJobSummary(summary) {
  if (!summary || !Object.keys(summary).length) return "No rows";
  return Object.entries(summary)
    .map(([key, value]) => `${value} ${key}`)
    .join(", ");
}

function runTypeLabel(job) {
  if (job.run_type === "preview") return "Preview";
  if (job.dry_run) return "Dry run";
  return "Live import";
}

export function renderJobHistory(jobs, { activeJobId = "", onSelect } = {}) {
  const el = $("job-history");
  if (!el) return;
  el.innerHTML = "";

  if (!jobs?.length) {
    el.innerHTML = '<p class="px-2 py-3 text-center text-[11px] text-slate-600">No reports yet.</p>';
    return;
  }

  for (const job of jobs) {
    const item = document.createElement("article");
    item.className = `history-item${job.job_id === activeJobId ? " history-item-active" : ""}`;

    const files = (job.source_files || []).join(", ") || "—";
    const headline = document.createElement("button");
    headline.type = "button";
    headline.className = "history-item-main w-full text-left";
    headline.innerHTML = `
      <div class="flex items-center justify-between gap-2">
        <span class="history-item-type">${escapeHtml(runTypeLabel(job))}</span>
        <span class="history-item-time">${escapeHtml(formatJobWhen(job.created_at))}</span>
      </div>
      <p class="history-item-summary">${escapeHtml(formatJobSummary(job.summary))}</p>
      <p class="history-item-files" title="${escapeHtml(files)}">${escapeHtml(files)}</p>
    `;
    headline.addEventListener("click", () => onSelect?.(job.job_id));

    const links = document.createElement("div");
    links.className = "history-item-links";
    for (const [key, url] of Object.entries(job.report_urls || {})) {
      const link = document.createElement("a");
      link.href = url;
      link.className = "history-item-link";
      link.textContent = key.replace("_csv", "");
      link.setAttribute("download", "");
      link.addEventListener("click", (event) => event.stopPropagation());
      links.appendChild(link);
    }

    item.appendChild(headline);
    item.appendChild(links);
    el.appendChild(item);
  }
}
