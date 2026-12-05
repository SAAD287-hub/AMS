import { describe, expect, it } from "vitest";

import { copilotBridgeOrigin } from "./copilotBridge";

describe("copilot iframe bridge origin (audit L-14)", () => {
  it("is off by default, with no localhost fallback", () => {
    expect(copilotBridgeOrigin({})).toBeNull();
    expect(copilotBridgeOrigin({ url: "http://localhost:3001" })).toBeNull();
    expect(copilotBridgeOrigin({ enabled: "false", url: "https://copilot.example.com" })).toBeNull();
  });

  it("needs a configured URL even when enabled", () => {
    expect(copilotBridgeOrigin({ enabled: "true" })).toBeNull();
    expect(copilotBridgeOrigin({ enabled: "true", url: "  " })).toBeNull();
    expect(copilotBridgeOrigin({ enabled: "true", url: "not a url" })).toBeNull();
  });

  it("returns the exact origin when enabled and configured", () => {
    expect(copilotBridgeOrigin({ enabled: "true", url: "https://copilot.example.com/" })).toBe("https://copilot.example.com");
    expect(copilotBridgeOrigin({ enabled: "true", url: "http://localhost:8001/app" })).toBe("http://localhost:8001");
  });
});
