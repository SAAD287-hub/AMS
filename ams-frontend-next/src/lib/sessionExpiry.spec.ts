import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFetch, invalidateCsrfToken, isSessionExpired, resetSessionExpiry, SESSION_EXPIRED_EVENT } from "@/lib/api";
import { handleSessionExpired, wasRedirectedForExpiry } from "@/lib/sessionExpiry";

// Audit M-17: when the refresh failed the user stayed on a dead dashboard and
// every poll sent another refresh that was bound to fail.
describe("session expiry", () => {
  let refreshes: number;
  let refreshStatus: number;
  let expiredEvents: number;
  const onExpired = () => { expiredEvents += 1; };

  beforeEach(() => {
    invalidateCsrfToken();
    resetSessionExpiry();
    refreshes = 0;
    refreshStatus = 401;
    expiredEvents = 0;
    window.addEventListener(SESSION_EXPIRED_EVENT, onExpired);
    vi.stubGlobal("fetch", vi.fn(async (url) => {
      const target = String(url);
      if (target.endsWith("/csrf/")) return Response.json({ csrfToken: "test-token" });
      if (target.endsWith("/refresh/")) {
        refreshes += 1;
        if (refreshStatus === 0) throw new TypeError("Failed to fetch");
        return Response.json({ detail: "Token is invalid or expired" }, { status: refreshStatus });
      }
      if (target.endsWith("/login/")) return Response.json({ detail: "ok" });
      return Response.json({ detail: "Authentication credentials were not provided." }, { status: 401 });
    }));
  });

  afterEach(() => {
    window.removeEventListener(SESSION_EXPIRED_EVENT, onExpired);
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("announces the expiry once and stops sending refreshes", async () => {
    await expect(apiFetch("/api/notifications/summary/")).rejects.toMatchObject({ status: 401 });
    await expect(apiFetch("/api/notifications/summary/")).rejects.toMatchObject({ status: 401 });
    await expect(apiFetch("/api/notifications/summary/")).rejects.toMatchObject({ status: 401 });

    expect(refreshes).toBe(1);
    expect(expiredEvents).toBe(1);
    expect(isSessionExpired()).toBe(true);
  });

  it("does not treat a network failure during refresh as an expiry", async () => {
    refreshStatus = 0;

    await expect(apiFetch("/api/notifications/summary/")).rejects.toMatchObject({ status: 401 });

    expect(expiredEvents).toBe(0);
    expect(isSessionExpired()).toBe(false);
  });

  it("clears the latch after a successful login", async () => {
    await expect(apiFetch("/api/notifications/summary/")).rejects.toMatchObject({ status: 401 });
    expect(isSessionExpired()).toBe(true);

    await apiFetch("/auth/cookie/login/", { method: "POST", body: "{}" });

    expect(isSessionExpired()).toBe(false);
  });

  it("redirects to the login page with the reason", () => {
    const location = { replace: vi.fn() };

    handleSessionExpired(location);

    expect(location.replace).toHaveBeenCalledWith("/login?reason=expired");
    expect(wasRedirectedForExpiry("?reason=expired")).toBe(true);
    expect(wasRedirectedForExpiry("")).toBe(false);
  });
});
