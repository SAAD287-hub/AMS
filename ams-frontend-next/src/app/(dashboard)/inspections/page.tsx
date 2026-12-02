"use client";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { useRouter, useSearchParams } from "next/navigation";
import { ListPagination } from "@/components/ListPagination";
import { MultiSelectFilter } from "@/components/MultiSelectFilter";
import { ThemedSelect } from "@/components/ThemedSelect";
import { Topbar } from "@/components/Topbar";
import { formatListSummary } from "@/lib/userUiShared";
import {
  InspectionIcon,
  InspectionModal,
  InspectionStagePill,
  RejectInspectionModal,
} from "@/components/inspections/InspectionDialogs";
import { apiFetch, ApiError } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { useClientPagination } from "@/lib/listPagination";
import { useCapabilities } from "@/contexts/CapabilitiesContext";
import { useCopilotAction } from "@/hooks/useCopilotAction";
import { useCopilotListControls } from "@/hooks/useCopilotListControls";
import { useCopilotReadable } from "@/hooks/useCopilotReadable";
import {
  consumePendingOpen,
  SAME_PAGE_OPEN_EVENT,
} from "@/lib/copilotPendingAction";
import {
  API_BASE,
  formatInspectionDate,
  formatInspectionDateShort,
  type InspectionRecord,
  type InspectionLocationOption,
  INSPECTION_STAGE_LABELS,
  normalizeInspectionList,
  relTime,
} from "@/lib/inspectionUi";
import {
  buildCopilotListContext,
  buildInspectionWorkflowContext,
} from "@/lib/copilotPageContext";
import { Button } from "@/components/ui/button";
import {
  dayInRange,
  DEFAULT_INSPECTION_DATE_FIELD,
  INSPECTION_DATE_FIELDS,
  INSPECTION_SECTIONS,
  inspectionDayKey,
  inspectionSectionForStage,
  IN_PROGRESS_STAGES,
  isInspectionDateField,
  isInspectionSection,
  sectionFromStageParam,
  type InspectionDateField,
  type InspectionSection,
} from "@/lib/inspectionListFilters";
import styles from "./inspections.module.css";

const busyActionStyle = { opacity: 0.75, cursor: "wait" } as const;
const unavailableActionStyle = {
  opacity: 0.55,
  cursor: "not-allowed",
} as const;
const INSPECTIONS_PAGE_SIZE = 12;

function DensityToggle({
  density,
  setDensity,
}: {
  density: "compact" | "balanced" | "comfortable";
  setDensity: (density: "compact" | "balanced" | "comfortable") => void;
}) {
  return (
    <div className="seg">
      {(["compact", "balanced", "comfortable"] as const).map((option) => (
        <button
          type="button"
          key={option}
          className={"seg-btn" + (density === option ? " active" : "")}
          onClick={() => setDensity(option)}
        >
          {option.charAt(0).toUpperCase() + option.slice(1)}
        </button>
      ))}
    </div>
  );
}

