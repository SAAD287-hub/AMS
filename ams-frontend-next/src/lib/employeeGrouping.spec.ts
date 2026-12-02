import { describe, expect, it } from "vitest";
import {
  buildEmployeeUnits,
  employeeInUnit,
  groupEmployeesByUnit,
  unitsByFamily,
  type GroupableEmployee,
  type GroupableLocation,
} from "./employeeGrouping";

const locations: GroupableLocation[] = [
  { id: 1, name: "NED University", code: "NED", kind: "Dept", depth: 0 },
  { id: 11, name: "CSIT Department", code: "DEPT-0001", kind: "Dept", depth: 1 },
  { id: 12, name: "Electrical Department", code: "DEPT-0002", kind: "Dept", depth: 1 },
  { id: 20, name: "Admin Block", code: "BLDG-0001", kind: "Bldg", depth: 1 },
];

function emp(id: number, units: number[], active = true, display?: string[]): GroupableEmployee {
  return {
    id,
    name: `E${id}`,
    is_active: active,
    standalone_locations: units,
    standalone_locations_display: display ?? units.map(u => `Unit ${u} (U-${u})`),
  };
}

describe("buildEmployeeUnits", () => {
  it("counts employees per unit, an employee in two units counting in both", () => {
    const units = buildEmployeeUnits([emp(1, [11]), emp(2, [11, 20]), emp(3, [20], false)], locations);

    expect(units.map(u => [u.key, u.total, u.active])).toEqual([
      ["unit:11", 2, 2],
      ["unit:20", 2, 1],
    ]);
  });

  it("orders university, departments, buildings, then other, then unassigned", () => {
    const units = buildEmployeeUnits(
      [emp(1, [20]), emp(2, [12]), emp(3, [1]), emp(4, [11]), emp(5, []), emp(6, [99], true, ["Workshop (WS-1)"])],
      locations,
    );

    expect(units.map(u => u.name)).toEqual([
      "NED University", "CSIT Department", "Electrical Department", "Admin Block", "Workshop", "Unassigned",
    ]);
    expect(units.find(u => u.id === 99)).toMatchObject({ code: "WS-1", family: "other" });
  });

  it("returns nothing for no employees", () => {
    expect(buildEmployeeUnits([], locations)).toEqual([]);
  });
});

describe("groupEmployeesByUnit", () => {
  const employees = [emp(1, [11]), emp(2, [11, 20]), emp(3, [])];
  const units = buildEmployeeUnits(employees, locations);

  it("groups every employee under each of their units", () => {
    const groups = groupEmployeesByUnit(employees, units);
    expect(groups.map(g => [g.unit.name, g.employees.map(e => e.id)])).toEqual([
      ["CSIT Department", [1, 2]],
      ["Admin Block", [2]],
      ["Unassigned", [3]],
    ]);
  });

  it("narrows to the selected unit", () => {
    expect(groupEmployeesByUnit(employees, units, "unit:20").map(g => g.unit.name)).toEqual(["Admin Block"]);
    expect(groupEmployeesByUnit(employees, units, "unassigned")[0].employees.map(e => e.id)).toEqual([3]);
  });

  it("drops groups emptied by other filters", () => {
    expect(groupEmployeesByUnit([employees[2]], units).map(g => g.unit.name)).toEqual(["Unassigned"]);
  });
});

describe("helpers", () => {
  it("matches employees to unit keys", () => {
    expect(employeeInUnit(emp(1, [11]), "all")).toBe(true);
    expect(employeeInUnit(emp(1, [11]), "unit:11")).toBe(true);
    expect(employeeInUnit(emp(1, [11]), "unit:12")).toBe(false);
    expect(employeeInUnit(emp(1, []), "unassigned")).toBe(true);
  });

  it("sections the rail by family without the unassigned bucket", () => {
    const units = buildEmployeeUnits([emp(1, [11]), emp(2, [20]), emp(3, [])], locations);
    expect(unitsByFamily(units).map(s => [s.label, s.units.map(u => u.name)])).toEqual([
      ["Departments", ["CSIT Department"]],
      ["Buildings", ["Admin Block"]],
    ]);
  });
});
