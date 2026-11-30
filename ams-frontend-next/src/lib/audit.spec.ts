import { describe, expect, it } from "vitest";
import {
  AUDIT_ACTIONS,
  EMPTY_AUDIT_FILTERS,
  auditActionLabel,
  auditActionTone,
  auditActorDisplay,
  auditCsvFilename,
  auditOperationLabel,
  auditOperationTone,
  auditPageSummary,
  auditStatusText,
  auditTargetLine,
  auditTotalPages,
  buildAuditCsv,
  buildAuditQuery,
  csvCell,
  formatAuditPayload,
  formatAuditTimestamp,
  formatAuditValue,
  formatDuration,
  formatRelativeTime,
  hasActiveAuditFilters,
  type AuditEvent,
} from "./audit";

function makeEvent(overrides: Partial<AuditEvent> = {}): AuditEvent {
  return {
    id: 1,
    timestamp: "2026-11-30T09:15:00Z",
    actor: { id: 7, username: "ali", full_name: "Ali Khan", role: "Store Keeper" },
    actor_label: "Ali Khan",
    action: "UPDATE",
    summary: 'Updated Item "LED"',
    target_model: "inventory.item",
    target_model_label: "Item",
    target_id: "42",
    target_repr: "LED",
    method: "PATCH",
    path: "/api/inventory/items/42/",
    endpoint: "item-detail",
    status_code: 200,
    success: true,
    ip_address: "10.0.0.5",
    user_agent: "Mozilla/5.0",
    duration_ms: 84,
    change_count: 2,
    ...overrides,
  };
}

describe("buildAuditQuery", () => {
  it("drops empty filters and the 'all' status", () => {
    expect(buildAuditQuery(EMPTY_AUDIT_FILTERS)).toBe("");
    expect(buildAuditQuery(EMPTY_AUDIT_FILTERS, { page: 1, pageSize: 50 })).toBe("page_size=50");
  });

  it("serialises every active filter with the contract's parameter names", () => {
    const query = new URLSearchParams(buildAuditQuery({
      search: "  led  ",
      actor: "7",
      action: "UPDATE",
      model: "inventory.item",
      status: "failed",
      dateFrom: "2026-11-01",
      dateTo: "2026-11-30",
    }, { page: 3, pageSize: 50, timeZone: "Asia/Karachi" }));
    expect(Object.fromEntries(query)).toEqual({
      page: "3",
      page_size: "50",
      search: "led",
      actor: "7",
      action: "UPDATE",
      model: "inventory.item",
      status: "failed",
      date_from: "2026-11-01",
      date_to: "2026-11-30",
      tz: "Asia/Karachi",
    });
  });

  it("sends the viewer's time zone only when a date filter is set", () => {
    const dated = new URLSearchParams(buildAuditQuery({ ...EMPTY_AUDIT_FILTERS, dateFrom: "2026-11-30" }, { timeZone: "Asia/Karachi" }));
    expect(dated.get("tz")).toBe("Asia/Karachi");
    expect(buildAuditQuery({ ...EMPTY_AUDIT_FILTERS, action: "LOGIN" }, { timeZone: "Asia/Karachi" })).toBe("action=LOGIN");
    // a runtime that cannot report its zone falls back to the server's
    expect(buildAuditQuery({ ...EMPTY_AUDIT_FILTERS, dateFrom: "2026-11-30" }, { timeZone: "" })).toBe("date_from=2026-11-30");
  });

  it("swaps a reversed date range and ignores malformed dates", () => {
    const swapped = new URLSearchParams(buildAuditQuery({ ...EMPTY_AUDIT_FILTERS, dateFrom: "2026-12-01", dateTo: "2026-11-01" }));
    expect(swapped.get("date_from")).toBe("2026-11-01");
    expect(swapped.get("date_to")).toBe("2026-12-01");
    expect(buildAuditQuery({ ...EMPTY_AUDIT_FILTERS, dateFrom: "30/11/2026" })).toBe("");
  });

  it("encodes search text safely", () => {
    expect(buildAuditQuery({ ...EMPTY_AUDIT_FILTERS, search: "a&b=c" })).toBe("search=a%26b%3Dc");
  });
});

