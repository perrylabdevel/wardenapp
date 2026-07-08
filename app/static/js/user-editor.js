/**
 * User editor workspace — lookup, edit, proxy heal, rename.
 */

import {
  cloudCheckAdUser,
  editAdUser,
  fetchAdUserDetail,
  fixCloudAlias,
  healAdUserProxies,
  removeDeletedObject,
  renameAdUser,
  searchAdUsers,
} from "./api.js?v=13";
import { $, showToast, withLoading } from "./ui.js?v=16";

let currentUser = null;

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function collectUpdates() {
  const updates = {};
  for (const control of document.querySelectorAll("[data-user-field]")) {
    const key = control.dataset.userField;
    if (!key) continue;
    if (control.dataset.userType === "bool") {
      updates[key] = control.checked;
    } else {
      updates[key] = control.value.trim();
    }
  }
  return updates;
}

function collectKeepAliases() {
  const keepStale = $("ue-keep-stale-aliases")?.checked;
  if (!keepStale || !currentUser?.proxy_diff?.entries) return [];
  return currentUser.proxy_diff.entries
    .filter((entry) => entry.status === "stale")
    .map((entry) => entry.address);
}

function populateForm(user) {
  currentUser = user;
  const detail = $("user-editor-detail");
  detail?.classList.remove("hidden");

  $("user-editor-title").textContent = user.display_name || user.sam_account_name || "User detail";
  $("user-editor-subtitle").textContent = user.distinguished_name || "";

  const pill = $("user-editor-enabled-pill");
  if (pill) {
    pill.className = `status-pill ${user.enabled ? "status-pill-ok" : "status-pill-error"}`;
    pill.textContent = user.enabled ? "Enabled" : "Disabled";
  }

  for (const control of document.querySelectorAll("[data-user-field]")) {
    const key = control.dataset.userField;
    const value = user[key];
    if (control.dataset.userType === "bool") {
      control.checked = Boolean(value);
    } else {
      control.value = value ?? "";
    }
  }

  $("ue-read-ou").textContent = user.ou || "—";
  $("ue-read-guid").textContent = user.object_guid || "—";
  $("ue-read-created").textContent = user.when_created || "—";
  $("ue-read-changed").textContent = user.when_changed || "—";
  $("ue-read-logon").textContent = user.last_logon || "—";

  renderProxyDiff(user.proxy_diff);
  resetCloudCheck();
}

function resetCloudCheck() {
  const health = $("ue-cloud-health");
  if (health) {
    health.textContent = "Not checked";
    health.className = "text-xs text-slate-500";
  }
  $("ue-cloud-messages") && ($("ue-cloud-messages").innerHTML = "");
  $("ue-cloud-user")?.classList.add("hidden");
  $("ue-cloud-deleted")?.classList.add("hidden");
  $("ue-cloud-fix")?.classList.add("hidden");
  $("ue-cloud-fix-result")?.classList.add("hidden");
  $("ue-cloud-recommendations") && ($("ue-cloud-recommendations").innerHTML = "");
}

function proxyEntryStyle(status) {
  if (status === "ok") return { icon: "✓", color: "text-emerald-400" };
  if (status === "kept") return { icon: "○", color: "text-slate-400" };
  if (status === "missing") return { icon: "!", color: "text-sky-400" };
  return { icon: "✗", color: "text-amber-400" };
}

function renderProxyEntryList(list, diff) {
  if (!list) return;
  list.innerHTML = "";
  if (!diff) return;
  const entries = diff.entries?.length
    ? diff.entries
    : (diff.current || []).map((address) => ({ address, status: "ok", detail: "" }));
  for (const entry of entries) {
    const li = document.createElement("li");
    const { icon, color } = proxyEntryStyle(entry.status);
    li.className = color;
    li.textContent = `${icon} ${entry.address}${entry.detail ? ` — ${entry.detail}` : ""}`;
    list.appendChild(li);
  }
}

