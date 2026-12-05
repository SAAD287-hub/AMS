import { describe, expect, it } from "vitest";

import {
  filterSourcesFor,
  movementHistoryPath,
  PENDING_ENTRIES_PATH,
  REPORT_FILTER_SOURCE_PATHS,
} from "./reportFilterSources";

describe("report filter sources (audit P-2)", () => {
  it("asks the server for pending entries only", () => {
    expect(PENDING_ENTRIES_PATH).toBe("/api/inventory/stock-entries/?status=PENDING_ACK");
    expect(REPORT_FILTER_SOURCE_PATHS.pendingEntries).toBe(PENDING_ENTRIES_PATH);
  });

  it("loads each list only for the report whose filter panel uses it", () => {
    expect(filterSourcesFor("pending-ack")).toEqual(["pendingEntries"]);
    expect(filterSourcesFor("asset-custody")).toEqual(["allocations"]);
    expect(filterSourcesFor("movement-ledger")).toEqual(["movements"]);
    expect(filterSourcesFor("correction-control")).toEqual(["corrections"]);
    expect(filterSourcesFor("procurement-trace")).toEqual(["inspections"]);
  });

  it("loads nothing for reports without a filter panel", () => {
    expect(filterSourcesFor("stock-position")).toEqual([]);
    expect(filterSourcesFor("unknown-report")).toEqual([]);
  });

  it("sends the movement ledger location and batch filters to the server", () => {
    expect(movementHistoryPath()).toBe("/api/inventory/movement-history/");
    expect(movementHistoryPath({ location: "", batch: "" })).toBe("/api/inventory/movement-history/");
    expect(movementHistoryPath({ location: "7", batch: "3" })).toBe("/api/inventory/movement-history/?location=7&batch=3");
  });
});
