import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { coordinatedRefresh, LAST_REFRESH_KEY, REFRESH_LOCK_NAME, type RefreshOutcome } from "./refreshCoordinator";

/** A Web Locks stand-in: callbacks for one name run one after another, like two tabs would. */
function installFakeLocks() {
  const queues = new Map<string, Promise<unknown>>();
  const request = vi.fn((name: string, callback: () => Promise<unknown>) => {
    const previous = queues.get(name) ?? Promise.resolve();
    const next = previous.then(callback, callback);
    queues.set(name, next.catch(() => undefined));
    return next;
  });
  vi.stubGlobal("navigator", { ...navigator, locks: { request } });
  return request;
}

describe("token refresh across tabs (audit L-16)", () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => vi.unstubAllGlobals());

  it("refreshes once when two tabs hit a 401 together", async () => {
    const locks = installFakeLocks();
    const sentAt = Date.now() - 10;
    let calls = 0;
    const refresh = async (): Promise<RefreshOutcome> => {
      calls += 1;
      await new Promise(resolve => setTimeout(resolve, 5));
      // The first refresh rotates the token; a second one with the old cookie is refused.
      return calls === 1 ? "refreshed" : "rejected";
    };

    const [tabA, tabB] = await Promise.all([coordinatedRefresh(sentAt, refresh), coordinatedRefresh(sentAt, refresh)]);

    expect([tabA, tabB]).toEqual(["refreshed", "refreshed"]);
    expect(calls).toBe(1);
    expect(locks).toHaveBeenCalledWith(REFRESH_LOCK_NAME, expect.any(Function));
  });

  it("still refreshes when the last refresh was before this request", async () => {
    installFakeLocks();
    window.localStorage.setItem(LAST_REFRESH_KEY, String(Date.now() - 60_000));
    const refresh = vi.fn(async (): Promise<RefreshOutcome> => "refreshed");
    expect(await coordinatedRefresh(Date.now(), refresh)).toBe("refreshed");
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("passes a real rejection through", async () => {
    installFakeLocks();
    expect(await coordinatedRefresh(Date.now(), async () => "rejected")).toBe("rejected");
    expect(window.localStorage.getItem(LAST_REFRESH_KEY)).toBeNull();
  });

  it("works without the Web Locks API", async () => {
    vi.stubGlobal("navigator", { ...navigator, locks: undefined });
    const refresh = vi.fn(async (): Promise<RefreshOutcome> => "refreshed");
    expect(await coordinatedRefresh(Date.now(), refresh)).toBe("refreshed");
    expect(refresh).toHaveBeenCalledTimes(1);
  });
});
