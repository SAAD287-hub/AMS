from rest_framework import permissions


class DjoserSelfOnly(permissions.BasePermission):
    """Read-only self view through Djoser (GET /auth/users/me/, /auth/users/<self>/).

    Every mutation path (PATCH/PUT/DELETE/POST) is blocked here so the Djoser
    UserViewSet cannot be used to change username/email/password or escalate
    privileges in parallel to the scoped /api/users/management/ admin flow.
    """

    def has_permission(self, request, view):
        if request.method not in permissions.SAFE_METHODS:
            return False
        return bool(request.user.is_authenticated and view.action != 'list')

    def has_object_permission(self, request, view, obj):
        if request.method not in permissions.SAFE_METHODS:
            return False
        return obj.pk == request.user.pk


class DjoserUserCreateDisabled(permissions.BasePermission):
    message = 'Use the scoped user management API to create accounts.'

    def has_permission(self, request, view):
        return False


class StrictDjangoModelPermissions(permissions.DjangoModelPermissions):
    """
    Extends DjangoModelPermissions to also check for 'view' permissions on GET requests.
    Allows GET if user has ANY of the model permissions (view, add, change, delete).
    """
    def __init__(self):
        self.perms_map = {
            'GET': ['%(app_label)s.view_%(model_name)s'],
            'OPTIONS': [],
            'HEAD': [],
            'POST': ['%(app_label)s.add_%(model_name)s'],
            'PUT': ['%(app_label)s.change_%(model_name)s'],
            'PATCH': ['%(app_label)s.change_%(model_name)s'],
            'DELETE': ['%(app_label)s.delete_%(model_name)s'],
        }

    def has_permission(self, request, view):
        # Workaround for custom actions: DRF DjangoModelPermissions checks 'add' for all POSTs.
        # For detail actions (e.g., transitions), we should allow it if they have 'change' permission.
        
        # Determine if this is a detail request
        # 1. Standard check
        is_detail = getattr(view, 'detail', False)
        # 2. Action check (for custom actions, DRF sets .action but might not set .detail on the instance early enough)
        if not is_detail:
            action = getattr(view, 'action', None)
            if action:
                method = getattr(view, action, None)
                is_detail = getattr(method, 'detail', False)

        queryset = self._queryset(view)
        model_cls = queryset.model
        user = request.user
        app_label = model_cls._meta.app_label
        model_name = model_cls._meta.model_name

        if request.method == 'POST' and is_detail:
            # A POST on a detail route acts on an existing record, so it needs
            # 'change'. It used to accept 'add' too, which let add-only users
            # run transitions such as return_to_stock (audit M-10).
            change_perm = f"{app_label}.change_{model_name}"
            if user.has_perm(change_perm):
                return True
                
        if request.method == 'GET':
            # Allow GET if user has ANY of the model permissions (view, add, change, delete)
            # This ensures someone with 'change' can still 'view' the object to edit it.
            perms = [
                f"{app_label}.view_{model_name}",
                f"{app_label}.add_{model_name}",
                f"{app_label}.change_{model_name}",
                f"{app_label}.delete_{model_name}"
            ]
            if any(user.has_perm(p) for p in perms):
                return True

        return super().has_permission(request, view)
