import { describe, expect, it } from "vitest";
import type { InspectionStage } from "./inspectionUi";
import {
  dayInRange,
  inspectionDayKey,
  inspectionSectionForStage,
  IN_PROGRESS_STAGES,
  sectionFromStageParam,
} from "./inspectionListFilters";

describe("sectionFromStageParam", () => {
  it("opens the section a notification link points at", () => {
    expect(sectionFromStageParam("COMPLETED")).toEqual({ section: "completed", stage: "all" });
    expect(sectionFromStageParam("REJECTED")).toEqual({ section: "cancelled", stage: "all" });
    expect(sectionFromStageParam("FINANCE_REVIEW")).toEqual({ section: "in_progress", stage: "FINANCE_REVIEW" });
  });

  it("falls back to everything in progress", () => {
    expect(sectionFromStageParam(null)).toEqual({ section: "in_progress", stage: "all" });
    expect(sectionFromStageParam("bogus")).toEqual({ section: "in_progress", stage: "all" });
  });
});

const record = (overrides: Partial<Record<"date" | "date_of_inspection" | "contract_date" | "created_at", string | null>> = {}) => ({
  date: "2026-11-30",
  date_of_inspection: null,
  contract_date: "2026-11-28",
  created_at: "2026-11-30T10:15:00Z",
  ...overrides,
});

describe("inspectionSectionForStage", () => {
  it("puts every workflow stage under in progress", () => {
    for (const stage of IN_PROGRESS_STAGES) {
      expect(inspectionSectionForStage(stage)).toBe("in_progress");
    }
  });

  it("separates completed and closed inspections", () => {
    expect(inspectionSectionForStage("COMPLETED")).toBe("completed");
    expect(inspectionSectionForStage("REJECTED" as InspectionStage)).toBe("cancelled");
  });
});

describe("inspectionDayKey", () => {
  it("uses date-only fields as stored", () => {
    expect(inspectionDayKey(record(), "date")).toBe("2026-11-30");
    expect(inspectionDayKey(record(), "contract_date")).toBe("2026-11-28");
  });

  it("returns null when the field is empty", () => {
    expect(inspectionDayKey(record(), "date_of_inspection")).toBeNull();
  });

  it("reads created_at in the viewer's local day", () => {
    const created = "2026-11-30T23:30:00Z";
    const local = new Date(created);
    const expected = `${local.getFullYear()}-${String(local.getMonth() + 1).padStart(2, "0")}-${String(local.getDate()).padStart(2, "0")}`;
    expect(inspectionDayKey(record({ created_at: created }), "created_at")).toBe(expected);
  });
});

describe("dayInRange", () => {
  it("passes everything when no bound is set", () => {
    expect(dayInRange(null, "", "")).toBe(true);
  });

  it("is inclusive on both ends", () => {
    expect(dayInRange("2026-11-30", "2026-11-30", "2026-11-30")).toBe(true);
    expect(dayInRange("2026-11-29", "2026-11-30", "")).toBe(false);
    expect(dayInRange("2026-12-01", "", "2026-11-30")).toBe(false);
  });

  it("drops records without a date once a bound is set", () => {
    expect(dayInRange(null, "2026-11-30", "")).toBe(false);
  });
});