function InspectionRowActions({
  inspection,
  canCancel,
  canFull,
  busy,
  onCancel,
  onDelete,
  onViewPdf,
}: {
  inspection: InspectionRecord;
  canCancel: boolean;
  canFull: boolean;
  busy: boolean;
  onCancel: () => void;
  onDelete: () => void;
  onViewPdf: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [menuPos, setMenuPos] = useState<{ top: number; left: number } | null>(null);
  const moreRef = useRef<HTMLDivElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const canDelete = canFull && inspection.stage === "DRAFT";

  const closeMenu = useCallback(() => {
    setOpen(false);
    setMenuPos(null);
  }, []);

  const updateMenuPosition = useCallback(() => {
    const wrapper = moreRef.current;
    const menu = menuRef.current;
    if (!wrapper) return;

    const wrapperRect = wrapper.getBoundingClientRect();
    const menuWidth = menu?.offsetWidth ?? 180;
    const menuHeight = menu?.offsetHeight ?? menu?.scrollHeight ?? 160;
    const gap = 4;
    const viewportW = window.innerWidth;
    const viewportH = window.innerHeight;

    const spaceBelow = viewportH - wrapperRect.bottom;
    const openUp = spaceBelow < menuHeight + gap && wrapperRect.top > menuHeight + gap;

    const top = openUp
      ? Math.max(8, wrapperRect.top - menuHeight - gap)
      : Math.min(viewportH - menuHeight - 8, wrapperRect.bottom + gap);
    const rawLeft = wrapperRect.right - menuWidth;
    const left = Math.max(8, Math.min(viewportW - menuWidth - 8, rawLeft));

    setMenuPos({ top, left });
  }, []);

  useEffect(() => {
    if (busy) closeMenu();
  }, [busy, closeMenu]);

  useLayoutEffect(() => {
    if (!open) return;
    updateMenuPosition();

    const handlePosition = (event?: Event) => {
      if (event && menuRef.current && event.target instanceof Node && menuRef.current.contains(event.target)) {
        return;
      }
      updateMenuPosition();
    };
    window.addEventListener("resize", handlePosition);
    window.addEventListener("scroll", handlePosition, true);

    return () => {
      window.removeEventListener("resize", handlePosition);
      window.removeEventListener("scroll", handlePosition, true);
    };
  }, [open, updateMenuPosition]);

  useEffect(() => {
    if (!open) return;
    const handleClickOutside = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (menuRef.current?.contains(target)) return;
      if (moreRef.current?.contains(target)) return;
      closeMenu();
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeMenu();
    };
    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [open, closeMenu]);

  return (
    <div className="row-actions" onClick={(event) => event.stopPropagation()}>
      <div className="row-action-more" ref={moreRef}>
        <Button
          type="button"
          variant="ghost" size="xs"
          onClick={() => setOpen((prev) => !prev)}
          disabled={busy}
          style={busy ? busyActionStyle : undefined}
        >
          <InspectionIcon
            d={
              <>
                <circle cx="12" cy="5" r="1" fill="currentColor" />
                <circle cx="12" cy="12" r="1" fill="currentColor" />
                <circle cx="12" cy="19" r="1" fill="currentColor" />
              </>
            }
            size={14}
          />
        </Button>
        {open && typeof document !== "undefined" && createPortal(
          <div
            ref={menuRef}
            className="row-menu row-menu-fixed"
            style={{
              top: menuPos?.top ?? -9999,
              left: menuPos?.left ?? -9999,
              visibility: menuPos ? "visible" : "hidden",
            }}
          >
            <button
              type="button"
              className="row-menu-item"
              onClick={() => {
                closeMenu();
                onViewPdf();
              }}
            >
              Open PDF
            </button>
            {canCancel &&
            !["COMPLETED", "REJECTED", "DRAFT"].includes(inspection.stage) ? (
              <button
                type="button"
                className="row-menu-item danger"
                onClick={() => {
                  closeMenu();
                  onCancel();
                }}
                disabled={busy}
              >
                Cancel certificate
              </button>
            ) : (
              <button
                type="button"
                className="row-menu-item"
                disabled
                style={unavailableActionStyle}
              >
                Cancel unavailable
              </button>
            )}
            {canDelete ? (
              <button
                type="button"
                className="row-menu-item danger"
                onClick={() => {
                  closeMenu();
                  onDelete();
                }}
                disabled={busy}
              >
                Delete draft
              </button>
            ) : (
              <button
                type="button"
                className="row-menu-item"
                disabled
                style={unavailableActionStyle}
              >
                Delete unavailable
              </button>
            )}
          </div>,
          document.body,
        )}
      </div>
    </div>
  );
}

function InspectionRow({
  inspection,
  canCancel,
  canFull,
  busy,
  onCancel,
  onDelete,
  onViewPdf,
}: {
  inspection: InspectionRecord;
  canCancel: boolean;
  canFull: boolean;
  busy: boolean;
  onCancel: () => void;
  onDelete: () => void;
  onViewPdf: () => void;
}) {
  const router = useRouter();

  return (
    <tr
      className="clickable-table-row"
      onClick={() => router.push(`/inspections/${inspection.id}`)}
      style={busy ? { opacity: 0.55, pointerEvents: "none" } : undefined}
    >
      <td className="col-user">
        <div className="user-cell">
          <div>
            <div className="user-name">{inspection.contract_no}</div>
          </div>
        </div>
      </td>
      <td>
        <div className="user-name">{inspection.indent_no || "-"}</div>
      </td>
      <td>
        <div className="user-name">
          {formatInspectionDate(inspection.contract_date)}
        </div>
      </td>
      <td>
        <div className="user-name">{inspection.contractor_name || "-"}</div>
      </td>
      <td>
        <span className="chip chip-loc" title={inspection.department_name ?? undefined}>
          {inspection.department_name}
        </span>
      </td>
      <td>
        <InspectionStagePill
          stage={inspection.stage}
          status={inspection.status}
        />
      </td>
      <td className="col-login">
        <div className="login-cell">
          <div>{relTime(inspection.created_at)}</div>
          <div className="login-cell-sub mono">
            {formatInspectionDateShort(inspection.created_at)}
          </div>
        </div>
      </td>
      <td className="col-login">
        <div className="login-cell">
          <div>{relTime(inspection.updated_at)}</div>
          <div className="login-cell-sub mono">
            {formatInspectionDateShort(inspection.updated_at)}
          </div>
        </div>
      </td>
      <td className="col-actions">
        <InspectionRowActions
          inspection={inspection}
          canCancel={canCancel}
          canFull={canFull}
          busy={busy}
          onCancel={onCancel}
          onDelete={onDelete}
          onViewPdf={onViewPdf}
        />
      </td>
    </tr>
  );
}

export default function InspectionsPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { user } = useAuth();
  const {
    can,
    hasInspectionStage,
    isLoading: capsLoading,
    isSuperuser,
  } = useCapabilities();

  const canView = can("inspections", "view");
  const canFull = can("inspections", "full");
  const canInitiateInspection = hasInspectionStage("initiate_inspection");
  const canCancelInspection =
    isSuperuser || hasInspectionStage("review_finance");

  const [inspections, setInspections] = useState<InspectionRecord[]>([]);
  const [locationOptions, setLocationOptions] = useState<
    InspectionLocationOption[]
  >([]);
  const [selectedLocationIds, setSelectedLocationIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [section, setSection] = useState<InspectionSection>(
    () => sectionFromStageParam(searchParams.get("stage")).section,
  );
  const [stageFilter, setStageFilter] = useState<string>(
    () => sectionFromStageParam(searchParams.get("stage")).stage,
  );
  const [dateField, setDateField] = useState<InspectionDateField>(DEFAULT_INSPECTION_DATE_FIELD);
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const dateActive = Boolean(dateFrom || dateTo);
  const [density, setDensity] = useState<
    "compact" | "balanced" | "comfortable"
  >("balanced");
  const [createOpen, setCreateOpen] = useState(false);
  const [editingInspection, setEditingInspection] =
    useState<InspectionRecord | null>(null);
  const [cancelTarget, setCancelTarget] = useState<InspectionRecord | null>(
    null,
  );
  const [busyId, setBusyId] = useState<number | null>(null);

  // Expose "open create inspection form" as an agent action so the assistant
  // can open the modal from anywhere on this page (mirrors what
  // CategoryListView does with open_create_category_form).
  useCopilotAction({
    name: "open_create_inspection_form",
    description:
      "Open the New Inspection Certificate modal on the Inspections page. " +
      "Prefer open_form for cross-page opens; use set_form_values after this action once fresh page context shows the active form.",
    parameters: {},
    allowed: canInitiateInspection,
    requiredCapabilities: [{ module: "inspections", level: "manage" }],
    handler: () => {
      if (!canInitiateInspection) {
        return {
          ok: false,
          reason:
            "You don't have permission to initiate inspections (inventory.initiate_inspection).",
        };
      }
      setEditingInspection(null);
      setCreateOpen(true);
      return { ok: true };
    },
  });

  // If the agent called `open_form("inspection_create")` from another page,
  // the navigation drops a token in sessionStorage. Consume it here on mount
  // and trigger the modal exactly once.
  useEffect(() => {
    if (consumePendingOpen("inspection_create") && canInitiateInspection) {
      setEditingInspection(null);
      setCreateOpen(true);
    }
  }, [canInitiateInspection]);

  // Same-page calls: agent dispatches a window event while we're already
  // on /inspections. Trigger the modal in response.
  useEffect(() => {
    const onOpen = (event: Event) => {
      const detail = (event as CustomEvent<{ formId?: string }>).detail;
      if (detail?.formId !== "inspection_create") return;
      if (!canInitiateInspection) return;
      setEditingInspection(null);
      setCreateOpen(true);
    };
    window.addEventListener(SAME_PAGE_OPEN_EVENT, onOpen);
    return () => window.removeEventListener(SAME_PAGE_OPEN_EVENT, onOpen);
  }, [canInitiateInspection]);

  useCopilotAction({
    name: "close_inspection_form",
    description:
      "Close the inspection create/edit modal without submitting. Use only when the user asks to cancel.",
    parameters: {},
    handler: () => {
      setCreateOpen(false);
      setEditingInspection(null);
      return { ok: true };
    },
  });

  const loadInspections = useCallback(
    async ({ showLoading = true }: { showLoading?: boolean } = {}) => {
      if (showLoading) setLoading(true);
      setFetchError(null);
      try {
        const locationQuery = selectedLocationIds
          .map((id) => `location=${encodeURIComponent(id)}`)
          .join("&");
        const [data, locationsData] = await Promise.all([
          apiFetch<
            | InspectionRecord[]
            | {
                count: number;
                next: string | null;
                previous: string | null;
                results: InspectionRecord[];
              }
          >(
            `/api/inventory/inspections/${locationQuery ? `?${locationQuery}` : ""}`,
          ),
          apiFetch<
            | InspectionLocationOption[]
            | {
                count: number;
                next: string | null;
                previous: string | null;
                results: InspectionLocationOption[];
              }
          >("/api/inventory/locations/?page_size=500"),
        ]);
        setInspections(normalizeInspectionList(data));
        setLocationOptions(
          (Array.isArray(locationsData)
            ? locationsData
            : locationsData.results
          ).filter((location) => location.is_standalone),
        );
        return true;
      } catch (err) {
        setFetchError(
          err instanceof Error ? err.message : "Failed to load inspections",
        );
        return false;
      } finally {
        if (showLoading) setLoading(false);
      }
    },
    [selectedLocationIds],
  );

  useEffect(() => {
    if (capsLoading) return;
    if (!canView) {
      router.replace("/403");
      return;
    }
    loadInspections();
  }, [capsLoading, canView, loadInspections, router]);

  useEffect(() => {
    const next = sectionFromStageParam(searchParams.get("stage"));
    setSection(next.section);
    setStageFilter(next.stage);
  }, [searchParams]);

  const changeSection = useCallback((next: InspectionSection) => {
    setSection(next);
    // The stage filter only narrows "In progress"; the other sections are one stage each.
    setStageFilter("all");
  }, []);

  const handleSave = useCallback(async () => {
    await loadInspections({ showLoading: false });
  }, [loadInspections]);

  const handleDelete = useCallback(async (inspection: InspectionRecord) => {
    if (
      !window.confirm(
        `Delete inspection ${inspection.contract_no}? This cannot be undone.`,
      )
    )
      return;
    setBusyId(inspection.id);
    setActionError(null);
    try {
      await apiFetch(`/api/inventory/inspections/${inspection.id}/`, {
        method: "DELETE",
      });
      setInspections((prev) =>
        prev.filter((candidate) => candidate.id !== inspection.id),
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Delete failed");
    } finally {
      setBusyId(null);
    }
  }, []);

  const handleCancelConfirm = useCallback(
    async (reason: string) => {
      if (!cancelTarget) return;
      setBusyId(cancelTarget.id);
      setActionError(null);
      try {
        await apiFetch(
          `/api/inventory/inspections/${cancelTarget.id}/cancel/`,
          {
            method: "POST",
            body: JSON.stringify({ reason }),
          },
        );
        await loadInspections({ showLoading: false });
        setCancelTarget(null);
      } catch (err) {
        setActionError(
          err instanceof ApiError ? err.message : "Cancellation failed",
        );
      } finally {
        setBusyId(null);
      }
    },
    [cancelTarget, loadInspections],
  );

  const canFilterByLocation = useMemo(() => {
    if (user?.is_superuser) return true;
    const assigned = new Set(
      (user?.assigned_locations ?? []).map((id) => Number(id)),
    );
    return locationOptions.some(
      (location) => location.hierarchy_level === 0 && assigned.has(location.id),
    );
  }, [locationOptions, user?.assigned_locations, user?.is_superuser]);

  // Search, location and date apply to every section, so the section counts
  // show where the matches are.
  const matching = useMemo(() => {
    const query = search.trim().toLowerCase();
    const selectedLocationSet = new Set(selectedLocationIds.map((id) => Number(id)));
    return inspections.filter((inspection) => {
      if (
        selectedLocationSet.size > 0 &&
        !selectedLocationSet.has(Number(inspection.department))
      ) {
        return false;
      }
      if (!dayInRange(inspectionDayKey(inspection, dateField), dateFrom, dateTo)) {
        return false;
      }
      if (!query) return true;
      const haystack =
        `${inspection.contract_no} ${inspection.indent_no} ${inspection.contractor_name} ${inspection.department_name}`.toLowerCase();
      return haystack.includes(query);
    });
  }, [inspections, search, selectedLocationIds, dateField, dateFrom, dateTo]);

  const sectionCounts = useMemo(() => {
    const counts: Record<InspectionSection, number> = { in_progress: 0, completed: 0, cancelled: 0 };
    for (const inspection of matching) counts[inspectionSectionForStage(inspection.stage)] += 1;
    return counts;
  }, [matching]);

  const filtered = useMemo(
    () =>
      matching.filter(
        (inspection) =>
          inspectionSectionForStage(inspection.stage) === section &&
          (section !== "in_progress" || stageFilter === "all" || inspection.stage === stageFilter),
      ),
    [matching, section, stageFilter],
  );

  const {
    page,
    totalPages,
    pageItems: pagedInspections,
    pageStart,
    pageEnd,
    setPage,
  } = useClientPagination(filtered, INSPECTIONS_PAGE_SIZE, [
    search,
    section,
    stageFilter,
    selectedLocationIds.join("|"),
    dateField,
    dateFrom,
    dateTo,
  ]);

  const inspectionListControls = useCopilotListControls({
    entity: "inspection",
    filters: [
      {
        name: "search",
        type: "string",
        defaultValue: "",
        label: "Search",
        description: "Search by contract number, indent number, contractor, or department.",
        setValue: value => setSearch(String(value ?? "")),
      },
      {
        name: "section",
        type: "enum",
        defaultValue: "in_progress",
        label: "Section",
        description: "Which list is shown: in-progress, completed, or cancelled/rejected inspections.",
        options: INSPECTION_SECTIONS.map(({ value, label }) => ({ value, label })),
        setValue: value => changeSection(isInspectionSection(value) ? value : "in_progress"),
      },
      {
        name: "stage",
        type: "enum",
        defaultValue: "all",
        label: "Stage",
        description: "Narrows the In progress section to one workflow stage. Setting a stage switches to In progress.",
        options: [
          { value: "all", label: "All stages" },
          ...IN_PROGRESS_STAGES.map((stage) => ({
            value: stage,
            label: INSPECTION_STAGE_LABELS[stage],
          })),
        ],
        setValue: value => {
          const next = String(value ?? "all");
          if ((IN_PROGRESS_STAGES as string[]).includes(next)) {
            setSection("in_progress");
            setStageFilter(next);
          } else {
            setStageFilter("all");
          }
        },
      },
      {
        name: "date_field",
        type: "enum",
        defaultValue: DEFAULT_INSPECTION_DATE_FIELD,
        label: "Date by",
        options: INSPECTION_DATE_FIELDS.map(({ value, label }) => ({ value, label })),
        setValue: value => setDateField(isInspectionDateField(value) ? value : DEFAULT_INSPECTION_DATE_FIELD),
      },
      {
        name: "date_from",
        type: "string",
        defaultValue: "",
        label: "From date",
        description: "Inclusive start day, YYYY-MM-DD. For a single day set date_from and date_to to the same day.",
        setValue: value => setDateFrom(String(value ?? "")),
      },
      {
        name: "date_to",
        type: "string",
        defaultValue: "",
        label: "To date",
        description: "Inclusive end day, YYYY-MM-DD.",
        setValue: value => setDateTo(String(value ?? "")),
      },
      {
        name: "location_ids",
        type: "multi_enum",
        defaultValue: [],
        label: "Locations",
        options: locationOptions.map((location) => ({
          value: String(location.id),
          label: location.name,
        })),
        setValue: value => {
          const next = Array.isArray(value) ? value.map(id => String(id)) : [];
          setSelectedLocationIds(next.filter(id => id !== "all"));
        },
      },
    ],
    page,
    totalPages,
    setPage,
    visibleRows: pagedInspections.map((inspection, index) => ({
      row_number: index + 1,
      id: inspection.id,
      detail_route: `/inspections/${inspection.id}`,
    })),
  });

  // Expose the inspections currently visible to the user so the agent can
  // resolve references like "the first one", "the pending ones", or
  // "CTR-2026-001" without firing a SQL query.
  const inspectionsListReadable = useMemo(() => buildCopilotListContext({
    route: "/inspections",
    entity: "inspection",
    total: inspections.length,
    filteredTotal: filtered.length,
    filters: {
      search: search || null,
      section,
      section_counts: sectionCounts,
      stage: stageFilter,
      location_ids: selectedLocationIds,
      date_field: dateField,
      date_from: dateFrom || null,
      date_to: dateTo || null,
    },
    pagination: { page, pageSize: INSPECTIONS_PAGE_SIZE, totalPages },
    rows: pagedInspections.map((i) => ({
      id: i.id,
      contract_no: i.contract_no,
      indent_no: i.indent_no,
      contractor_name: i.contractor_name,
      department_name: i.department_name,
      department_hierarchy_level: i.department_hierarchy_level,
      stage: i.stage,
      status: i.status ?? null,
      date_of_inspection: i.date_of_inspection ?? null,
      detail_route: `/inspections/${i.id}`,
      workflow: buildInspectionWorkflowContext(i),
      available_actions: {
        open_detail: true,
        view_pdf: true,
        cancel: canCancelInspection && !["COMPLETED", "REJECTED", "DRAFT"].includes(i.stage),
        delete: canFull && i.stage === "DRAFT",
      },
    })),
    actions: {
      ...inspectionListControls,
      create_inspection: canInitiateInspection,
      filter_by_stage: true,
      filter_by_location: canFilterByLocation,
    },
    loading: loading || capsLoading,
  }), [
    inspections.length,
    filtered.length,
    pagedInspections,
    search,
    section,
    sectionCounts,
    stageFilter,
    selectedLocationIds,
    dateField,
    dateFrom,
    dateTo,
    inspectionListControls,
    canCancelInspection,
    canFilterByLocation,
    canFull,
    canInitiateInspection,
    capsLoading,
    loading,
    page,
    totalPages,
  ]);

  useCopilotReadable({
    description:
      "Inspections currently displayed on the /inspections list page (after search/stage/location filters and pagination). Use 'visible_rows' to resolve references like 'the first inspection', 'CTR-2026-001', or 'the pending ones' without a SQL lookup. Each row's detail_route is the page to navigate to for stage-2/3/4 work on that record.",
    value: inspectionsListReadable,
  });

  const openPdf = (inspection: InspectionRecord) => {
    window.open(
      `${API_BASE}/api/inventory/inspections/${inspection.id}/view_pdf/`,
      "_blank",
    );
  };

  return (
    <div data-density={density}>
      <InspectionModal
        open={createOpen || editingInspection !== null}
        mode={editingInspection ? "edit" : "create"}
        inspection={editingInspection}
        hasStage={hasInspectionStage}
        onClose={() => {
          setCreateOpen(false);
          setEditingInspection(null);
        }}
        onSave={handleSave}
      />
      <RejectInspectionModal
        open={cancelTarget !== null}
        onClose={() => setCancelTarget(null)}
        onConfirm={handleCancelConfirm}
      />

      <Topbar breadcrumb={["Operations", "Inspection Certificates"]} />

      <div className="page">
        {fetchError && (
          <div
            style={{
              padding: "12px 16px",
              background: "var(--danger-weak)",
              border:
                "1px solid color-mix(in oklch, var(--danger) 30%, transparent)",
              borderRadius: "var(--radius)",
              color: "var(--danger)",
              fontSize: 13,
              marginBottom: 16,
            }}
          >
            {fetchError}
          </div>
        )}
        {actionError && (
          <div
            style={{
              padding: "12px 16px",
              background: "var(--danger-weak)",
              border:
                "1px solid color-mix(in oklch, var(--danger) 30%, transparent)",
              borderRadius: "var(--radius)",
              color: "var(--danger)",
              fontSize: 13,
              marginBottom: 16,
            }}
          >
            {actionError}
          </div>
        )}

        <div className="page-head">
          <div className="page-title-group">
            <h1>Inspection Certificates</h1>
            <div className="muted-note" style={{ marginTop: 4 }}>
              Browse inspection certificates. Open a row to continue a draft or review its stock details.
            </div>
          </div>
        </div>

        <div className="filter-bar">
          <div className="filter-bar-left">
            <label className="search-input">
              <InspectionIcon
                d={
                  <>
                    <circle cx="11" cy="11" r="7" />
                    <path d="M21 21l-4.3-4.3" />
                  </>
                }
                size={14}
              />
              <input
                placeholder="Search by contract, indent, contractor or location…"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                onClick={e => { if (!e.currentTarget.value) e.currentTarget.setSelectionRange(0, 0); }}
                onFocus={e => { if (!e.currentTarget.value) e.currentTarget.setSelectionRange(0, 0); }}
              />
              {search && (
                <button
                  type="button"
                  className="clear-search"
                  onClick={e => { e.preventDefault(); setSearch(""); }}
                >
                  ×
                </button>
              )}
            </label>
            {section === "in_progress" ? (
              <div className="filter-select-group">
                <div className="chip-filter-label">Stage</div>
                <div className="filter-select-wrap">
                  <ThemedSelect
                    value={stageFilter}
                    onChange={setStageFilter}
                    size="compact"
                    ariaLabel="Filter in-progress inspections by stage"
                    options={[
                      { value: "all", label: "All stages" },
                      ...IN_PROGRESS_STAGES.map((stage) => ({
                        value: stage,
                        label: INSPECTION_STAGE_LABELS[stage],
                      })),
                    ]}
                  />
                </div>
              </div>
            ) : null}
            <div className="filter-select-group">
              <div className="chip-filter-label">Date</div>
              <div className={styles.dateField}>
                <ThemedSelect
                  value={dateField}
                  onChange={(value) => setDateField(isInspectionDateField(value) ? value : DEFAULT_INSPECTION_DATE_FIELD)}
                  size="compact"
                  ariaLabel="Which date to filter by"
                  options={INSPECTION_DATE_FIELDS}
                />
              </div>
              <div className={styles.dateRange}>
                <input
                  type="date"
                  className={styles.dateInput}
                  value={dateFrom}
                  max={dateTo || undefined}
                  onChange={(event) => setDateFrom(event.target.value)}
                  aria-label="From date"
                  title="From"
                />
                <span aria-hidden="true">–</span>
                <input
                  type="date"
                  className={styles.dateInput}
                  value={dateTo}
                  min={dateFrom || undefined}
                  onChange={(event) => setDateTo(event.target.value)}
                  aria-label="To date"
                  title="To"
                />
                {dateActive ? (
                  <button
                    type="button"
                    className={styles.dateClear}
                    onClick={() => {
                      setDateFrom("");
                      setDateTo("");
                    }}
                    aria-label="Clear date filter"
                    title="Clear dates"
                  >
                    ×
                  </button>
                ) : null}
              </div>
            </div>
            {canFilterByLocation ? (
              <div className="filter-select-group">
                <div className="chip-filter-label">Location</div>
                <MultiSelectFilter
                  options={locationOptions.map((location) => ({
                    id: String(location.id),
                    label: location.name,
                    meta:
                      location.hierarchy_level === 0 ? "Root" : "Standalone",
                  }))}
                  value={selectedLocationIds}
                  onChange={(tokens) =>
                    setSelectedLocationIds(
                      tokens.filter((token) => token !== "all"),
                    )
                  }
                  placeholder="All locations"
                  searchPlaceholder="Search locations..."
                  minWidth={280}
                />
              </div>
            ) : null}
          </div>

          <div className="filter-bar-right">
            <DensityToggle density={density} setDensity={setDensity} />
            {canInitiateInspection && (
              <Button
                type="button"
                size="sm"
                onClick={() => setCreateOpen(true)}
              >
                <InspectionIcon d="M12 5v14M5 12h14" size={14} />
                New Certificate
              </Button>
            )}
          </div>
        </div>

        <div className="table-card">
          <div className="table-card-head">
            <div className={styles.sections} role="tablist" aria-label="Inspection sections">
              {INSPECTION_SECTIONS.map(({ value, label }) => (
                <button
                  key={value}
                  type="button"
                  role="tab"
                  aria-selected={section === value}
                  className={styles.sectionTab}
                  data-section={value}
                  onClick={() => changeSection(value)}
                >
                  <span className={styles.sectionDot} aria-hidden="true" />
                  {label}
                  <span className={styles.sectionCount}>{sectionCounts[value]}</span>
                </button>
              ))}
            </div>
          </div>
          <div className="h-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Invoice / Contract No</th>
                  <th>Indent Number</th>
                  <th>Contract Date</th>
                  <th>Contractor</th>
                  <th>Location</th>
                  <th>Status</th>
                  <th>Created</th>
                  <th>Updated</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {loading ? (
                  <tr>
                    <td colSpan={9}>
                      <div
                        style={{
                          padding: "32px 12px",
                          textAlign: "center",
                          color: "var(--text-2)",
                          fontSize: 13,
                        }}
                      >
                        Loading inspections…
                      </div>
                    </td>
                  </tr>
                ) : filtered.length > 0 ? (
                  pagedInspections.map((inspection) => (
                    <InspectionRow
                      key={inspection.id}
                      inspection={inspection}
                      canCancel={canCancelInspection}
                      canFull={canFull}
                      busy={busyId === inspection.id}
                      onCancel={() => setCancelTarget(inspection)}
                      onDelete={() => handleDelete(inspection)}
                      onViewPdf={() => openPdf(inspection)}
                    />
                  ))
                ) : (
                  <tr>
                    <td colSpan={9}>
                      <div
                        style={{
                          padding: "32px 12px",
                          textAlign: "center",
                          color: "var(--text-2)",
                          fontSize: 13,
                        }}
                      >
                        {matching.length === inspections.length && stageFilter === "all"
                          ? section === "completed"
                            ? "No completed inspections yet."
                            : section === "cancelled"
                              ? "No cancelled or rejected inspections."
                              : "No inspections in progress."
                          : "No inspections in this section match the current filters."}
                      </div>
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <ListPagination
            summary={formatListSummary(filtered.length, pageStart, pageEnd, "inspection", "inspections")}
            page={page}
            totalPages={totalPages}
            onPrev={() => setPage((current) => Math.max(1, current - 1))}
            onNext={() =>
              setPage((current) => Math.min(totalPages, current + 1))
            }
          />
        </div>
      </div>
    </div>
  );
}
