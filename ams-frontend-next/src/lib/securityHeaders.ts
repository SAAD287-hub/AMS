/**
 * Response headers for every frontend route (audit M-15).
 *
 * The CSP covers framing, plugins, <base> and form targets. It does not yet
 * restrict script sources: Next.js's inline hydration scripts and the
 * pre-paint theme script in layout.tsx would need a per-request nonce, which
 * makes every page dynamically rendered. That step is left for later.
 *
 * HSTS takes effect only when the site is served over HTTPS; browsers ignore
 * it on plain HTTP. It is not extended to subdomains.
 */
export const SECURITY_HEADERS: ReadonlyArray<{ key: string; value: string }> = [
  {
    key: "Content-Security-Policy",
    value: "base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'",
  },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  // Voice input records audio, so the microphone stays available to this origin.
  { key: "Permissions-Policy", value: "camera=(), geolocation=(), payment=(), usb=(), microphone=(self)" },
  { key: "Strict-Transport-Security", value: "max-age=31536000" },
];
