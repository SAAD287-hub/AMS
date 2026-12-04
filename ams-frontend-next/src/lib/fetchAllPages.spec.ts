// Regression tests for audit finding H-12 (frontend half): lists read only the
// first page, so rows past the backend's 500-row page cap silently vanished
// from dropdowns, list pages, reports and exports.
import { afterEach, describe, expect, it, vi } from "vitest";

import { fetchAllPages } from "@/lib/api";
import { _clearApiCacheForTests, cachedApiFetch, invalidateApiCache } from "@/lib/apiCache";

function json(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

function serve(pages: Record<string, unknown>) {
  const fetchMock = vi.fn(async (url: RequestInfo | URL) => {
    const path = new URL(String(url)).pathname + new URL(String(url)).search;
    if (!(path in pages)) throw new Error(`unexpected ${path}`);
    return json(pages[path]);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  _clearApiCacheForTests();
});

describe("fetchAllPages", () => {
  it("follows next links until the last page", async () => {
    const fetchMock = serve({
      "/api/inventory/locations/?page_size=500": {
        count: 3, next: "http://localhost:8000/api/inventory/locations/?page=2&page_size=500", previous: null,
        results: [{ id: 1 }, { id: 2 }],
      },
      "/api/inventory/locations/?page=2&page_size=500": {
        count: 3, next: null, previous: "x", results: [{ id: 501 }],
      },
    });

    const rows = await fetchAllPages<{ id: number }>("/api/inventory/locations/?page_size=500");

    expect(rows.map(row => row.id)).toEqual([1, 2, 501]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("accepts an unpaginated array", async () => {
    serve({ "/api/inventory/location-tags/?page_size=500": [{ id: 7 }] });

    await expect(fetchAllPages<{ id: number }>("/api/inventory/location-tags/?page_size=500")).resolves.toEqual([{ id: 7 }]);
  });
});

describe("cachedApiFetch with fetchAllPages", () => {
  it("caches the whole list and is cleared by the existing prefix invalidation", async () => {
    const fetchMock = serve({
      "/api/users/management/?page_size=500": {
        count: 2, next: "http://localhost:8000/api/users/management/?page=2&page_size=500", previous: null,
        results: [{ id: 1 }],
      },
      "/api/users/management/?page=2&page_size=500": { count: 2, next: null, previous: null, results: [{ id: 2 }] },
    });
    const load = () => cachedApiFetch<Array<{ id: number }>>("/api/users/management/?page_size=500", {
      ttlMs: 60_000,
      fetcher: fetchAllPages<{ id: number }>,
    });

    expect((await load()).map(row => row.id)).toEqual([1, 2]);
    await load();
    expect(fetchMock).toHaveBeenCalledTimes(2);

    invalidateApiCache("/api/users/management/");
    await load();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });
});
