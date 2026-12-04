"use client";

// Replaces the root layout when the layout itself fails (audit M-18), so it
// renders its own <html> and <body> and uses plain styles: the app's fonts,
// theme script and providers may be what failed.
export default function GlobalError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <html lang="en">
      <body style={{ margin: 0, minHeight: "100vh", display: "grid", placeItems: "center", fontFamily: "system-ui, sans-serif", background: "#f7f7f5", color: "#1d1d1b" }}>
        <div role="alert" style={{ width: "min(560px, 92vw)", border: "1px solid #ddd", borderRadius: 16, background: "#fff", padding: "28px 24px" }}>
          <h1 style={{ margin: 0, fontSize: 28 }}>Something went wrong</h1>
          <p style={{ margin: "12px 0 20px", fontSize: 14, color: "#555" }}>
            The application could not be displayed. Try again, or reload the page.
          </p>
          <div style={{ display: "flex", gap: 10 }}>
            <button type="button" onClick={() => reset()} style={{ padding: "8px 14px", borderRadius: 8, border: "1px solid #1d1d1b", background: "#1d1d1b", color: "#fff", cursor: "pointer" }}>
              Try again
            </button>
            <button type="button" onClick={() => window.location.assign("/dashboard")} style={{ padding: "8px 14px", borderRadius: 8, border: "1px solid #ccc", background: "#fff", cursor: "pointer" }}>
              Go to Dashboard
            </button>
          </div>
          {error.digest ? <p style={{ margin: "16px 0 0", fontSize: 12, color: "#777" }}>Reference: {error.digest}</p> : null}
        </div>
      </body>
    </html>
  );
}
