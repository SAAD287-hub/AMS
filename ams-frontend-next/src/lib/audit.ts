/**
 * Audit log: API types, fetch helpers and pure formatting helpers.
 *
 * The backend records every request-driven change (and sign-in activity) as an
 * AuditEvent with per-object field changes. Every endpoint here is admin-only
 * (superuser or "System Admin"); anyone else gets a 403. Reading the log is not
 * itself logged.
 *
 * Everything below the fetch helpers is pure so it can be unit-tested without
 * a DOM or network.
 */

import { apiFetch, type Page } from "@/lib/api";
import { neutralizeCsvFormula } from "./csv";

// ── API contract ─────────────────────────────────────────────────────────────

export type AuditAction =
  | "CREATE"
  | "UPDATE"
  | "DELETE"
  | "ACTION"
  | "LOGIN"
  | "LOGIN_FAILED"
  | "LOGOUT";

export type AuditOperation =
  | "create"
  | "update"
  | "delete"
  | "m2m_add"
  | "m2m_remove"
  | "m2m_clear";

export interface AuditActor {
  id: number;
  username: string;
  full_name: string;
  /** Comma-joined group names, or "Superuser". */
  role: string | null;
}

export interface AuditEvent {
  id: number;
  timestamp: string;
  actor: AuditActor | null;
  /** Display name; "System" for non-request events, the attempted username for LOGIN_FAILED. */
  actor_label: string;
  action: AuditAction;
  summary: string;
  target_model: string | null;
  target_model_label: string | null;
  target_id: string | null;
  target_repr: string | null;
  method: string | null;
  path: string | null;
  /** Django url_name, e.g. "inspection-complete". */
  endpoint: string | null;
  status_code: number | null;
  success: boolean;
  ip_address: string | null;
  user_agent: string | null;
  duration_ms: number | null;
  change_count: number;
}

export interface AuditFieldChange {
  field: string;
  label: string;
  before: unknown;
  after: unknown;
}

export interface AuditObjectChange {
  id: number;
  model: string;
  model_label: string;
  object_id: string;
  object_repr: string;
  operation: AuditOperation;
  fields: AuditFieldChange[];
}

export interface AuditEventDetail extends AuditEvent {
  /** Sanitized request body; null for multipart, oversized or non-JSON bodies. */
  request_payload: Record<string, unknown> | unknown[] | null;
  changes: AuditObjectChange[];
}

export interface AuditFacets {
  actors: { id: number; label: string }[];
  models: { value: string; label: string }[];
  actions: { value: string; label: string }[];
}

export type AuditStatusFilter = "all" | "success" | "failed";

/** Filter state as the page holds it. Empty string / "all" means "no filter". */
export interface AuditFilters {
  search: string;
  actor: string;
  action: string;
  model: string;
  status: AuditStatusFilter;
  /** YYYY-MM-DD, inclusive. */
  dateFrom: string;
  /** YYYY-MM-DD, inclusive. */
  dateTo: string;
}

export const EMPTY_AUDIT_FILTERS: AuditFilters = {
  search: "",
  actor: "",
  action: "",
  model: "",
  status: "all",
  dateFrom: "",
  dateTo: "",
};

export const AUDIT_PAGE_SIZE = 50;
/** The backend's StandardPagination cap; also the CSV export ceiling. */
export const AUDIT_EXPORT_LIMIT = 500;

// ── Query building ───────────────────────────────────────────────────────────

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/**
 * Builds the query string (without the leading "?") for /api/audit/events/.
 * Blank values and "all" are dropped so the URL only carries active filters.
 * A reversed date range is swapped rather than sent as a range that can never
 * match anything.
 */
/** The viewer's IANA time zone, or "" if the runtime cannot tell. */
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? "";
  } catch {
    return "";
  }
}

export function buildAuditQuery(
  filters: AuditFilters,
  options: { page?: number; pageSize?: number; timeZone?: string } = {},
): string {
  const params = new URLSearchParams();
  const { page, pageSize, timeZone = browserTimeZone() } = options;
  if (page && page > 1) params.set("page", String(page));
  if (pageSize) params.set("page_size", String(pageSize));

  const search = filters.search.trim();
  if (search) params.set("search", search);
  if (filters.actor) params.set("actor", filters.actor);
  if (filters.action) params.set("action", filters.action);
  if (filters.model) params.set("model", filters.model);
  if (filters.status !== "all") params.set("status", filters.status);

  let from = DATE_RE.test(filters.dateFrom) ? filters.dateFrom : "";
  let to = DATE_RE.test(filters.dateTo) ? filters.dateTo : "";
  // ISO dates compare correctly as strings.
  if (from && to && from > to) [from, to] = [to, from];
  if (from) params.set("date_from", from);
  if (to) params.set("date_to", to);
  // The table shows times in the viewer's zone, so the server must cut days
  // in that zone too — otherwise "30 Nov" returns rows shown as 1 Dec.
  if ((from || to) && timeZone) params.set("tz", timeZone);

  return params.toString();
}

