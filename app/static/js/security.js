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
 * Attach the CSRF token to same-origin state-changing requests, and on a 401
 * show the session-expired banner instead of failing with an opaque error.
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
    if (response.status === 401 && isSameOrigin(input)) showSessionExpired();
    return response;
  };
}

/**
 * Tell the operator the session ended, and let them choose when to sign in.
 *
 * This used to navigate straight to /auth/login on any 401, including one from
 * a background poll in a tab nobody was looking at. That sent an unattended
 * browser into Microsoft sign-in after every idle timeout, and anything on the
 * machine holding a stale password for the account (a browser profile, a
 * password manager, Windows SSO) then failed there on its own, counting
 * towards the account's lockout. A signed-out page load is still redirected
 * by the server, so this path is only ever reached by a page that had a session.
 */
export function showSessionExpired() {
  const banner = document.getElementById("session-expired-banner");
  if (!banner) return;
  const link = document.getElementById("session-expired-signin");
  if (link) {
    const returnTo = encodeURIComponent(window.location.pathname + window.location.search);
    link.href = `/auth/login?return_to=${returnTo}`;
  }
  if (!banner.classList.contains("hidden")) return;
  banner.classList.remove("hidden");
  banner.classList.add("flex");
  window.dispatchEvent(new CustomEvent("warden:session-expired"));
}

export async function fetchIdentity() {
  const response = await window.fetch("/api/auth/me", { cache: "no-store" });
  if (!response.ok) return null;
  return response.json();
}
