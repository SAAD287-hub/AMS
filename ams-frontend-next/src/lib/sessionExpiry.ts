/** Session-expiry redirect (audit M-17). */
export const SESSION_EXPIRED_MESSAGE = "Your session has expired. Sign in again to continue.";

export function wasRedirectedForExpiry(search: string): boolean {
  return new URLSearchParams(search).get("reason") === "expired";
}

/**
 * A full page load rather than a client-side route change: it also drops
 * every in-memory cache and poller of the signed-out user.
 */
export function handleSessionExpired(location: Pick<Location, "replace"> = window.location): void {
  location.replace("/login?reason=expired");
}
