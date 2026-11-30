import { describe, expect, it } from "vitest";
import { reportMonogram } from "./reportMonogram";

describe("reportMonogram", () => {
  it("takes the first letters of the first two meaningful words", () => {
    expect(reportMonogram("Low Stock and Stock Risk")).toBe("LS");
    expect(reportMonogram("Procurement-to-Register Trace")).toBe("PR");
    expect(reportMonogram("Asset Adjustment / Disposal / Loss")).toBe("AA");
    expect(reportMonogram("Capitalization Pending")).toBe("CP");
  });

  it("gives every current report a distinct tag", () => {
    const titles = [
      "Inventory Position and Availability", "Low Stock and Stock Risk", "Pending Acknowledgement",
      "Asset Custody and Allocation", "Stock Movement Ledger", "Correction and Reversal Control",
      "Inspection Aging and Stage Compliance", "Procurement-to-Register Trace", "Capitalization Pending",
      "Fixed Asset Register and Depreciation Summary", "Asset Adjustment / Disposal / Loss", "University Asset Snapshot",
    ];
    const tags = titles.map(reportMonogram);
    expect(new Set(tags).size).toBe(titles.length);
  });
});