function renderProxyDiff(diff) {
  const list = $("ue-proxy-list");
  const health = $("ue-proxy-health");
  if (!list || !health) return;
  list.innerHTML = "";
  if (!diff) {
    health.textContent = "No mail — proxy check skipped";
    return;
  }
  health.textContent = diff.healthy ? "Healthy" : "Needs attention";
  health.className = diff.healthy ? "text-xs text-emerald-400" : "text-xs text-amber-400";
  renderProxyEntryList(list, diff);
}

function renderCloudCheck(result) {
  const health = $("ue-cloud-health");
  const messages = $("ue-cloud-messages");
  const userWrap = $("ue-cloud-user");
  const deletedWrap = $("ue-cloud-deleted");
  const recs = $("ue-cloud-recommendations");
  if (!health || !messages) return;

  if (result.error && !result.configured) {
    health.textContent = "Not configured";
    health.className = "text-xs text-slate-500";
    messages.innerHTML = `<li>${escapeHtml(result.error)}</li>`;
    return;
  }

  if (result.error) {
    health.textContent = "Check failed";
    health.className = "text-xs text-red-400";
    messages.innerHTML = `<li>${escapeHtml(result.error)}</li>`;
    return;
  }

  health.textContent = result.healthy ? "Aligned" : "Drift detected";
  health.className = result.healthy ? "text-xs text-emerald-400" : "text-xs text-amber-400";

  messages.innerHTML = "";
  for (const line of result.messages || []) {
    const li = document.createElement("li");
    li.textContent = line;
    messages.appendChild(li);
  }

  const cloudUser = result.cloud_user;
  if (cloudUser) {
    userWrap?.classList.remove("hidden");
    $("ue-cloud-upn").textContent = cloudUser.user_principal_name || "—";
    $("ue-cloud-mail").textContent = cloudUser.mail || "—";
    $("ue-cloud-sync").textContent = cloudUser.on_premises_sync_enabled ? "Yes" : "No";
    renderProxyEntryList($("ue-cloud-proxy-list"), result.cloud_proxy_diff);
  } else {
    userWrap?.classList.add("hidden");
  }

  const deleted = result.deleted_conflicts || [];
  if (deleted.length) {
    deletedWrap?.classList.remove("hidden");
    const list = $("ue-cloud-deleted-list");
    list.innerHTML = "";
    for (const item of deleted) {
      const li = document.createElement("li");
      li.className = "flex flex-wrap items-center gap-2";
      const label = document.createElement("span");
      label.textContent = `${item.display_name || item.user_principal_name || item.id} — deleted ${item.deleted_date_time || "?"}`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-danger text-[11px]";
      btn.textContent = "Purge permanently…";
      btn.addEventListener("click", () => {
        handleRemoveDeleted(item, btn).catch((err) => showToast(String(err), "error"));
      });
      li.append(label, btn);
      list.appendChild(li);
    }
  } else {
    deletedWrap?.classList.add("hidden");
  }

  const cloudDrift = result.cloud_user && result.cloud_proxy_diff && !result.cloud_proxy_diff.healthy;
  const graphOnlyDrift =
    result.graph_proxy_diff && !result.graph_proxy_diff.healthy && result.cloud_proxy_diff?.healthy;
  if (cloudDrift) {
    $("ue-cloud-fix")?.classList.remove("hidden");
  } else if (graphOnlyDrift) {
    $("ue-cloud-fix")?.classList.add("hidden");
  } else {
    $("ue-cloud-fix")?.classList.add("hidden");
  }

  if (result.cloud_proxy_source === "exo") {
    const note = document.createElement("li");
    note.className = "text-slate-400";
    note.textContent = "Cloud aliases verified via Exchange Online (authoritative for routing).";
    messages.appendChild(note);
  }

  if (recs) {
    recs.innerHTML = "";
    for (const line of result.recommendations || []) {
      const li = document.createElement("li");
      li.textContent = `→ ${line}`;
      recs.appendChild(li);
    }
  }
}

