import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as apiModule from "./api";
import { _clearApiCacheForTests, cachedApiFetch, setApiCacheOwner } from "./apiCache";

// Audit M-14: the module-level cache outlived sign-out, so the next user on a
// shared PC was served the previous user's lists for up to a minute.
describe("API cache owner", () => {
  const spy = vi.spyOn(apiModule, "apiFetch");

  beforeEach(() => {
    _clearApiCacheForTests();
    setApiCacheOwner(null);
    spy.mockReset();
  });

  afterEach(() => {
    _clearApiCacheForTests();
  });

  it("does not serve one user's cached list to the next user", async () => {
    setApiCacheOwner(1);
    spy.mockResolvedValueOnce(["admin-wide list"]);
    await cachedApiFetch("/api/users/management/?page_size=500");

    setApiCacheOwner(null); // sign-out
    setApiCacheOwner(2);    // next sign-in
    spy.mockResolvedValueOnce(["clerk list"]);
    const seen = await cachedApiFetch("/api/users/management/?page_size=500");

    expect(seen).toEqual(["clerk list"]);
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("keeps the cache while the same user stays signed in", async () => {
    setApiCacheOwner(1);
    spy.mockResolvedValueOnce(["list"]);
    await cachedApiFetch("/api/users/groups/?page_size=500");

    setApiCacheOwner(1); // e.g. profile update
    await cachedApiFetch("/api/users/groups/?page_size=500");

    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("drops a request still in flight at sign-out", async () => {
    setApiCacheOwner(1);
    let release!: (value: unknown) => void;
    spy.mockReturnValueOnce(new Promise(resolve => { release = resolve; }));
    const pending = cachedApiFetch("/api/users/management/");

    setApiCacheOwner(null);
    setApiCacheOwner(2);
    spy.mockResolvedValueOnce(["clerk list"]);
    const next = await cachedApiFetch("/api/users/management/");
    release(["admin-wide list"]);
    await pending;

    expect(next).toEqual(["clerk list"]);
    // The late answer must not land in the new user's cache either.
    expect(await cachedApiFetch("/api/users/management/")).toEqual(["clerk list"]);
  });
});