/** True when any filter differs from the defaults (drives the Reset button). */
export function hasActiveAuditFilters(filters: AuditFilters): boolean {
  return (Object.keys(EMPTY_AUDIT_FILTERS) as (keyof AuditFilters)[]).some(key =>
    key === "search"
      ? filters.search.trim() !== ""
      : filters[key] !== EMPTY_AUDIT_FILTERS[key],
  );
}

// ── Fetch helpers ────────────────────────────────────────────────────────────

export function fetchAuditEvents(
  filters: AuditFilters,
  page: number,
  pageSize: number = AUDIT_PAGE_SIZE,
  signal?: AbortSignal,
): Promise<Page<AuditEvent>> {
  const query = buildAuditQuery(filters, { page, pageSize });
  return apiFetch<Page<AuditEvent>>(`/api/audit/events/${query ? `?${query}` : ""}`, { signal });
}

export function fetchAuditEvent(id: number, signal?: AbortSignal): Promise<AuditEventDetail> {
  return apiFetch<AuditEventDetail>(`/api/audit/events/${id}/`, { signal });
}

export function fetchAuditFacets(signal?: AbortSignal): Promise<AuditFacets> {
  return apiFetch<AuditFacets>("/api/audit/facets/", { signal });
}

export function isAbortError(err: unknown): boolean {
  return err instanceof DOMException
    ? err.name === "AbortError"
    : err instanceof Error && err.name === "AbortError";
}

// ── Action / operation presentation ──────────────────────────────────────────

export type AuditTone = "success" | "info" | "danger" | "accent" | "neutral";

const ACTION_META: Record<AuditAction, { label: string; tone: AuditTone }> = {
  CREATE: { label: "Create", tone: "success" },
  UPDATE: { label: "Update", tone: "info" },
  DELETE: { label: "Delete", tone: "danger" },
  ACTION: { label: "Action", tone: "accent" },
  LOGIN: { label: "Sign in", tone: "success" },
  LOGIN_FAILED: { label: "Failed sign-in", tone: "danger" },
  LOGOUT: { label: "Sign out", tone: "neutral" },
};

/** Every action in display order, for the action filter. */
export const AUDIT_ACTIONS = Object.keys(ACTION_META) as AuditAction[];

function isKnownAction(action: string): action is AuditAction {
  return Object.prototype.hasOwnProperty.call(ACTION_META, action);
}

/** Human label for an action; unknown values fall back to a title-cased form. */
export function auditActionLabel(action: string): string {
  if (isKnownAction(action)) return ACTION_META[action].label;
  return titleCase(action);
}

export function auditActionTone(action: string): AuditTone {
  return isKnownAction(action) ? ACTION_META[action].tone : "neutral";
}

const OPERATION_LABEL: Record<AuditOperation, string> = {
  create: "Created",
  update: "Updated",
  delete: "Deleted",
  m2m_add: "Linked",
  m2m_remove: "Unlinked",
  m2m_clear: "Links cleared",
};

export function auditOperationLabel(operation: string): string {
  return Object.prototype.hasOwnProperty.call(OPERATION_LABEL, operation)
    ? OPERATION_LABEL[operation as AuditOperation]
    : titleCase(operation);
}

export function auditOperationTone(operation: string): AuditTone {
  if (operation === "create" || operation === "m2m_add") return "success";
  if (operation === "delete" || operation === "m2m_remove" || operation === "m2m_clear") return "danger";
  return "info";
}

function titleCase(value: string): string {
  const words = value.replace(/[_-]+/g, " ").trim().toLowerCase();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "—";
}

// ── Event presentation ───────────────────────────────────────────────────────

/** Name + role for the User column. System and failed-sign-in rows have no role line. */
export function auditActorDisplay(event: Pick<AuditEvent, "actor" | "actor_label">): {
  name: string;
  role: string | null;
  username: string | null;
  isSystem: boolean;
} {
  if (event.actor) {
    return {
      name: event.actor.full_name?.trim() || event.actor.username,
      role: event.actor.role?.trim() || null,
      username: event.actor.username,
      isSystem: false,
    };
  }
  const label = event.actor_label?.trim() || "System";
  return { name: label, role: null, username: null, isSystem: label === "System" };
}

/**
 * The record line under a summary. Summaries usually already quote the record
 * ('Updated Item "LED"'), so the repr is only repeated when it adds something.
 */
export function auditTargetLine(event: Pick<AuditEvent, "summary" | "target_repr">): string | null {
  const repr = event.target_repr?.trim();
  if (!repr) return null;
  return event.summary.includes(repr) ? null : repr;
}

/** "Success" / "Failed", with the HTTP status when there is one. */
export function auditStatusText(event: Pick<AuditEvent, "success" | "status_code">): string {
  const label = event.success ? "Success" : "Failed";
  return event.status_code ? `${label} · ${event.status_code}` : label;
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
}

// ── Values ───────────────────────────────────────────────────────────────────

export const EMPTY_VALUE = "—";

