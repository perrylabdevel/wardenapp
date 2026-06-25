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

export async function fetchJobHistory(limit = 50) {
  const response = await fetch(`/api/jobs?limit=${limit}`);
  return parseJson(response);
}

export async function fetchJob(jobId) {
  const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
  return parseJson(response);
}
