/**
 * Name lookup workspace — paste a name list, classify against AD (issue #2).
 * Read-only: renders FOUND / NOT_FOUND / AMBIGUOUS / PARSE_ERROR rows.
 */

import { runNameLookup } from "./api.js?v=37";
import {
  $,
  escapeHtml,
  setDebugOutput,
  setWorkspace,
  showToast,
  withLoading,
} from "./ui.js?v=51";
import { openUsersMode } from "./user-editor.js?v=23";

let lookupRows = [];
let onJobRecorded = null;

const STATUS_COLORS = {
  FOUND: "feedback-success",
  NOT_FOUND: "feedback-danger",
  AMBIGUOUS: "feedback-warning",
  PARSE_ERROR: "theme-text-dim",
};

const STATUS_ORDER = ["FOUND", "NOT_FOUND", "AMBIGUOUS", "PARSE_ERROR"];

function debounce(fn, ms = 180) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

function renderLookupSummary(summary) {
  const el = $("name-lookup-summary");
  if (!el) return;
  el.innerHTML = "";
  const queries = summary?.QUERIES;
  if (queries !== undefined) {
    const badge = document.createElement("span");
    badge.className = "summary-badge";
    badge.textContent = `${queries} name${queries === 1 ? "" : "s"} parsed`;
    el.appendChild(badge);
  }
  const scanned = summary?.USERS_SCANNED;
  if (scanned !== undefined) {
    const badge = document.createElement("span");
    badge.className = "summary-badge theme-text-dim";
    badge.textContent = `${scanned} cached AD accounts`;
    el.appendChild(badge);
  }
  for (const key of STATUS_ORDER) {
    const value = Number(summary?.[key] || 0);
    if (!value) continue;
    const badge = document.createElement("span");
    badge.className = `summary-badge status-${key}`;
    badge.textContent = `${value} ${key.replace(/_/g, " ").toLowerCase()}`;
    el.appendChild(badge);
  }
}

function updateLookupStatusFilter(rows) {
  const select = $("name-lookup-status-filter");
  if (!select) return;
  const current = select.value;
  const statuses = [...new Set(rows.map((row) => row.status).filter(Boolean))]
    .sort((a, b) => STATUS_ORDER.indexOf(a) - STATUS_ORDER.indexOf(b));
  select.innerHTML = '<option value="">All statuses</option>';
  for (const status of statuses) {
    const option = document.createElement("option");
    option.value = status;
    option.textContent = status.replace(/_/g, " ");
    select.appendChild(option);
  }
  select.value = statuses.includes(current) ? current : "";
}