describe("hasActiveAuditFilters", () => {
  it("is false for defaults and whitespace-only search", () => {
    expect(hasActiveAuditFilters(EMPTY_AUDIT_FILTERS)).toBe(false);
    expect(hasActiveAuditFilters({ ...EMPTY_AUDIT_FILTERS, search: "   " })).toBe(false);
  });

  it("is true when any filter is set", () => {
    expect(hasActiveAuditFilters({ ...EMPTY_AUDIT_FILTERS, status: "success" })).toBe(true);
    expect(hasActiveAuditFilters({ ...EMPTY_AUDIT_FILTERS, dateTo: "2026-11-30" })).toBe(true);
  });
});

describe("action and operation presentation", () => {
  it("labels and tones every action", () => {
    expect(AUDIT_ACTIONS).toEqual(["CREATE", "UPDATE", "DELETE", "ACTION", "LOGIN", "LOGIN_FAILED", "LOGOUT"]);
    expect(auditActionLabel("LOGIN_FAILED")).toBe("Failed sign-in");
    expect(auditActionTone("CREATE")).toBe("success");
    expect(auditActionTone("UPDATE")).toBe("info");
    expect(auditActionTone("DELETE")).toBe("danger");
    expect(auditActionTone("ACTION")).toBe("accent");
    expect(auditActionTone("LOGIN")).toBe("success");
    expect(auditActionTone("LOGIN_FAILED")).toBe("danger");
    expect(auditActionTone("LOGOUT")).toBe("neutral");
  });

  it("falls back gracefully for values added to the backend later", () => {
    expect(auditActionLabel("PASSWORD_RESET")).toBe("Password reset");
    expect(auditActionTone("PASSWORD_RESET")).toBe("neutral");
    expect(auditOperationLabel("restore")).toBe("Restore");
  });

  it("labels operations", () => {
    expect(auditOperationLabel("m2m_add")).toBe("Linked");
    expect(auditOperationLabel("m2m_clear")).toBe("Links cleared");
    expect(auditOperationTone("create")).toBe("success");
    expect(auditOperationTone("delete")).toBe("danger");
    expect(auditOperationTone("update")).toBe("info");
  });
});

describe("auditActorDisplay", () => {
  it("uses the full name and role for a real user", () => {
    expect(auditActorDisplay(makeEvent())).toEqual({ name: "Ali Khan", role: "Store Keeper", username: "ali", isSystem: false });
  });

  it("falls back to the username when the user has no name", () => {
    const event = makeEvent({ actor: { id: 7, username: "ali", full_name: " ", role: null } });
    expect(auditActorDisplay(event)).toMatchObject({ name: "ali", role: null });
  });

  it("shows System and attempted usernames without a role", () => {
    expect(auditActorDisplay(makeEvent({ actor: null, actor_label: "System" }))).toEqual({ name: "System", role: null, username: null, isSystem: true });
    expect(auditActorDisplay(makeEvent({ actor: null, actor_label: "" }))).toMatchObject({ name: "System", isSystem: true });
    expect(auditActorDisplay(makeEvent({ actor: null, actor_label: "intruder", action: "LOGIN_FAILED" }))).toMatchObject({ name: "intruder", isSystem: false });
  });
});

describe("event text helpers", () => {
  it("only repeats the record when the summary does not already name it", () => {
    expect(auditTargetLine(makeEvent())).toBeNull();
    expect(auditTargetLine(makeEvent({ summary: "Completed inspection (inspection-complete)", target_repr: "IC-2026-014" }))).toBe("IC-2026-014");
    expect(auditTargetLine(makeEvent({ target_repr: null }))).toBeNull();
  });

  it("describes the result with the HTTP status", () => {
    expect(auditStatusText(makeEvent())).toBe("Success · 200");
    expect(auditStatusText(makeEvent({ success: false, status_code: 403 }))).toBe("Failed · 403");
    expect(auditStatusText(makeEvent({ status_code: null }))).toBe("Success");
  });

  it("formats durations", () => {
    expect(formatDuration(null)).toBe("—");
    expect(formatDuration(84.4)).toBe("84 ms");
    expect(formatDuration(1520)).toBe("1.52 s");
    expect(formatDuration(12_340)).toBe("12.3 s");
  });
});

