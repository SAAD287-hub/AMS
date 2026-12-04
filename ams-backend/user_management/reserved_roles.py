"""Reserved roles: groups whose *name* confers privileges.

Several code paths identify administrators by group name rather than by a
permission: ``groups.filter(name='System Admin')`` grants global location
scope and audit-log access, and ``'Central Store Manager'`` bypasses the
stock-correction approval scope. Because the name itself is the privilege,
only someone who already holds administrator rights may create such a role,
rename one, delete one, or change who belongs to it (audit finding C-1).

Matching is case- and whitespace-insensitive so a look-alike such as
``"  system   ADMIN"`` is refused as well and cannot confuse admins reading
the role list.
"""
from inventory.permissions import _is_system_admin

RESERVED_ROLE_NAMES = ("System Admin", "Central Store Manager")

RESERVED_ROLE_MESSAGE = (
    "This role name is reserved for a system role. Only system administrators "
    "can create, rename or delete system roles."
)
RESERVED_MEMBERSHIP_MESSAGE = (
    "Only system administrators can add users to, or remove users from, "
    "system roles ({names})."
)


def normalize_role_name(name) -> str:
    return " ".join(str(name or "").split()).casefold()


_RESERVED_KEYS = frozenset(normalize_role_name(name) for name in RESERVED_ROLE_NAMES)


def is_reserved_role_name(name) -> bool:
    return normalize_role_name(name) in _RESERVED_KEYS


def can_manage_reserved_roles(user) -> bool:
    """Superusers and existing System Admin members."""
    return _is_system_admin(user)


def changed_reserved_roles(before, after) -> list[str]:
    """Names of reserved roles whose membership differs between two group collections."""
    before_ids = {group.pk: group.name for group in before or []}
    after_ids = {group.pk: group.name for group in after or []}
    changed = set(before_ids) ^ set(after_ids)
    names = {**before_ids, **after_ids}
    return sorted(names[pk] for pk in changed if is_reserved_role_name(names[pk]))
