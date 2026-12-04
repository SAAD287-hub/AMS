from rest_framework import viewsets, permissions, filters
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, UserRateThrottle
from rest_framework.views import APIView
from django.contrib.auth.models import User, Permission, Group
from django.db.models import Count, Prefetch
from django.http import QueryDict


class _RegisterRateThrottle(ScopedRateThrottle):
    """Throttle admin user-creation POSTs, keyed per admin.

    Rate from DEFAULT_THROTTLE_RATES['user_provisioning'].
    """
    def allow_request(self, request, view):
        self.scope = 'user_provisioning'
        self.rate = self.get_rate()
        self.num_requests, self.duration = self.parse_rate(self.rate)
        return super(ScopedRateThrottle, self).allow_request(request, view)


class _PasswordChangeRateThrottle(UserRateThrottle):
    """Throttle only when the request is actually changing the password."""
    scope = 'password_change'

    def allow_request(self, request, view):
        data = getattr(request, 'data', None)
        if not data:
            return True
        try:
            pw = data.get('password')
        except AttributeError:
            return True
        if not pw:
            return True
        return super().allow_request(request, view)


class _AvatarUploadRateThrottle(UserRateThrottle):
    """Throttle only when the request is actually uploading an avatar file."""
    scope = 'avatar_upload'

    def allow_request(self, request, view):
        data = getattr(request, 'data', None)
        if not data:
            return True
        try:
            av = data.get('avatar')
        except AttributeError:
            return True
        # empty string / None means "clear", not an upload: skip throttling
        if av in (None, ''):
            return True
        # if it's just a string URL (not a file), skip too
        if isinstance(av, str):
            return True
        return super().allow_request(request, view)

from rest_framework.exceptions import PermissionDenied

from .models import UserProfile
from .reserved_roles import RESERVED_ROLE_MESSAGE, can_manage_reserved_roles, is_reserved_role_name
from .permissions import (
    AvailableRolePermissionsPermission,
    RolePermission,
    UserAccountPermission,
    _has_perm,
)
from .serializers import (
    GroupSerializer,
    UserManagementSerializer,
    UserProfileSerializer,
    UserSerializer,
    target_account_block_reason,
)

# Fields a non-admin is allowed to change on their OWN record via the
# /api/users/management/ self-edit path. Keep this set tight since adding a
# field here means a regular user can self-assign it without admin perms.
SELF_EDIT_ALLOWED_FIELDS = frozenset({
    "first_name",
    "last_name",
    "email",
    "avatar",
    "ai_enabled",  # only to switch it off; see _refuse_self_enabling_assistant
})


def _requested_true(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "on"}

# A user may also change their OWN password from the topbar dialog. These keys
# are let through only on the /api/users/management/ self-edit path, where
# UserManagementSerializer.update() requires the correct current password,
# runs AUTH_PASSWORD_VALIDATORS and revokes refresh tokens (audit H-1).
SELF_PASSWORD_CHANGE_FIELDS = frozenset({
    "password",
    "current_password",
})


def _visible_users_queryset(request_user):
    base_qs = (
        User.objects.all()
        .select_related("profile")
        .prefetch_related(
            "profile__assigned_locations",
            Prefetch(
                "user_permissions",
                queryset=Permission.objects.select_related("content_type"),
            ),
            Prefetch(
                "groups",
                queryset=Group.objects.prefetch_related(
                    Prefetch(
                        "permissions",
                        queryset=Permission.objects.select_related("content_type"),
                    )
                ),
            ),
        )
        .order_by("id")
    )
    if request_user.is_superuser:
        return base_qs
    has_user_view = (
        request_user.has_perm("user_management.view_user_accounts")
        or request_user.has_perm("user_management.view_all_user_accounts")
    )
    if not has_user_view:
        return base_qs.filter(id=request_user.id)
    try:
        profile = request_user.profile
    except UserProfile.DoesNotExist:
        return base_qs.filter(id=request_user.id)
    if profile.has_root_user_management_scope():
        return base_qs
    managed_locations = profile.get_user_management_locations()
    if managed_locations.exists():
        return base_qs.filter(
            profile__assigned_locations__in=managed_locations
        ).distinct()
    return base_qs.filter(id=request_user.id)


class UserProfileViewSet(viewsets.ModelViewSet):
    http_method_names = ['get', 'patch', 'put', 'head', 'options']
    queryset = UserProfile.objects.all().select_related("user").prefetch_related("assigned_locations")
    serializer_class = UserProfileSerializer
    permission_classes = [permissions.IsAuthenticated, UserAccountPermission]
    filter_backends = [filters.SearchFilter]
    search_fields = ["user__username", "employee_id"]

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.user_id == request.user.pk and not (
            request.user.is_superuser or _has_perm(request.user, 'edit_user_accounts')
        ):
            UserViewSet._refuse_self_enabling_assistant(instance.user, request.data)
            serializer = self.get_serializer(
                instance, data=UserViewSet._restrict_to_self_edit_fields(request.data),
                partial=True,
            )
            serializer.is_valid(raise_exception=True)
            self.perform_update(serializer)
            return Response(serializer.data)
        return super().partial_update(request, *args, **kwargs)

    def get_queryset(self):
        request_user = self.request.user
        base_qs = (
            UserProfile.objects.all()
            .select_related("user")
            .prefetch_related("assigned_locations")
            .order_by("id")
        )
        if request_user.is_superuser:
            return base_qs
        has_user_view = (
            request_user.has_perm("user_management.view_user_accounts")
            or request_user.has_perm("user_management.view_all_user_accounts")
        )
        if not has_user_view:
            return base_qs.filter(user=request_user)
        try:
            profile = request_user.profile
        except UserProfile.DoesNotExist:
            return base_qs.filter(user=request_user)
        if profile.has_root_user_management_scope():
            return base_qs
        managed_locations = profile.get_user_management_locations()
        if managed_locations.exists():
            return base_qs.filter(
                assigned_locations__in=managed_locations
            ).distinct()
        return base_qs.filter(user=request_user)


