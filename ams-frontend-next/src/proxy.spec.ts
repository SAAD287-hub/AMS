// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

async function loadProxy() {
  vi.resetModules();
  return import("./proxy");
}

const request = (path: string, cookie = "") =>
  new NextRequest(`http://localhost:3000${path}`, { headers: cookie ? { cookie } : {} });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("proxy route guard (audit L-18)", () => {
  it("covers the sections that were missing from the matcher", async () => {
    const { config } = await loadProxy();
    for (const prefix of ["/vendors", "/stores", "/depreciation", "/digital-registers", "/audit", "/dashboard", "/notifications"]) {
      expect(config.matcher).toContain(`${prefix}/:path*`);
    }
  });

  it("sends visitors without a session to the login page", async () => {
    const { proxy } = await loadProxy();
    for (const path of ["/dashboard", "/notifications", "/vendors", "/audit", "/depreciation", "/stores/4"]) {
      const response = await proxy(request(path));
      expect(response.headers.get("location"), path).toBe("http://localhost:3000/login");
    }
  });

  it("checks the section permission for depreciation, stores and digital registers", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ is_superuser: false, permissions: ["inventory.view_items"] })));
    const { proxy } = await loadProxy();
    const denied = await proxy(request("/depreciation", "ams_access=token-a"));
    expect(denied.headers.get("location")).toBe("http://localhost:3000/403");
    const allowed = await proxy(request("/stores", "ams_access=token-b"));
    expect(allowed.headers.get("location")).toBeNull();
    const registers = await proxy(request("/digital-registers/9", "ams_access=token-c"));
    expect(registers.headers.get("location")).toBe("http://localhost:3000/403");
  });

  it("lets signed-in users into the open sections without a backend lookup", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const { proxy } = await loadProxy();
    const response = await proxy(request("/dashboard", "ams_access=token-d"));
    expect(response.headers.get("location")).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("asks the private backend address when AMS_BACKEND_URL is set", async () => {
    vi.stubEnv("AMS_BACKEND_URL", "http://backend.internal:8000");
    const fetch = vi.fn(async () => Response.json({ is_superuser: true }));
    vi.stubGlobal("fetch", fetch);
    const { proxy } = await loadProxy();
    await proxy(request("/users", "ams_access=token-e"));
    expect(String(fetch.mock.calls[0]?.[0])).toBe("http://backend.internal:8000/auth/users/me/");
  });
});
