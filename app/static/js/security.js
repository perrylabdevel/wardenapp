/**
 * Client-side security plumbing.
 *
 * The session cookie is HTTP-only and unreachable from here by design. The only
 * thing this module touches is the CSRF double-submit token and the redirect to
 * sign-in when the server says the session is gone.
 */

const CSRF_COOKIE = "warden_csrf";
const CSRF_HEADER = "X-CSRF-Token";
const CONFIRM_HEADER = "X-Warden-Confirm";
const STATE_CHANGING = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function csrfToken() {
  const match = document.cookie.match(new RegExp(`(?:^|; )${CSRF_COOKIE}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

/** Headers for a destructive endpoint, carrying the phrase the operator typed. */
export function confirmHeaders(phrase) {
  return { [CONFIRM_HEADER]: String(phrase || "").toUpperCase() };
}

function isSameOrigin(input) {
  try {
    const url = new URL(typeof input === "string" ? input : input.url, window.location.origin);
    return url.origin === window.location.origin;
  } catch {
    return false;
  }
}

/**
 * Attach the CSRF token to same-origin state-changing requests and send the
 * browser to sign-in on 401 instead of failing with an opaque error.
 */
export function installFetchInterceptor() {
  const original = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    const method = String(init.method || (typeof input !== "string" && input.method) || "GET").toUpperCase();
    let options = init;
    if (STATE_CHANGING.has(method) && isSameOrigin(input)) {
      const token = csrfToken();
      if (token) {
        options = { ...init, headers: { ...(init.headers || {}), [CSRF_HEADER]: token } };
      }
    }
    const response = await original(input, options);
    if (response.status === 401 && isSameOrigin(input)) {
      const returnTo = encodeURIComponent(window.location.pathname + window.location.search);
      window.location.assign(`/auth/login?return_to=${returnTo}`);
    }
    return response;
  };
}

export async function fetchIdentity() {
  const response = await window.fetch("/api/auth/me", { cache: "no-store" });
  if (!response.ok) return null;
  return response.json();
}
