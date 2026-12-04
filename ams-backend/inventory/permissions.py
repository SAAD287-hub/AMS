"""DRF permission classes for inventory endpoints."""
from rest_framework import permissions


def _is_system_admin(user) -> bool:
    """A user who is allowed to bypass department-scoped register gates.

    Mirrors the queryset bypass used in stock_register_views.py, so the UI,
    the permission class, and the view's scoping stay aligned.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name="System Admin").exists()


def _has_perm(user, codename: str) -> bool:
    dotted = codename if "." in codename else f"inventory.{codename}"
    # Role editors and tests can mutate permissions on an authenticated user
    # object during the same process. Avoid stale Django permission caches here.
    for cache_name in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, cache_name):
            delattr(user, cache_name)
    return user.has_perm(dotted)


class LocationPermission(permissions.BasePermission):
    """Domain-permission gate for /api/inventory/locations/."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_locations")
        if request.method == "POST":
            return _has_perm(user, "inventory.create_locations")
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_locations")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_locations")
        return False


class VendorPermission(permissions.BasePermission):
    """Gate for /api/inventory/vendors/ (audit H-8).

    Vendors belong to the Items module in the app (sidebar `module: "items"`),
    so writes use the items domain permissions. Reads stay open to every
    authenticated user because the stock-entry form loads the vendor list.
    """

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return True
        if request.method == "POST":
            return _has_perm(user, "inventory.create_items")
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_items")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_items")
        return False


class StockEntryPermission(permissions.BasePermission):
    """Domain-permission gate for /api/inventory/stock-entries/."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_stock_entries")

        if request.method == "POST":
            action = getattr(view, "action", None)
            if action == "acknowledge":
                return _has_perm(user, "inventory.edit_stock_entries") or _has_perm(user, "inventory.acknowledge_stockentry")
            if action in {"cancel", "correction_preview", "request_correction"}:
                return _has_perm(user, "inventory.edit_stock_entries")
            return _has_perm(user, "inventory.create_stock_entries")

        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_stock_entries")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_stock_entries")
        return False


class EmployeePermission(permissions.BasePermission):
    """Domain-permission gate for /api/inventory/employees/ and /persons/."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_employees") or _has_perm(user, "inventory.view_person")
        if request.method == "POST":
            return _has_perm(user, "inventory.create_employees")
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_employees")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_employees")
        return False


class CategoryPermission(permissions.BasePermission):
    """Domain-permission gate for /api/inventory/categories/.

    Category creation is restricted to superusers (admins). Edit and delete
    still honor the domain permissions, but POST will refuse any non-admin
    even when they hold ``inventory.create_categories``.
    """

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_categories")
        if request.method == "POST":
            return False
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_categories")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_categories")
        return False


class ItemPermission(permissions.BasePermission):
    """Domain-permission gate for /api/inventory/items/."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_items")
        if request.method == "POST":
            return _has_perm(user, "inventory.create_items")
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_items")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_items")
        return False


class ItemReadPermission(permissions.BasePermission):
    """Read-only companion gate for item-owned support endpoints."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_items")
        return False


class ItemCopilotSearchPermission(permissions.BasePermission):
    """
    Gate for the agent-only POST /items/copilot-search/ endpoint. Uses POST
    because the search payload is structured, but is logically a read, so
    we only require view_items, not create_items.
    """

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        return _has_perm(user, "inventory.view_items")


class ItemInstancePermission(permissions.BasePermission):
    """Item module gate for instance reads plus controlled instance edits."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_items")
        if request.method == "POST":
            action = getattr(view, "action", None)
            if action in {"serial_import_preview", "serial_import_apply"}:
                return (
                    _has_perm(user, "inventory.edit_items")
                    or _has_perm(user, "inventory.change_item_instance")
                )
            return _has_perm(user, "inventory.create_items")
        if request.method in {"PUT", "PATCH"}:
            return (
                _has_perm(user, "inventory.edit_items")
                or _has_perm(user, "inventory.change_item_instance")
            )
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_items")
        return False


class StockRegisterPermission(permissions.BasePermission):
    """Domain-permission gate for /api/inventory/stock-registers/.

    Creating and deleting a register is admin-only — the three defaults (CSR,
    DSR, FFR) are auto-seeded on every main store, the Central Store included,
    so no one needs to add or remove them. Edit, close, and reopen stay on their domain permissions
    so department users can still manage register lifecycle on their own store.
    """

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_stock_registers")
        if request.method == "POST":
            action = getattr(view, "action", None)
            if action in {"close", "reopen"}:
                return _has_perm(user, "inventory.edit_stock_registers")
            # Fresh create — admin only.
            return _is_system_admin(user)
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_stock_registers")
        if request.method == "DELETE":
            # Hard delete — admin only.
            return _is_system_admin(user)
        return False


class DepreciationPermission(permissions.BasePermission):
    """Domain-permission gate for depreciation endpoints."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        action = getattr(view, "action", None)
        if request.method in permissions.SAFE_METHODS or action in {"preview", "schedule", "uncapitalized"}:
            return _has_perm(user, "inventory.view_depreciation")
        if action in {"post", "reverse"}:
            return _has_perm(user, "inventory.post_depreciation")
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            # A viewset can ask for a stronger write permission. Rate versions
            # do (audit M-6): rates drive every posted figure.
            return _has_perm(user, getattr(view, "write_permission", "inventory.manage_depreciation"))
        return False


class StockAllocationPermission(permissions.BasePermission):
    """Gate for /api/inventory/stock-allocations/ (audit M-10).

    Allocations are written only by stock entries; the API is read-only apart
    from ``return_to_stock``, which puts stock back into a store and so needs
    the same domain permission as recording a stock movement.
    """

    READ_PERMS = (
        "inventory.view_stockallocation",
        "inventory.add_stockallocation",
        "inventory.change_stockallocation",
        "inventory.delete_stockallocation",
    )

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        if request.method in permissions.SAFE_METHODS:
            return any(_has_perm(user, perm) for perm in self.READ_PERMS)
        if getattr(view, "action", None) == "return_to_stock":
            return _has_perm(user, "inventory.create_stock_entries")
        return False


class MaintenancePermission(permissions.BasePermission):
    """Domain-permission gate for maintenance work-order endpoints."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        action = getattr(view, "action", None)
        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_maintenance")
        if action == "approve":
            return _has_perm(user, "inventory.approve_maintenance")
        if action == "complete":
            return _has_perm(user, "inventory.close_maintenance")
        if action in {"start", "cancel", "add_note"}:
            return _has_perm(user, "inventory.edit_maintenance")
        if request.method == "POST":
            return _has_perm(user, "inventory.create_maintenance")
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_maintenance")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_maintenance")
        return False


class MaintenancePlanPermission(permissions.BasePermission):
    """Domain-permission gate for preventive maintenance plans."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_maintenance")
        return _has_perm(user, "inventory.manage_maintenance_plans")


class MaintenanceMeterReadingPermission(permissions.BasePermission):
    """Domain-permission gate for maintenance meter and condition readings."""

    def has_permission(self, request, view):  # type: ignore[override]
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True

        if request.method in permissions.SAFE_METHODS:
            return _has_perm(user, "inventory.view_maintenance")
        if request.method == "POST":
            return _has_perm(user, "inventory.create_maintenance")
        if request.method in {"PUT", "PATCH"}:
            return _has_perm(user, "inventory.edit_maintenance")
        if request.method == "DELETE":
            return _has_perm(user, "inventory.delete_maintenance")
        return False
