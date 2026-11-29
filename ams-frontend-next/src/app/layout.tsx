import type { Metadata, Viewport } from "next";
import { Suspense } from "react";
import { Inter, Instrument_Serif, JetBrains_Mono } from "next/font/google";
// @openuidev/react-ui/components.css is imported by the dashboard layout, not
// here: only the assistant/Copilot surfaces consume its tokens, and at ~360 KB
// it was the single largest asset on /login, which renders none of them.
import "./globals.css";
import { AuthProvider } from "@/contexts/AuthContext";
import { TopLoader } from "@/components/TopLoader";

// Self-hosted via next/font to remove the duplicate <link>+@import font load
// and the render-blocking round-trip to fonts.googleapis.com.
const inter = Inter({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  display: "swap",
  variable: "--font-inter",
});
const instrumentSerif = Instrument_Serif({
  subsets: ["latin"],
  weight: ["400"],
  style: ["normal", "italic"],
  display: "swap",
  variable: "--font-instrument-serif",
});
const jetBrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  display: "swap",
  variable: "--font-jetbrains-mono",
});

export const metadata: Metadata = {
  title: {
    default: "NEDUET AMS",
    template: "%s · NEDUET AMS",
  },
  description: "NEDUET Asset Management System: track inventory, locations, employees, maintenance, and depreciation across the university.",
  applicationName: "NEDUET AMS",
  keywords: ["NEDUET", "AMS", "Asset Management", "Inventory", "NED University"],
  authors: [{ name: "NED University of Engineering & Technology" }],
  creator: "NED University of Engineering & Technology",
  publisher: "NED University of Engineering & Technology",
  robots: {
    index: false,
    follow: false,
    nocache: true,
    googleBot: { index: false, follow: false },
  },
  icons: {
    icon: "/ned_seal.webp",
    apple: "/ned_seal.webp",
    shortcut: "/ned_seal.webp",
  },
  openGraph: {
    title: "NEDUET AMS",
    description: "Asset Management System for NED University of Engineering & Technology.",
    siteName: "NEDUET AMS",
    type: "website",
    locale: "en_PK",
    images: [{ url: "/ned_seal.webp", width: 512, height: 512, alt: "NED University" }],
  },
  twitter: {
    card: "summary",
    title: "NEDUET AMS",
    description: "Asset Management System for NED University of Engineering & Technology.",
    images: ["/ned_seal.webp"],
  },
  formatDetection: { email: false, address: false, telephone: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 5,
  // Extend layout under the iOS gesture bar / Android notch so the Topbar
  // and bottom chrome stop being partially hidden by the status bar.
  viewportFit: "cover",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#7c3aed" },
    { media: "(prefers-color-scheme: dark)", color: "#0F0A1A" },
  ],
  colorScheme: "light dark",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    // suppressHydrationWarning belongs on <html>, not only on <body>: the
    // pre-paint script below sets data-theme and style.colorScheme on
    // document.documentElement, so the client's <html> always carries
    // attributes the server never rendered. Without this React reports a
    // root-level mismatch it declines to patch up on every single load.
    <html
      lang="en"
      className={`${inter.variable} ${instrumentSerif.variable} ${jetBrainsMono.variable}`}
      suppressHydrationWarning
    >
      <head>
        {/* Apply theme before paint to avoid flash-of-wrong-theme */}
        <script
          dangerouslySetInnerHTML={{
            __html: `(function(){try{var t=localStorage.getItem('ams.theme');if(!t){t=window.matchMedia&&window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';}document.documentElement.setAttribute('data-theme',t);document.documentElement.style.colorScheme=t;}catch(e){}})();`,
          }}
        />
      </head>
      <body suppressHydrationWarning>
        <Suspense fallback={null}><TopLoader /></Suspense>
        <AuthProvider>{children}</AuthProvider>
      </body>
    </html>
  );
}
