"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import dynamic from "next/dynamic";
import { ListPagination } from "@/components/ListPagination";
import { ThemedSelect } from "@/components/ThemedSelect";
import { Topbar } from "@/components/Topbar";

// Lazy-load the StockRegisterModal so it doesn't ship until the user
// actually opens create/edit on the registers list page.
const StockRegisterModal = dynamic(
  () => import("@/components/StockRegisterModal").then(mod => ({ default: mod.StockRegisterModal })),
  { ssr: false },
);
import { useAuth } from "@/contexts/AuthContext";
import { locationTypeLabel } from "@/lib/userUiShared";
import { useCan, useCapabilities } from "@/contexts/CapabilitiesContext";
import { useCopilotAction } from "@/hooks/useCopilotAction";
import { useCopilotListControls } from "@/hooks/useCopilotListControls";
import { useCopilotReadable } from "@/hooks/useCopilotReadable";
import { apiFetch, friendlyMessage, type Page } from "@/lib/api";
import { buildCopilotListContext } from "@/lib/copilotPageContext";
import { consumePendingOpen, SAME_PAGE_OPEN_EVENT } from "@/lib/copilotPendingAction";
import { useClientPagination } from "@/lib/listPagination";
import { filterStockRegisters, getCreatableStockRegisterStoreOptions } from "@/lib/stockRegisterUi";
import { relTime, formatListSummary, registerTypeFullName, type LocationRecord, type StockRegisterRecord } from "@/lib/userUiShared";
import { Button } from "@/components/ui/button";


const STOCK_REGISTERS_PAGE_SIZE = 12;

const Ic = ({ d, size = 16 }: { d: React.ReactNode | string; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0 }} aria-hidden="true" focusable="false">
    {typeof d === "string" ? <path d={d} /> : d}
  </svg>
);

function ModalField({
  label,
  hint,
  children,
  span = 1,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
  span?: number;
}) {
  return (
    <div className="field" style={{ gridColumn: `span ${span}` }}>
      <div className="field-label">{label}</div>
      {children}
      {hint ? <div className="field-hint">{hint}</div> : null}
    </div>
  );
}

function Section({ n, title, sub, children }: { n: number; title: string; sub?: string; children: React.ReactNode }) {
  return (
    <section className="form-section">
      <header className="form-section-head">
        <div className="form-section-n mono">{String(n).padStart(2, "0")}</div>
        <div>
          <h3>{title}</h3>
          {sub && <div className="form-section-sub">{sub}</div>}
        </div>
      </header>
      <div className="form-section-body">{children}</div>
    </section>
  );
}

function DensityToggle({ density, setDensity }: { density: "compact" | "balanced" | "comfortable"; setDensity: (density: "compact" | "balanced" | "comfortable") => void }) {
  return (
    <div className="seg">
      {(["compact", "balanced", "comfortable"] as const).map((option) => (
        <button type="button" key={option} className={"seg-btn" + (density === option ? " active" : "")} onClick={() => setDensity(option)}>
          {option.charAt(0).toUpperCase() + option.slice(1)}
        </button>
      ))}
    </div>
  );
}

function StatusPill({ active }: { active: boolean }) {
  return (
    <span className={"pill " + (active ? "pill-success" : "pill-neutral")}>
      <span className={"status-dot " + (active ? "active" : "inactive")} />
      {active ? "Active" : "Closed"}
    </span>
  );
}

