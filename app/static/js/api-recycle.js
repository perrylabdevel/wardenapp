export async function parseJson(response) {
  const text = await response.text();
  if (!text) return {};
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(text || `HTTP ${response.status}`);
  }
}

function confirmHeaders(confirm = "") {
  return confirm ? { "X-Warden-Confirm": confirm } : {};
}

export async function getAdRecycleBinStatus({ refresh = false } = {}) {
  const params = new URLSearchParams();
  if (refresh) params.set("refresh", "true");
  const query = params.toString();
  const response = await fetch(`/api/ad/recycle-bin/status${query ? `?${query}` : ""}`);
  return parseJson(response);
}

export async function searchAdRecycleBin({ query, mode = "query" }) {
  const response = await fetch("/api/ad/recycle-bin/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, mode }),
  });
  return parseJson(response);
}

export async function restoreAdRecycle({ accounts, dryRun, confirm = "" }) {
  const response = await fetch("/api/ad/recycle-bin/restore", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({ accounts, dry_run: dryRun }),
  });
  return parseJson(response);
}
