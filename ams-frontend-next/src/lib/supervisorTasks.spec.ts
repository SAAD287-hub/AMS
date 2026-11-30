/**
 * End-to-end verification of the seven supervisor-requested behaviours.
 *
 * This file covers the frontend side; backend coverage lives in
 * ``ams-backend/inventory/tests_supervisor_tasks.py``. Tasks 1, 2, 5 and 7
 * are enforced by the backend, so only their frontend symptoms are checked
 * here (e.g., that the stock-entry terminology module exports the revised
 * labels for task 6, or that CategoryModal exposes the subcategory prefix
 * UI for task 4).
 *
 *   3. Low stock threshold default = 1 + helper note
 *   4. Subcategory parent name auto-fill & read-only prefix
 *   5. Tracking type removed from subcategory form (+ moved to item form)
 *   6. Entry type terminology revised
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { buildCategoryCopilotValuePatch } from "../components/CategoryModal";
import { buildItemCopilotValuePatch } from "../components/ItemModuleViews";
import {
  ENTRY_DIRECTION_LABEL,
  ENTRY_DIRECTION_TOOLTIP,
  RELATED_ENTRY_LABEL,
  classifyRelatedEntry,
  formatStockEntryKind,
  formatStockEntryVerb,
} from "./stockEntryLabels";

const SRC_ROOT = resolve(__dirname, "..");

function readSource(relPath: string) {
  return readFileSync(resolve(SRC_ROOT, relPath), "utf8");
}

// =================================================================
//  TASK 3 — Low stock threshold default = 1 + inline helper note
// =================================================================
describe("Task 3: Low stock threshold default = 1 with helper note", () => {
  const itemSource = readSource("components/ItemModuleViews.tsx");

  it("initializes low_stock_threshold to '1' for a brand-new item", () => {
    // The default lives in a JSX-only state initializer. Guard it with a
    // source-level assertion so a silent rename or `|| '0'` flip is caught.
    expect(itemSource).toMatch(
      /low_stock_threshold:\s*item\?\.low_stock_threshold\s*==\s*null\s*\?\s*"1"/,
    );
  });

  it("renders the 'If you are not sure, leave it as 1' helper note", () => {
    expect(itemSource).toMatch(/If you are not sure,\s*leave it as 1/);
  });

  it("enforces the minimum of 1 at the input and validator level", () => {
    expect(itemSource).toMatch(/min=\{1\}/);
    expect(itemSource).toMatch(/Low-stock threshold must be at least 1/);
  });

  it("buildItemCopilotValuePatch stringifies a numeric low_stock_threshold", () => {
    const patch = buildItemCopilotValuePatch({ low_stock_threshold: 1 });
    expect(patch.low_stock_threshold).toBe("1");
  });
});

// =================================================================
//  TASK 4 — Subcategory parent name auto-filled & read-only
// =================================================================
describe("Task 4: Subcategory inherits parent name as a read-only prefix", () => {
  const modalSource = readSource("components/CategoryModal.tsx");

  it("renders a read-only label element for the parent name when creating a subcategory", () => {
    // The UI uses a visible read-only gray chip that holds the parent
    // name and an editable suffix input next to it.
    expect(modalSource).toMatch(/aria-label="Parent category name \(read-only\)"/);
    expect(modalSource).toMatch(/placeholder="Add further detail \(optional\)"/);
  });

  it("concatenates the parent name as a prefix on submit via toPayload", () => {
    // `toPayload` is module-private; check the source carries the
    // `${prefix} - ${trimmed}` concat pattern so a refactor cannot silently
    // drop the auto-prefix behaviour.
    expect(modalSource).toMatch(
      /const prefix = options\?\.namePrefix\?\.trim\(\)/,
    );
    expect(modalSource).toMatch(
      /prefix[\s\S]*\?\s*\(trimmed\s*\?\s*`\$\{prefix\}\s*-\s*\$\{trimmed\}`/,
    );
  });

  it("surfaces the 'Parent name is fixed' helper line in the hint prop", () => {
    expect(modalSource).toMatch(
      /Parent name is fixed\. Add further detail to make this subcategory unique/,
    );
  });
});

// =================================================================
//  TASK 5 — Tracking type removed from subcategory form
// =================================================================
describe("Task 5: Tracking type removed from subcategory create form", () => {
  it("buildCategoryCopilotValuePatch does not accept or surface tracking_type", () => {
    const patch = buildCategoryCopilotValuePatch({
      name: "x",
      tracking_type: "INDIVIDUAL",  // supplied — should be dropped silently
      parent_category: 1,
    });
    expect(patch).not.toHaveProperty("tracking_type");
    expect(patch.name).toBe("x");
    expect(patch.parent_category).toBe("1");
  });

  it("CategoryFormState has no tracking_type field in the modal source", () => {
    const modalSource = readSource("components/CategoryModal.tsx");
    // The category create form state must not re-introduce a tracking_type
    // field; a regression here would re-open the supervisor's concern.
    expect(modalSource).not.toMatch(/\btype CategoryFormState\s*=\s*\{[^}]*tracking_type/);
  });

  it("the item create form still asks for tracking_type as a required field", () => {
    const itemSource = readSource("components/ItemModuleViews.tsx");
    expect(itemSource).toMatch(/Select a tracking type for this item/);
    expect(itemSource).toMatch(/tracking[_-]type/i);
  });
});

// =================================================================
//  TASK 6 — Entry type terminology revised
// =================================================================
describe("Task 6: Stock-entry terminology uses plain-English labels", () => {
  it("replaces raw enum directions with Stock In / Stock Out / Rejection Return", () => {
    expect(ENTRY_DIRECTION_LABEL.ISSUE).toBe("Stock Out");
    expect(ENTRY_DIRECTION_LABEL.RECEIPT).toBe("Stock In");
    expect(ENTRY_DIRECTION_LABEL.RETURN).toBe("Rejection Return (automatic)");
  });

  it("direction tooltips explain each flow in storekeeper language", () => {
    for (const key of ["ISSUE", "RECEIPT", "RETURN"] as const) {
      expect(typeof ENTRY_DIRECTION_TOOLTIP[key]).toBe("string");
      expect(ENTRY_DIRECTION_TOOLTIP[key].length).toBeGreaterThan(0);
    }
  });

  it("formatStockEntryKind disambiguates transfer receipt vs rejection return", () => {
    expect(
      formatStockEntryKind({
        entry_type: "RETURN",
      }),
    ).toBe("Rejection Return (automatic)");

    expect(
      formatStockEntryKind({
        entry_type: "RECEIPT",
        reference_purpose: "AUTO_RECEIPT",
      }),
    ).toBe("Transfer Receipt");

    expect(
      formatStockEntryKind({
        entry_type: "ISSUE",
        issue_target: "STORE",
      }),
    ).toBe("Store Transfer");

    expect(
      formatStockEntryKind({
        entry_type: "ISSUE",
        issue_target: "PERSON",
      }),
    ).toBe("Issue to Employee");

    expect(
      formatStockEntryKind({
        entry_type: "ISSUE",
        issue_target: "LOCATION",
      }),
    ).toBe("Issue to Department");

    expect(
      formatStockEntryKind({
        entry_type: "RECEIPT",
        vendor: 1,
      }),
    ).toBe("Vendor Delivery");
  });

  it("labels stock generated by a completed inspection as an inspection receipt, not a return", () => {
    expect(formatStockEntryKind({ entry_type: "RECEIPT", inspection_certificate: 9 })).toBe("Inspection Receipt");
    expect(formatStockEntryVerb({ entry_type: "RECEIPT", inspection_certificate: 9 })).toBe("received");
    // the acknowledgement receipt of the onward transfer keeps its own kind
    expect(
      formatStockEntryKind({ entry_type: "RECEIPT", reference_purpose: "AUTO_RECEIPT", inspection_certificate: 9 }),
    ).toBe("Transfer Receipt");
    // a genuine department return is unchanged
    expect(formatStockEntryKind({ entry_type: "RECEIPT", return_source: "LOCATION" })).toBe("Return from Department");
  });

  it("formatStockEntryVerb returns an english verb aligned with each kind", () => {
    expect(formatStockEntryVerb({ entry_type: "ISSUE", issue_target: "STORE" }))
      .toBe("issued");
    expect(formatStockEntryVerb({ entry_type: "RECEIPT", vendor: 1 }))
      .toBe("delivered");
    expect(formatStockEntryVerb({ entry_type: "RETURN" }))
      .toBe("returned");
  });

  it("related-entry labels expose a human-readable relation description", () => {
    const labels = Object.values(RELATED_ENTRY_LABEL);
    expect(labels.every(l => typeof l === "string" && l.length > 0)).toBe(true);
    // Verify a few specific relations the supervisor flagged in the WhatsApp
    // thread so renames are caught.
    expect(labels.join(" | ").toLowerCase()).toMatch(/transfer|return|correction/);
  });

  it("classifyRelatedEntry returns a non-empty relation for a receiving transfer", () => {
    const relation = classifyRelatedEntry(
      {
        id: 1, entry_type: "ISSUE",
        reference_entry: null, reference_purpose: null,
      } as never,
      {
        id: 2, entry_type: "RECEIPT",
        reference_entry: 1, reference_purpose: "AUTO_RECEIPT",
      } as never,
    );
    expect(relation).toBeTruthy();
  });

  it("the stockEntryLabels module docstring forbids hardcoded raw-enum labels elsewhere", () => {
    const labelsSource = readSource("lib/stockEntryLabels.ts");
    expect(labelsSource).toMatch(
      /Nothing else in the[\s\S]*?frontend should hardcode "Receipt"\s*\/\s*"Issue"\s*\/\s*"Return"\s*\/\s*"Allocation"/,
    );
  });
});
