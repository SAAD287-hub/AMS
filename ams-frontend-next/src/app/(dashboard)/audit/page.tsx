"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useRouter } from "next/navigation";
import { Topbar } from "@/components/Topbar";
import { ThemedSelect, type ThemedSelectOption } from "@/components/ThemedSelect";
import { ListPagination } from "@/components/ListPagination";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/Toast";
import { useCapabilities } from "@/contexts/CapabilitiesContext";
import { ApiError, type Page } from "@/lib/api";
import {
  AUDIT_ACTIONS,
  AUDIT_EXPORT_LIMIT,
  AUDIT_PAGE_SIZE,
  EMPTY_AUDIT_FILTERS,
  EMPTY_VALUE,
  auditActionLabel,
  auditActionTone,
  auditActorDisplay,
  auditCsvFilename,
  auditOperationLabel,
  auditOperationTone,
  auditPageSummary,
  auditTargetLine,
  auditTotalPages,
  buildAuditCsv,
  fetchAuditEvent,
  fetchAuditEvents,
  fetchAuditFacets,
  formatAuditPayload,
  formatAuditTimestamp,
  formatAuditValue,
  formatDuration,
  formatRelativeTime,
  hasActiveAuditFilters,
  isAbortError,
  type AuditEvent,
  type AuditEventDetail,
  type AuditFacets,
  type AuditFilters,
  type AuditObjectChange,
  type AuditStatusFilter,
  type AuditTone,
} from "@/lib/audit";
import styles from "./audit.module.css";

// ── Small shared pieces ──────────────────────────────────────────────────────

const Ic = ({ d, size = 16 }: { d: React.ReactNode | string; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0 }} aria-hidden="true" focusable="false">
    {typeof d === "string" ? <path d={d} /> : d}
  </svg>
);

function TonePill({ tone, children }: { tone: AuditTone; children: React.ReactNode }) {
  return <span className={`${styles.tone} ${styles[`tone-${tone}`]}`}>{children}</span>;
}

function ActionPill({ action }: { action: string }) {
  return <TonePill tone={auditActionTone(action)}>{auditActionLabel(action)}</TonePill>;
}

function ResultPill({ event }: { event: Pick<AuditEvent, "success" | "status_code"> }) {
  return (
    <span className={styles.statusCell}>
      <TonePill tone={event.success ? "success" : "danger"}>{event.success ? "Success" : "Failed"}</TonePill>
      {event.status_code ? <span className={styles.statusCode}>{event.status_code}</span> : null}
    </span>
  );
}