describe("formatAuditValue", () => {
  it("renders empties as an em dash", () => {
    for (const value of [null, undefined, "", "   ", [], {}]) {
      expect(formatAuditValue(value)).toBe("—");
    }
  });

  it("renders scalars", () => {
    expect(formatAuditValue("LED")).toBe("LED");
    expect(formatAuditValue(0)).toBe("0");
    expect(formatAuditValue(true)).toBe("Yes");
    expect(formatAuditValue(false)).toBe("No");
  });

  it("renders scalar lists as a comma list and structures as compact JSON", () => {
    expect(formatAuditValue(["Store A", "Store B"])).toBe("Store A, Store B");
    expect(formatAuditValue([{ id: 1 }])).toBe('[{"id":1}]');
    expect(formatAuditValue({ id: 1, name: "LED" })).toBe('{"id":1,"name":"LED"}');
  });

  it("pretty-prints payloads and survives circular values", () => {
    expect(formatAuditPayload({ a: 1 })).toBe('{\n  "a": 1\n}');
    const circular: Record<string, unknown> = {};
    circular.self = circular;
    expect(() => formatAuditValue(circular)).not.toThrow();
  });
});

describe("time helpers", () => {
  it("formats local date and time parts", () => {
    const iso = new Date(2026, 10, 30, 14, 5, 9).toISOString();
    expect(formatAuditTimestamp(iso)).toEqual({ date: "30 Nov 2026", time: "14:05:09" });
    expect(formatAuditTimestamp("not a date")).toEqual({ date: "—", time: "" });
  });

  it("formats relative times", () => {
    const now = Date.parse("2026-11-30T12:00:00Z");
    expect(formatRelativeTime("2026-11-30T11:59:50Z", now)).toBe("just now");
    expect(formatRelativeTime("2026-11-30T11:55:00Z", now)).toBe("5 minutes ago");
    expect(formatRelativeTime("2026-11-30T11:00:00Z", now)).toBe("1 hour ago");
    expect(formatRelativeTime("2026-11-27T12:00:00Z", now)).toBe("3 days ago");
    expect(formatRelativeTime("2026-12-01T12:00:00Z", now)).toBe("just now");
  });
});

describe("pagination helpers", () => {
  it("computes total pages and the range summary", () => {
    expect(auditTotalPages(0)).toBe(1);
    expect(auditTotalPages(101, 50)).toBe(3);
    expect(auditPageSummary(1, 0)).toBe("0 events");
    expect(auditPageSummary(1, 1)).toBe("1–1 of 1 event");
    expect(auditPageSummary(3, 1234, 50)).toBe("101–150 of 1,234 events");
    expect(auditPageSummary(25, 1234, 50)).toBe("1,201–1,234 of 1,234 events");
  });
});

describe("CSV export", () => {
  it("quotes cells and neutralises spreadsheet formulas", () => {
    expect(csvCell(null)).toBe("");
    expect(csvCell(42)).toBe("42");
    expect(csvCell(-5)).toBe("-5");
    expect(csvCell('He said "hi", then left')).toBe('"He said ""hi"", then left"');
    expect(csvCell("=HYPERLINK(\"x\")")).toBe("\"'=HYPERLINK(\"\"x\"\")\"");
    expect(csvCell("@cmd")).toBe("'@cmd");
  });

  it("builds a header row plus one row per event", () => {
    const csv = buildAuditCsv([makeEvent(), makeEvent({ id: 2, actor: null, actor_label: "System", success: false, status_code: 500 })]);
    expect(csv.startsWith("﻿")).toBe(true);
    const lines = csv.slice(1).split("\r\n");
    expect(lines).toHaveLength(3);
    expect(lines[0].split(",")[0]).toBe("Timestamp");
    expect(lines[1]).toContain('"Updated Item ""LED"""');
    expect(lines[1]).toContain("Ali Khan,ali,Store Keeper,Update");
    expect(lines[2]).toContain("System,,,Update");
    expect(lines[2]).toContain("Failed,500");
  });

  it("names the file after the export date", () => {
    expect(auditCsvFilename(new Date(2026, 0, 5))).toBe("audit-log-2026-01-05.csv");
  });
});
