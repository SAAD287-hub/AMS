export function formatListSummary(
  total: number,
  pageStart: number,
  pageEnd: number,
  nounSingular: string,
  nounPlural: string,
): string {
  if (total === 0) return `No ${nounPlural}`;
  if (total === 1) return `1 ${nounSingular}`;
  if (pageStart === 1 && pageEnd === total) return `All ${total} ${nounPlural}`;
  // Use the word "to" instead of an en-dash so the summary doesn't visually
  // compress to "16-26 of 26" in mono/uppercase renders, which reads like a
  // single number (16) followed by a stray "of 26".
  return `Showing ${pageStart} to ${pageEnd} of ${total} ${nounPlural}`;
}

export interface User {
  id: number;
  username: string;
  first_name: string;
  last_name: string;
  email: string;
  employee_id: string;
  is_active: boolean;
  power_level: number; // 0=Global, 1=Scoped, 3=Personal
  is_superuser: boolean;
  is_staff: boolean;
  assigned_locations_display: string[];
  groups_display: string[];
  last_login: string | null;
  created_at?: string | null;
  avatar_url?: string | null;
}

export interface Location {
  id: number;
  name: string;
  code: string;
  kind: string;
  parent_id: number | null;
  depth: number;
  asset_count: number;
  item_count: number;
  custodian: string;
  is_active: boolean;
  children?: Location[];
}

export interface LocationRecord {
  id: number;
  name: string;
  code: string;
  parent_location: number | null;
  parent_location_display?: string | null;
  tags?: number[];
  tags_display?: LocationTagRecord[];
  location_type: string;
  description: string | null;
  address: string | null;
  in_charge: string | null;
  contact_number: string | null;
  is_active: boolean;
  is_store: boolean;
  is_standalone: boolean;
  is_main_store?: boolean | null;
  main_store_id?: number | null;
  main_store_display?: string | null;
  main_store_code?: string | null;
  root_main_store_id?: number | null;
  root_main_store_display?: string | null;
  hierarchy_level: number;
  updated_at: string;
  can_delete?: boolean;
  delete_blockers?: string[];
}

export interface LocationTagRecord {
  id: number;
  name: string;
  code: string;
  category: string;
  category_display?: string;
  label?: string;
  color: string;
  is_active: boolean;
}

export const LOCATION_TAG_CATEGORY_LABELS: Record<string, string> = {
  BUILDING: "Building",
  DEAN_FACULTY: "Dean Faculty",
  DEPARTMENT_NATURE: "Department Nature",
  CAMPUS_ZONE: "Campus Zone",
  USAGE_TYPE: "Usage Type",
  OTHER: "Other",
};

export function locationTagCategoryLabel(category: string) {
  return LOCATION_TAG_CATEGORY_LABELS[category] ?? category;
}

export const REGISTER_TYPE_FULL_NAMES: Record<"CSR" | "DSR" | "FFR", string> = {
  CSR: "Consumable Stock Register",
  DSR: "Dead Stock Register",
  FFR: "Furniture and Fixture Register",
};

export function registerTypeFullName(type: "CSR" | "DSR" | "FFR" | string | null | undefined): string {
  if (!type) return "";
  return REGISTER_TYPE_FULL_NAMES[type as "CSR" | "DSR" | "FFR"] ?? type;
}

export interface StockRegisterRecord {
  id: number;
  register_number: string;
  register_type: "CSR" | "DSR" | "FFR";
  store: number;
  store_name?: string | null;
  department?: { id: number; name: string } | null;
  is_active: boolean;
  closed_at?: string | null;
  closed_by?: number | null;
  closed_by_name?: string | null;
  closed_reason?: string | null;
  reopened_at?: string | null;
  reopened_by?: number | null;
  reopened_by_name?: string | null;
  reopened_reason?: string | null;
  created_at: string;
  updated_at: string;
  created_by_name?: string | null;
  can_delete?: boolean;
  delete_blockers?: string[];
}

export const LOCATION_TYPE_LABELS: Record<string, string> = {
  UNIVERSITY: "University",
  DEPARTMENT: "Department",
  BUILDING: "Building",
  ROOM: "Room",
  LAB: "Lab",
  JUNKYARD: "Junkyard",
  OFFICE: "Office",
  AV_HALL: "AV Hall",
  AUDITORIUM: "Auditorium",
  OTHER: "Other",
};

export function locationTypeLabel(type: string) {
  return LOCATION_TYPE_LABELS[type] ?? type;
}

export function buildLocationTree(locations: Location[]): Location[] {
  const byId: Record<number, Location> = {};
  locations.forEach((l) => {
    byId[l.id] = { ...l, children: [] };
  });
  const roots: Location[] = [];
  Object.values(byId).forEach((l) => {
    if (l.parent_id && byId[l.parent_id]) byId[l.parent_id].children!.push(l);
    else roots.push(l);
  });
  return roots;
}

export function tierMeta(power_level: number) {
  if (power_level === 0) return { label: "Global", desc: "Full University Access", color: "var(--tier-0)" };
  if (power_level === 1) return { label: "Scoped", desc: "Assigned Locations", color: "var(--tier-1)" };
  return { label: "Personal", desc: "No Assignment", color: "var(--tier-3)" };
}

export function relTime(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 1) return "Just now";
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.round(hrs / 24);
  if (days < 30) return `${days}d ago`;
  const months = Math.round(days / 30);
  if (months < 12) return `${months}mo ago`;
  return `${Math.round(months / 12)}y ago`;
}