/**
 * Renders a before/after value. Null, undefined, blank strings and empty
 * collections all read as "—"; objects and arrays become compact JSON.
 */
export function formatAuditValue(value: unknown): string {
  if (value === null || value === undefined) return EMPTY_VALUE;
  if (typeof value === "string") return value.trim() === "" ? EMPTY_VALUE : value;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number" || typeof value === "bigint") return String(value);
  if (Array.isArray(value)) {
    if (value.length === 0) return EMPTY_VALUE;
    // A flat list of scalars reads better as a comma list than as JSON.
    if (value.every(item => item === null || ["string", "number", "boolean"].includes(typeof item))) {
      return value.map(item => (item === null ? EMPTY_VALUE : String(item))).join(", ");
    }
    return safeStringify(value);
  }
  if (typeof value === "object") {
    if (Object.keys(value as object).length === 0) return EMPTY_VALUE;
    return safeStringify(value);
  }
  return String(value);
}

/** Pretty JSON for the request payload block. */
export function formatAuditPayload(payload: unknown): string {
  return safeStringify(payload, 2);
}

function safeStringify(value: unknown, indent?: number): string {
  try {
    return JSON.stringify(value, null, indent) ?? EMPTY_VALUE;
  } catch {
    return String(value);
  }
}

// ── Time ─────────────────────────────────────────────────────────────────────

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const pad = (n: number) => String(n).padStart(2, "0");

/** Local-time date ("30 Nov 2026") and time ("14:05:09") parts. */
export function formatAuditTimestamp(iso: string): { date: string; time: string } {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return { date: EMPTY_VALUE, time: "" };
  return {
    date: `${pad(d.getDate())} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`,
    time: `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`,
  };
}

/** "just now", "5 minutes ago", "3 days ago"; future timestamps read as "just now". */
export function formatRelativeTime(iso: string, now: number = Date.now()): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const seconds = Math.max(0, Math.round((now - then) / 1000));
  if (seconds < 45) return "just now";
  const units: [number, string][] = [
    [60 * 60 * 24 * 365, "year"],
    [60 * 60 * 24 * 30, "month"],
    [60 * 60 * 24 * 7, "week"],
    [60 * 60 * 24, "day"],
    [60 * 60, "hour"],
    [60, "minute"],
  ];
  for (const [size, unit] of units) {
    const count = Math.floor(seconds / size);
    if (count >= 1) return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
  }
  return "1 minute ago";
}

// ── Pagination ───────────────────────────────────────────────────────────────

export function auditTotalPages(count: number, pageSize: number = AUDIT_PAGE_SIZE): number {
  return Math.max(1, Math.ceil(count / pageSize));
}

/** "1–50 of 1,234 events" style summary for the table footer. */
export function auditPageSummary(page: number, count: number, pageSize: number = AUDIT_PAGE_SIZE): string {
  if (count <= 0) return "0 events";
  const start = (page - 1) * pageSize + 1;
  const end = Math.min(count, page * pageSize);
  const noun = count === 1 ? "event" : "events";
  return `${start.toLocaleString("en-US")}–${end.toLocaleString("en-US")} of ${count.toLocaleString("en-US")} ${noun}`;
}

// ── CSV export ───────────────────────────────────────────────────────────────

/**
 * Quotes a CSV cell. Cells that a spreadsheet would evaluate as a formula
 * (=, +, -, @, tab, CR) get a leading apostrophe: summaries and reprs carry
 * user-entered text, so an exported log must not become a formula-injection
 * vector when an admin opens it in Excel.
 */
export function csvCell(value: string | number | boolean | null | undefined): string {
  if (value === null || value === undefined) return "";
  let text = String(value);
  if (typeof value === "string") text = neutralizeCsvFormula(text);
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

const CSV_HEADERS = [
  "Timestamp",
  "User",
  "Username",
  "Role",
  "Action",
  "Summary",
  "Record type",
  "Record ID",
  "Record",
  "Result",
  "HTTP status",
  "Method",
  "Path",
  "Endpoint",
  "IP address",
  "Duration (ms)",
  "Changes",
];

export function buildAuditCsv(events: AuditEvent[]): string {
  const rows = events.map(event => {
    const actor = auditActorDisplay(event);
    return [
      event.timestamp,
      actor.name,
      actor.username,
      actor.role,
      auditActionLabel(event.action),
      event.summary,
      event.target_model_label,
      event.target_id,
      event.target_repr,
      event.success ? "Success" : "Failed",
      event.status_code,
      event.method,
      event.path,
      event.endpoint,
      event.ip_address,
      event.duration_ms,
      event.change_count,
    ].map(csvCell).join(",");
  });
  // CRLF line endings and a BOM so Excel opens UTF-8 names correctly.
  return "﻿" + [CSV_HEADERS.map(csvCell).join(","), ...rows].join("\r\n");
}

/** File name for an export taken on `date` (local time). */
export function auditCsvFilename(date: Date = new Date()): string {
  return `audit-log-${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}.csv`;
}