function renderMatches(matches) {
  const wrap = $("user-editor-matches");
  const list = $("user-editor-match-list");
  if (!wrap || !list) return;
  if (matches.length <= 1) {
    wrap.classList.add("hidden");
    list.innerHTML = "";
    return;
  }
  wrap.classList.remove("hidden");
  list.innerHTML = "";
  for (const match of matches) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-secondary justify-start text-left text-xs";
    btn.innerHTML = `<span class="font-medium">${escapeHtml(match.display_name || match.sam_account_name)}</span>
      <span class="ml-2 text-slate-500">${escapeHtml(match.mail || match.extension_attribute3 || "")}</span>`;
    btn.addEventListener("click", () => {
      loadUser(match.distinguished_name).catch((err) => showToast(String(err), "error"));
    });
    list.appendChild(btn);
  }
}

export async function loadUser(dn) {
  const user = await fetchAdUserDetail(dn);
  populateForm(user);
  $("user-editor-matches")?.classList.add("hidden");
  return user;
}

async function handleSearch(button) {
  const query = $("user-editor-query")?.value.trim();
  if (!query) throw new Error("Enter a search term.");
  await withLoading(button, async () => {
    const data = await searchAdUsers(query);
    const matches = data.matches || [];
    if (!matches.length) {
      $("user-editor-detail")?.classList.add("hidden");
      showToast("No users found", "warning");
      return;
    }
    if (matches.length === 1) {
      await loadUser(matches[0].distinguished_name);
      showToast("User loaded", "success");
      return;
    }
    renderMatches(matches);
    showToast(`${matches.length} matches — select one`, "info");
  }, { loadingLabel: "Searching…" });
}