function downloadText(filename: string, text: string, type: string) {
  const blob = new Blob([text], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  // Revoke on the next tick so the browser has started the download.
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

const STATUS_OPTIONS: ThemedSelectOption[] = [
  { value: "all", label: "All results" },
  { value: "success", label: "Success" },
  { value: "failed", label: "Failed" },
];

const SKELETON_ROWS = 6;

// ── Page ─────────────────────────────────────────────────────────────────────

export default function AuditLogPage() {
  const router = useRouter();
  const toast = useToast();
  const { isAdmin, isLoading: capsLoading } = useCapabilities();

  const [searchInput, setSearchInput] = useState("");
  const [filters, setFilters] = useState<AuditFilters>(EMPTY_AUDIT_FILTERS);
  const [page, setPage] = useState(1);
  const [reloadKey, setReloadKey] = useState(0);

  const [data, setData] = useState<Page<AuditEvent> | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [facets, setFacets] = useState<AuditFacets | null>(null);
  const [selected, setSelected] = useState<AuditEvent | null>(null);
  const [exporting, setExporting] = useState(false);

  // Admin-only: everyone else goes to the shared 403 page, like other gated pages.
  useEffect(() => {
    if (!capsLoading && !isAdmin) router.replace("/403");
  }, [capsLoading, isAdmin, router]);

  // Every filter change returns to the first page.
  const updateFilters = useCallback((patch: Partial<AuditFilters>) => {
    setFilters(prev => ({ ...prev, ...patch }));
    setPage(1);
  }, []);

  // Debounce free-text search so typing doesn't fire a request per keystroke.
  useEffect(() => {
    if (searchInput === filters.search) return;
    const handle = setTimeout(() => updateFilters({ search: searchInput }), 300);
    return () => clearTimeout(handle);
  }, [searchInput, filters.search, updateFilters]);

  // Facets fill the user / record-type / action dropdowns with values that
  // actually occur in the log. A failure just leaves the defaults in place.
  useEffect(() => {
    if (!isAdmin) return;
    const controller = new AbortController();
    fetchAuditFacets(controller.signal)
      .then(setFacets)
      .catch(() => { /* filters fall back to their static options */ });
    return () => controller.abort();
  }, [isAdmin, reloadKey]);

  useEffect(() => {
    if (!isAdmin) return;
    const controller = new AbortController();
    setIsLoading(true);
    setError(null);
    fetchAuditEvents(filters, page, AUDIT_PAGE_SIZE, controller.signal)
      .then(result => {
        setData(result);
        setIsLoading(false);
      })
      .catch(err => {
        if (isAbortError(err)) return;
        // DRF answers 404 for a page past the end (e.g. after the log was
        // filtered down); fall back to the first page instead of erroring.
        if (err instanceof ApiError && err.status === 404 && page > 1) {
          setPage(1);
          return;
        }
        setError(err instanceof Error ? err.message : "Failed to load the audit log.");
        setData(null);
        setIsLoading(false);
      });
    return () => controller.abort();
  }, [isAdmin, filters, page, reloadKey]);

  const closeDrawer = useCallback(() => setSelected(null), []);

  const resetFilters = useCallback(() => {
    setSearchInput("");
    setFilters(EMPTY_AUDIT_FILTERS);
    setPage(1);
  }, []);

  const handleExport = useCallback(async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const result = await fetchAuditEvents(filters, 1, AUDIT_EXPORT_LIMIT);
      downloadText(auditCsvFilename(), buildAuditCsv(result.results), "text/csv;charset=utf-8");
      if (result.count > result.results.length) {
        toast.info(`Exported the newest ${result.results.length.toLocaleString("en-US")} of ${result.count.toLocaleString("en-US")} events.`);
      } else {
        toast.success(`Exported ${result.results.length.toLocaleString("en-US")} event${result.results.length === 1 ? "" : "s"}.`);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Export failed.");
    } finally {
      setExporting(false);
    }
  }, [exporting, filters, toast]);

  const actorOptions = useMemo<ThemedSelectOption[]>(() => [
    { value: "", label: "All users" },
    ...(facets?.actors ?? []).map(actor => ({ value: String(actor.id), label: actor.label })),
  ], [facets]);

  const actionOptions = useMemo<ThemedSelectOption[]>(() => {
    const values = facets?.actions?.length ? facets.actions.map(a => a.value) : AUDIT_ACTIONS;
    return [{ value: "", label: "All actions" }, ...values.map(value => ({ value, label: auditActionLabel(value) }))];
  }, [facets]);

  const modelOptions = useMemo<ThemedSelectOption[]>(() => [
    { value: "", label: "All records" },
    ...(facets?.models ?? []).map(model => ({ value: model.value, label: model.label })),
  ], [facets]);

  const filtersActive = hasActiveAuditFilters({ ...filters, search: searchInput });
  const events = data?.results ?? [];
  const count = data?.count ?? 0;
  const totalPages = auditTotalPages(count);
  const showSkeleton = isLoading && !data;

  if (capsLoading || !isAdmin) {
    return <Topbar breadcrumb={["Administration", "Audit Log"]} />;
  }

  return (
    <div>
      <Topbar breadcrumb={["Administration", "Audit Log"]} />
      <div className="page">
        <div className="page-head">
          <div className="page-title-group">
            <h1>Audit Log</h1>
          </div>
        </div>

        <div className={`filter-bar ${styles.filterBar}`}>
          <div className="filter-bar-left">
            <label className="search-input">
              <Ic d={<><circle cx="11" cy="11" r="7" /><path d="M21 21l-4.3-4.3" /></>} size={14} />
              <input
                placeholder="Search summary, record, path or user…"
                value={searchInput}
                onChange={e => setSearchInput(e.target.value)}
                aria-label="Search the audit log"
              />
              {searchInput && (
                <button type="button" className="clear-search" aria-label="Clear search" onClick={e => { e.preventDefault(); setSearchInput(""); }}>×</button>
              )}
            </label>

            <div className="filter-select-wrap">
              <ThemedSelect value={filters.actor} onChange={actor => updateFilters({ actor })} options={actorOptions} size="compact" ariaLabel="Filter by user" />
            </div>
            <div className="filter-select-wrap">
              <ThemedSelect value={filters.action} onChange={action => updateFilters({ action })} options={actionOptions} size="compact" ariaLabel="Filter by action" />
            </div>
            <div className="filter-select-wrap">
              <ThemedSelect value={filters.model} onChange={model => updateFilters({ model })} options={modelOptions} size="compact" ariaLabel="Filter by record type" />
            </div>
            <div className="filter-select-wrap">
              <ThemedSelect value={filters.status} onChange={status => updateFilters({ status: status as AuditStatusFilter })} options={STATUS_OPTIONS} size="compact" ariaLabel="Filter by result" />
            </div>

            <div className={styles.dateRange}>
              <input
                type="date"
                className={styles.dateInput}
                value={filters.dateFrom}
                max={filters.dateTo || undefined}
                onChange={e => updateFilters({ dateFrom: e.target.value })}
                aria-label="From date"
              />
              <span aria-hidden="true">–</span>
              <input
                type="date"
                className={styles.dateInput}
                value={filters.dateTo}
                min={filters.dateFrom || undefined}
                onChange={e => updateFilters({ dateTo: e.target.value })}
                aria-label="To date"
              />
            </div>
          </div>

          <div className="filter-bar-right">
            {filtersActive && (
              <Button type="button" variant="ghost" size="sm" onClick={resetFilters}>Reset</Button>
            )}
            <Button type="button" variant="outline" size="icon-sm" onClick={() => setReloadKey(key => key + 1)} title="Refresh" aria-label="Refresh">
              <Ic d={<><path d="M21 12a9 9 0 11-2.64-6.36" /><path d="M21 4v5h-5" /></>} size={14} />
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={handleExport} disabled={exporting || count === 0}>
              <Ic d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M7 10l5 5 5-5M12 15V3" size={13} />
              {exporting ? "Exporting…" : "Export CSV"}
            </Button>
          </div>
        </div>

        <div className="table-card">
          <div className="h-scroll">
            <table className={`data-table ${styles.table}`} aria-busy={isLoading} style={{ minWidth: 920, opacity: isLoading && data ? 0.6 : 1 }}>
              <colgroup>
                <col style={{ width: 128 }} />
                <col style={{ width: "18%" }} />
                <col style={{ width: 120 }} />
                <col />
                <col style={{ width: 128 }} />
                <col style={{ width: 128 }} />
              </colgroup>
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">User</th>
                  <th scope="col">Action</th>
                  <th scope="col">Summary</th>
                  <th scope="col">Result</th>
                  <th scope="col">IP</th>
                </tr>
              </thead>
              <tbody>
                {showSkeleton ? (
                  Array.from({ length: SKELETON_ROWS }, (_, i) => (
                    <tr key={i} aria-hidden="true">
                      {[60, 70, 50, 90, 55, 60].map((w, j) => (
                        <td key={j}><span className={styles.skeleton} style={{ width: `${w}%` }} /></td>
                      ))}
                    </tr>
                  ))
                ) : error ? (
                  <tr className={styles.stateRow}>
                    <td colSpan={6}>
                      <div className={styles.stateError} role="alert">{error}</div>
                      <Button type="button" variant="outline" size="sm" style={{ marginTop: 12 }} onClick={() => setReloadKey(key => key + 1)}>Try again</Button>
                    </td>
                  </tr>
                ) : events.length === 0 ? (
                  <tr className={styles.stateRow}>
                    <td colSpan={6}>{filtersActive ? "No activity matches these filters" : "No activity recorded yet"}</td>
                  </tr>
                ) : (
                  events.map(event => (
                    <AuditRow
                      key={event.id}
                      event={event}
                      selected={selected?.id === event.id}
                      onOpen={setSelected}
                    />
                  ))
                )}
              </tbody>
            </table>
          </div>
          {!error && count > 0 && (
            <ListPagination
              summary={auditPageSummary(page, count)}
              page={page}
              totalPages={totalPages}
              onPrev={() => setPage(current => Math.max(1, current - 1))}
              onNext={() => setPage(current => Math.min(totalPages, current + 1))}
            />
          )}
        </div>
      </div>

      {selected && <AuditDetailDrawer event={selected} onClose={closeDrawer} />}
    </div>
  );
}

// ── Table row ────────────────────────────────────────────────────────────────

function AuditRow({
  event,
  selected,
  onOpen,
}: {
  event: AuditEvent;
  selected: boolean;
  onOpen: (event: AuditEvent) => void;
}) {
  const { date, time } = formatAuditTimestamp(event.timestamp);
  const actor = auditActorDisplay(event);
  const target = auditTargetLine(event);

  return (
    <tr
      className={"clickable-table-row" + (selected ? ` ${styles.rowSelected}` : "")}
      // The summary button is the keyboard entry point; its click bubbles
      // here, so mouse clicks anywhere on the row and Enter/Space on the
      // button share this one handler.
      onClick={() => onOpen(event)}
    >
      <td>
        <div className={styles.timeCell} title={formatRelativeTime(event.timestamp)}>
          <span className={styles.timeDate}>{date}</span>
          <span className={styles.timeClock}>{time}</span>
        </div>
      </td>
      <td>
        <div className={styles.userCell}>
          <span className={`${styles.userName}${actor.isSystem ? ` ${styles.userSystem}` : ""}`} title={actor.username ? `@${actor.username}` : undefined}>
            {actor.name}
          </span>
          {actor.role && <span className={styles.userRole} title={actor.role}>{actor.role}</span>}
        </div>
      </td>
      <td><ActionPill action={event.action} /></td>
      <td>
        <button type="button" className={styles.summaryButton} data-audit-trigger={event.id} aria-haspopup="dialog">
          <span className={styles.summaryText}>{event.summary}</span>
          {target && <span className={styles.summaryTarget}>{target}</span>}
        </button>
      </td>
      <td><ResultPill event={event} /></td>
      <td className={styles.ipCell}>{event.ip_address || <span className={styles.muted}>{EMPTY_VALUE}</span>}</td>
    </tr>
  );
}

// ── Detail drawer ────────────────────────────────────────────────────────────

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

function AuditDetailDrawer({ event, onClose }: { event: AuditEvent; onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  const [detail, setDetail] = useState<AuditEventDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setDetail(null);
    setError(null);
    fetchAuditEvent(event.id, controller.signal)
      .then(setDetail)
      .catch(err => {
        if (isAbortError(err)) return;
        setError(err instanceof Error ? err.message : "Failed to load event details.");
      });
    return () => controller.abort();
  }, [event.id]);

  // Focus moves into the dialog, Esc closes it, Tab stays inside it, the page
  // behind doesn't scroll, and focus goes back to the row on close.
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    closeRef.current?.focus();

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key !== "Tab" || !panelRef.current) return;
      const focusable = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || !panelRef.current.contains(active))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !panelRef.current.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);

    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      // A mouse click on a row leaves focus on <body>; send it to that row's
      // button instead so keyboard users land where they were.
      const fallback = document.querySelector<HTMLElement>(`[data-audit-trigger="${event.id}"]`);
      const target = previous && previous !== document.body && previous.isConnected ? previous : fallback;
      target?.focus();
    };
    // `onClose` is a stable useCallback in the page, so this runs once per event.
  }, [event.id, onClose]);

  const shown: AuditEvent = detail ?? event;
  const actor = auditActorDisplay(shown);
  const { date, time } = formatAuditTimestamp(shown.timestamp);
  const titleId = `audit-event-${event.id}-title`;
  const request = [shown.method, shown.path].filter(Boolean).join(" ");
  const record = [shown.target_model_label, shown.target_repr].filter(Boolean).join(" · ");

  return createPortal(
    <>
      <div className={styles.backdrop} onClick={onClose} aria-hidden="true" />
      <div ref={panelRef} className={styles.drawer} role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <div className={styles.drawerHead}>
          <div className={styles.drawerHeadMain}>
            <div className={styles.drawerMeta}>
              <ActionPill action={shown.action} />
              <ResultPill event={shown} />
            </div>
            <h2 id={titleId} className={styles.drawerTitle}>{shown.summary}</h2>
          </div>
          <button ref={closeRef} type="button" className={styles.closeButton} onClick={onClose} aria-label="Close">
            <Ic d="M6 6l12 12M6 18L18 6" size={16} />
          </button>
        </div>

        {/* Focusable so keyboard users can scroll it even when it holds no
            other focusable element (e.g. a DELETE snapshot with no payload). */}
        <div className={styles.drawerBody} tabIndex={0} role="region" aria-label="Event details">
          <section className={styles.section} aria-label="Event">
            <dl className={styles.facts}>
              <Fact label="User">
                {actor.name}
                {actor.username && <span className={`${styles.factMono} ${styles.factSub}`}> @{actor.username}</span>}
              </Fact>
              <Fact label="Role">{actor.role}</Fact>
              <Fact label="When">
                {date} <span className={styles.factMono}>{time}</span>
                <span className={styles.factSub}> · {formatRelativeTime(shown.timestamp)}</span>
              </Fact>
              <Fact label="Record">
                {record || null}
                {record && shown.target_id && <span className={`${styles.factMono} ${styles.factSub}`}> #{shown.target_id}</span>}
              </Fact>
              <Fact label="IP address" mono>{shown.ip_address}</Fact>
              <Fact label="Request" mono>{request || null}</Fact>
              <Fact label="Endpoint" mono>{shown.endpoint}</Fact>
              <Fact label="Duration">{shown.duration_ms !== null ? formatDuration(shown.duration_ms) : null}</Fact>
              <Fact label="User agent" mono>{shown.user_agent}</Fact>
            </dl>
          </section>

          {error ? (
            <div className={styles.drawerError} role="alert">{error}</div>
          ) : !detail ? (
            shown.change_count > 0 ? (
              <section className={styles.section} aria-busy="true">
                <h3 className={styles.sectionTitle}>Changes</h3>
                <span className={styles.skeleton} style={{ width: "100%", height: 72 }} />
              </section>
            ) : null
          ) : (
            <>
              {detail.changes.length > 0 && (
                <section className={styles.section}>
                  <h3 className={styles.sectionTitle}>Changes</h3>
                  {detail.changes.map(change => <ChangeGroup key={change.id} change={change} />)}
                </section>
              )}
              {detail.request_payload !== null && detail.request_payload !== undefined && (
                <details className={styles.payload}>
                  <summary>Request payload</summary>
                  <pre>{formatAuditPayload(detail.request_payload)}</pre>
                </details>
              )}
            </>
          )}
        </div>
      </div>
    </>,
    document.body,
  );
}

