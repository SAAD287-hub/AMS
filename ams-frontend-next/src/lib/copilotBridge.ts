/**
 * Origin of the external copilot iframe, or null when the bridge is off
 * (audit L-14).
 *
 * The iframe side panel is no longer mounted, but CopilotContext still
 * listened for `message` events and ran CALL_ACTION requests from
 * NEXT_PUBLIC_COPILOT_URL, falling back to http://localhost:3001. Any page
 * on that origin holding a reference to the app window could trigger
 * actions as the signed-in user. The bridge now needs an explicit opt-in
 * and a configured URL; there is no default origin.
 */
export function copilotBridgeOrigin(env: { enabled?: string; url?: string }): string | null {
  if (env.enabled !== "true") return null;
  const url = env.url?.trim();
  if (!url) return null;
  try {
    return new URL(url).origin;
  } catch {
    return null;
  }
}