function formatDateTime(value: Date | string) {
  const date = typeof value === "string" ? new Date(value) : value;
  return date.toLocaleString("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function TimestampCell({ value, fallback }: { value: string | null | undefined; fallback: string }) {
  if (!value) {
    return <div className="login-cell"><div>{fallback}</div></div>;
  }

  return (
    <div className="login-cell">
      <div>{relTime(value)}</div>
      <div className="login-cell-sub mono">{new Date(value).toLocaleDateString("en-GB", { day: "2-digit", month: "short" })}</div>
    </div>
  );
}

function RowActions({
  onEdit,
  onDelete,
  onClose,
  onReopen,
  canEdit,
  canDelete,
  disabled = false,
  deleteBusy = false,
}: {
  onEdit?: () => void;
  onDelete?: () => void;
  onClose?: () => void;
  onReopen?: () => void;
  canEdit: boolean;
  canDelete: boolean;
  disabled?: boolean;
  deleteBusy?: boolean;
}) {
  const canRenderEdit = canEdit && Boolean(onEdit);
  const canRenderDelete = canDelete && Boolean(onDelete);
  const canRenderClose = canEdit && Boolean(onClose);
  const canRenderReopen = canEdit && Boolean(onReopen);

  if (!canRenderEdit && !canRenderDelete && !canRenderClose && !canRenderReopen) {
    return <span className="muted-note mono">No actions</span>;
  }

  return (
    <div className="row-actions">
      {canRenderEdit && (
        <Button type="button" variant="ghost" size="xs" className="row-action" onClick={(event) => { event.stopPropagation(); onEdit?.(); }} title="Edit stock register" disabled={disabled}>
          <Ic d="M12 20h9 M16.5 3.5a2.121 2.121 0 013 3L7 19l-4 1 1-4L16.5 3.5z" size={13} />
          <span className="ra-label">Edit</span>
        </Button>
      )}
      {canRenderClose && (
        <Button type="button" variant="ghost" size="xs" className="row-action" onClick={(event) => { event.stopPropagation(); onClose?.(); }} title="Close stock register" disabled={disabled}>
          <Ic d="M19 7L10 16l-5-5" size={13} />
          <span className="ra-label">Close</span>
        </Button>
      )}
      {canRenderReopen && (
        <Button type="button" variant="ghost" size="xs" className="row-action" onClick={(event) => { event.stopPropagation(); onReopen?.(); }} title="Reopen stock register" disabled={disabled}>
          <Ic d="M3 12a9 9 0 101.8-5.4M3 4v5h5" size={13} />
          <span className="ra-label">Reopen</span>
        </Button>
      )}
      {canRenderDelete && (
        <Button type="button" variant="outline" size="xs" className="btn-danger-ghost row-action" onClick={(event) => { event.stopPropagation(); onDelete?.(); }} title="Delete stock register" disabled={disabled}>
          <Ic d="M3 6h18 M19 6v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6 M8 6V4a2 2 0 012-2h4a2 2 0 012 2v2 M10 11v6 M14 11v6" size={13} />
          <span className="ra-label">{deleteBusy ? "Deleting…" : "Delete"}</span>
        </Button>
      )}
    </div>
  );
}

function StockRegisterRow({
  register,
  canEdit,
  canDelete,
  pageBusy,
  deleteBusy,
  onEdit,
  onDelete,
  onClose,
  onReopen,
  onOpen,
}: {
  register: StockRegisterRecord;
  canEdit: boolean;
  canDelete: boolean;
  pageBusy: boolean;
  deleteBusy: boolean;
  onEdit: () => void;
  onDelete: () => void;
  onClose: () => void;
  onReopen: () => void;
  onOpen: () => void;
}) {
  return (
    <tr onClick={onOpen} style={{ cursor: "pointer" }}>
      <td className="col-user">
        <div className="user-cell">
          <div>
            <div className="user-name">{register.register_number}</div>
            <div className="user-username mono">{register.store_name ?? "Unknown store"}</div>
          </div>
        </div>
      </td>
      <td><span className="chip" title={registerTypeFullName(register.register_type)}>{register.register_type}</span></td>
      <td><span className="chip chip-loc">{register.store_name ?? "Unknown store"}</span></td>
      <td><StatusPill active={register.is_active} /></td>
      <td className="col-login"><TimestampCell value={register.updated_at} fallback="Unknown" /></td>
      <td className="col-actions">
        <RowActions
          canEdit={canEdit}
          canDelete={canDelete}
          disabled={pageBusy}
          deleteBusy={deleteBusy}
          onEdit={onEdit}
          onDelete={onDelete}
          onClose={register.is_active ? onClose : undefined}
          onReopen={!register.is_active ? onReopen : undefined}
        />
      </td>
    </tr>
  );
}

function StockRegisterCard({
  register,
  canEdit,
  canDelete,
  pageBusy,
  deleteBusy,
  onEdit,
  onDelete,
  onClose,
  onReopen,
  onOpen,
}: {
  register: StockRegisterRecord;
  canEdit: boolean;
  canDelete: boolean;
  pageBusy: boolean;
  deleteBusy: boolean;
  onEdit: () => void;
  onDelete: () => void;
  onClose: () => void;
  onReopen: () => void;
  onOpen: () => void;
}) {
  return (
    <div className="user-card" onClick={onOpen} style={{ cursor: "pointer" }}>
      <div className="user-card-head">
        <StatusPill active={register.is_active} />
      </div>
      <div className="user-card-name">{register.register_number}</div>
      <div className="user-card-meta mono" title={registerTypeFullName(register.register_type)}>{register.register_type}</div>
      <div className="user-card-section">
        <div className="eyebrow">Store</div>
        <div style={{ fontSize: 13, color: "var(--text-1)" }}>{register.store_name ?? "Unknown store"}</div>
      </div>
      <div className="user-card-section">
        <div className="eyebrow">Created By</div>
        <div className="mono" style={{ fontSize: 13, color: "var(--text-1)" }}>{register.created_by_name ?? "Unknown"}</div>
      </div>
      <div className="user-card-foot">
        <div>
          <div className="eyebrow">Updated</div>
          <div className="user-card-last mono">{relTime(register.updated_at)}</div>
        </div>
        <RowActions
          canEdit={canEdit}
          canDelete={canDelete}
          disabled={pageBusy}
          deleteBusy={deleteBusy}
          onEdit={onEdit}
          onDelete={onDelete}
          onClose={register.is_active ? onClose : undefined}
          onReopen={!register.is_active ? onReopen : undefined}
        />
      </div>
    </div>
  );
}

function RegisterLifecycleModal({
  open,
  mode,
  register,
  actorName,
  submitting,
  submitError,
  onClose,
  onConfirm,
}: {
  open: boolean;
  mode: "close" | "reopen";
  register: StockRegisterRecord | null;
  actorName: string;
  submitting: boolean;
  submitError: string | null;
  onClose: () => void;
  onConfirm: (reason: string) => void;
}) {
  const [reason, setReason] = useState("");
  const [effectiveAt, setEffectiveAt] = useState(() => new Date());

  useEffect(() => {
    if (!open) return;
    setReason(register?.closed_reason ?? "");
    setEffectiveAt(new Date());
  }, [open, register]);

  if (!open || !register) return null;

  const isClose = mode === "close";
  const title = isClose ? "Close Stock Register" : "Reopen Stock Register";
  const actorLabel = isClose ? "Closed by" : "Reopened by";
  const timeLabel = isClose ? "Closing at" : "Reopening at";
  const reasonLabel = isClose ? "Closing reason" : "Reopening reason";
  const reasonHint = isClose
    ? "Optional. Leave blank if no reason needs to be recorded."
    : "Optional. Record why this register is being brought back into use.";

  return (
    <div className="modal-backdrop">
      <div className="modal modal-lg" role="dialog" aria-modal="true" aria-labelledby="stock-register-lifecycle-title">
        <header className="modal-head">
          <div>
            <h2 id="stock-register-lifecycle-title">{title}</h2>
          </div>
          <button type="button" className="modal-close" onClick={onClose} aria-label="Close">
            <Ic d="M6 6l12 12M6 18L18 6" />
          </button>
        </header>
        <div className="modal-body">
          <div className="stock-entry-help" style={{ margin: "20px 24px 0" }}>
            <div className="stock-entry-help-title">What is a stock register?</div>
            <div className="stock-entry-help-body">
              A stock register is the physical paper ledger that each store maintains alongside the system, and every movement (receipt / issue / return) is hand-written there with a page number. This record links the digital entry to its paper trail so auditors can cross-check both. Create one register per store (e.g. &quot;REG-001&quot; for Central Store).
            </div>
          </div>
          <div style={{ paddingTop: 20 }}>
            <div style={{ display: "grid", gap: 16, padding: "0 24px 24px" }}>
              {submitError && (
                <div style={{ padding: "10px 14px", background: "var(--danger-weak)", border: "1px solid color-mix(in oklch, var(--danger) 30%, transparent)", borderRadius: "var(--radius)", color: "var(--danger)", fontSize: 13 }}>
                  {submitError}
                </div>
              )}

              <Section n={1} title="Register Context">
                <div className="form-grid cols-2">
                  <ModalField label="Register">
                    <input value={register.register_number} readOnly />
                  </ModalField>
                  <ModalField label="Store">
                    <input value={register.store_name ?? "Unknown store"} readOnly />
                  </ModalField>
                </div>
              </Section>

              <Section n={2} title={isClose ? "Close Details" : "Reopen Details"} sub={isClose ? "This action will hide the register from active operational dropdowns." : "This action will make the register active and selectable again."}>
                <div className="form-grid cols-2">
                  <ModalField label={timeLabel}>
                    <input value={formatDateTime(effectiveAt)} readOnly />
                  </ModalField>
                  <ModalField label={actorLabel}>
                    <input value={actorName} readOnly />
                  </ModalField>
                  {!isClose && register.closed_at && (
                    <ModalField label="Previously closed at">
                      <input value={formatDateTime(register.closed_at)} readOnly />
                    </ModalField>
                  )}
                  {!isClose && (
                    <ModalField label="Previously closed by">
                      <input value={register.closed_by_name ?? "Unknown user"} readOnly />
                    </ModalField>
                  )}
                  <ModalField label={reasonLabel} hint={reasonHint} span={2}>
                    <textarea
                      value={reason}
                      onChange={(event) => setReason(event.target.value)}
                      placeholder={isClose ? "Optional reason for closing this register" : "Optional reason for reopening this register"}
                      rows={4}
                    />
                  </ModalField>
                </div>
              </Section>
            </div>
          </div>
        </div>
        <footer className="modal-foot">
          <div className="modal-foot-meta mono">
            {isClose ? "Closed registers are hidden from active stock-register dropdowns." : "Reopened registers return to active stock-register dropdowns."}
          </div>
          <div className="modal-foot-actions">
            <Button type="button" variant="outline" size="md" onClick={onClose} disabled={submitting}>Cancel</Button>
            <Button type="button" size="md" onClick={() => onConfirm(reason)} disabled={submitting}>
              {submitting ? (isClose ? "Closing…" : "Reopening…") : (isClose ? "Close register" : "Reopen register")}
            </Button>
          </div>
        </footer>
      </div>
    </div>
  );
}

// Named "department" after the API field, but the owner is any non-root
// standalone location — the default registers are seeded for all of them, so
// an Office or Building lands here just as a Department does.
type DepartmentGroup = {
  key: string;
  department: { id: number | null; name: string; location_type?: string };
  registers: StockRegisterRecord[];
};

function deptKeyOf(register: StockRegisterRecord): string {
  return register.department ? String(register.department.id) : "__unassigned__";
}

function DepartmentCard({ group, onOpen }: { group: DepartmentGroup; onOpen: () => void }) {
  const typeCounts = group.registers.reduce<Record<string, number>>((acc, r) => {
    acc[r.register_type] = (acc[r.register_type] ?? 0) + 1;
    return acc;
  }, {});
  const activeCount = group.registers.filter(r => r.is_active).length;
  const closedCount = group.registers.length - activeCount;
  return (
    <button
      type="button"
      onClick={onOpen}
      className="table-card"
      style={{
        textAlign: "left",
        padding: 16,
        cursor: "pointer",
        display: "flex",
        flexDirection: "column",
        gap: 10,
        border: "1px solid var(--border)",
        background: "var(--surface-1)",
      }}
    >
      <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <div
            style={{
              width: 36,
              height: 36,
              borderRadius: 8,
              background: "var(--accent-weak)",
              color: "var(--accent)",
              display: "grid",
              placeItems: "center",
              flexShrink: 0,
            }}
          >
            <Ic d="M3 21h18M5 21V7l7-4 7 4v14M9 9h.01M9 13h.01M9 17h.01M15 9h.01M15 13h.01M15 17h.01" size={18} />
          </div>
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: 15, fontWeight: 600, color: "var(--text-1)" }}>
              {group.department.name}
            </div>
            {group.department.location_type ? (
              <div className="eyebrow" style={{ marginTop: 2 }}>
                {locationTypeLabel(group.department.location_type)}
              </div>
            ) : null}
          </div>
        </div>
        <Ic d="M9 6l6 6-6 6" size={14} />
      </div>
      <div className="eyebrow mono">
        {group.registers.length} register{group.registers.length === 1 ? "" : "s"} · {activeCount} active{closedCount ? ` · ${closedCount} closed` : ""}
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
        {Object.entries(typeCounts).map(([code, count]) => (
          <span key={code} className="chip" title={registerTypeFullName(code)}>
            {code} · {count}
          </span>
        ))}
      </div>
    </button>
  );
}

