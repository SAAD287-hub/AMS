import type { InspectionStage } from "@/lib/inspectionUi";

export type InspectionSection = "in_progress" | "completed" | "cancelled";

export const INSPECTION_SECTIONS: { value: InspectionSection; label: string }[] = [
  { value: "in_progress", label: "In progress" },
  { value: "completed", label: "Completed" },
  { value: "cancelled", label: "Cancelled / Rejected" },
];

export const IN_PROGRESS_STAGES: InspectionStage[] = [
  "DRAFT",
  "STOCK_DETAILS",
  "CENTRAL_REGISTER",
  "FINANCE_REVIEW",
  "SIGNED_CERTIFICATE",
];

export function isInspectionSection(value: unknown): value is InspectionSection {
  return value === "in_progress" || value === "completed" || value === "cancelled";
}

export function inspectionSectionForStage(stage: InspectionStage): InspectionSection {
  if (stage === "COMPLETED") return "completed";
  if (stage === "REJECTED") return "cancelled";
  return "in_progress";
}

/**
 * Links such as `/inspections?stage=FINANCE_REVIEW` open the matching section;
 * a workflow stage also preselects the stage filter inside "In progress".
 */
export function sectionFromStageParam(
  param: string | null,
): { section: InspectionSection; stage: InspectionStage | "all" } {
  if (param === "COMPLETED") return { section: "completed", stage: "all" };
  if (param === "REJECTED") return { section: "cancelled", stage: "all" };
  if (param && (IN_PROGRESS_STAGES as string[]).includes(param)) {
    return { section: "in_progress", stage: param as InspectionStage };
  }
  return { section: "in_progress", stage: "all" };
}

export type InspectionDateField = "date" | "date_of_inspection" | "contract_date" | "created_at";

export const INSPECTION_DATE_FIELDS: { value: InspectionDateField; label: string }[] = [
  { value: "created_at", label: "Created on" },
  { value: "date", label: "Certificate date" },
  { value: "date_of_inspection", label: "Inspection date" },
  { value: "contract_date", label: "Contract date" },
];

export const DEFAULT_INSPECTION_DATE_FIELD: InspectionDateField = "created_at";

export function isInspectionDateField(value: unknown): value is InspectionDateField {
  return INSPECTION_DATE_FIELDS.some(field => field.value === value);
}

const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;

/**
 * The calendar day (YYYY-MM-DD) an inspection falls on for the chosen field.
 * Date-only fields are used as stored: parsing them with `new Date` would read
 * them as UTC midnight and could shift them a day. `created_at` is a timestamp,
 * so it is converted to the viewer's local day.
 */
export function inspectionDayKey(
  inspection: { [K in InspectionDateField]?: string | null },
  field: InspectionDateField,
): string | null {
  const raw = inspection[field];
  if (!raw) return null;
  const head = raw.slice(0, 10);
  if (field !== "created_at" && DATE_ONLY.test(head)) return head;
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return null;
  const month = String(parsed.getMonth() + 1).padStart(2, "0");
  const day = String(parsed.getDate()).padStart(2, "0");
  return `${parsed.getFullYear()}-${month}-${day}`;
}

/** Inclusive range check on YYYY-MM-DD strings; an empty bound is open. */
export function dayInRange(day: string | null, from: string, to: string): boolean {
  if (!from && !to) return true;
  if (!day) return false;
  if (from && day < from) return false;
  if (to && day > to) return false;
  return true;
}
