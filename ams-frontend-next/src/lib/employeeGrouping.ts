/**
 * Organise employees by the units (departments, buildings, ...) they are
 * assigned to, for the Employees page's unit rail and grouped table.
 */

export interface GroupableEmployee {
  id: number;
  name: string;
  is_active: boolean;
  standalone_locations: number[];
  standalone_locations_display: string[];
}

export interface GroupableLocation {
  id: number;
  name: string;
  code: string;
  /** Short kind label from the page, e.g. "Dept", "Bldg". */
  kind: string;
  depth: number;
}

export type UnitFamily = "university" | "department" | "building" | "other";

export const UNIT_FAMILY_LABELS: Record<UnitFamily, string> = {
  university: "University-wide",
  department: "Departments",
  building: "Buildings",
  other: "Other units",
};

const FAMILY_ORDER: UnitFamily[] = ["university", "department", "building", "other"];

export interface EmployeeUnit {
  /** "unit:<id>" for a location, "unassigned" for nobody's unit. */
  key: string;
  id: number | null;
  name: string;
  code: string;
  family: UnitFamily;
  total: number;
  active: number;
}

export const UNASSIGNED_KEY = "unassigned";
export const ALL_UNITS_KEY = "all";

export function unitKey(id: number) {
  return `unit:${id}`;
}

function familyOf(location: GroupableLocation | undefined): UnitFamily {
  if (!location) return "other";
  if (location.depth === 0) return "university";
  if (location.kind === "Dept") return "department";
  if (location.kind === "Bldg") return "building";
  return "other";
}

/** "CSIT Department (DEPT-0001)" -> { name: "CSIT Department", code: "DEPT-0001" } */
function splitDisplay(display: string | undefined): { name: string; code: string } {
  if (!display) return { name: "", code: "" };
  const match = /^(.*)\s+\(([^()]+)\)\s*$/.exec(display);
  return match ? { name: match[1].trim(), code: match[2].trim() } : { name: display.trim(), code: "" };
}

/**
 * Every unit that has at least one employee, plus "Unassigned" when someone
 * has no unit. An employee in two units counts in both. Sorted by family
 * (university, departments, buildings, other) then name.
 */
export function buildEmployeeUnits(
  employees: GroupableEmployee[],
  locations: GroupableLocation[],
): EmployeeUnit[] {
  const byId = new Map(locations.map(location => [location.id, location]));
  const units = new Map<string, EmployeeUnit>();
  let unassigned: EmployeeUnit | null = null;

  for (const employee of employees) {
    const ids = employee.standalone_locations ?? [];
    if (ids.length === 0) {
      unassigned ??= { key: UNASSIGNED_KEY, id: null, name: "Unassigned", code: "", family: "other", total: 0, active: 0 };
      unassigned.total += 1;
      if (employee.is_active) unassigned.active += 1;
      continue;
    }
    ids.forEach((id, index) => {
      const key = unitKey(id);
      let unit = units.get(key);
      if (!unit) {
        const location = byId.get(id);
        const fallback = splitDisplay(employee.standalone_locations_display?.[index]);
        unit = {
          key,
          id,
          name: location?.name ?? (fallback.name || `Unit #${id}`),
          code: location?.code ?? fallback.code,
          family: familyOf(location),
          total: 0,
          active: 0,
        };
        units.set(key, unit);
      }
      unit.total += 1;
      if (employee.is_active) unit.active += 1;
    });
  }

  const sorted = [...units.values()].sort((a, b) =>
    FAMILY_ORDER.indexOf(a.family) - FAMILY_ORDER.indexOf(b.family) || a.name.localeCompare(b.name),
  );
  return unassigned ? [...sorted, unassigned] : sorted;
}

export function employeeInUnit(employee: GroupableEmployee, key: string) {
  if (key === ALL_UNITS_KEY) return true;
  const ids = employee.standalone_locations ?? [];
  if (key === UNASSIGNED_KEY) return ids.length === 0;
  return ids.some(id => unitKey(id) === key);
}

export interface EmployeeGroup<T extends GroupableEmployee> {
  unit: EmployeeUnit;
  employees: T[];
}

/**
 * Split `employees` into unit groups, in the order of `units`. With a single
 * unit selected only that group is returned. Employees keep their incoming
 * order inside each group.
 */
export function groupEmployeesByUnit<T extends GroupableEmployee>(
  employees: T[],
  units: EmployeeUnit[],
  selectedKey: string = ALL_UNITS_KEY,
): EmployeeGroup<T>[] {
  const wanted = selectedKey === ALL_UNITS_KEY ? units : units.filter(unit => unit.key === selectedKey);
  return wanted
    .map(unit => ({ unit, employees: employees.filter(employee => employeeInUnit(employee, unit.key)) }))
    .filter(group => group.employees.length > 0);
}

/** Group units by family for the rail, dropping empty families. */
export function unitsByFamily(units: EmployeeUnit[]) {
  return FAMILY_ORDER
    .map(family => ({
      family,
      label: UNIT_FAMILY_LABELS[family],
      units: units.filter(unit => unit.family === family && unit.key !== UNASSIGNED_KEY),
    }))
    .filter(section => section.units.length > 0);
}