function rowMatchesFilter(row, { status, search }) {
  if (status && row.status !== status) return false;
  if (!search) return true;
  const haystack = [
    row.status,
    row.raw_line,
    row.display_name,
    row.ad_display_name,
    row.extension_attribute3,
    row.sam_account_name,
    row.mail,
    row.user_principal_name,
    row.target_ou,
    row.match_tier,
    row.details,
    (row.parse_flags || []).join(" "),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(search);
}

function buildNotesCell(row) {
  const parts = [];
  if (row.match_tier) parts.push(escapeHtml(row.match_tier));
  if (row.parse_flags?.length) {
    parts.push(`<span class="text-slate-500">${escapeHtml(row.parse_flags.join(", "))}</span>`);
  }
  if (row.details) parts.push(escapeHtml(row.details));
  let html = parts.join(" · ");
  if (row.candidates?.length) {
    // Candidates are pickable, not just printed: an ambiguous row is exactly
    // where an operator needs to open one of them and decide.
    const items = row.candidates
      .map((candidate) => {
        const label = [
          candidate.display_name || "",
          candidate.sam_account_name || "",
          candidate.mail || candidate.user_principal_name || "",
          candidate.target_ou || "",
        ].filter(Boolean).map(escapeHtml).join(" — ");
        const disabled = candidate.enabled === false
          ? ' <span class="text-rose-400/90">disabled</span>'
          : "";
        if (!candidate.distinguished_name) {
          return `<li class="py-0.5">${label}${disabled}</li>`;
        }
        return `<li class="py-0.5"><button type="button" class="lookup-candidate-btn text-left underline`
          + ` decoration-dotted hover:text-sky-300" data-candidate-dn="${escapeHtml(candidate.distinguished_name)}"`
          + ` title="Open this account in the user detail card">${label}</button>${disabled}</li>`;
      })
      .join("");
    html += `<ul class="mt-1 list-disc space-y-0.5 pl-4 font-mono text-[11px] text-slate-400">${items}</ul>`;
  }
  return html;
}

export function applyNameLookupFilters() {
  const tbody = document.querySelector("#name-lookup-table tbody");
  if (!tbody) return;
  const status = $("name-lookup-status-filter")?.value ?? "";
  const search = $("name-lookup-search-filter")?.value.trim().toLowerCase() ?? "";
  tbody.innerHTML = "";

  const filtered = lookupRows.filter((row) => rowMatchesFilter(row, { status, search }));
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="9" class="px-3 py-12 text-center text-slate-500">${
      lookupRows.length ? "No rows match the current filters." : "No lookup results yet."
    }</td></tr>`;
    return;
  }

  for (const row of filtered) {
    const tr = document.createElement("tr");
    tr.className = "theme-surface-hover align-top";
    const color = STATUS_COLORS[row.status] || "theme-text";
    const enabledNote =
      row.enabled === false
        ? ' <span class="text-[10px] font-medium text-rose-400/90">disabled</span>'
        : "";
    tr.innerHTML = `
      <td class="px-2 py-2 text-xs text-slate-500">${escapeHtml(String(row.line_number ?? ""))}</td>
      <td class="px-2 py-2 text-xs font-medium ${color}">${escapeHtml((row.status || "").replace(/_/g, " "))}</td>
      <td class="px-2 py-2" title="${escapeHtml(row.raw_line || "")}">${escapeHtml(row.display_name || row.query_email || "")}</td>
      <td class="px-2 py-2">${escapeHtml(row.ad_display_name || "")}${enabledNote}</td>
      <td class="px-2 py-2 font-mono text-xs">${escapeHtml(row.extension_attribute3 || "")}</td>
      <td class="px-2 py-2 font-mono text-xs">${escapeHtml(row.sam_account_name || "")}</td>
      <td class="px-2 py-2 font-mono text-xs">${escapeHtml(row.mail || row.user_principal_name || "")}</td>
      <td class="px-2 py-2 text-xs text-slate-400">${escapeHtml(row.target_ou || "")}</td>
      <td class="px-2 py-2 text-xs text-slate-400">${buildNotesCell(row)}</td>
    `;
    tbody.appendChild(tr);
  }
}

function renderLookupReportLinks(data) {
  const el = $("name-lookup-report-links");
  if (!el) return;
  el.innerHTML = "";
  for (const [key, url] of Object.entries(data.report_urls || {})) {
    const link = document.createElement("a");
    link.href = url;
    link.className = "report-link";
    link.textContent = key.replace("_csv", "");
    link.setAttribute("download", "");
    el.appendChild(link);
  }
}

function lookupRowLabel(row) {
  return row.display_name || row.query_email || row.raw_line || "?";
}

function buildEmailSummary(rows) {
  const found = rows.filter((row) => row.status === "FOUND");
  const notFound = rows.filter((row) => row.status === "NOT_FOUND");
  const review = rows.filter((row) => row.status === "AMBIGUOUS" || row.status === "PARSE_ERROR");
  const lines = [`AD account lookup — ${new Date().toLocaleDateString()}`];
  lines.push(`Found (${found.length}): ${found.map(lookupRowLabel).join(", ") || "—"}`);
  lines.push(`Not found (${notFound.length}): ${notFound.map(lookupRowLabel).join(", ") || "—"}`);
  const reviewText = review
    .map((row) => {
      if (row.status === "AMBIGUOUS") {
        return `${lookupRowLabel(row)} (${row.candidate_count || "several"} possible matches)`;
      }
      return `${lookupRowLabel(row)} (could not parse)`;
    })
    .join(", ");
  lines.push(`Needs review (${review.length}): ${reviewText || "—"}`);
  return lines.join("\n");
}

async function copyEmailSummary() {
  if (!lookupRows.length) throw new Error("Run a lookup first.");
  const text = buildEmailSummary(lookupRows);
  try {
    await navigator.clipboard.writeText(text);
    showToast("Lookup summary copied for email", "success");
  } catch {
    setDebugOutput(text);
    showToast("Clipboard unavailable — summary shown in Debug panel", "warning");
  }
}

export function displayNameLookupJobResult(data) {
  // The paste list is a mode of the Users workspace now, not a workspace of its
  // own — opening a name_lookup job from history has to land there.
  setWorkspace("user-editor");
  openUsersMode("lookup");
  lookupRows = data.rows || [];
  renderLookupSummary(data.summary || {});
  updateLookupStatusFilter(lookupRows);
  applyNameLookupFilters();
  renderLookupReportLinks(data);
  $("name-lookup-copy-email-btn")?.classList.toggle("hidden", !lookupRows.length);
  setDebugOutput(data);
}

export function configureNameLookupPanel(config) {
  const lookupCfg = config?.name_lookup || {};
  const searchBase = $("name-lookup-search-base");
  if (searchBase) {
    searchBase.value = lookupCfg.search_base || config?.ad_audit?.search_base || config?.ad?.base_dn || "";
  }
  const useCache = $("name-lookup-use-cache");
  if (useCache && lookupCfg.use_scan_cache !== undefined) {
    useCache.checked = Boolean(lookupCfg.use_scan_cache);
  }
  const hint = $("name-lookup-cache-hint");
  if (hint) {
    const scanSec = Number(config?.ad_audit?.scan_cache_seconds ?? 600);
    hint.textContent =
      scanSec > 0
        ? `Reuses an AD audit scan up to ${Math.round(scanSec / 60)} min old; otherwise runs targeted LDAP lookups.`
        : "AD scan cache disabled — every lookup runs targeted LDAP queries.";
  }
  $("user-editor-mode-lookup")?.classList.toggle("hidden", lookupCfg.enabled === false);
}

async function handleRunLookup(button) {
  const input = $("name-lookup-input");
  const namesText = input?.value ?? "";
  if (!namesText.trim()) throw new Error("Paste at least one name to look up.");
  await withLoading(button, async () => {
    const data = await runNameLookup({
      namesText,
      searchBase: $("name-lookup-search-base")?.value.trim() || "",
      useScanCache: Boolean($("name-lookup-use-cache")?.checked),
    });
    displayNameLookupJobResult(data);
    onJobRecorded?.(data);
    const found = data.summary?.FOUND || 0;
    const notFound = data.summary?.NOT_FOUND || 0;
    const ambiguous = data.summary?.AMBIGUOUS || 0;
    showToast(
      `Name lookup — ${found} found, ${notFound} not found${ambiguous ? `, ${ambiguous} ambiguous` : ""}`,
      "success",
    );
  }, { loadingLabel: "Looking up…" });
}

export function wireNameLookup({ onJob, onPickCandidate } = {}) {
  onJobRecorded = onJob || null;
  // Delegated: the results table is re-rendered on every filter change.
  document.querySelector("#name-lookup-table")?.addEventListener("click", (event) => {
    const button = event.target.closest(".lookup-candidate-btn");
    if (!button) return;
    const dn = button.dataset.candidateDn;
    if (dn) onPickCandidate?.({ dn });
  });
  $("name-lookup-run-btn")?.addEventListener("click", (e) => {
    handleRunLookup(e.currentTarget).catch((err) => {
      showToast(String(err), "error");
      setDebugOutput({ error: String(err) });
    });
  });
  $("name-lookup-clear-btn")?.addEventListener("click", () => {
    const input = $("name-lookup-input");
    if (input) input.value = "";
    lookupRows = [];
    renderLookupSummary({});
    updateLookupStatusFilter([]);
    applyNameLookupFilters();
    $("name-lookup-report-links") && ($("name-lookup-report-links").innerHTML = "");
    $("name-lookup-copy-email-btn")?.classList.add("hidden");
  });
  $("name-lookup-copy-email-btn")?.addEventListener("click", () => {
    copyEmailSummary().catch((err) => showToast(String(err), "error"));
  });
  $("name-lookup-status-filter")?.addEventListener("change", applyNameLookupFilters);
  $("name-lookup-search-filter")?.addEventListener("input", debounce(applyNameLookupFilters));
}
