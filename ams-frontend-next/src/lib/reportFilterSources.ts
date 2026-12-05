/**
 * Which full lists each report's filter panel needs (audit P-2).
 *
 * The reports page used to download every stock entry, allocation, movement,
 * correction and inspection in scope as soon as it opened, only to fill the
 * dropdowns of five filter panels. Each list is now fetched the first time a
 * report that uses it is selected, and pending entries are filtered to
 * PENDING_ACK by the server instead of in the browser.
 */
export type ReportFilterSource = "pendingEntries" | "allocations" | "movements" | "corrections" | "inspections";

export const PENDING_ENTRIES_PATH = "/api/inventory/stock-entries/?status=PENDING_ACK";

export const REPORT_FILTER_SOURCE_PATHS: Record<ReportFilterSource, string> = {
  pendingEntries: PENDING_ENTRIES_PATH,
  allocations: "/api/inventory/stock-allocations/",
  movements: "/api/inventory/movement-history/",
  corrections: "/api/inventory/stock-corrections/",
  inspections: "/api/inventory/inspections/",
};

const SOURCES_BY_REPORT: Record<string, ReportFilterSource[]> = {
  "pending-ack": ["pendingEntries"],
  "asset-custody": ["allocations"],
  "movement-ledger": ["movements"],
  "correction-control": ["corrections"],
  "procurement-trace": ["inspections"],
};

export function filterSourcesFor(reportId: string): ReportFilterSource[] {
  return SOURCES_BY_REPORT[reportId] ?? [];
}

/** Movement ledger path with the filters the API applies in SQL (location, batch). */
export function movementHistoryPath(filters?: { location?: string; batch?: string }): string {
  const params = new URLSearchParams();
  if (filters?.location) params.set("location", filters.location);
  if (filters?.batch) params.set("batch", filters.batch);
  const query = params.toString();
  return `/api/inventory/movement-history/${query ? `?${query}` : ""}`;
}
