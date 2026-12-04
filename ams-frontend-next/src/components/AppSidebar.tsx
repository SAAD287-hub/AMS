"use client";

import { useEffect, useMemo, useState } from "react";
import Link, { useLinkStatus } from "next/link";
import { usePathname } from "next/navigation";
import Image from "next/image";
import { useCapabilities, type CapabilityLevel } from "@/contexts/CapabilitiesContext";
import { useNotifications } from "@/contexts/NotificationsContext";
import { topLoader } from "@/components/TopLoader";

/**
 * Immediate feedback for a clicked section while it loads: the row takes the
 * active look (via CSS :has), a small spinner shows, and the top progress bar
 * runs. Without it a slow first load (dev compile, busy backend) looked like
 * the click had been ignored.
 */
function NavPending() {
  const { pending } = useLinkStatus();
  useEffect(() => {
    if (!pending) return;
    topLoader.start();
    return () => topLoader.done();
  }, [pending]);
  return <span className={"sb-pending" + (pending ? " is-pending" : "")} aria-hidden="true" />;
}

type NavItem = {
  key: string;
  label: string;
  href: string;
  icon: React.ReactNode | string;
  module?: string;
  level?: CapabilityLevel;
  /** Visible only to superusers and "System Admin" members, regardless of module capabilities. */
  adminOnly?: boolean;
};

type NavGroup = {
  group: string;
  items: NavItem[];
};

const IMPLEMENTED_ROUTES = new Set(["/dashboard", "/users", "/employees", "/roles", "/locations", "/categories", "/items", "/vendors", "/stores", "/stock-entries", "/stock-registers", "/reports", "/inspections", "/maintenance", "/depreciation", "/audit"]);

const NavIcon = ({ d, size = 18 }: { d: React.ReactNode | string; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0 }} aria-hidden="true" focusable="false">
    {typeof d === "string" ? <path d={d} /> : d}
  </svg>
);

