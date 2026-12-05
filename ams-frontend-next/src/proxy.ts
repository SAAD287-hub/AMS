import { createHash } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { PROTECTED_ADMIN_ROUTES, SIGNED_IN_ROUTES, hasPermission } from "@/lib/adminPermissions";

// Server side, so the private backend address is preferred when set (audit L-18).
const API_BASE = process.env.AMS_BACKEND_URL ?? process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type MeResponse = {
  is_superuser?: boolean;
  permissions?: string[];
};

type CachedMe = { me: MeResponse; expiresAt: number };

// The proxy runs before every navigation to a protected section. Asking the
// backend "who is this?" each time put a full Django round trip in front of
// every sidebar click, and when the backend was busy the click simply hung.
// The answer is cached per access token for a short while, and the lookup is
// bounded by a timeout. This is a convenience gate only: the backend still
// authorises every API request on its own, and pages check capabilities
// client-side, so a stale or skipped check cannot expose data.
const ME_CACHE_TTL_MS = 60_000;
const ME_CACHE_MAX = 500;
const ME_TIMEOUT_MS = 2_500;
const meCache = new Map<string, CachedMe>();

function cacheKey(request: NextRequest) {
  const token = request.cookies.get("ams_access")?.value;
  if (!token) return null;
  // Keep a digest, not the token itself.
  return createHash("sha256").update(token).digest("base64url");
}

function readCache(key: string | null) {
  if (!key) return null;
  const hit = meCache.get(key);
  if (!hit) return null;
  if (hit.expiresAt <= Date.now()) {
    meCache.delete(key);
    return null;
  }
  return hit.me;
}

function writeCache(key: string | null, me: MeResponse) {
  if (!key) return;
  if (meCache.size >= ME_CACHE_MAX) {
    // Drop the oldest entry (Map keeps insertion order).
    const oldest = meCache.keys().next().value;
    if (oldest !== undefined) meCache.delete(oldest);
  }
  meCache.set(key, { me, expiresAt: Date.now() + ME_CACHE_TTL_MS });
}

function requiredPermissionForPath(pathname: string) {
  const match = Object.entries(PROTECTED_ADMIN_ROUTES).find(([routePrefix]) => pathname === routePrefix || pathname.startsWith(`${routePrefix}/`));
  return match?.[1];
}

function isSignedInRoute(pathname: string) {
  return SIGNED_IN_ROUTES.some(prefix => pathname === prefix || pathname.startsWith(`${prefix}/`));
}

function decide(request: NextRequest, me: MeResponse, requiredPermission: string) {
  const isAllowed = Boolean(me.is_superuser) || hasPermission(me.permissions, requiredPermission);
  return isAllowed ? NextResponse.next() : NextResponse.redirect(new URL("/403", request.url));
}

export async function proxy(request: NextRequest) {
  const requiredPermission = requiredPermissionForPath(request.nextUrl.pathname);
  const signedInOnly = !requiredPermission && isSignedInRoute(request.nextUrl.pathname);
  if (!requiredPermission && !signedInOnly) return NextResponse.next();

  const cookie = request.headers.get("cookie") ?? "";
  const hasAccessCookie = cookie.includes("ams_access=") || cookie.includes("ams_refresh=");
  if (!hasAccessCookie) {
    return NextResponse.redirect(new URL("/login", request.url));
  }
  if (!requiredPermission) return NextResponse.next();

  const key = cacheKey(request);
  const cached = readCache(key);
  if (cached) return decide(request, cached, requiredPermission);

  try {
    const meResponse = await fetch(`${API_BASE}/auth/users/me/`, {
      method: "GET",
      headers: {
        cookie,
      },
      cache: "no-store",
      signal: AbortSignal.timeout(ME_TIMEOUT_MS),
    });

    if (meResponse.status === 401) {
      // The client API layer rotates a valid refresh token before retrying.
      // Backend permissions still authorize every request.
      if (request.cookies.has('ams_refresh')) return NextResponse.next();
      return NextResponse.redirect(new URL("/login", request.url));
    }

    if (!meResponse.ok) {
      return NextResponse.next();
    }

    const me = (await meResponse.json()) as MeResponse;
    writeCache(key, me);
    return decide(request, me, requiredPermission);
  } catch {
    // Backend slow or down: do not hold the navigation hostage. The page and
    // the API still enforce access.
    return NextResponse.next();
  }
}

export const config = {
  matcher: [
    "/users/:path*", "/roles/:path*", "/locations/:path*", "/categories/:path*", "/items/:path*",
    "/stock-entries/:path*", "/employees/:path*", "/stock-registers/:path*", "/reports/:path*",
    "/inspections/:path*", "/maintenance/:path*",
    "/depreciation/:path*", "/stores/:path*", "/digital-registers/:path*",
    "/dashboard/:path*", "/notifications/:path*", "/vendors/:path*", "/audit/:path*",
  ],
};
