"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ArrowUpRight,
  BarChart3,
  Bell,
  Boxes,
  CheckCircle2,
  ClipboardCheck,
  FileText,
  LineChart,
  Lock,
  MapPin,
  Package,
  RefreshCw,
  ShieldCheck,
  Truck,
  Wrench,
} from "lucide-react";
import { Topbar } from "@/components/Topbar";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/contexts/AuthContext";
import { useCapabilities, type CapabilityLevel } from "@/contexts/CapabilitiesContext";
import { useNotifications } from "@/contexts/NotificationsContext";
import { apiFetch, type Page } from "@/lib/api";
import { formatStockEntryKind, type StockEntryKindInput } from "@/lib/stockEntryLabels";
import styles from "./dashboard.module.css";

type ApiList<T> = Page<T> | T[];
type Tone = "blue" | "green" | "amber" | "red" | "violet" | "neutral";

/** `/api/inventory/distribution/summary/`: totals over every visible stock row. */
interface StockSummary {
  total: number;
  available: number;
  allocated: number;
  in_transit: number;
  records: number;
  low_stock_records: number;
}

interface StockEntryItem {
  item_name?: string | null;
  quantity?: number | string | null;
}

interface StockEntryRecord {
  id: number;
  entry_number?: string | null;
  entry_type?: string | null;
  status?: string | null;
  from_location_name?: string | null;
  to_location_name?: string | null;
  issued_to_name?: string | null;
  created_by_name?: string | null;
  acknowledged_by_name?: string | null;
  created_at?: string | null;
  entry_date?: string | null;
  items?: StockEntryItem[];
}

interface InspectionRecord {
  id: number;
  contract_no?: string | null;
  department_name?: string | null;
  stage?: string | null;
  status?: string | null;
  initiated_by_name?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

interface MaintenanceWorkOrderRecord {
  id: number;
  work_order_number?: string | null;
  title?: string | null;
  status?: string | null;
  priority?: string | null;
  location_name?: string | null;
  assigned_to_name?: string | null;
  due_date?: string | null;
  updated_at?: string | null;
  created_at?: string | null;
}

interface DepreciationAssetRecord {
  id: number;
  asset_number?: string | null;
  item_name?: string | null;
  status?: string | null;
  closing_value?: string | number | null;
}

/** One month of a module summary's `activity`; `month` is "YYYY-MM". */
interface MonthCount {
  month: string;
  count: number;
}

/**
 * `/stock-entries/summary/`, `/inspections/summary/`,
 * `/maintenance/work-orders/summary/`: counts computed in SQL over the
 * caller's whole scope. The lists below only feed the "recent" rows; counting
 * them capped every number at the page size (audit H-12).
 */
interface StockEntrySummary {
  total: number;
  pending_acknowledgements: number;
  activity: MonthCount[];
}

interface InspectionSummary {
  total: number;
  waiting: number;
  activity: MonthCount[];
}

interface MaintenanceSummary {
  total: number;
  overdue: number;
  activity: MonthCount[];
}

interface DashboardData {
  stock: StockSummary | null;
  stockEntries: StockEntryRecord[];
  inspections: InspectionRecord[];
  maintenance: MaintenanceWorkOrderRecord[];
  depreciationAssets: DepreciationAssetRecord[];
  stockEntrySummary: StockEntrySummary | null;
  inspectionSummary: InspectionSummary | null;
  maintenanceSummary: MaintenanceSummary | null;
}

interface MetricCard {
  label: string;
  value: string;
  tone: Tone;
  icon: React.ComponentType<{ "aria-hidden"?: boolean }>;
  trend?: string;
  /** Where the number comes from; shown as the tile's tooltip. */
  scope: string;
  /** The page that lists what the number counts. */
  href: string;
}

interface AttentionItem {
  title: string;
  meta: string;
  count: number;
  tone: "critical" | "warning" | "info" | "clear";
  href: string;
  module: string;
}

/** Empty queues read as calm; only queues with work in them raise a tone. */
function queueTone(count: number, criticalAbove: number): AttentionItem["tone"] {
  if (count <= 0) return "clear";
  return count > criticalAbove ? "critical" : "warning";
}

interface ActivityRow {
  kind: string;
  subject: string;
  location: string;
  actor: string;
  time: string;
  tone: Tone;
  href: string;
}

const MODULES: Array<{
  key: string;
  label: string;
  href: string;
  icon: React.ComponentType<{ "aria-hidden"?: boolean }>;
}> = [
  { key: "items", label: "Items", href: "/items", icon: Package },
  { key: "locations", label: "Locations", href: "/locations", icon: MapPin },
  { key: "stock-entries", label: "Stock Entries", href: "/stock-entries", icon: FileText },
  { key: "reports", label: "Reports", href: "/reports", icon: BarChart3 },
  { key: "inspections", label: "Inspections", href: "/inspections", icon: ClipboardCheck },
  { key: "maintenance", label: "Maintenance", href: "/maintenance", icon: Wrench },
  { key: "depreciation", label: "Depreciation", href: "/depreciation", icon: LineChart },
];

const EMPTY_DATA: DashboardData = {
  stock: null,
  stockEntries: [],
  inspections: [],
  maintenance: [],
  depreciationAssets: [],
  stockEntrySummary: null,
  inspectionSummary: null,
  maintenanceSummary: null,
};

// Simple module-scope cache so navigating away and back to /dashboard
// does not re-issue the five heavy list requests. A navigation from
// /items → /dashboard within the cache window should feel instant and
// save ~1-2s of wall-clock plus the CPU of re-rendering 5 charts.
const DASHBOARD_CACHE_TTL_MS = 60_000;
let dashboardCache: { data: DashboardData; at: number; accessKey: string } | null = null;

function normalizeList<T>(data: ApiList<T>) {
  return Array.isArray(data) ? data : data.results;
}

async function safeGet<T>(path: string) {
  try {
    return await apiFetch<T>(path);
  } catch {
    return null;
  }
}

async function safeList<T>(path: string) {
  try {
    return normalizeList(await apiFetch<ApiList<T>>(path));
  } catch {
    return [] as T[];
  }
}

function n(value: number | string | null | undefined) {
  const parsed = typeof value === "number" ? value : Number(value ?? 0);
  return Number.isFinite(parsed) ? parsed : 0;
}

function fmtNumber(value: number) {
  return new Intl.NumberFormat("en-PK", { maximumFractionDigits: 0 }).format(Math.max(0, Math.round(value)));
}

function fmtDateTime(value: string | null | undefined) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-GB", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function statusText(value: string | null | undefined) {
  return (value ?? "Unknown").replace(/_/g, " ").replace(/\b\w/g, letter => letter.toUpperCase());
}

