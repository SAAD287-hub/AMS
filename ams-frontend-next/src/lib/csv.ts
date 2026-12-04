/**
 * Spreadsheet formula neutralising for CSV exports (audit M-16).
 *
 * Excel and LibreOffice evaluate a cell that starts with `=`, `+`, `-`, `@`,
 * a tab or a carriage return as a formula. Exported cells carry
 * user-entered text (item, location and person names), so such a cell gets
 * a leading apostrophe and is shown as text. Plain numbers such as `-5` or
 * `-1,250.5` cannot run anything and are left as they are.
 */
const FORMULA_START = /^[=+\-@\t\r]/;
const PLAIN_NUMBER = /^[+-]?(\d{1,3}(,\d{3})+|\d+)?(\.\d+)?$/;

export function neutralizeCsvFormula(text: string): string {
  if (!FORMULA_START.test(text) || (text.length > 1 && PLAIN_NUMBER.test(text))) return text;
  return `'${text}`;
}

/** A cell that is always quoted (reports and distribution exports). */
export function quotedCsvCell(value: string | number): string {
  const text = typeof value === "number" ? String(value) : neutralizeCsvFormula(value);
  return `"${text.replace(/"/g, '""')}"`;
}

/** A cell that is quoted only when it has to be (role export). */
export function minimalCsvCell(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return "";
  const text = typeof value === "number" ? String(value) : neutralizeCsvFormula(value);
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}