class UserViewSet(viewsets.ModelViewSet):
    serializer_class = UserManagementSerializer
    permission_classes = [permissions.IsAuthenticated, UserAccountPermission]
    filter_backends = [filters.SearchFilter]
    search_fields = ["username", "email", "first_name", "last_name"]

    def get_queryset(self):
        return _visible_users_queryset(self.request.user)

    def get_throttles(self):
        throttles = super().get_throttles()
        if self.action == 'create':
            throttles.append(_RegisterRateThrottle())
        if self.action in {'update', 'partial_update'}:
            throttles.append(_PasswordChangeRateThrottle())
            throttles.append(_AvatarUploadRateThrottle())
        return throttles

    def partial_update(self, request, *args, **kwargs):
        """Override to sanitize input for non-admin self-edits.

        Background: the profile-settings modal in the topbar lets any user
        update their own name and avatar via PATCH. The permission class
        allows this (see UserAccountPermission), but we still need to
        prevent a regular user from escalating privileges by including
        fields like ``is_superuser`` or ``groups`` in the same request.
        Here we strip every field that isn't in ``SELF_EDIT_ALLOWED_FIELDS``
        when the requester is editing their own record without admin perms.
        Admins and superusers are unaffected.
        """
        instance = self.get_object()
        user = request.user
        is_admin = (
            user.is_superuser
            or _has_perm(user, "user_management.edit_user_accounts")
        )
        if instance.pk == user.pk and not is_admin:
            self._refuse_self_enabling_assistant(instance, request.data)
            sanitized = self._restrict_to_self_edit_fields(
                request.data,
                allowed=SELF_EDIT_ALLOWED_FIELDS | SELF_PASSWORD_CHANGE_FIELDS,
            )
            serializer = self.get_serializer(
                instance, data=sanitized, partial=True,
            )
            serializer.is_valid(raise_exception=True)
            self.perform_update(serializer)
            return Response(serializer.data)
        return super().partial_update(request, *args, **kwargs)

    def perform_destroy(self, instance):
        # Same rule as edits: a scoped admin cannot delete a superuser, a
        # System Admin member, or anyone holding permissions they lack (audit H-2).
        reason = target_account_block_reason(self.request.user, instance)
        if reason:
            raise PermissionDenied(reason)
        super().perform_destroy(instance)

    @staticmethod
    def _refuse_self_enabling_assistant(instance, data):
        """The assistant sends inventory data to an external provider, so an
        administrator decides who uses it (audit M-23). A user may still switch
        it off, or resend the value they already have."""
        if "ai_enabled" not in data or not _requested_true(data.get("ai_enabled")):
            return
        profile = getattr(instance, "profile", None)
        if profile is not None and profile.ai_enabled:
            return
        raise PermissionDenied("An administrator must enable the assistant for your account.")

    @staticmethod
    def _restrict_to_self_edit_fields(data, allowed=SELF_EDIT_ALLOWED_FIELDS):
        """Return a copy of `data` containing only the safe self-edit fields.

        Handles both QueryDict (multipart upload, what the avatar form
        sends) and plain dict (JSON). Preserves the original type so the
        downstream serializer parses files correctly.
        """
        if isinstance(data, QueryDict):
            clean = QueryDict("", mutable=True)
            for key in data.keys():
                if key in allowed:
                    clean.setlist(key, data.getlist(key))
            return clean
        # Plain dict / Mapping
        return {k: v for k, v in data.items() if k in allowed}


class GroupViewSet(viewsets.ModelViewSet):
    queryset = (
        Group.objects.all()
        .select_related("role_metadata", "role_metadata__created_by")
        .prefetch_related(
            Prefetch(
                "permissions",
                queryset=Permission.objects.select_related("content_type"),
                to_attr="prefetched_permissions",
            )
        )
        .annotate(
            permission_count=Count("permissions", distinct=True),
            user_count=Count("user", distinct=True),
        )
        .order_by("name", "id")
    )
    serializer_class = GroupSerializer
    permission_classes = [permissions.IsAuthenticated, RolePermission]
    filter_backends = [filters.SearchFilter]
    search_fields = ["name"]

    def perform_destroy(self, instance):
        # Deleting a reserved role demotes every member at once and frees the
        # name for re-use; only administrators may do it (audit C-1).
        if is_reserved_role_name(instance.name) and not can_manage_reserved_roles(self.request.user):
            raise PermissionDenied(RESERVED_ROLE_MESSAGE)
        super().perform_destroy(instance)


class AvailablePermissionsView(APIView):
    """Legacy endpoint: returns the raw Django permission catalog.

    Kept for the advanced/escape-hatch flow. New admin UI should render from
    /auth/capabilities/ manifest instead of listing individual permissions.
    """

    permission_classes = [permissions.IsAuthenticated, AvailableRolePermissionsPermission]

    def get(self, request):
        perms = list(
            Permission.objects.filter(
                content_type__app_label__in=["inventory", "user_management"]
            ).select_related("content_type")
        )
        data = [
            {
                "id": p.id,
                "name": p.name,
                "codename": p.codename,
                "app_label": p.content_type.app_label,
                "model": p.content_type.model,
            }
            for p in perms
        ]
        return Response(data)
