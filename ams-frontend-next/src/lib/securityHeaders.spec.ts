import { describe, expect, it } from "vitest";

import nextConfig from "../../next.config";
import { SECURITY_HEADERS } from "./securityHeaders";

// Audit M-15: the frontend sent no CSP, frame, sniffing, referrer,
// permissions or HSTS header.
describe("frontend security headers", () => {
  const byName = Object.fromEntries(SECURITY_HEADERS.map(header => [header.key, header.value]));

  it("blocks framing, plugins, <base> hijacking and MIME sniffing", () => {
    expect(byName["Content-Security-Policy"]).toContain("frame-ancestors 'none'");
    expect(byName["Content-Security-Policy"]).toContain("object-src 'none'");
    expect(byName["Content-Security-Policy"]).toContain("base-uri 'self'");
    expect(byName["X-Frame-Options"]).toBe("DENY");
    expect(byName["X-Content-Type-Options"]).toBe("nosniff");
    expect(byName["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
    expect(byName["Strict-Transport-Security"]).toMatch(/max-age=\d+/);
  });

  it("keeps the microphone for voice input and turns the camera off", () => {
    expect(byName["Permissions-Policy"]).toContain("microphone=(self)");
    expect(byName["Permissions-Policy"]).toContain("camera=()");
  });

  it("applies them to every route", async () => {
    const rules = await nextConfig.headers!();
    expect(rules).toEqual([{ source: "/:path*", headers: [...SECURITY_HEADERS] }]);
  });
});