async function handleEdit(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  if (!dryRun && !window.confirm("Apply attribute changes to Active Directory?")) return;
  await withLoading(button, async () => {
    const data = await editAdUser({
      distinguishedName: currentUser.distinguished_name,
      updates: collectUpdates(),
      dryRun,
    });
    showToast(dryRun ? "Dry-run save complete" : "Changes applied", dryRun ? "info" : "success");
    if (!dryRun) await loadUser(currentUser.distinguished_name);
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Saving…" });
}

async function handleHeal(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  if (!dryRun && !window.confirm("Replace proxy addresses with the expected set?")) return;
  const runAdsync = Boolean($("ue-sync-after-heal")?.checked);
  await withLoading(button, async () => {
    const data = await healAdUserProxies({
      distinguishedName: currentUser.distinguished_name,
      dryRun,
      keepAliases: collectKeepAliases(),
      runAdsync: !dryRun && runAdsync,
    });
    showToast(dryRun ? "Dry-run heal complete" : "Proxy addresses healed", dryRun ? "info" : "success");
    if (!dryRun) await loadUser(currentUser.distinguished_name);
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Healing…" });
}

async function handleRename(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  const givenName = $("ue-given-name")?.value.trim();
  const surname = $("ue-surname")?.value.trim();
  if (!givenName || !surname) throw new Error("Given name and surname are required for rename.");
  if (!dryRun && !window.confirm("Rename this account in Active Directory?")) return;
  const runAdsync = Boolean($("ue-sync-after-heal")?.checked);
  await withLoading(button, async () => {
    const data = await renameAdUser({
      distinguishedName: currentUser.distinguished_name,
      givenName,
      surname,
      dryRun,
      healProxies: true,
      keepAliases: collectKeepAliases(),
      runAdsync: !dryRun && runAdsync,
    });
    showToast(dryRun ? "Dry-run rename complete" : "Account renamed", dryRun ? "info" : "success");
    if (!dryRun && data.rows?.[0]?.distinguished_name) {
      await loadUser(data.rows[0].distinguished_name);
    }
    return data;
  }, { loadingLabel: dryRun ? "Dry running…" : "Renaming…" });
}

function renderCloudFixResult(job) {
  const row = job.rows?.[0] || {};
  const wrap = $("ue-cloud-fix-result");
  wrap?.classList.remove("hidden");
  const status = $("ue-cloud-fix-status");
  if (status) {
    const messages = (row.messages || []).join(" ");
    status.textContent = `${row.status || "?"} — ${messages}`;
  }
  const planList = $("ue-cloud-fix-plan");
  if (planList) {
    planList.innerHTML = "";
    const plan = row.plan || {};
    for (const address of plan.add || []) {
      const li = document.createElement("li");
      li.className = "text-emerald-400";
      li.textContent = `+ ${address}`;
      planList.appendChild(li);
    }
    for (const address of plan.remove || []) {
      const li = document.createElement("li");
      li.className = "text-amber-400";
      li.textContent = `− ${address}`;
      planList.appendChild(li);
    }
  }
  const scriptEl = $("ue-cloud-fix-script");
  if (scriptEl) scriptEl.textContent = row.script || "";
}

async function handleCloudFix(dryRun, button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  if (!dryRun && !window.confirm("Update this mailbox's onmicrosoft alias in Exchange Online?")) return;
  await withLoading(button, async () => {
    const job = await fixCloudAlias({
      distinguishedName: currentUser.distinguished_name,
      dryRun,
    });
    renderCloudFixResult(job);
    const status = job.rows?.[0]?.status;
    if (status === "MANUAL") {
      showToast("Manual mode — copy the generated script into an EXO session", "warning");
    } else {
      showToast(dryRun ? "Dry-run cloud fix complete" : "Cloud alias fix submitted", dryRun ? "info" : "success");
    }
    return job;
  }, { loadingLabel: dryRun ? "Planning…" : "Fixing…" });
}

async function handleRemoveDeleted(item, button) {
  const label = item.display_name || item.user_principal_name || item.id;
  const first = window.confirm(
    `PERMANENTLY purge deleted Entra object "${label}"?\n\nThis cannot be undone — the object and its addresses are gone for good.`,
  );
  if (!first) return;
  const typed = window.prompt(`Type PURGE to confirm removing "${label}":`);
  if (typed !== "PURGE") {
    showToast("Purge cancelled", "info");
    return;
  }
  await withLoading(button, async () => {
    const job = await removeDeletedObject({ objectId: item.id, dryRun: false });
    const row = job.rows?.[0] || {};
    showToast(`${row.status || "?"} — ${(row.messages || []).join(" ")}`, row.status === "REMOVED" ? "success" : "error");
    if (row.status === "REMOVED") await handleCloudCheck($("ue-cloud-check-btn"));
    return job;
  }, { loadingLabel: "Purging…" });
}

async function handleCloudCheck(button) {
  if (!currentUser?.distinguished_name) throw new Error("Load a user first.");
  await withLoading(button, async () => {
    const result = await cloudCheckAdUser({ distinguishedName: currentUser.distinguished_name });
    renderCloudCheck(result);
    showToast(result.healthy ? "Cloud check: aligned" : "Cloud check: drift detected", result.healthy ? "success" : "warning");
    return result;
  }, { loadingLabel: "Checking cloud…" });
}

export function wireUserEditor() {
  $("user-editor-search-btn")?.addEventListener("click", (e) => {
    handleSearch(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("user-editor-query")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      handleSearch($("user-editor-search-btn")).catch((err) => showToast(String(err), "error"));
    }
  });
  $("ue-edit-dry-btn")?.addEventListener("click", (e) => {
    handleEdit(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-edit-btn")?.addEventListener("click", (e) => {
    handleEdit(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-heal-dry-btn")?.addEventListener("click", (e) => {
    handleHeal(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-heal-btn")?.addEventListener("click", (e) => {
    handleHeal(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-rename-dry-btn")?.addEventListener("click", (e) => {
    handleRename(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-rename-btn")?.addEventListener("click", (e) => {
    handleRename(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-check-btn")?.addEventListener("click", (e) => {
    handleCloudCheck(e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-fix-dry-btn")?.addEventListener("click", (e) => {
    handleCloudFix(true, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
  $("ue-cloud-fix-btn")?.addEventListener("click", (e) => {
    handleCloudFix(false, e.currentTarget).catch((err) => showToast(String(err), "error"));
  });
}
