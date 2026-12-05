import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import LoginPage from "./page";

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), push: vi.fn() }) }));
vi.mock("next/image", () => ({ default: (props: { alt: string }) => createElement("img", { alt: props.alt }) }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ login: vi.fn() }) }));

// Audit L-17: the login inputs had no autocomplete hints and their captions
// were not tied to them, so password managers and screen readers could not
// tell the fields apart.
describe("login form labels", () => {
  const html = renderToStaticMarkup(createElement(LoginPage));

  it("ties each caption to its input", () => {
    expect(html).toContain('for="login-username"');
    expect(html).toContain('id="login-username"');
    expect(html).toContain('for="login-password"');
    expect(html).toContain('id="login-password"');
  });

  it("gives password managers the right hints", () => {
    expect(html).toMatch(/id="login-username"[^>]*autoComplete="username"|autoComplete="username"[^>]*id="login-username"/i);
    expect(html).toMatch(/autoComplete="current-password"/i);
  });

  it("names the show-password button", () => {
    expect(html).toContain('aria-label="Show password"');
  });
});