function includesStatus(value: string | null | undefined, terms: string[]) {
  const normalized = (value ?? "").toLowerCase();
  return terms.some(term => normalized.includes(term));
}

function firstItemName(entry: StockEntryRecord) {
  const first = entry.items?.[0]?.item_name;
  if (!first) return entry.entry_type ? formatStockEntryKind(entry as StockEntryKindInput) : "Stock movement";
  const extra = (entry.items?.length ?? 0) > 1 ? ` +${(entry.items?.length ?? 1) - 1}` : "";
  return `${first}${extra}`;
}

interface ActivityMonth {
  month: string;
  stock: number;
  inspections: number;
  maintenance: number;
  notifications: number;
}

function monthKey(date: Date) {
  return `${date.getFullYear()}-${String(date.getMonth()).padStart(2, "0")}`;
}

function monthLabel(date: Date) {
  return date.toLocaleString("en-GB", { month: "short", year: "2-digit" });
}

function recentMonths(reference = new Date(), count = 6) {
  return Array.from({ length: count }, (_, index) => {
    const date = new Date(reference.getFullYear(), reference.getMonth() - (count - 1 - index), 1);
    return { key: monthKey(date), label: monthLabel(date) };
  });
}

function addSummaryMonths(months: Map<string, ActivityMonth>, rows: MonthCount[] | undefined, field: keyof Omit<ActivityMonth, "month">) {
  rows?.forEach(({ month, count }) => {
    const [year, monthNumber] = month.split("-").map(Number);
    if (!year || !monthNumber) return;
    const row = months.get(monthKey(new Date(year, monthNumber - 1, 1)));
    if (row) row[field] += count;
  });
}

function browserTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    return "";
  }
}

function addMonthCount(months: Map<string, ActivityMonth>, value: string | null | undefined, field: keyof Omit<ActivityMonth, "month">) {
  if (!value) return;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return;
  const row = months.get(monthKey(date));
  if (!row) return;
  row[field] += 1;
}

function maxActivityTotal(rows: ActivityMonth[]) {
  return Math.max(1, ...rows.map(row => row.stock + row.inspections + row.maintenance + row.notifications));
}

function getCapabilityLabel(level: CapabilityLevel | null | undefined) {
  if (!level) return "Locked";
  if (level === "full") return "Full";
  if (level === "manage") return "Manage";
  return "View";
}

function capabilityTone(level: CapabilityLevel | null | undefined) {
  if (level === "full" || level === "manage") return "green";
  if (level === "view") return "violet";
  return "neutral";
}

