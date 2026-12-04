import type { ReactNode } from "react";

/**
 * Centered card for route-level states: not found and render errors
 * (audit M-18). Matches the 403 page.
 */
export function RouteStatusPanel({
  title,
  message,
  actions,
  reference,
  fullScreen = true,
}: {
  title: string;
  message: string;
  actions: ReactNode;
  reference?: string;
  fullScreen?: boolean;
}) {
  return (
    <div style={{ minHeight: fullScreen ? "100vh" : "60vh", display: "grid", placeItems: "center", background: fullScreen ? "var(--bg)" : undefined }}>
      <div
        role="alert"
        style={{
          width: "min(560px, 92vw)",
          border: "1px solid var(--hairline)",
          borderRadius: "var(--radius-xl)",
          background: "var(--card)",
          padding: "28px 24px",
          boxShadow: "0 20px 45px color-mix(in oklch, var(--ink) 10%, transparent)",
        }}
      >
        <h1 style={{ margin: 0, fontSize: 30, lineHeight: 1.15 }}>{title}</h1>
        <p style={{ margin: "12px 0 20px", color: "var(--text-2)", fontSize: 14 }}>{message}</p>
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>{actions}</div>
        {reference ? (
          <p style={{ margin: "16px 0 0", color: "var(--text-3, var(--text-2))", fontSize: 12 }}>Reference: {reference}</p>
        ) : null}
      </div>
    </div>
  );
}
