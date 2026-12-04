import { describe, expect, it } from "vitest";

import { minimalCsvCell, neutralizeCsvFormula, quotedCsvCell } from "./csv";

describe("neutralizeCsvFormula (audit M-16)", () => {
  it("turns cells a spreadsheet would evaluate into text", () => {
    expect(neutralizeCsvFormula("=1+1")).toBe("'=1+1");
    expect(neutralizeCsvFormula('=HYPERLINK("http://x","click")')).toBe('\'=HYPERLINK("http://x","click")');
    expect(neutralizeCsvFormula("+cmd|' /C calc'!A0")).toBe("'+cmd|' /C calc'!A0");
    expect(neutralizeCsvFormula("-2+3")).toBe("'-2+3");
    expect(neutralizeCsvFormula("@SUM(A1)")).toBe("'@SUM(A1)");
    expect(neutralizeCsvFormula("\t=1")).toBe("'\t=1");
    expect(neutralizeCsvFormula("-")).toBe("'-");
  });

  it("leaves ordinary text and plain numbers alone", () => {
    expect(neutralizeCsvFormula("Laptop")).toBe("Laptop");
    expect(neutralizeCsvFormula("")).toBe("");
    expect(neutralizeCsvFormula("-5")).toBe("-5");
    expect(neutralizeCsvFormula("-1,250.5")).toBe("-1,250.5");
    expect(neutralizeCsvFormula("+12")).toBe("+12");
    expect(neutralizeCsvFormula("a=b")).toBe("a=b");
  });
});

describe("CSV cell helpers", () => {
  it("quotedCsvCell quotes every cell and neutralises formulas", () => {
    expect(quotedCsvCell("=1+1")).toBe("\"'=1+1\"");
    expect(quotedCsvCell('Chair "A"')).toBe('"Chair ""A"""');
    expect(quotedCsvCell(-3)).toBe('"-3"');
  });

  it("minimalCsvCell quotes only when needed and neutralises formulas", () => {
    expect(minimalCsvCell("=1+1")).toBe("'=1+1");
    expect(minimalCsvCell("@x,y")).toBe("\"'@x,y\"");
    expect(minimalCsvCell("Store Keeper")).toBe("Store Keeper");
    expect(minimalCsvCell(null)).toBe("");
    expect(minimalCsvCell(7)).toBe("7");
  });
});