function DonutChart({ total, available, allocated, transit }: { total: number; available: number; allocated: number; transit: number }) {
  // Segments share the ring by units. Low stock is a count of rows, not
  // units, so it is listed beside the ring instead of drawn on it.
  const ringTotal = Math.max(available + allocated + transit, 1);
  const segments = [
    // Flat token colours. These were hardcoded hex pairs that survived any
    // palette change — #8b5cf6 in particular left stranded purple on the chart.
    { value: available, startColor: "var(--success)", endColor: "var(--success)", label: "Available", gid: "donut-gradient-available" },
    { value: allocated, startColor: "var(--cat-1)", endColor: "var(--cat-1)", label: "Allocated", gid: "donut-gradient-allocated" },
    { value: transit, startColor: "var(--warn)", endColor: "var(--warn)", label: "In transit", gid: "donut-gradient-transit" },
  ];
  let offset = 25;

  return (
    <div className={styles.donutWrap}>
      <svg viewBox="0 0 44 44" className={styles.donut} role="img" aria-label="Stock status donut chart">
        <defs>
          {segments.map(s => (
            <linearGradient key={s.gid} id={s.gid} x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stopColor={s.startColor} />
              <stop offset="100%" stopColor={s.endColor} />
            </linearGradient>
          ))}
          <filter id="donut-shadow" x="-20%" y="-20%" width="140%" height="140%">
            <feGaussianBlur in="SourceAlpha" stdDeviation="0.5" />
            <feOffset dx="0" dy="0.3" result="offsetblur" />
            <feComponentTransfer><feFuncA type="linear" slope="0.3" /></feComponentTransfer>
            <feMerge><feMergeNode /><feMergeNode in="SourceGraphic" /></feMerge>
          </filter>
        </defs>
        <circle cx="22" cy="22" r="15.915" fill="transparent" stroke="var(--surface-2)" strokeWidth="4.2" />
        {segments.map(segment => {
          const dash = (segment.value / ringTotal) * 100;
          if (segment.value <= 0 || dash <= 0.5) {
            // Skip tiny/zero segments to avoid stray round-cap dots.
            offset -= dash;
            return null;
          }
          const circle = (
            <circle
              key={segment.label}
              cx="22"
              cy="22"
              r="15.915"
              fill="transparent"
              stroke={`url(#${segment.gid})`}
              strokeWidth="4.2"
              strokeLinecap="butt"
              strokeDasharray={`${dash} ${100 - dash}`}
              strokeDashoffset={offset}
              filter="url(#donut-shadow)"
            />
          );
          offset -= dash;
          return circle;
        })}
      </svg>
      <div className={styles.donutCenter}>
        <strong>{fmtNumber(total)}</strong>
        <span>Total units</span>
      </div>
    </div>
  );
}

function ActivityChart({ rows }: { rows: ActivityMonth[] }) {
  const max = maxActivityTotal(rows);

  return (
    <div className={styles.healthChart} aria-label="Accessible activity by month">
      <div className={styles.chartGrid} aria-hidden="true">
        <span />
        <span />
        <span />
      </div>
      {rows.map(row => {
        const total = row.stock + row.inspections + row.maintenance + row.notifications;
        // Empty months get a short stub so the axis still reads as a series.
        const height = total === 0 ? 8 : Math.max(16, Math.round((total / max) * 112));
        const tooltip = `${row.month} - Stock: ${row.stock}, Inspections: ${row.inspections}, Maintenance: ${row.maintenance}, Notifications: ${row.notifications}`;
        return (
          <div key={row.month} className={styles.healthColumn} title={tooltip}>
            <div className={styles.healthTotal}>{fmtNumber(total)}</div>
            <div className={styles.healthStack} style={{ height }}>
              {row.notifications > 0 ? <span className={styles.healthUnknown} style={{ flexGrow: row.notifications }} /> : null}
              {row.maintenance > 0 ? <span className={styles.healthCritical} style={{ flexGrow: row.maintenance }} /> : null}
              {row.inspections > 0 ? <span className={styles.healthFair} style={{ flexGrow: row.inspections }} /> : null}
              {row.stock > 0 ? <span className={styles.healthGood} style={{ flexGrow: row.stock }} /> : null}
            </div>
            <div className={styles.healthMonth}>{row.month}</div>
          </div>
        );
      })}
    </div>
  );
}

function MetricCardView({ metric }: { metric: MetricCard }) {
  const Icon = metric.icon;

  return (
    <Link
      href={metric.href}
      className={styles.metricCard}
      data-tone={metric.tone}
      title={metric.scope}
      aria-label={`${metric.label}: ${metric.value}${metric.trend ? `, ${metric.trend}` : ""}`}
    >
      <span className={styles.metricIcon}>
        <Icon aria-hidden />
      </span>
      <span className={styles.metricBody}>
        <span className={styles.metricLabel}>{metric.label}</span>
        <span className={styles.metricValueRow}>
          <span className={styles.metricValue}>{metric.value}</span>
          {metric.trend ? (
            <span className={styles.metricTrend}>
              <span className={styles.metricTrendDot} aria-hidden="true" />
              {metric.trend}
            </span>
          ) : null}
        </span>
      </span>
      <ArrowUpRight className={styles.metricArrow} aria-hidden />
    </Link>
  );
}

