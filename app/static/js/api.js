/**
 * API layer — keep fetch calls here for easy swap to React Query / tRPC in Option B.
 */

async function parseJson(response) {
  const data = await response.json();
  if (!response.ok) {
    const detail =
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail || data, null, 2);
    throw new Error(detail);
  }
  return data;
}

export async function fetchConfig() {
  const response = await fetch("/api/config");
  return parseJson(response);
}

export async function fetchConfigSettings() {
  const response = await fetch("/api/config/settings");
  return parseJson(response);
}

export async function saveConfigSettings(updates) {
  const response = await fetch("/api/config/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ updates }),
  });
  return parseJson(response);
}

export async function testConnection() {
  const response = await fetch("/api/ad/test-connection");
  return parseJson(response);
}

export async function discoverOus() {
  const response = await fetch("/api/ad/discover");
  return parseJson(response);
}

export async function fetchAdSyncStatus() {
  const response = await fetch("/api/ad/sync/status");
  return parseJson(response);
}

export async function triggerAdSync(policyType) {
  const response = await fetch(
    `/api/ad/sync?policy_type=${encodeURIComponent(policyType)}`,
    { method: "POST" },
  );
  return parseJson(response);
}

export async function previewImport({ files, userType, suffixStrategy, targetOu }) {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  const params = new URLSearchParams({
    user_type: userType,
    suffix_strategy: suffixStrategy,
  });
  if (targetOu) {
    params.set("target_ou", targetOu);
  }
  const response = await fetch(`/api/preview?${params.toString()}`, {
    method: "POST",
    body: formData,
  });
  return parseJson(response);
}

export async function runImport({ plannedRows, sourceFiles, dryRun, runAdsync }) {
  const response = await fetch("/api/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      planned_rows: plannedRows,
      source_files: sourceFiles,
      dry_run: dryRun,
      run_adsync: runAdsync,
    }),
  });
  return parseJson(response);
}

export async function compareCsvToAd({ files, searchBase, userType, refresh = false }) {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  const params = new URLSearchParams({ user_type: userType || "student" });
  if (searchBase) params.set("search_base", searchBase);
  if (refresh) params.set("refresh", "true");
  const response = await fetch(`/api/ad/compare?${params.toString()}`, {
    method: "POST",
    body: formData,
  });
  return parseJson(response);
}

export async function runRemediation({ actions, dryRun, targetOu }) {
  const response = await fetch("/api/ad/remediate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      actions,
      dry_run: dryRun,
      target_ou: targetOu || "",
    }),
  });
  return parseJson(response);
}

export async function runAdAudit({ searchBase, staleDays, refresh = false }) {
  const params = new URLSearchParams();
  if (searchBase) params.set("search_base", searchBase);
  if (staleDays) params.set("stale_days", String(staleDays));
  if (refresh) params.set("refresh", "true");
  const query = params.toString();
  const response = await fetch(`/api/ad/audit${query ? `?${query}` : ""}`, { method: "POST" });
  return parseJson(response);
}

export async function fetchJobHistory(limit = 50) {
  const response = await fetch(`/api/jobs?limit=${limit}`);
  return parseJson(response);
}

export async function fetchJob(jobId) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
  return parseJson(response);
}

export async function assignJobLicenses(jobId) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/assign-licenses`, {
    method: "POST",
  });
  return parseJson(response);
}

export async function searchAdUsers(query) {
  const params = new URLSearchParams({ q: query });
  const response = await fetch(`/api/ad/users/search?${params.toString()}`);
  return parseJson(response);
}

export async function fetchAdUserDetail(dn) {
  const params = new URLSearchParams({ dn });
  const response = await fetch(`/api/ad/users/detail?${params.toString()}`);
  return parseJson(response);
}

export async function editAdUser({ distinguishedName, updates, dryRun }) {
  const response = await fetch("/api/ad/users/edit", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      updates,
      dry_run: dryRun,
    }),
  });
  return parseJson(response);
}

export async function healAdUserProxies({ distinguishedName, dryRun, keepAliases, runAdsync }) {
  const response = await fetch("/api/ad/users/heal-proxies", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      dry_run: dryRun,
      keep_aliases: keepAliases,
      run_adsync: runAdsync,
    }),
  });
  return parseJson(response);
}

export async function renameAdUser({
  distinguishedName,
  givenName,
  surname,
  dryRun,
  healProxies,
  keepAliases,
  runAdsync,
}) {
  const response = await fetch("/api/ad/users/rename", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      distinguished_name: distinguishedName,
      given_name: givenName,
      surname: surname,
      dry_run: dryRun,
      heal_proxies: healProxies,
      keep_aliases: keepAliases,
      run_adsync: runAdsync,
    }),
  });
  return parseJson(response);
}

export async function cloudCheckAdUser({ distinguishedName }) {
  const response = await fetch("/api/ad/users/cloud-check", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ distinguished_name: distinguishedName }),
  });
  return parseJson(response);
}

export async function fixCloudAlias({ distinguishedName, dryRun }) {
  const response = await fetch("/api/ad/users/fix-cloud-alias", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ distinguished_name: distinguishedName, dry_run: dryRun }),
  });
  return parseJson(response);
}

export async function removeDeletedObject({ objectId, dryRun }) {
  const response = await fetch("/api/ad/users/remove-deleted-object", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ object_id: objectId, dry_run: dryRun }),
  });
  return parseJson(response);
}
