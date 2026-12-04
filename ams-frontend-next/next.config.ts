import path from "node:path";
import type { NextConfig } from "next";
import { SECURITY_HEADERS } from "./src/lib/securityHeaders";

const nextConfig: NextConfig = {
  reactCompiler: true,
  turbopack: {
    root: path.resolve(__dirname),
  },
  // Hide the Next.js server banner (tiny security + response-header saving).
  poweredByHeader: false,
  // Gzip responses so large JSON list payloads and the single large
  // globals.css shed most of their wire size.
  compress: true,
  // Rewrites barrel imports (e.g. `import { X } from "lucide-react"`) at
  // build time so only the icons/components actually used ship in the
  // chunk. Zero runtime cost, measurable JS savings on every page that
  // touches lucide-react or Radix.
  experimental: {
    optimizePackageImports: [
      "lucide-react",
      "@radix-ui/react-slot",
      "@radix-ui/react-switch",
      "@radix-ui/react-tabs",
    ],
  },
  // Negotiate modern image formats for every next/image we migrate to.
  images: {
    formats: ["image/avif", "image/webp"],
  },
  // Clickjacking, MIME sniffing, referrer and browser-feature headers on
  // every route (audit M-15).
  async headers() {
    return [{ source: "/:path*", headers: [...SECURITY_HEADERS] }];
  },
};

export default nextConfig;