/** One label/value row; rows without a value are left out entirely. */
function Fact({ label, mono = false, children }: { label: string; mono?: boolean; children: React.ReactNode }) {
  const empty = children === null || children === undefined || children === "" || (Array.isArray(children) && children.every(c => c === null || c === undefined || c === false || c === ""));
  if (empty) return null;
  return (
    <>
      <dt>{label}</dt>
      <dd className={mono ? styles.factMono : undefined}>{children}</dd>
    </>
  );
}

function ChangeValue({ value, className }: { value: unknown; className: string }) {
  const text = formatAuditValue(value);
  return <span className={`${styles.changeValue} ${text === EMPTY_VALUE ? styles.valueEmpty : className}`}>{text}</span>;
}

function ChangeGroup({ change }: { change: AuditObjectChange }) {
  // A create has no "before" and a delete has no "after", so those show a
  // single value column instead of a column of dashes.
  const single = change.operation === "create" ? "after" : change.operation === "delete" ? "before" : null;

  return (
    <div className={styles.changeGroup}>
      <div className={styles.changeGroupHead}>
        <TonePill tone={auditOperationTone(change.operation)}>{auditOperationLabel(change.operation)}</TonePill>
        <span className={styles.changeModel}>{change.model_label}</span>
        <span className={styles.changeRepr}>{change.object_repr || `#${change.object_id}`}</span>
      </div>
      {change.fields.length === 0 ? (
        <div className={styles.noFields}>{EMPTY_VALUE}</div>
      ) : (
        <table className={styles.changeTable}>
          <colgroup>
            <col />
            {single ? <col /> : <><col /><col /></>}
          </colgroup>
          <thead>
            <tr>
              <th scope="col">Field</th>
              {single ? <th scope="col">Value</th> : <><th scope="col">Before</th><th scope="col">After</th></>}
            </tr>
          </thead>
          <tbody>
            {change.fields.map(field => (
              <tr key={field.field}>
                <td className={styles.changeField} title={field.field}>{field.label || field.field}</td>
                {single ? (
                  <td><ChangeValue value={single === "after" ? field.after : field.before} className={styles.valueAfter} /></td>
                ) : (
                  <>
                    <td><ChangeValue value={field.before} className={styles.valueBefore} /></td>
                    <td><ChangeValue value={field.after} className={styles.valueAfter} /></td>
                  </>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
