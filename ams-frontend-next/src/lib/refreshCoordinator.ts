/**
 * One token refresh at a time across browser tabs (audit L-16).
 *
 * Refresh tokens rotate and the old one is blacklisted. When two tabs got a
 * 401 together, both posted the same refresh cookie: the first rotated it,
 * the second was refused and its tab treated the session as over. Refreshes
 * now take a Web Lock shared by every tab of the origin, and a tab that waited
 * checks whether another tab refreshed after its request was sent; if so the
 * new cookie is already in place and it only retries.
 */
export type RefreshOutcome = "refreshed" | "rejected" | "failed";

export const REFRESH_LOCK_NAME = "ams-token-refresh";
export const LAST_REFRESH_KEY = "ams:last-token-refresh";

function lastRefreshAt(): number {
  try {
    return Number(window.localStorage.getItem(LAST_REFRESH_KEY)) || 0;
  } catch {
    return 0;
  }
}

function recordRefresh(): void {
  try {
    window.localStorage.setItem(LAST_REFRESH_KEY, String(Date.now()));
  } catch {
    // Storage blocked: the lock still keeps refreshes apart.
  }
}

export async function coordinatedRefresh(
  requestSentAt: number,
  refresh: () => Promise<RefreshOutcome>,
): Promise<RefreshOutcome> {
  const run = async (): Promise<RefreshOutcome> => {
    if (lastRefreshAt() >= requestSentAt) return "refreshed";
    const outcome = await refresh();
    if (outcome === "refreshed") recordRefresh();
    return outcome;
  };
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  if (!locks?.request) return run();
  return locks.request(REFRESH_LOCK_NAME, run);
}
