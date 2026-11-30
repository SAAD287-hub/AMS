/**
 * Gap-filling unit tests for inspection UI helpers in `inspectionUi.ts`.
 *
 * `inspectionUi.spec.ts` already covers the big-ticket helpers (workflow
 * steps, audit entries, register coverage). This file picks up the smaller
 * helpers that the earlier spec skipped — label maps, date formatters,
 * normalisers, transition path, stage-required-permission, workflow
 * contract edge cases, and stage guidance copy — so that a renaming or
 * off-by-one change in any of these is caught by CI rather than by
 * production.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  INSPECTION_STAGE_LABELS,
  INSPECTION_STAGE_PILL,
  formatInspectionDate,
  formatInspectionDateShort,
  getCreateInspectionSubmitLabel,
  getInspectionStageDisplayLabel,
  getInspectionStageGuidance,
  getInspectionStageRequiredPermission,
  getInspectionStageTransitionPath,
  getInspectionWorkflowContract,
  canResumeInspectionEditor,
  normalizeInspectionList,
  relTime,
  requiresDepartmentalStockStage,
  type InspectionRecord,
} from "./inspectionUi";

const noopHasStage = (_stage: string) => false;
const allHasStage = (_stage: string) => true;

function makeInspection(partial: Partial<InspectionRecord> = {}): InspectionRecord {
  // Only the fields the helpers under test look at are supplied; everything
  // else is nulled out to catch any helper that reads an unmentioned field.
  return {
    id: 1,
    contract_no: "TEST-1",
    department: 1,
    department_name: "Test Dept",
    department_hierarchy_level: 1,
    stage: "DRAFT",
    status: "DRAFT",
    items: [],
    ...partial,
  } as unknown as InspectionRecord;
}

describe("stage label and pill maps", () => {
  it("has a human label for every known stage, and nothing extra", () => {
    const stages = [
      "DRAFT", "STOCK_DETAILS", "CENTRAL_REGISTER",
      "FINANCE_REVIEW", "SIGNED_CERTIFICATE", "COMPLETED", "REJECTED",
    ];
    expect(Object.keys(INSPECTION_STAGE_LABELS).sort()).toEqual([...stages].sort());
    expect(Object.keys(INSPECTION_STAGE_PILL).sort()).toEqual([...stages].sort());
    // Terminal stages must be visually distinct from active ones. We only
    // assert "they carry a non-empty label" — the actual copy can drift.
    for (const stage of stages) {
      expect(INSPECTION_STAGE_LABELS[stage as keyof typeof INSPECTION_STAGE_LABELS]).toBeTruthy();
      expect(INSPECTION_STAGE_PILL[stage as keyof typeof INSPECTION_STAGE_PILL]).toBeTruthy();
    }
  });
});

describe("normalizeInspectionList", () => {
  it("passes an array through unchanged", () => {
    const arr = [makeInspection({ id: 1 }), makeInspection({ id: 2 })];
    expect(normalizeInspectionList(arr)).toBe(arr);
  });

  it("extracts results from a paginated response", () => {
    const paged = {
      count: 2, next: null, previous: null,
      results: [makeInspection({ id: 10 }), makeInspection({ id: 11 })],
    };
    expect(normalizeInspectionList(paged)).toEqual(paged.results);
  });
});

describe("requiresDepartmentalStockStage", () => {
  it("is false for root-level (hierarchy_level == 0) departments", () => {
    expect(requiresDepartmentalStockStage({ department_hierarchy_level: 0 })).toBe(false);
  });
  it("is true for any sub-department", () => {
    expect(requiresDepartmentalStockStage({ department_hierarchy_level: 1 })).toBe(true);
    expect(requiresDepartmentalStockStage({ department_hierarchy_level: 4 })).toBe(true);
  });
});

describe("getCreateInspectionSubmitLabel", () => {
  it("skips directly to central register for the main university", () => {
    expect(getCreateInspectionSubmitLabel(0)).toBe("Submit to Central Store");
  });
  it("routes through stock details for a department", () => {
    expect(getCreateInspectionSubmitLabel(1)).toBe("Submit to Stock Details");
  });
  it("defaults to the departmental label when hierarchy level is unknown", () => {
    expect(getCreateInspectionSubmitLabel(null)).toBe("Submit to Stock Details");
    expect(getCreateInspectionSubmitLabel(undefined)).toBe("Submit to Stock Details");
  });
});

describe("getInspectionStageDisplayLabel", () => {
  it("shows Cancelled for a REJECTED stage with CANCELLED status", () => {
    expect(getInspectionStageDisplayLabel({ stage: "REJECTED", status: "CANCELLED" }))
      .toBe("Cancelled");
  });

  it("uses the human label for a known stage", () => {
    expect(getInspectionStageDisplayLabel({ stage: "STOCK_DETAILS", status: "IN_PROGRESS" }))
      .toBe(INSPECTION_STAGE_LABELS.STOCK_DETAILS);
  });

  it("title-cases an unknown stage string as a defensive fallback", () => {
    expect(getInspectionStageDisplayLabel({ stage: "LEGACY_MIGRATION_STAGE", status: "IN_PROGRESS" }))
      .toBe("Legacy Migration Stage");
  });

  it("returns Unknown Stage for a null stage", () => {
    expect(getInspectionStageDisplayLabel({ stage: null, status: null }))
      .toBe("Unknown Stage");
  });
});

describe("getInspectionStageTransitionPath", () => {
  it("maps each active stage to its correct @action url suffix", () => {
    expect(getInspectionStageTransitionPath({ stage: "DRAFT" })).toBe("initiate");
    expect(getInspectionStageTransitionPath({ stage: "STOCK_DETAILS" })).toBe("submit_to_central_register");
    expect(getInspectionStageTransitionPath({ stage: "CENTRAL_REGISTER" })).toBe("submit_to_finance_review");
    expect(getInspectionStageTransitionPath({ stage: "FINANCE_REVIEW" })).toBe("submit_to_signed_certificate");
    expect(getInspectionStageTransitionPath({ stage: "SIGNED_CERTIFICATE" })).toBe("complete");
  });

  it("has no transition out of COMPLETED or REJECTED", () => {
    expect(getInspectionStageTransitionPath({ stage: "COMPLETED" })).toBeNull();
    expect(getInspectionStageTransitionPath({ stage: "REJECTED" })).toBeNull();
  });
});

describe("getInspectionStageRequiredPermission", () => {
  it("maps each active stage to its workflow permission codename", () => {
    expect(getInspectionStageRequiredPermission("DRAFT")).toBe("initiate_inspection");
    expect(getInspectionStageRequiredPermission("STOCK_DETAILS")).toBe("fill_stock_details");
    expect(getInspectionStageRequiredPermission("CENTRAL_REGISTER")).toBe("fill_central_register");
    expect(getInspectionStageRequiredPermission("FINANCE_REVIEW")).toBe("review_finance");
    // Stage 5 is owned by the initiator / stock-details filler, not a role.
    expect(getInspectionStageRequiredPermission("SIGNED_CERTIFICATE")).toBeNull();
  });
  it("has no stage permission for terminal stages", () => {
    expect(getInspectionStageRequiredPermission("COMPLETED")).toBeNull();
    expect(getInspectionStageRequiredPermission("REJECTED")).toBeNull();
  });
});

describe("getInspectionWorkflowContract — blocked reasons", () => {
  const baseCert = makeInspection({
    stage: "CENTRAL_REGISTER",
    status: "IN_PROGRESS",
    department_hierarchy_level: 1,
  });

  it("blocks when a terminal stage is reached (COMPLETED)", () => {
    const c = getInspectionWorkflowContract(
      { ...baseCert, stage: "COMPLETED" },
      { canManage: true, hasStage: allHasStage },
    );
    expect(c.canAdvance).toBe(false);
    expect(c.blockedReason).toMatch(/completed/i);
    expect(c.nextStage).toBeNull();
    expect(c.transition).toBeNull();
  });

  it("blocks when another transition is already running (busyAction)", () => {
    const c = getInspectionWorkflowContract(
      baseCert,
      { canManage: true, hasStage: allHasStage, busyAction: "complete" },
    );
    expect(c.canAdvance).toBe(false);
    expect(c.blockedReason).toContain("busy");
  });

  it("blocks past DRAFT without manage capability", () => {
    const c = getInspectionWorkflowContract(
      baseCert,
      { canManage: false, hasStage: allHasStage },
    );
    expect(c.canAdvance).toBe(false);
    expect(c.blockedReason).toMatch(/manage/i);
  });

  it("blocks when the required stage permission is missing", () => {
    const c = getInspectionWorkflowContract(
      baseCert,
      { canManage: true, hasStage: noopHasStage },
    );
    expect(c.canAdvance).toBe(false);
    expect(c.blockedReason).toContain("fill_central_register");
    expect(c.hasRequiredStageCapability).toBe(false);
  });

  it("unblocks when manage + stage capability are both present", () => {
    const c = getInspectionWorkflowContract(
      baseCert,
      { canManage: true, hasStage: allHasStage },
    );
    expect(c.canAdvance).toBe(true);
    expect(c.blockedReason).toBeNull();
    expect(c.transition).toBe("submit_to_finance_review");
    expect(c.nextStage).toBe("FINANCE_REVIEW");
  });
});

describe("getInspectionStageGuidance", () => {
  it("returns distinct, non-empty guidance for each active stage", () => {
    const stages = ["DRAFT", "STOCK_DETAILS", "CENTRAL_REGISTER", "FINANCE_REVIEW"] as const;
    const guidances = stages.map(stage =>
      getInspectionStageGuidance(makeInspection({ stage })),
    );
    for (const g of guidances) {
      expect(typeof g).toBe("string");
      expect(g.length).toBeGreaterThan(0);
    }
    // No two stages should share the same guidance copy.
    expect(new Set(guidances).size).toBe(guidances.length);
  });
});

describe("date formatting helpers", () => {
  it("formatInspectionDate returns '-' for falsy input", () => {
    expect(formatInspectionDate(null)).toBe("-");
    expect(formatInspectionDate(undefined)).toBe("-");
    expect(formatInspectionDate("")).toBe("-");
  });

  it("formatInspectionDate returns a GB-formatted date string with the year", () => {
    const rendered = formatInspectionDate("2026-05-25T09:00:00.000Z");
    expect(rendered).toMatch(/2026/);
    expect(rendered).toMatch(/May/);
    expect(rendered).toMatch(/25/);
  });

  it("formatInspectionDateShort returns '-' for falsy input", () => {
    expect(formatInspectionDateShort(null)).toBe("-");
    expect(formatInspectionDateShort(undefined)).toBe("-");
  });

  it("formatInspectionDateShort omits the year", () => {
    const rendered = formatInspectionDateShort("2026-05-25T09:00:00.000Z");
    expect(rendered).toMatch(/May/);
    expect(rendered).not.toMatch(/2026/);
  });
});

describe("relTime", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-06-01T12:00:00.000Z"));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("returns 'just now' for timestamps less than a minute old", () => {
    expect(relTime("2026-06-01T11:59:40.000Z")).toBe("just now");
  });

  it("returns minutes-ago for timestamps in the last hour", () => {
    expect(relTime("2026-06-01T11:45:00.000Z")).toBe("15m ago");
  });

  it("returns hours-ago for timestamps in the last day", () => {
    expect(relTime("2026-06-01T09:00:00.000Z")).toBe("3h ago");
  });

  it("returns days-ago for timestamps in the last month", () => {
    expect(relTime("2026-05-25T12:00:00.000Z")).toBe("7d ago");
  });

  it("falls back to an absolute date for anything beyond a month", () => {
    // ~60 days old -> absolute date (e.g. "02 Apr 26")
    const rendered = relTime("2026-04-02T12:00:00.000Z");
    expect(rendered).toMatch(/Apr/);
    expect(rendered).toMatch(/\d{2}/);
  });
});

describe("Signed Certificate stage is owned by a person, not a role", () => {
  const allStages = () => true;

  it("lets only the server-approved owner act, whatever roles they hold", () => {
    expect(canResumeInspectionEditor({ stage: "SIGNED_CERTIFICATE", can_act_signed_certificate: true }, false, () => false)).toBe(true);
    expect(canResumeInspectionEditor({ stage: "SIGNED_CERTIFICATE", can_act_signed_certificate: false }, true, allStages)).toBe(false);
    expect(canResumeInspectionEditor({ stage: "SIGNED_CERTIFICATE" }, true, allStages)).toBe(false);
  });

  it("blocks the workflow contract for anyone else and explains why", () => {
    const base = { id: 9, stage: "SIGNED_CERTIFICATE" as const, status: "IN_PROGRESS", department_hierarchy_level: 1 };

    const outsider = getInspectionWorkflowContract({ ...base, can_act_signed_certificate: false }, { canManage: true, hasStage: allStages });
    expect(outsider.canAdvance).toBe(false);
    expect(outsider.blockedReason).toMatch(/initiated this inspection/);

    const owner = getInspectionWorkflowContract({ ...base, can_act_signed_certificate: true }, { canManage: false, hasStage: () => false });
    expect(owner.canAdvance).toBe(true);
    expect(owner.transition).toBe("complete");
    expect(owner.nextStage).toBe("COMPLETED");
  });
});
