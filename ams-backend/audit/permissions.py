"""Access to the audit log: superusers and members of the "System Admin" group only."""
from rest_framework.permissions import BasePermission

from inventory.permissions import _is_system_admin


def is_system_admin(user) -> bool:
    """Single definition of "admin" shared with inventory's register gates."""
    return _is_system_admin(user)


class IsSystemAdmin(BasePermission):
    message = 'Only system administrators can view the audit log.'

    def has_permission(self, request, view):  # type: ignore[override]
        return is_system_admin(request.user)
