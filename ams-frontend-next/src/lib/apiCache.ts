/**
 * Lightweight in-session API cache and a useCachedApi hook that plugs over
 * the existing apiFetch helper without pulling in react-query / SWR.
 *
 * Why a custom hook and not react-query?
 *   - react-query adds ~50 KB gzipped + a QueryClient provider wiring step.
 *     The app's immediate pain is "the same list is refetched every time
 *     you navigate back to it," which a 50-line module scope map solves.
 *   - If/when we need retries, background refetch, mutation invalidation,
 *     and stale-while-revalidate, we can swap this for react-query without
 *     touching the consumers.
 *
 * Cache semantics:
 *   - Keyed by the request URL (second param `cacheKey` lets callers scope
 *     by extra state, e.g., filter inputs).
 *   - TTL is passed by the caller (default 60s). After TTL, the next read
 *     refetches.
 *   - `invalidate(prefix?)` wipes matching keys — call after mutations.
 *   - `inflight` map de-duplicates concurrent requests for the same key so
 *     mounting two components that read the same list only fires one GET.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { apiFetch } from "@/lib/api";

type CacheEntry = {
  at: number;
  ttlMs: number;
  // Stored as `unknown` so each consumer narrows on the way out; the key
  // itself already encodes shape via url + cacheKey.
  data: unknown;
};

const cache = new Map<string, CacheEntry>();
const inflight = new Map<string, Promise<unknown>>();

const DEFAULT_TTL_MS = 60_000;

function buildKey(url: string, cacheKey?: string): string {
  return cacheKey ? `${url}::${cacheKey}` : url;
}

/**
 * Low-level cached fetch. Returns the cached payload if fresh, otherwise
 * issues a single apiFetch request (de-duplicated across concurrent callers).
 * Not a hook — safe to call from event handlers / effects / tests.
 */
export async function cachedApiFetch<T>(
  url: string,
  opts: {
    cacheKey?: string;
    ttlMs?: number;
    signal?: AbortSignal;
    /** Replaces the single GET, e.g. `fetchAllPages` for a whole list. */
    fetcher?: (url: string) => Promise<T>;
  } = {},
): Promise<T> {
  const key = buildKey(url, opts.cacheKey);
  const ttlMs = opts.ttlMs ?? DEFAULT_TTL_MS;
  const now = Date.now();
  const entry = cache.get(key);
  if (entry && now - entry.at < entry.ttlMs) {
    return entry.data as T;
  }
  const pending = inflight.get(key) as Promise<T> | undefined;
  if (pending) return pending;
  const request = opts.fetcher ? opts.fetcher(url) : apiFetch<T>(url, { signal: opts.signal });
  const startedIn = generation;
  const next: Promise<T> = request.then(
    (data) => {
      if (startedIn === generation) {
        cache.set(key, { at: Date.now(), ttlMs, data });
        if (inflight.get(key) === next) inflight.delete(key);
      }
      return data;
    },
    (err) => {
      if (inflight.get(key) === next) inflight.delete(key);
      throw err;
    },
  );
  inflight.set(key, next as Promise<unknown>);
  return next;
}

/**
 * The user the cached responses belong to (audit M-14). The cache lives at
 * module scope, so on a shared PC the next user to sign in could be served
 * the previous user's lists, fetched with that user's wider scope. The auth
 * context reports every sign-in and sign-out here; a different owner (or
 * none) empties the cache and forgets in-flight requests.
 */
let cacheOwner: number | null = null;
// Bumped on every owner change; a response that arrives for an older
// generation is returned to its caller but never stored.
let generation = 0;

export function setApiCacheOwner(userId: number | null): void {
  if (userId === cacheOwner) return;
  cacheOwner = userId;
  generation += 1;
  cache.clear();
  inflight.clear();
}

/** Drop every entry whose cache key matches the given prefix (startsWith). */
export function invalidateApiCache(prefix: string): void {
  for (const key of Array.from(cache.keys())) {
    if (key.startsWith(prefix)) {
      cache.delete(key);
    }
  }
  for (const key of Array.from(inflight.keys())) {
    if (key.startsWith(prefix)) {
      inflight.delete(key);
    }
  }
}

/** Visible for tests — never call from product code. */
export function _clearApiCacheForTests(): void {
  cache.clear();
  inflight.clear();
}

type UseCachedApiState<T> = {
  data: T | undefined;
  isLoading: boolean;
  error: unknown;
  /** Force a refetch, bypassing the cache. */
  refetch: () => Promise<void>;
};

/**
 * Hook wrapper that returns React state for a cached GET endpoint. Fires
 * on mount and whenever `url`/`cacheKey` changes. Unmount-safe.
 *
 *   const { data, isLoading, refetch } = useCachedApi<Item[]>(
 *     "/api/inventory/items/?page_size=500",
 *     { ttlMs: 30_000 },
 *   );
 */
export function useCachedApi<T>(
  url: string | null,
  opts: { cacheKey?: string; ttlMs?: number; enabled?: boolean } = {},
): UseCachedApiState<T> {
  const { cacheKey, ttlMs, enabled = true } = opts;
  const [data, setData] = useState<T | undefined>(() => {
    if (!url || !enabled) return undefined;
    const existing = cache.get(buildKey(url, cacheKey));
    if (!existing) return undefined;
    const effectiveTtl = ttlMs ?? existing.ttlMs;
    if (Date.now() - existing.at < effectiveTtl) {
      return existing.data as T;
    }
    return undefined;
  });
  const [isLoading, setIsLoading] = useState<boolean>(() => {
    if (!url || !enabled) return false;
    const existing = cache.get(buildKey(url, cacheKey));
    const effectiveTtl = ttlMs ?? (existing?.ttlMs ?? DEFAULT_TTL_MS);
    return !(existing && Date.now() - existing.at < effectiveTtl);
  });
  const [error, setError] = useState<unknown>(null);

  // Keep the latest settings in a ref so the fetch callback doesn't have to
  // re-create on every render, which would cancel/restart the request.
  const settingsRef = useRef({ url, cacheKey, ttlMs, enabled });
  settingsRef.current = { url, cacheKey, ttlMs, enabled };

  const run = useCallback(async (bypassCache: boolean) => {
    const current = settingsRef.current;
    if (!current.url || !current.enabled) return;
    setError(null);
    setIsLoading(true);
    const startedIn = generation;
    try {
      const value = bypassCache
        ? await apiFetch<T>(current.url)
        : await cachedApiFetch<T>(current.url, {
            cacheKey: current.cacheKey,
            ttlMs: current.ttlMs,
          });
      if (bypassCache && startedIn === generation) {
        cache.set(buildKey(current.url, current.cacheKey), {
          at: Date.now(),
          ttlMs: current.ttlMs ?? DEFAULT_TTL_MS,
          data: value,
        });
      }
      setData(value);
    } catch (err) {
      setError(err);
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!url || !enabled) return;
    void run(false);
  }, [url, cacheKey, enabled, run]);

  const refetch = useCallback(async () => {
    await run(true);
  }, [run]);

  return { data, isLoading, error, refetch };
}