function getTimeGreeting(): string {
  const h = new Date().getHours();
  if (h < 12) return "Good morning";
  if (h < 17) return "Good afternoon";
  return "Good evening";
}

export default function DashboardPage() {
  const { user } = useAuth();
  const { modules, can, isSuperuser, isLoading: capabilitiesLoading } = useCapabilities();
  const { summary, alerts, feed, isSummaryLoading, refreshSummary } = useNotifications();
  const [now, setNow] = useState<Date>(() => new Date());
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 60000);
    return () => clearInterval(t);
  }, []);
  const [data, setData] = useState<DashboardData>(EMPTY_DATA);
  const [isLoading, setIsLoading] = useState(true);

  const access = useMemo(() => ({
    stock: can("items", "view") || can("stock-entries", "view") || can("reports", "view"),
    stockEntries: can("stock-entries", "view"),
    inspections: can("inspections", "view"),
    maintenance: can("maintenance", "view"),
    depreciation: can("depreciation", "view"),
  }), [can]);

  useEffect(() => {
    if (capabilitiesLoading) return;

    // Cache key encodes which permissions the user has, so a role change
    // mid-session doesn't surface the previous role's cached data.
    // Keyed by user as well, so a later sign-in on the same tab never sees this user's figures (audit M-14).
    const accessKey = `${user?.id ?? "anon"}:${access.stock ? 1 : 0}-${access.stockEntries ? 1 : 0}-${access.inspections ? 1 : 0}-${access.maintenance ? 1 : 0}-${access.depreciation ? 1 : 0}`;

    if (
      dashboardCache
      && dashboardCache.accessKey === accessKey
      && Date.now() - dashboardCache.at < DASHBOARD_CACHE_TTL_MS
    ) {
      setData(dashboardCache.data);
      setIsLoading(false);
      return;
    }

    let cancelled = false;
    async function load() {
      setIsLoading(true);
      const tz = browserTimeZone();
      const tzQuery = tz ? `?tz=${encodeURIComponent(tz)}` : "";
      const [
        stock,
        stockEntries,
        inspections,
        maintenance,
        depreciationAssets,
        stockEntrySummary,
        inspectionSummary,
        maintenanceSummary,
      ] = await Promise.all([
        access.stock ? safeGet<StockSummary>("/api/inventory/distribution/summary/") : Promise.resolve(null),
        access.stockEntries ? safeList<StockEntryRecord>("/api/inventory/stock-entries/?page_size=10") : Promise.resolve([]),
        access.inspections ? safeList<InspectionRecord>("/api/inventory/inspections/?page_size=10") : Promise.resolve([]),
        access.maintenance ? safeList<MaintenanceWorkOrderRecord>("/api/inventory/maintenance/work-orders/?page_size=10") : Promise.resolve([]),
        access.depreciation ? safeList<DepreciationAssetRecord>("/api/inventory/depreciation/assets/?page_size=200") : Promise.resolve([]),
        access.stockEntries ? safeGet<StockEntrySummary>(`/api/inventory/stock-entries/summary/${tzQuery}`) : Promise.resolve(null),
        access.inspections ? safeGet<InspectionSummary>(`/api/inventory/inspections/summary/${tzQuery}`) : Promise.resolve(null),
        access.maintenance ? safeGet<MaintenanceSummary>(`/api/inventory/maintenance/work-orders/summary/${tzQuery}`) : Promise.resolve(null),
      ]);
      if (!cancelled) {
        const nextData = {
          stock,
          stockEntries,
          inspections,
          maintenance,
          depreciationAssets,
          stockEntrySummary,
          inspectionSummary,
          maintenanceSummary,
        };
        dashboardCache = { data: nextData, at: Date.now(), accessKey };
        setData(nextData);
        setIsLoading(false);
      }
    }

    void load();
    return () => {
      cancelled = true;
    };
  }, [access.depreciation, access.inspections, access.maintenance, access.stock, access.stockEntries, capabilitiesLoading, user?.id]);

  const totals = useMemo(() => {
    const stockTotal = n(data.stock?.total);
    const available = n(data.stock?.available);
    const allocated = n(data.stock?.allocated);
    const transit = n(data.stock?.in_transit);
    const lowStock = n(data.stock?.low_stock_records);
    // Counted by the backend over the whole scope (see the summary types).
    const pendingAcknowledgements = n(data.stockEntrySummary?.pending_acknowledgements);
    // Every stage between initiation and completion is waiting on someone.
    const inspectionWaiting = n(data.inspectionSummary?.waiting);
    const maintenanceOverdue = n(data.maintenanceSummary?.overdue);

    return {
      stockTotal,
      available,
      allocated,
      transit,
      lowStock,
      pendingAcknowledgements,
      inspectionWaiting,
      maintenanceOverdue,
      openAlerts: summary.open_alerts ?? 0,
      unread: summary.unread_notifications ?? 0,
    };
  }, [data, summary.open_alerts, summary.unread_notifications]);

  const accessibleModuleCount = MODULES.filter(module => can(module.key)).length;
  const scopeLabel = isSuperuser ? "University scope" : accessibleModuleCount > 3 ? "Multi-module scope" : "Limited scope";
  const activityMonths = useMemo(() => {
    const rows = recentMonths();
    const byKey = new Map(rows.map(row => [row.key, {
      month: row.label,
      stock: 0,
      inspections: 0,
      maintenance: 0,
      notifications: 0,
    } satisfies ActivityMonth]));

    addSummaryMonths(byKey, data.stockEntrySummary?.activity, "stock");
    addSummaryMonths(byKey, data.inspectionSummary?.activity, "inspections");
    addSummaryMonths(byKey, data.maintenanceSummary?.activity, "maintenance");
    feed.forEach(item => addMonthCount(byKey, item.created_at, "notifications"));

    return rows.map(row => byKey.get(row.key)).filter((row): row is ActivityMonth => Boolean(row));
  }, [data.inspectionSummary, data.maintenanceSummary, data.stockEntrySummary, feed]);

  const metrics: MetricCard[] = useMemo(() => {
    // Assets are listed on Items; without that module, the next page that
    // still shows stock (access.stock also covers these two).
    const assetsHref = can("items", "view") ? "/items" : can("reports", "view") ? "/reports" : "/stock-entries";
    // Stock goes in transit when a transfer is issued and stays there until
    // the receiving store acknowledges it, so both counts live in that list.
    const awaitingAckHref = "/stock-entries?status=PENDING_ACK";
    const queueHref = access.inspections ? "/inspections" : access.maintenance ? "/maintenance" : "/notifications";
    // A failed stock request must not read as "0 assets".
    const stockFailed = !isLoading && data.stock === null;
    const stockValue = (value: number) => (stockFailed ? "—" : fmtNumber(value));
    const base: MetricCard[] = [
      {
        label: access.stock ? "Total university assets" : "Accessible modules",
        value: access.stock ? stockValue(totals.stockTotal) : fmtNumber(accessibleModuleCount),
        tone: "violet",
        icon: Boxes,
        scope: scopeLabel,
        href: access.stock ? assetsHref : "#access-map",
      },
      {
        label: access.stock ? "In transit" : "Unread updates",
        value: access.stock ? stockValue(totals.transit) : fmtNumber(totals.unread),
        tone: "blue",
        icon: Truck,
        trend: access.stock && totals.transit > 0 ? "active" : undefined,
        scope: access.stock ? "Live stock" : "Inbox",
        href: access.stock && access.stockEntries ? awaitingAckHref : "/notifications",
      },
      {
        label: "Open alerts",
        value: fmtNumber(totals.openAlerts),
        tone: totals.openAlerts > 0 ? "amber" : "green",
        icon: Bell,
        trend: totals.openAlerts > 0 ? "review" : "clear",
        scope: "Your scope",
        href: "/notifications",
      },
      {
        label: access.stockEntries ? "Pending acknowledgements" : "Actionable queues",
        value: access.stockEntries ? fmtNumber(totals.pendingAcknowledgements) : fmtNumber(totals.inspectionWaiting + totals.maintenanceOverdue),
        tone: (access.stockEntries ? totals.pendingAcknowledgements : totals.inspectionWaiting + totals.maintenanceOverdue) > 0 ? "red" : "green",
        icon: ClipboardCheck,
        trend: access.stockEntries ? (totals.pendingAcknowledgements > 0 ? "waiting" : "clear") : undefined,
        scope: access.stockEntries ? getCapabilityLabel(modules["stock-entries"]) : scopeLabel,
        href: access.stockEntries ? awaitingAckHref : queueHref,
      },
    ];
    return base;
  }, [access.inspections, access.maintenance, access.stock, access.stockEntries, accessibleModuleCount, can, data.stock, isLoading, modules, scopeLabel, totals]);

  const attentionItems: AttentionItem[] = useMemo(() => {
    const items: AttentionItem[] = [];
    if (access.stockEntries) {
      items.push({
        title: "Acknowledge transfer",
        meta: "Stock entries waiting for receiving action",
        count: totals.pendingAcknowledgements,
        tone: queueTone(totals.pendingAcknowledgements, 4),
        href: "/stock-entries",
        module: "Stock Entries",
      });
    }
    if (access.inspections) {
      items.push({
        title: "Inspections waiting for action",
        meta: "Certificates still moving through register stages",
        count: totals.inspectionWaiting,
        tone: queueTone(totals.inspectionWaiting, 8),
        href: "/inspections",
        module: "Inspections",
      });
    }
    if (access.stock) {
      items.push({
        title: "Low stock threshold",
        meta: "Rows below available stock threshold",
        count: totals.lowStock,
        tone: queueTone(totals.lowStock, 10),
        href: "/reports",
        module: "Inventory",
      });
    }
    if (access.maintenance) {
      items.push({
        title: "Maintenance overdue",
        meta: "Open work orders past due or high priority",
        count: totals.maintenanceOverdue,
        tone: queueTone(totals.maintenanceOverdue, 0),
        href: "/maintenance",
        module: "Maintenance",
      });
    }
    if (items.length === 0) {
      items.push({
        title: "No module queues assigned",
        meta: "Your role currently has read-only or limited access",
        count: accessibleModuleCount,
        tone: "info",
        href: "/notifications",
        module: "Access",
      });
    }
    return items.slice(0, 4);
  }, [access.inspections, access.maintenance, access.stock, access.stockEntries, accessibleModuleCount, totals]);

  const activityRows: ActivityRow[] = useMemo(() => {
    const stockRows = data.stockEntries.slice(0, 4).map<ActivityRow>(entry => ({
      kind: entry.entry_type ? formatStockEntryKind(entry as StockEntryKindInput) : "Stock entry",
      subject: `${entry.entry_number ?? `SE-${entry.id}`} - ${firstItemName(entry)}`,
      location: entry.to_location_name ?? entry.from_location_name ?? entry.issued_to_name ?? "Accessible location",
      actor: entry.acknowledged_by_name ?? entry.created_by_name ?? "System",
      time: fmtDateTime(entry.created_at ?? entry.entry_date),
      tone: includesStatus(entry.status, ["cancel", "reject"]) ? "red" : includesStatus(entry.status, ["pending", "issued"]) ? "amber" : "green",
      href: `/stock-entries/${entry.id}`,
    }));

    const inspectionRows = data.inspections.slice(0, 3).map<ActivityRow>(inspection => ({
      kind: "Inspection",
      subject: `${inspection.contract_no ?? `INSP-${inspection.id}`} - ${statusText(inspection.stage)}`,
      location: inspection.department_name ?? "Inspection department",
      actor: inspection.initiated_by_name ?? "System",
      time: fmtDateTime(inspection.updated_at ?? inspection.created_at),
      tone: includesStatus(inspection.status, ["reject", "revision"]) ? "red" : "violet",
      href: `/inspections/${inspection.id}`,
    }));

    const maintenanceRows = data.maintenance.slice(0, 2).map<ActivityRow>(order => ({
      kind: "Maintenance",
      subject: `${order.work_order_number ?? `WO-${order.id}`} - ${order.title ?? "Work order"}`,
      location: order.location_name ?? "Assigned location",
      actor: order.assigned_to_name ?? "Maintenance desk",
      time: fmtDateTime(order.updated_at ?? order.created_at ?? order.due_date),
      tone: includesStatus(order.priority, ["critical", "high"]) ? "red" : "blue",
      href: "/maintenance",
    }));

    const notificationRows = feed.slice(0, 2).map<ActivityRow>(item => ({
      kind: statusText(item.module),
      subject: item.title,
      location: item.entity_type || "Notification",
      actor: item.actor_name ?? "System",
      time: fmtDateTime(item.created_at),
      tone: item.severity === "critical" ? "red" : item.severity === "warning" ? "amber" : "blue",
      href: item.href || "/notifications",
    }));

    return [...stockRows, ...inspectionRows, ...maintenanceRows, ...notificationRows]
      .sort((a, b) => (a.time === "-" ? 1 : b.time === "-" ? -1 : 0))
      .slice(0, 6);
  }, [data.inspections, data.maintenance, data.stockEntries, feed]);

  const suggestedActions = useMemo(() => {
    const actions = [
      access.stockEntries ? {
        href: "/stock-entries",
        icon: ClipboardCheck,
        title: "Review pending acknowledgements",
        hint: `${fmtNumber(totals.pendingAcknowledgements)} entries need closure`,
        tone: "violet" as Tone,
      } : null,
      access.stock ? {
        href: "/reports",
        icon: BarChart3,
        title: "Open low stock report",
        hint: `${fmtNumber(totals.lowStock)} rows are below threshold`,
        tone: "amber" as Tone,
      } : null,
      access.inspections ? {
        href: "/inspections",
        icon: ClipboardCheck,
        title: "Continue inspection register",
        hint: `${fmtNumber(totals.inspectionWaiting)} inspections need review`,
        tone: "blue" as Tone,
      } : null,
      access.maintenance ? {
        href: "/maintenance",
        icon: Wrench,
        title: "Review maintenance queue",
        hint: `${fmtNumber(totals.maintenanceOverdue)} overdue or high priority`,
        tone: "red" as Tone,
      } : null,
    ].filter((action): action is NonNullable<typeof action> => Boolean(action));

    if (actions.length > 0) return actions.slice(0, 3);
    return [{
      href: "/notifications",
      icon: ShieldCheck,
      title: "Review your notifications",
      hint: `${fmtNumber(totals.unread)} unread updates in your inbox`,
      tone: "green" as Tone,
    }];
  }, [access.inspections, access.maintenance, access.stock, access.stockEntries, totals]);

  const isBusy = isLoading || capabilitiesLoading || isSummaryLoading;

  return (
    <div>
      <Topbar breadcrumb={["Overview", "Dashboard"]} />
      <main className="page">
        <section className={styles.hero}>
          <div className={styles.heroBg} aria-hidden="true">
            <span className={styles.heroBlob1} />
            <span className={styles.heroBlob2} />
            <span className={styles.heroGrid} />
          </div>
          <div className={styles.heroContent}>
            <div className={styles.heroLeft}>
              <div className={styles.heroEyebrow}>
                {now.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" })}
                <span className={styles.heroDot} aria-hidden="true">·</span>
                {now.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}
              </div>
              <h1 className={styles.heroTitle}>
                {getTimeGreeting()},
                <span className={styles.heroName}> {user?.first_name || user?.username || "Admin"}</span>
              </h1>
              <p className={styles.heroSub}>Here is a quick overview of the inventory, operations and alerts you own.</p>
            </div>
            <div className={styles.heroRight}>
              <span className={styles.heroScope}>
                <ShieldCheck aria-hidden />
                {scopeLabel}
              </span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => { void refreshSummary(); }}
              >
                <RefreshCw aria-hidden />
                Refresh
              </Button>
            </div>
          </div>
        </section>

        <div className={styles.dashboardStack} aria-busy={isBusy}>
          <nav className={styles.metricWrap} aria-label="Dashboard summary">
            <div className={styles.metricGrid}>
              {metrics.map(metric => <MetricCardView key={metric.label} metric={metric} />)}
            </div>
          </nav>

          <div className={styles.mainWrap}>
          <section className={styles.mainGrid}>
            <div className={`card ${styles.activityCard}`}>
              <header className="card-head">
                <h3>Accessible activity by month</h3>
              </header>
              <div className="card-body">
                <div className={styles.chartLegend}>
                  <span><i className={styles.dotGood} />Stock entries</span>
                  <span><i className={styles.dotFair} />Inspections</span>
                  <span><i className={styles.dotCritical} />Maintenance</span>
                  <span><i className={styles.dotUnknown} />Notifications</span>
                </div>
                <ActivityChart rows={activityMonths} />
              </div>
            </div>

            <div className={`card ${styles.stockCard}`}>
              <header className="card-head">
                <h3>Stock status</h3>
                <span className="head-meta">{access.stock ? "Live stock" : "Limited"}</span>
              </header>
              <div className={`card-body ${styles.stockStatusCard}`}>
                <div className={styles.stockStatusBody}>
                  <DonutChart
                    total={totals.stockTotal}
                    available={totals.available}
                    allocated={totals.allocated}
                    transit={totals.transit}
                  />
                  <div className={styles.donutLegend}>
                    <span><i className={styles.dotGood} />Available <strong>{fmtNumber(totals.available)}</strong></span>
                    <span><i className={styles.dotBlue} />Allocated <strong>{fmtNumber(totals.allocated)}</strong></span>
                    <span><i className={styles.dotFair} />In transit <strong>{fmtNumber(totals.transit)}</strong></span>
                    <span className={styles.legendRows} title="Stock rows whose available units are at or below 20% of what they hold">
                      <AlertTriangle aria-hidden />Low-stock rows <strong>{fmtNumber(totals.lowStock)}</strong>
                    </span>
                  </div>
                </div>
                {!access.stock ? (
                  <div className={styles.limitedNote}>Stock values are hidden because this role does not have inventory visibility.</div>
                ) : null}
              </div>
            </div>

            <div className={`card ${styles.attentionCard}`}>
              <header className="card-head">
                <h3>Needs attention</h3>
                <span className="head-meta">{fmtNumber(attentionItems.reduce((sum, item) => sum + item.count, 0))} open</span>
              </header>
              <div className="card-body-tight">
                <div className={styles.attentionList}>
                  {attentionItems.map(item => (
                    <Link key={item.title} href={item.href} className={styles.attentionRow}>
                      <span className={`${styles.attentionIcon} ${styles[`attention_${item.tone}`]}`}>
                        {item.tone === "critical" ? <AlertTriangle aria-hidden /> : item.tone === "warning" ? <Bell aria-hidden /> : <CheckCircle2 aria-hidden />}
                      </span>
                      <span className={styles.attentionMain}>
                        <strong>{item.title}</strong>
                        <span>{item.meta}</span>
                      </span>
                      <span className={`${styles.attentionBadge} ${styles[`attention_${item.tone}`]}`}>{fmtNumber(item.count)}</span>
                      <ArrowRight aria-hidden />
                    </Link>
                  ))}
                </div>
              </div>
            </div>
          </section>

          </div>

          <section className="card" id="access-map">
            <header className="card-head">
              <h3>Your access map</h3>
              <Link href="/roles" className={styles.inlineLink}>
                View permissions matrix
                <ArrowRight aria-hidden />
              </Link>
            </header>
            <div className="card-body-tight">
              <div className={styles.accessGrid}>
                {MODULES.map(module => {
                  const level = isSuperuser ? "full" : modules[module.key];
                  const Icon = module.icon;
                  const isLocked = !level;
                  const card = (
                    <span className={`${styles.accessCard} ${isLocked ? styles.accessLocked : ""}`}>
                      <span className={`${styles.accessIcon} ${styles[`tone_${capabilityTone(level)}`]}`}>
                        {isLocked ? <Lock aria-hidden /> : <Icon aria-hidden />}
                      </span>
                      <span>
                        <strong>{module.label}</strong>
                        <em>{getCapabilityLabel(level)}</em>
                      </span>
                    </span>
                  );

                  return isLocked ? (
                    <span key={module.key}>{card}</span>
                  ) : (
                    <Link key={module.key} href={module.href} className={styles.accessLink}>
                      {card}
                    </Link>
                  );
                })}
              </div>
            </div>
          </section>

          <section className={styles.bottomGrid}>
            <div className="table-card">
              <div className="table-card-head">
                <div className="table-card-head-left">
                  <div>
                    <strong className={styles.tableTitle}>Recent activity in your scope</strong>
                  </div>
                </div>
                <span className="table-count"><span className="mono">{activityRows.length}</span> rows</span>
              </div>
              <div className={styles.tableScroll}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Activity</th>
                      <th>Asset / Document</th>
                      <th>Location</th>
                      <th>Actor</th>
                      <th>Time</th>
                    </tr>
                  </thead>
                  <tbody>
                    {activityRows.length > 0 ? activityRows.map(row => (
                      <tr key={`${row.kind}-${row.subject}-${row.time}`}>
                        <td className="col-user">
                          <span className={`${styles.rowDot} ${styles[`tone_${row.tone}`]}`} />
                          {row.kind}
                        </td>
                        <td><Link href={row.href} className={styles.tableLink}>{row.subject}</Link></td>
                        <td>{row.location}</td>
                        <td>{row.actor}</td>
                        <td className="mono">{row.time}</td>
                      </tr>
                    )) : (
                      <tr>
                        <td colSpan={5}>
                          <div className={styles.emptyInline}>No recent records were returned for the modules this role can access.</div>
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <div className="table-card-foot">
                <Link href="/notifications" className={styles.inlineLink}>View all updates <ArrowRight aria-hidden /></Link>
              </div>
            </div>

            <aside className="card">
              <header className="card-head">
                <h3>Suggested next actions</h3>
              </header>
              <div className="card-body-tight">
                <div className={styles.actionList}>
                  {suggestedActions.map(action => {
                    const Icon = action.icon;
                    return (
                      <Link href={action.href} key={action.title} className={styles.actionRow}>
                        <span className={`${styles.actionIcon} ${styles[`tone_${action.tone}`]}`}>
                          <Icon aria-hidden />
                        </span>
                        <span>
                          <strong>{action.title}</strong>
                          <em>{action.hint}</em>
                        </span>
                        <ArrowRight aria-hidden />
                      </Link>
                    );
                  })}
                </div>
              </div>
              <footer className="card-foot">
                <span>{alerts.length > 0 ? `${fmtNumber(alerts.length)} visible alerts` : "No visible alert rows"}</span>
                <Link href="/notifications" className={styles.inlineLink}>Open inbox</Link>
              </footer>
            </aside>
          </section>
        </div>
      </main>
    </div>
  );
}
