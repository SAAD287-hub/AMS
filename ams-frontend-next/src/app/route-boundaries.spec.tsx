import { existsSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import RouteError from "./error";
import GlobalError from "./global-error";
import NotFound from "./not-found";
import DashboardRouteError from "./(dashboard)/error";

vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: unknown }) => createElement("a", { href }, children as never),
}));

// Audit M-18: without these files a render exception showed Next's default
// screen with no way back, and unknown URLs showed the bare default 404.
describe("route boundaries", () => {
  it("exist at the app root and inside the dashboard", () => {
    for (const file of ["src/app/error.tsx", "src/app/global-error.tsx", "src/app/not-found.tsx", "src/app/(dashboard)/error.tsx"]) {
      expect(existsSync(file), file).toBe(true);
    }
  });

  it("offer recovery without exposing the error message", () => {
    const error = Object.assign(new Error("relation inventory_secret does not exist"), { digest: "abc123" });
    for (const Boundary of [RouteError, DashboardRouteError, GlobalError]) {
      const html = renderToStaticMarkup(createElement(Boundary, { error, reset: () => {} }));
      expect(html).toContain("Try again");
      expect(html).toContain("abc123");
      expect(html).not.toContain("inventory_secret");
    }
  });

  it("not-found links back to the dashboard", () => {
    const html = renderToStaticMarkup(createElement(NotFound));
    expect(html).toContain("Page not found");
    expect(html).toContain('href="/dashboard"');
  });
});
