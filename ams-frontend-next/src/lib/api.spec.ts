import { describe, expect, it, vi, afterEach, beforeEach } from "vitest";

import { apiFetch, ApiError, extractApiErrorDetails, invalidateCsrfToken } from "@/lib/api";

describe("apiFetch", () => {
  beforeEach(() => {
    // The CSRF token is cached at module scope, so clear it between tests to
    // stop one test's token from satisfying the next one's assertions.
    invalidateCsrfToken();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("surfaces delete blockers before generic detail text", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url) => new Response(JSON.stringify(String(url).endsWith('/csrf/') ? { csrfToken: 'test-token' } : {
      detail: "Delete is blocked by existing dependencies.",
      delete_blockers: [
        "This location has stock registers.",
        "This location is used in stock entries.",
      ],
    }), {
      status: String(url).endsWith('/csrf/') ? 200 : 400,
      headers: { "Content-Type": "application/json" },
    })));

    await expect(apiFetch("/api/inventory/locations/2/", { method: "DELETE" }))
      .rejects
      .toMatchObject({
        status: 400,
        message: "This location has stock registers. This location is used in stock entries.",
        body: {
          detail: "Delete is blocked by existing dependencies.",
          delete_blockers: [
            "This location has stock registers.",
            "This location is used in stock entries.",
          ],
        },
      } satisfies Partial<ApiError>);
  });

  it("adds CSRF headers without forcing a multipart content type", async () => {
    const calls: RequestInit[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      calls.push(init);
      return Response.json(String(url).endsWith('/csrf/') ? { csrfToken: 'test-token' } : { saved: true });
    }));
    const body = new FormData();
    body.set('first_name', 'Allowed');
    await apiFetch('/api/users/management/1/', { method: 'PATCH', body });
    const request = calls.at(-1)!;
    expect(new Headers(request.headers).get('X-CSRFToken')).toBe('test-token');
    expect(new Headers(request.headers).has('Content-Type')).toBe(false);
    expect(request.credentials).toBe('include');
  });

  it("refreshes an expired access cookie once before retrying a safe read", async () => {
    let reads = 0;
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (String(url).endsWith('/csrf/')) return Response.json({ csrfToken: 'test-token' });
      if (String(url).endsWith('/refresh/')) return Response.json({ detail: 'refreshed' });
      reads += 1;
      return Response.json({ username: 'still-signed-in' }, { status: reads === 1 ? 401 : 200 });
    }));
    await expect(apiFetch('/auth/users/me/')).resolves.toEqual({ username: 'still-signed-in' });
    expect(reads).toBe(2);
  });

  it("fetches the CSRF token once and reuses it across mutations", async () => {
    let csrfFetches = 0;
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (String(url).endsWith('/csrf/')) {
        csrfFetches += 1;
        return Response.json({ csrfToken: 'test-token' });
      }
      return Response.json({ saved: true });
    }));

    await apiFetch('/api/inventory/vendors/', { method: 'POST', body: '{}' });
    await apiFetch('/api/inventory/vendors/1/', { method: 'PATCH', body: '{}' });

    // Django rotates the CSRF secret only on login, so one token covers both
    // writes; re-fetching it would put a round-trip in front of every write.
    expect(csrfFetches).toBe(1);
  });

  it("shares a single CSRF request between mutations started together", async () => {
    let csrfFetches = 0;
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (String(url).endsWith('/csrf/')) {
        csrfFetches += 1;
        return Response.json({ csrfToken: 'test-token' });
      }
      return Response.json({ saved: true });
    }));

    await Promise.all([
      apiFetch('/api/inventory/vendors/', { method: 'POST', body: '{}' }),
      apiFetch('/api/inventory/vendors/', { method: 'POST', body: '{}' }),
    ]);

    expect(csrfFetches).toBe(1);
  });

  it("drops the cached CSRF token after login so a rotated secret is not reused", async () => {
    const issued = ['first-token', 'second-token'];
    let csrfFetches = 0;
    const sent: (string | null)[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      if (String(url).endsWith('/csrf/')) {
        const token = issued[Math.min(csrfFetches, issued.length - 1)];
        csrfFetches += 1;
        return Response.json({ csrfToken: token });
      }
      sent.push(new Headers(init?.headers).get('X-CSRFToken'));
      return Response.json({ detail: 'ok' });
    }));

    await apiFetch('/auth/cookie/login/', { method: 'POST', body: '{}' });
    await apiFetch('/api/inventory/vendors/', { method: 'POST', body: '{}' });

    // CookieLoginView calls rotate_token, so the token minted before login is
    // dead and the write after it must carry a freshly fetched one.
    expect(sent).toEqual(['first-token', 'second-token']);
  });

  it("retries once with a fresh token when the cached one is rejected", async () => {
    const issued = ['first-token', 'second-token'];
    let csrfFetches = 0;
    let secretRotated = false;
    const sent: (string | null)[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      if (String(url).endsWith('/csrf/')) {
        const token = issued[Math.min(csrfFetches, issued.length - 1)];
        csrfFetches += 1;
        return Response.json({ csrfToken: token });
      }
      const token = new Headers(init?.headers).get('X-CSRFToken');
      sent.push(token);
      if (secretRotated && token === 'first-token') {
        return Response.json({ detail: 'CSRF Failed: CSRF token incorrect.' }, { status: 403 });
      }
      return Response.json({ saved: true });
    }));

    // Prime the cache with a write the server accepts.
    await apiFetch('/api/inventory/vendors/', { method: 'POST', body: '{}' });
    // The server's secret changes underneath us; the cached token is now dead.
    secretRotated = true;
    sent.length = 0;

    await expect(
      apiFetch('/api/inventory/vendors/', { method: 'POST', body: '{}' }),
    ).resolves.toEqual({ saved: true });

    expect(sent).toEqual(['first-token', 'second-token']);
  });

  it("does not retry when a freshly fetched token is rejected", async () => {
    // Retrying a token minted moments ago would just fail again, so the error
    // surfaces instead of doubling the request count.
    let writes = 0;
    vi.stubGlobal('fetch', vi.fn(async (url) => {
      if (String(url).endsWith('/csrf/')) return Response.json({ csrfToken: 'doomed-token' });
      writes += 1;
      return Response.json({ detail: 'CSRF Failed: CSRF token incorrect.' }, { status: 403 });
    }));

    await expect(
      apiFetch('/api/inventory/vendors/', { method: 'POST', body: '{}' }),
    ).rejects.toMatchObject({ status: 403 });
    expect(writes).toBe(1);
  });

  it("retries a login that a token cached from a previous session rejects", async () => {
    // Caching introduces this case: a token held from before the server
    // rotated its secret is sent with the sign-in request. The retry has to
    // happen even though logging in is itself what invalidates the cache,
    // otherwise sign-in fails until the user reloads the page.
    const issued = ['previous-session-token', 'current-token'];
    let csrfFetches = 0;
    const sent: (string | null)[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url, init) => {
      if (String(url).endsWith('/csrf/')) {
        const token = issued[Math.min(csrfFetches, issued.length - 1)];
        csrfFetches += 1;
        return Response.json({ csrfToken: token });
      }
      const token = new Headers(init?.headers).get('X-CSRFToken');
      sent.push(token);
      if (token === 'previous-session-token') {
        return Response.json({ detail: 'CSRF Failed: CSRF token incorrect.' }, { status: 403 });
      }
      return Response.json({ detail: 'Login successful.' });
    }));

    // Prime the cache with the doomed token via an unrelated read-then-write.
    await apiFetch('/api/inventory/vendors/1/', { method: 'PATCH', body: '{}' })
      .catch(() => undefined);
    sent.length = 0;

    await expect(
      apiFetch('/auth/cookie/login/', { method: 'POST', body: '{}' }),
    ).resolves.toEqual({ detail: 'Login successful.' });
    // The stale token is tried, rejected, then replaced within the same call.
    expect(sent).toEqual(['previous-session-token', 'current-token']);
  });

  it("keeps nested DRF validation errors addressable by field path", () => {
    const body = {
      non_field_errors: ["Fix the highlighted inspection rows."],
      items: [
        { central_register: ["This field is required."] },
        { central_register_page_no: ["Enter a page number."] },
      ],
    };

    expect(extractApiErrorDetails(body)).toEqual({
      message:
        "Fix the highlighted inspection rows. items.0.central_register: This field is required. items.1.central_register_page_no: Enter a page number.",
      globalErrors: ["Fix the highlighted inspection rows."],
      fieldErrors: {
        "items.0.central_register": "This field is required.",
        "items.1.central_register_page_no": "Enter a page number.",
      },
    });
  });
});
