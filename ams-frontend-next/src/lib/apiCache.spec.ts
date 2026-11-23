import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as apiModule from "./api";
import {
  _clearApiCacheForTests,
  cachedApiFetch,
  invalidateApiCache,
} from "./apiCache";

describe("cachedApiFetch", () => {
  const spy = vi.spyOn(apiModule, "apiFetch");

  beforeEach(() => {
    _clearApiCacheForTests();
    spy.mockReset();
  });

  afterEach(() => {
    _clearApiCacheForTests();
  });

  it("issues exactly one apiFetch for a repeated identical call within TTL", async () => {
    spy.mockResolvedValue({ rows: [{ id: 1 }] });
    const first = await cachedApiFetch<{ rows: { id: number }[] }>(
      "/api/inventory/items/",
      { ttlMs: 10_000 },
    );
    const second = await cachedApiFetch<{ rows: { id: number }[] }>(
      "/api/inventory/items/",
      { ttlMs: 10_000 },
    );
    expect(first).toEqual({ rows: [{ id: 1 }] });
    expect(second).toEqual({ rows: [{ id: 1 }] });
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("de-duplicates concurrent requests for the same key", async () => {
    // Defer resolution so both calls land while the first request is still
    // in flight — the shared inflight promise must be reused.
    let resolveInner: ((value: unknown) => void) | undefined;
    spy.mockReturnValue(new Promise(resolve => {
      resolveInner = resolve;
    }));

    const a = cachedApiFetch<{ x: number }>("/api/inventory/items/");
    const b = cachedApiFetch<{ x: number }>("/api/inventory/items/");
    resolveInner?.({ x: 1 });
    const [aResult, bResult] = await Promise.all([a, b]);

    expect(aResult).toEqual({ x: 1 });
    expect(bResult).toEqual({ x: 1 });
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("refires after TTL has elapsed", async () => {
    let now = 1_000;
    const dateSpy = vi.spyOn(Date, "now").mockImplementation(() => now);
    spy.mockResolvedValue({ n: 1 });

    await cachedApiFetch("/api/inventory/items/", { ttlMs: 500 });
    now += 600;  // past TTL
    await cachedApiFetch("/api/inventory/items/", { ttlMs: 500 });

    expect(spy).toHaveBeenCalledTimes(2);
    dateSpy.mockRestore();
  });

  it("invalidateApiCache clears entries by prefix", async () => {
    spy.mockResolvedValue({ x: 1 });
    await cachedApiFetch("/api/inventory/items/", { ttlMs: 10_000 });
    await cachedApiFetch("/api/inventory/locations/", { ttlMs: 10_000 });
    expect(spy).toHaveBeenCalledTimes(2);

    invalidateApiCache("/api/inventory/items/");
    await cachedApiFetch("/api/inventory/items/", { ttlMs: 10_000 });
    // locations untouched; items refires
    expect(spy).toHaveBeenCalledTimes(3);
    await cachedApiFetch("/api/inventory/locations/", { ttlMs: 10_000 });
    expect(spy).toHaveBeenCalledTimes(3);
  });

  it("treats different cacheKey values as separate entries", async () => {
    spy.mockResolvedValue({ x: 1 });
    await cachedApiFetch("/api/inventory/items/", { cacheKey: "a" });
    await cachedApiFetch("/api/inventory/items/", { cacheKey: "b" });
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("does not poison the cache if the request errors", async () => {
    spy.mockRejectedValueOnce(new Error("boom"));
    await expect(
      cachedApiFetch("/api/inventory/items/"),
    ).rejects.toThrow("boom");
    spy.mockResolvedValueOnce({ x: 1 });
    const next = await cachedApiFetch<{ x: number }>("/api/inventory/items/");
    expect(next).toEqual({ x: 1 });
    expect(spy).toHaveBeenCalledTimes(2);
  });
});