export function StockRegisterListView() {
  const router = useRouter();
  const { user } = useAuth();
  const { isLoading: capsLoading } = useCapabilities();
  const canViewRegisters = useCan("stock-registers");
  const canManageRegisters = useCan("stock-registers", "manage");
  const canDeleteRegisters = useCan("stock-registers", "full");
  // Create/delete are admin-only — mirror the backend StockRegisterPermission
  // which requires is_superuser OR the "System Admin" group. The three defaults
  // (CSR / DSR / FFR) are auto-seeded per department, so department users
  // never need to add or remove registers.
  const isSystemAdmin = Boolean(user?.is_superuser) || Boolean(user?.groups_display?.includes("System Admin"));
  const canCreateRegister = isSystemAdmin;
  const canDeleteRegister = isSystemAdmin;

  const [registers, setRegisters] = useState<StockRegisterRecord[]>([]);
  const [locations, setLocations] = useState<LocationRecord[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [storesLoading, setStoresLoading] = useState(true);
  const [storesError, setStoresError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  useEffect(() => {
    const handle = setTimeout(() => setDebouncedSearch(search), 250);
    return () => clearTimeout(handle);
  }, [search]);
  const [typeFilter, setTypeFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [density, setDensity] = useState<"compact" | "balanced" | "comfortable">("balanced");
  const [mode, setMode] = useState<"table" | "grid">("table");
  const [modalOpen, setModalOpen] = useState(false);
  const [editingRegister, setEditingRegister] = useState<StockRegisterRecord | null>(null);
  const [statusModal, setStatusModal] = useState<{ mode: "close" | "reopen"; register: StockRegisterRecord } | null>(null);
  const [busyAction, setBusyAction] = useState<{ kind: "delete" | "close" | "reopen"; registerId: number } | null>(null);
  const [lifecycleError, setLifecycleError] = useState<string | null>(null);
  const [selectedDeptKey, setSelectedDeptKey] = useState<string | null>(null);

  const clearActionError = useCallback(() => setActionError(null), []);

  const loadRegisters = useCallback(async ({ showLoading = true }: { showLoading?: boolean } = {}) => {
    if (showLoading) setIsLoading(true);
    setFetchError(null);
    try {
      const data = await apiFetch<Page<StockRegisterRecord> | StockRegisterRecord[]>("/api/inventory/stock-registers/?page_size=500");
      setRegisters(Array.isArray(data) ? data : data.results);
      return true;
    } catch (err) {
      setFetchError(err instanceof Error ? err.message : "Failed to load stock registers");
      return false;
    } finally {
      if (showLoading) setIsLoading(false);
    }
  }, []);

  const loadStores = useCallback(async () => {
    setStoresLoading(true);
    setStoresError(null);
    try {
      const data = await apiFetch<Page<LocationRecord> | LocationRecord[]>("/api/inventory/locations/?page_size=500");
      setLocations(Array.isArray(data) ? data : data.results);
    } catch (err) {
      setStoresError(err instanceof Error ? err.message : "Failed to load stores");
      setLocations([]);
    } finally {
      setStoresLoading(false);
    }
  }, []);

  useEffect(() => {
    if (capsLoading) return;
    if (!canViewRegisters) {
      router.replace("/403");
      return;
    }
    loadRegisters();
    loadStores();
  }, [capsLoading, canViewRegisters, loadRegisters, loadStores, router]);

  const handleSave = useCallback(async (savedRegister: StockRegisterRecord) => {
    setRegisters(prev => [
      savedRegister,
      ...prev.filter(register => register.id !== savedRegister.id),
    ]);
    setSearch("");
    setTypeFilter("all");
    setStatusFilter("all");
    const refreshed = await loadRegisters({ showLoading: false });
    if (!refreshed) {
      setActionError("Register saved, but the list could not be refreshed. Reload to resync the list.");
    }
  }, [loadRegisters]);

  const handleDelete = useCallback(async (register: StockRegisterRecord) => {
    if (busyAction) return;
    if (register.can_delete === false) {
      setActionError(register.delete_blockers?.map(friendlyMessage).join(" ") || "This stock register cannot be deleted because it is linked to existing records.");
      return;
    }
    const confirmed = window.confirm(`Delete ${register.register_number}? This cannot be undone.`);
    if (!confirmed) return;

    setBusyAction({ kind: "delete", registerId: register.id });
    setLifecycleError(null);
    clearActionError();
    try {
      await apiFetch(`/api/inventory/stock-registers/${register.id}/`, {
        method: "DELETE",
      });
      setRegisters((prev) => prev.filter((item) => item.id !== register.id));
      const refreshed = await loadRegisters({ showLoading: false });
      if (!refreshed) {
        setActionError("Register deleted, but the list could not be refreshed. The row has been removed locally; reload to resync.");
      }
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to delete stock register");
    } finally {
      setBusyAction(null);
    }
  }, [busyAction, clearActionError, loadRegisters]);

  const handleLifecycle = useCallback(async (reason: string) => {
    if (!statusModal || busyAction) return;

    const { mode: lifecycleMode, register } = statusModal;
    setBusyAction({ kind: lifecycleMode, registerId: register.id });
    setLifecycleError(null);
    clearActionError();
    try {
      await apiFetch(`/api/inventory/stock-registers/${register.id}/${lifecycleMode}/`, {
        method: "POST",
        body: JSON.stringify(lifecycleMode === "close" ? { reason } : {}),
      });
      const refreshed = await loadRegisters({ showLoading: false });
      if (!refreshed) {
        setActionError(`Register ${lifecycleMode}d, but the list could not be refreshed. Reload to resync.`);
      }
      setStatusModal(null);
    } catch (err) {
      const message = err instanceof Error ? err.message : `Failed to ${lifecycleMode} stock register`;
      setLifecycleError(message);
      setActionError(message);
    } finally {
      setBusyAction(null);
    }
  }, [busyAction, clearActionError, loadRegisters, statusModal]);

  const departmentGroups = useMemo<DepartmentGroup[]>(() => {
    const buckets = new Map<string, DepartmentGroup>();
    registers.forEach(register => {
      const key = deptKeyOf(register);
      const name = register.department?.name ?? "Unassigned";
      const existing = buckets.get(key);
      if (existing) {
        existing.registers.push(register);
      } else {
        buckets.set(key, {
          key,
          department: { id: register.department?.id ?? null, name },
          registers: [register],
        });
      }
    });
    const list = Array.from(buckets.values());
    list.sort((a, b) => {
      if (a.department.id === null && b.department.id !== null) return 1;
      if (b.department.id === null && a.department.id !== null) return -1;
      return a.department.name.localeCompare(b.department.name);
    });
    list.forEach(group => {
      group.registers.sort((a, b) => a.register_number.localeCompare(b.register_number));
    });
    return list;
  }, [registers]);

  const departmentView = useMemo(() => {
    const query = debouncedSearch.trim().toLowerCase();
    if (!query) return departmentGroups;
    return departmentGroups.filter(group => group.department.name.toLowerCase().includes(query));
  }, [departmentGroups, debouncedSearch]);

  const selectedGroup = useMemo(() => {
    if (!selectedDeptKey) return null;
    return departmentGroups.find(group => group.key === selectedDeptKey) ?? null;
  }, [departmentGroups, selectedDeptKey]);

  useEffect(() => {
    if (selectedDeptKey && !selectedGroup && !isLoading) {
      setSelectedDeptKey(null);
    }
  }, [selectedDeptKey, selectedGroup, isLoading]);

  useEffect(() => {
    setSearch("");
    setTypeFilter("all");
    setStatusFilter("all");
    // Reset list-view filters whenever the user enters or leaves a department
    // so a stale search typed in one view doesn't silently filter the other.
  }, [selectedDeptKey]);

  const filteredRegisters = useMemo(() => {
    if (!selectedGroup) return [];
    return filterStockRegisters(selectedGroup.registers, { search: debouncedSearch, typeFilter, statusFilter });
  }, [selectedGroup, debouncedSearch, typeFilter, statusFilter]);

  const {
    page,
    totalPages,
    pageItems: pagedRegisters,
    pageStart,
    pageEnd,
    setPage,
  } = useClientPagination(filteredRegisters, STOCK_REGISTERS_PAGE_SIZE, [debouncedSearch, typeFilter, statusFilter]);

  const storeOptions = useMemo(
    () => getCreatableStockRegisterStoreOptions(locations, user?.assigned_locations),
    [locations, user?.assigned_locations],
  );
  const stockRegisterListControls = useCopilotListControls({
    entity: "stock_register",
    filters: [
      {
        name: "search",
        type: "string",
        defaultValue: "",
        label: "Search",
        description: "Search by stock register number, type, or store.",
        setValue: value => setSearch(String(value ?? "")),
      },
      {
        name: "type",
        type: "enum",
        defaultValue: "all",
        label: "Type",
        options: [
          { value: "all", label: "All types" },
          { value: "CSR", label: "Consumable" },
          { value: "DSR", label: "Dead Stock" },
          { value: "FFR", label: "Furniture & Fixture" },
        ],
        setValue: value => setTypeFilter(String(value ?? "all")),
      },
      {
        name: "status",
        type: "enum",
        defaultValue: "all",
        label: "Status",
        options: [
          { value: "all", label: "All statuses" },
          { value: "active", label: "Active" },
          { value: "inactive", label: "Disabled" },
        ],
        setValue: value => setStatusFilter(String(value ?? "all")),
      },
    ],
    page,
    totalPages,
    setPage,
    visibleRows: pagedRegisters.map((register, index) => ({
      row_number: index + 1,
      id: register.id,
      detail_route: `/stock-registers/${register.id}`,
    })),
  });
  const pageBusy = busyAction !== null;
  const deleteBusyRegisterId = busyAction?.kind === "delete" ? busyAction.registerId : null;

  const stockRegistersListReadable = useMemo(() => buildCopilotListContext({
    route: "/stock-registers",
    entity: "stock_register",
    total: registers.length,
    filteredTotal: filteredRegisters.length,
    filters: {
      search: debouncedSearch || null,
      type: typeFilter,
      status: statusFilter,
    },
    pagination: { page, pageSize: STOCK_REGISTERS_PAGE_SIZE, totalPages },
    rows: pagedRegisters.map(register => ({
      id: register.id,
      register_number: register.register_number,
      register_type: register.register_type,
      store: register.store,
      store_name: register.store_name ?? null,
      is_active: register.is_active,
      can_delete: register.can_delete,
      detail_route: `/stock-registers/${register.id}`,
      available_actions: {
        edit: canManageRegisters,
        delete: canDeleteRegister && register.can_delete !== false,
        close: canManageRegisters && register.is_active,
        reopen: canManageRegisters && !register.is_active,
      },
    })),
    actions: {
      ...stockRegisterListControls,
      create_stock_register: canCreateRegister,
    },
    loading: isLoading || capsLoading || storesLoading,
    extra: {
      creatable_stores: storeOptions.map(store => ({
        id: store.id,
        name: store.name,
        code: store.code ?? null,
        location_type: store.location_type ?? null,
      })),
    },
  }), [
    canDeleteRegisters,
    canManageRegisters,
    capsLoading,
    filteredRegisters.length,
    isLoading,
    page,
    pagedRegisters,
    registers.length,
    debouncedSearch,
    statusFilter,
    storeOptions,
    stockRegisterListControls,
    storesLoading,
    totalPages,
    typeFilter,
  ]);

  useCopilotReadable({
    description:
      "Stock registers displayed after filters/pagination. Use visible_rows to resolve register numbers, stores, and active/closed status without SQL. Use extra.creatable_stores as the allowed store option source for the create form.",
    value: stockRegistersListReadable,
  });

  const openCreateModal = useCallback(() => {
    setEditingRegister(null);
    setModalOpen(true);
  }, []);

  useCopilotAction({
    name: "open_create_stock_register_form",
    description:
      "Open the Create Stock Register modal on the Stock Registers page before filling a new stock-register ledger.",
    parameters: {},
    allowed: canCreateRegister,
    enabled: true,
    requiredCapabilities: [{ module: "stock-registers", level: "manage" }],
    handler: () => {
      openCreateModal();
      return { ok: true };
    },
  });

  useEffect(() => {
    if (consumePendingOpen("stock_register_create") && canCreateRegister) {
      openCreateModal();
    }
  }, [canCreateRegister, openCreateModal]);

  useEffect(() => {
    const onOpen = (event: Event) => {
      const detail = (event as CustomEvent<{ formId?: string }>).detail;
      if (detail?.formId !== "stock_register_create") return;
      if (!canCreateRegister) return;
      openCreateModal();
    };
    window.addEventListener(SAME_PAGE_OPEN_EVENT, onOpen);
    return () => window.removeEventListener(SAME_PAGE_OPEN_EVENT, onOpen);
  }, [canCreateRegister, openCreateModal]);

  return (
    <div data-density={density}>
      <Topbar breadcrumb={["Operations", "Stock Registers"]} />

      <div className="page">
        {fetchError && (
          <div style={{ padding: "12px 16px", background: "var(--danger-weak)", border: "1px solid color-mix(in oklch, var(--danger) 30%, transparent)", borderRadius: "var(--radius)", color: "var(--danger)", fontSize: 13, marginBottom: 16 }}>
            {fetchError}
          </div>
        )}
        {actionError && (
          <div style={{ padding: "12px 16px", background: "var(--danger-weak)", border: "1px solid color-mix(in oklch, var(--danger) 30%, transparent)", borderRadius: "var(--radius)", color: "var(--danger)", fontSize: 13, marginBottom: 16 }}>
            {actionError}
          </div>
        )}
        {isLoading && (
          <div style={{ padding: "32px 0", textAlign: "center", color: "var(--text-2)", fontSize: 13 }}>
            Loading stock registers…
          </div>
        )}

        <div className="page-head">
          <div className="page-title-group">
            <h1>Stock Registers</h1>
            <div className="muted-note" style={{ marginTop: 4 }}>
              {selectedGroup
                ? `Registers under ${selectedGroup.department.name}. Open a register to see its stock entries.`
                : "Pick a location to see its registers."}
            </div>
          </div>
          {selectedGroup && (
            <Button type="button" variant="outline" size="sm" onClick={() => setSelectedDeptKey(null)}>
              <Ic d="M15 18l-6-6 6-6" size={12} />
              <span>All locations</span>
            </Button>
          )}
        </div>

        <div style={{ fontSize: 13, color: "var(--muted)", margin: "4px 0 12px" }}>
          Three default registers — Consumable (CSR), Dead Stock (DSR), and Furniture & Fixture (FFR) — are created automatically for every standalone location that holds stock, whatever its type. Only a system admin can add new ones.
        </div>

        <div className="filter-bar">
          <div className="filter-bar-left">
            <label className="search-input">
              <Ic d={<><circle cx="11" cy="11" r="7" /><path d="M21 21l-4.3-4.3" /></>} size={14} />
              <input
                placeholder={selectedGroup ? "Search by register number, type, or store…" : "Search locations…"}
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                onClick={e => { if (!e.currentTarget.value) e.currentTarget.setSelectionRange(0, 0); }}
                onFocus={e => { if (!e.currentTarget.value) e.currentTarget.setSelectionRange(0, 0); }}
              />
              {search && <button type="button" className="clear-search" onClick={e => { e.preventDefault(); setSearch(""); }}>×</button>}
            </label>

            {selectedGroup && (
              <>
                <div className="filter-select-group">
                  <div className="chip-filter-label">Type</div>
                  <div className="filter-select-wrap">
                    <ThemedSelect
                      value={typeFilter}
                      onChange={setTypeFilter}
                      size="compact"
                      ariaLabel="Filter stock registers by type"
                      options={[
                        { value: "all", label: "All types" },
                        { value: "CSR", label: "Consumable" },
                        { value: "DSR", label: "Dead Stock" },
                        { value: "FFR", label: "Furniture & Fixture" },
                      ]}
                    />
                  </div>
                </div>

                <div className="filter-select-group">
                  <div className="chip-filter-label">Status</div>
                  <div className="filter-select-wrap">
                    <ThemedSelect
                      value={statusFilter}
                      onChange={setStatusFilter}
                      size="compact"
                      ariaLabel="Filter stock registers by status"
                      options={[
                        { value: "all", label: "All statuses" },
                        { value: "active", label: "Active" },
                        { value: "inactive", label: "Disabled" },
                      ]}
                    />
                  </div>
                </div>
              </>
            )}
          </div>

          <div className="filter-bar-right">
            {selectedGroup && (
              <>
                <DensityToggle density={density} setDensity={setDensity} />
                <div className="seg" title="View mode">
                  <button type="button" className={"seg-btn icon-only" + (mode === "table" ? " active" : "")} onClick={() => setMode("table")} title="Table">
                    <Ic d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" size={14} />
                  </button>
                  <button type="button" className={"seg-btn icon-only" + (mode === "grid" ? " active" : "")} onClick={() => setMode("grid")} title="Grid">
                    <Ic d={<><rect x="3" y="3" width="7" height="7" /><rect x="14" y="3" width="7" height="7" /><rect x="3" y="14" width="7" height="7" /><rect x="14" y="14" width="7" height="7" /></>} size={14} />
                  </button>
                </div>
              </>
            )}
            {canCreateRegister && (
              <Button type="button" size="sm" onClick={openCreateModal} disabled={pageBusy}>
                <Ic d="M12 5v14M5 12h14" size={14} />
                Add Register
              </Button>
            )}
          </div>
        </div>

        {!selectedGroup ? (
          departmentView.length === 0 ? (
            <div className="table-card">
              <div style={{ padding: 24, textAlign: "center", color: "var(--muted)" }}>
                {registers.length === 0 ? "No stock registers yet." : "No locations match the current search."}
              </div>
            </div>
          ) : (
            <>
              <div className="muted-note mono" style={{ marginBottom: 12 }}>
                {departmentGroups.length} location{departmentGroups.length === 1 ? "" : "s"} · {registers.length} register{registers.length === 1 ? "" : "s"}
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 12 }}>
                {departmentView.map(group => (
                  <DepartmentCard key={group.key} group={group} onOpen={() => setSelectedDeptKey(group.key)} />
                ))}
              </div>
            </>
          )
        ) : mode === "table" ? (
          <div className="table-card">
            <div className="table-card-head">
              <div className="table-card-head-left">
                <div className="eyebrow">Registers list</div>
                <div className="table-count">
                  <span className="mono">{filteredRegisters.length}</span>
                  <span>of</span>
                  <span className="mono">{selectedGroup.registers.length}</span>
                  <span>registers</span>
                </div>
              </div>
            </div>
            <div className="h-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Register</th>
                    <th>Type</th>
                    <th>Store</th>
                    <th>Status</th>
                    <th>Updated</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredRegisters.length === 0 ? (
                    <tr>
                      <td colSpan={6}>
                        <div style={{ padding: "32px 12px", textAlign: "center", color: "var(--text-2)", fontSize: 13 }}>
                          No stock registers match the current filters.
                        </div>
                      </td>
                    </tr>
                  ) : (
                    pagedRegisters.map((register) => (
                      <StockRegisterRow
                        key={register.id}
                        register={register}
                        canEdit={canManageRegisters}
                        canDelete={canDeleteRegister && register.can_delete !== false}
                        pageBusy={pageBusy}
                        deleteBusy={deleteBusyRegisterId === register.id}
                        onEdit={() => { setEditingRegister(register); setModalOpen(true); }}
                        onDelete={() => handleDelete(register)}
                        onClose={() => { setLifecycleError(null); setStatusModal({ mode: "close", register }); }}
                        onReopen={() => { setLifecycleError(null); setStatusModal({ mode: "reopen", register }); }}
                        onOpen={() => router.push(`/stock-registers/${register.id}`)}
                      />
                    ))
                  )}
                </tbody>
              </table>
            </div>
            <ListPagination
              summary={formatListSummary(filteredRegisters.length, pageStart, pageEnd, "stock register", "stock registers")}
              page={page}
              totalPages={totalPages}
              onPrev={() => setPage(current => Math.max(1, current - 1))}
              onNext={() => setPage(current => Math.min(totalPages, current + 1))}
            />
          </div>
        ) : filteredRegisters.length > 0 ? (
          <div className="users-grid">
            {pagedRegisters.map((register) => (
              <StockRegisterCard
                key={register.id}
                register={register}
                canEdit={canManageRegisters}
                canDelete={canDeleteRegister && register.can_delete !== false}
                pageBusy={pageBusy}
                deleteBusy={deleteBusyRegisterId === register.id}
                onEdit={() => { setEditingRegister(register); setModalOpen(true); }}
                onDelete={() => handleDelete(register)}
                onClose={() => { setLifecycleError(null); setStatusModal({ mode: "close", register }); }}
                onReopen={() => { setLifecycleError(null); setStatusModal({ mode: "reopen", register }); }}
                onOpen={() => router.push(`/stock-registers/${register.id}`)}
              />
            ))}
          </div>
        ) : (
          <div className="table-card">
            <div style={{ padding: 24, textAlign: "center", color: "var(--muted)" }}>
              No stock registers match the current filters.
            </div>
          </div>
        )}
        {mode === "grid" && filteredRegisters.length > 0 ? (
          <ListPagination
            summary={formatListSummary(filteredRegisters.length, pageStart, pageEnd, "stock register", "stock registers")}
            page={page}
            totalPages={totalPages}
            onPrev={() => setPage(current => Math.max(1, current - 1))}
            onNext={() => setPage(current => Math.min(totalPages, current + 1))}
            standalone
          />
        ) : null}

        <StockRegisterModal
          open={modalOpen}
          mode={editingRegister ? "edit" : "create"}
          register={editingRegister}
          stores={storeOptions}
          storesLoading={storesLoading}
          storesError={storesError}
          onClose={() => { setModalOpen(false); setEditingRegister(null); }}
          onSave={handleSave}
        />
        <RegisterLifecycleModal
          open={statusModal !== null}
          mode={statusModal?.mode ?? "close"}
          register={statusModal?.register ?? null}
          actorName={user ? `${user.first_name} ${user.last_name}`.trim() || user.username : "Current user"}
          submitting={busyAction?.kind === "close" || busyAction?.kind === "reopen"}
          submitError={lifecycleError}
          onClose={() => { if (!busyAction) { setLifecycleError(null); setStatusModal(null); } }}
          onConfirm={handleLifecycle}
        />
      </div>
    </div>
  );
}