const LockIcon = ({ size = 12 }: { size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <rect x="4" y="11" width="16" height="10" rx="2" />
    <path d="M8 11V7a4 4 0 018 0v4" />
  </svg>
);

// Double chevron pointing left; CSS mirrors it when the rail is collapsed.
const SidebarToggleIcon = ({ size = 16 }: { size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <path d="M11 17l-5-5 5-5" />
    <path d="M18 17l-5-5 5-5" />
  </svg>
);

const NAV_ITEMS: NavGroup[] = [
  {
    group: "Overview",
    items: [
      { key: "dashboard", label: "Dashboard", href: "/dashboard", icon: "M3 12l9-8 9 8M5 10v10h14V10" },
    ],
  },
  {
    group: "Inventory",
    items: [
      { key: "locations", label: "Locations", href: "/locations", module: "locations", icon: <><path d="M12 21s-7-6.5-7-12a7 7 0 1114 0c0 5.5-7 12-7 12z"/><circle cx="12" cy="9" r="2.5"/></> },
      { key: "categories", label: "Categories", href: "/categories", module: "categories", icon: <><path d="M20.5 13.5l-7 7a1.5 1.5 0 01-2.12 0L3 12.12V3h9.12l8.38 8.38a1.5 1.5 0 010 2.12z"/><circle cx="7.5" cy="7.5" r="1.2" fill="currentColor"/></> },
      { key: "items", label: "Items", href: "/items", module: "items", icon: <><path d="M21 16V8a2 2 0 00-1-1.73l-7-4a2 2 0 00-2 0l-7 4A2 2 0 003 8v8a2 2 0 001 1.73l7 4a2 2 0 002 0l7-4A2 2 0 0021 16z"/><path d="M3.3 7L12 12l8.7-5M12 22V12"/></> },
      { key: "vendors", label: "Vendors", href: "/vendors", module: "items", icon: <><path d="M3 9l1-6h16l1 6"/><path d="M4 9v11a1 1 0 001 1h14a1 1 0 001-1V9"/><path d="M9 21v-6h6v6"/></> },
      { key: "stores", label: "Stores", href: "/stores", module: "items", icon: <><path d="M4 7h16l-1 4a2 2 0 01-2 2H7a2 2 0 01-2-2L4 7z"/><path d="M4 7V5a1 1 0 011-1h14a1 1 0 011 1v2"/><path d="M6 13v7a1 1 0 001 1h10a1 1 0 001-1v-7"/><path d="M10 21v-5h4v5"/></> },
    ],
  },
  {
    group: "Operations",
    items: [
      { key: "stock-entries", label: "Stock Entries", href: "/stock-entries", module: "stock-entries", icon: <><path d="M14 3H6a2 2 0 00-2 2v14a2 2 0 002 2h12a2 2 0 002-2V9z"/><path d="M14 3v6h6M9 13h6M9 17h4"/></> },
      { key: "inspections", label: "Inspections", href: "/inspections", module: "inspections", icon: <><path d="M9 11l3 3 7-7"/><path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11"/></> },
      { key: "maintenance", label: "Maintenance", href: "/maintenance", module: "maintenance", icon: <><path d="M14.7 6.3a1 1 0 000 1.4l1.6 1.6a1 1 0 001.4 0l3.1-3.1a5 5 0 01-6.6 6.6l-6 6a2.1 2.1 0 01-3-3l6-6a5 5 0 016.6-6.6z"/><path d="M4 20l4-4"/></> },
      { key: "stock-registers", label: "Stock Registers", href: "/stock-registers", module: "stock-registers", icon: <><path d="M4 19.5A2.5 2.5 0 016.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 014 19.5v-15A2.5 2.5 0 016.5 2z"/></> },
      { key: "reports", label: "Reports", href: "/reports", module: "reports", icon: <><path d="M4 19h16"/><path d="M7 16V9M12 16V5M17 16v-4"/><path d="M5 5h14"/></> },
      { key: "depreciation", label: "Depreciation", href: "/depreciation", module: "depreciation", icon: <><path d="M4 19h16"/><path d="M7 16V8M12 16V5M17 16v-3"/><path d="M5 8l5-5 4 4 5-5"/></> },
    ],
  },
  {
    group: "Administration",
    items: [
      { key: "users", label: "User Management", href: "/users", module: "users", icon: <><circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><circle cx="17" cy="7" r="2.6"/><path d="M21 19c0-2.7-1.8-5-4.5-5"/></> },
      { key: "employees", label: "Employees", href: "/employees", module: "employees", icon: <><path d="M20 21a8 8 0 10-16 0"/><circle cx="12" cy="7" r="4"/><path d="M16 11l2 2 4-4"/></> },
      { key: "roles", label: "Roles", href: "/roles", module: "roles", icon: <><rect x="4" y="5" width="16" height="14" rx="3"/><path d="M8 9h8M8 13h5"/></> },
      { key: "audit", label: "Audit Log", href: "/audit", module: "audit", adminOnly: true, icon: <><path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/></> },
    ],
  },
];

export function AppSidebar() {
  const pathname = usePathname();
  const { can, isAdmin } = useCapabilities();
  const { getModuleCount, markModuleAlertsViewed } = useNotifications();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);

  // Close the mobile drawer whenever the route changes (user tapped a nav
  // link). Desktop state stays untouched.
  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  // ESC closes the mobile drawer.
  useEffect(() => {
    if (!mobileOpen) return;
    const handle = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileOpen(false);
    };
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  }, [mobileOpen]);

  const isActive = (href: string) => pathname === href || pathname.startsWith(href + "/");
  const activeModule = useMemo(() => {
    for (const group of NAV_ITEMS) {
      const item = group.items.find(candidate => candidate.module && isActive(candidate.href));
      if (item?.module) return item.module;
    }
    return null;
  }, [pathname]);

  useEffect(() => {
    if (activeModule) {
      markModuleAlertsViewed(activeModule);
    }
  }, [activeModule, markModuleAlertsViewed]);

  const isAllowed = (item: NavItem) => {
    if (item.adminOnly) return isAdmin;
    if (!item.module) return true;
    return can(item.module, item.level ?? "view");
  };

  const isImplemented = (item: NavItem) => IMPLEMENTED_ROUTES.has(item.href);

  return (
    <>
      {/* Mobile-only hamburger. Hidden with CSS on desktop. Rendered as a
          sibling of the sidebar so it stays visible when the sidebar is
          slid off-screen on small viewports. */}
      <button
        type="button"
        className={"sb-mobile-hamburger" + (mobileOpen ? " is-open" : "")}
        onClick={() => setMobileOpen(prev => !prev)}
        aria-label={mobileOpen ? "Close navigation menu" : "Open navigation menu"}
        aria-expanded={mobileOpen}
        aria-controls="app-sidebar"
      >
        <svg width={20} height={20} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" aria-hidden="true">
          {mobileOpen
            ? <path d="M6 6l12 12M6 18L18 6" />
            : <>
                <path d="M4 7h16" />
                <path d="M4 12h16" />
                <path d="M4 17h16" />
              </>}
        </svg>
      </button>
      {mobileOpen ? (
        <div
          className="sb-mobile-backdrop"
          onClick={() => setMobileOpen(false)}
          aria-hidden="true"
        />
      ) : null}
      <aside
        id="app-sidebar"
        className={
          "sidebar" +
          (collapsed ? " collapsed" : "") +
          (mobileOpen ? " is-mobile-open" : "")
        }
      >
      {/* Brand */}
      <div className="sb-brand">
        <div className="sb-brand-mark">
          <Image src="/ned_seal.webp" alt="NED" width={28} height={28} style={{ width: "100%", height: "100%", objectFit: "contain", padding: 3 }} />
        </div>
        {!collapsed && (
          <div className="sb-brand-copy">
            <div className="sb-brand-title">NEDUET AMS</div>
            <div className="sb-brand-sub">Asset Management</div>
          </div>
        )}
        <button
          type="button"
          className="sb-brand-toggle"
          onClick={() => setCollapsed(!collapsed)}
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!collapsed}
          aria-controls="app-sidebar"
        >
          <SidebarToggleIcon size={16} />
        </button>
      </div>

      {/* Nav */}
      <nav className="sb-nav">
        {NAV_ITEMS.map(group => (
          <div key={group.group} className="sb-group">
            {!collapsed && <div className="sb-group-label">{group.group}</div>}
            {group.items.map(item => {
              const allowed = isAllowed(item);
              const implemented = isImplemented(item);
              const locked = !allowed || !implemented;
              const reason = !implemented
                ? "Coming soon"
                : !allowed
                  ? item.adminOnly ? "Admins only" : "You don't have access to this section"
                  : undefined;
              const className =
                "sb-item" +
                (isActive(item.href) && !locked ? " active" : "") +
                (locked ? " locked" : "");
              const alertCount = !locked && item.module ? getModuleCount(item.module) : 0;
              const badge = alertCount > 99 ? "99+" : String(alertCount);

              if (locked) {
                return (
                  <span
                    key={item.key}
                    className={className}
                    aria-disabled="true"
                    title={reason}
                  >
                    <span className="sb-rail" />
                    <span className="sb-icon">
                      <NavIcon d={item.icon} size={16} />
                    </span>
                    {!collapsed && (
                      <>
                        <span className="sb-label">{item.label}</span>
                        <span className="sb-lock" aria-hidden="true">
                          <LockIcon size={12} />
                        </span>
                      </>
                    )}
                  </span>
                );
              }

              const active = isActive(item.href);
              // Collapsed rows are icon-only, so they carry their name (and
              // alert count) for hover tooltips and screen readers.
              const collapsedName = alertCount > 0
                ? `${item.label}, ${badge} alert${alertCount === 1 ? "" : "s"}`
                : item.label;

              return (
                <Link
                  key={item.key}
                  href={item.href}
                  className={className}
                  aria-current={active ? "page" : undefined}
                  title={collapsed ? collapsedName : undefined}
                  aria-label={collapsed ? collapsedName : undefined}
                >
                  <span className="sb-rail" />
                  <span className="sb-icon">
                    <NavIcon d={item.icon} size={16} />
                    {collapsed && alertCount > 0 ? <span className="sb-icon-badge" aria-hidden="true">{badge}</span> : null}
                  </span>
                  {!collapsed && <span className="sb-label">{item.label}</span>}
                  {!collapsed && alertCount > 0 ? (
                    <span className="sb-badge">
                      {badge}
                      <span className="sr-only"> alert{alertCount === 1 ? "" : "s"}</span>
                    </span>
                  ) : null}
                  <NavPending />
                </Link>
              );
            })}
          </div>
        ))}
      </nav>

      {/* Footer: version */}
      {!collapsed && (
        <div className="sb-footer">
          <div className="sb-ver">
            <span className="sb-ver-dot" aria-hidden="true" />
            AMS v4.1.0
          </div>
        </div>
      )}
      </aside>
    </>
  );
}
