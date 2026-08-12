import { confirmHeaders } from "./security.js";

async function parseJson(response) {
  const raw = await response.text();
  let data;
  try {
    data = raw ? JSON.parse(raw) : {};
  } catch {
    const message = raw.trim() || `Request failed (${response.status})`;
    throw new Error(response.ok ? `Invalid JSON response: ${message}` : message);
  }
  if (!response.ok) {
    const detail =
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail || data, null, 2);
    throw new Error(detail);
  }
  return data;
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

export async function restoreAdRecycle({ accounts, dryRun, confirm = "RESTORE" }) {
  const response = await fetch("/api/ad/recycle-bin/restore", {
    method: "POST",
    headers: { "Content-Type": "application/json", ...confirmHeaders(confirm) },
    body: JSON.stringify({ accounts, dry_run: dryRun }),
  });
  return parseJson(response);
}
