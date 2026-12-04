from rest_framework import serializers
from django.contrib.auth.models import User, Permission, Group
from django.contrib.auth.password_validation import validate_password as django_validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from inventory.permissions import _is_system_admin
from .models import RoleMetadata, UserProfile
from .reserved_roles import (
    RESERVED_MEMBERSHIP_MESSAGE,
    RESERVED_ROLE_MESSAGE,
    can_manage_reserved_roles,
    changed_reserved_roles,
    is_reserved_role_name,
)
from .services.capability_service import (
    apply_module_selections,
    compute_capabilities_for_user,
    compute_inspection_stages_for_group,
    resolve_selections_to_codenames,
)
from ams.permissions_manifest import MODULES, INSPECTION_STAGE_PERMS
from inventory.models.location_model import Location


# Avatar upload safety limits. Enforced in UserManagementSerializer.validate_avatar.
_AVATAR_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB
_AVATAR_ALLOWED_CONTENT_TYPES = frozenset({'image/jpeg', 'image/png', 'image/webp'})
_AVATAR_ALLOWED_EXTENSIONS = frozenset({'.jpg', '.jpeg', '.png', '.webp'})


def _blacklist_user_refresh_tokens(user) -> None:
    """Blacklist every outstanding refresh token for the user.

    Invoked after a password change so that previously issued sessions
    (including any leaked refresh cookie) cannot survive the reset.
    """
    try:
        from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
        from rest_framework_simplejwt.tokens import RefreshToken
        from rest_framework_simplejwt.exceptions import TokenError
    except Exception:  # pragma: no cover - app always installed in this project
        return
    for outstanding in OutstandingToken.objects.filter(user=user):
        try:
            RefreshToken(outstanding.token).blacklist()
        except TokenError:
            continue


def _actor_permission_codenames(actor) -> set[str]:
    """All permission codenames (app_label.codename) the actor currently holds."""
    if actor is None or not getattr(actor, 'is_authenticated', False):
        return set()
    if actor.is_superuser:
        return set()  # unused — callers short-circuit on is_superuser.
    return set(actor.get_all_permissions())


def _group_permission_codenames(groups) -> set[str]:
    """Union of app_label.codename for every Permission reachable through `groups`."""
    out: set[str] = set()
    for group in groups or []:
        for perm in group.permissions.select_related('content_type').all():
            out.add(f"{perm.content_type.app_label}.{perm.codename}")
    return out


def _permissions_to_codenames(perms) -> set[str]:
    out: set[str] = set()
    for perm in perms or []:
        out.add(f"{perm.content_type.app_label}.{perm.codename}")
    return out


def _held_permission_codenames(user) -> set[str]:
    """Every app_label.codename granted to `user`, directly or through a role.

    Unlike ``User.get_all_permissions()`` this ignores ``is_active``: a
    disabled account still counts as privileged, otherwise an admin could
    reset its password and re-enable it.
    """
    perms = Permission.objects.filter(
        Q(user=user) | Q(group__user=user)
    ).values_list('content_type__app_label', 'codename').distinct()
    return {f"{app_label}.{codename}" for app_label, codename in perms}


TARGET_NOT_MODIFIABLE_MESSAGE = "You do not have permission to modify this account."
TARGET_SYSTEM_ADMIN_MESSAGE = "Only system administrators can modify or delete a System Admin account."
TARGET_MORE_PRIVILEGED_MESSAGE = (
    "You cannot modify or delete an account that holds permissions you do not have: {perms}"
)


def target_account_block_reason(actor, target):
    """Why `actor` may not write to or delete `target`, or None if allowed (audit H-2).

    A non-superuser admin may only manage accounts that are no more
    privileged than themselves: never superuser/staff accounts, never System
    Admin members unless they are one, and never an account whose effective
    permissions are not a subset of their own. This mirrors the rule that an
    admin cannot grant a permission they do not hold.
    """
    if target is None or actor is None or not getattr(actor, 'is_authenticated', False):
        return None
    if actor.is_superuser or target.pk == actor.pk:
        return None
    if target.is_superuser or target.is_staff:
        return TARGET_NOT_MODIFIABLE_MESSAGE
    if _is_system_admin(target) and not can_manage_reserved_roles(actor):
        return TARGET_SYSTEM_ADMIN_MESSAGE
    extra = _held_permission_codenames(target) - _actor_permission_codenames(actor)
    if extra:
        return TARGET_MORE_PRIVILEGED_MESSAGE.format(perms=", ".join(sorted(extra)))
    return None


def _run_django_password_validators(password: str, user=None) -> None:
    """Translate django password-validator errors into DRF ValidationError."""
    try:
        django_validate_password(password, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError({'password': list(exc.messages)})

class UserSerializer(serializers.ModelSerializer):
    permissions = serializers.SerializerMethodField()
    avatar_url = serializers.SerializerMethodField()
    ai_enabled = serializers.BooleanField(source='profile.ai_enabled', read_only=True)
    assigned_locations = serializers.PrimaryKeyRelatedField(
        source='profile.assigned_locations',
        many=True,
        read_only=True
    )
    groups_display = serializers.StringRelatedField(
        source='groups',
        many=True,
        read_only=True
    )

    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'first_name', 'last_name', 'is_superuser', 'is_staff', 'permissions', 'assigned_locations', 'groups_display', 'avatar_url', 'ai_enabled')
        read_only_fields = ('id', 'is_superuser', 'is_staff')


    def get_permissions(self, obj):
        return list(obj.get_all_permissions())

    def get_avatar_url(self, obj):
        avatar = getattr(getattr(obj, 'profile', None), 'avatar', None)
        if not avatar:
            return None
        request = self.context.get('request')
        url = avatar.url
        return request.build_absolute_uri(url) if request else url

class UserManagementSerializer(serializers.ModelSerializer):
    employee_id = serializers.CharField(source='profile.employee_id', required=False, allow_blank=True)
    avatar = serializers.ImageField(source='profile.avatar', required=False, allow_null=True, write_only=True)
    avatar_url = serializers.SerializerMethodField()
    ai_enabled = serializers.BooleanField(source='profile.ai_enabled', required=False)
    assigned_locations = serializers.PrimaryKeyRelatedField(
        source='profile.assigned_locations',
        many=True,
        queryset=Location.objects.all(),
        required=False
    )
    assigned_locations_display = serializers.StringRelatedField(
        source='profile.assigned_locations',
        many=True,
        read_only=True
    )
    user_permissions_list = serializers.SlugRelatedField(
        source='user_permissions',
        many=True,
        queryset=Permission.objects.all(),
        slug_field='codename',
        required=False
    )
    groups = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Group.objects.all(),
        required=False
    )
    groups_display = serializers.StringRelatedField(
        source='groups',
        many=True,
        read_only=True
    )
    is_active = serializers.BooleanField(source='profile.is_active', required=False)
    power_level = serializers.IntegerField(source='profile.power_level', read_only=True)
    password = serializers.CharField(write_only=True, required=False)
    current_password = serializers.CharField(write_only=True, required=False, allow_blank=True)
    created_at = serializers.DateTimeField(source='profile.created_at', read_only=True)

    class Meta:
        model = User
        fields = (
            'id', 'username', 'email', 'first_name', 'last_name', 'password',
            'current_password',
            'is_superuser', 'is_staff', 'is_active', 'power_level',
            'employee_id', 'assigned_locations', 'assigned_locations_display',
            'user_permissions_list', 'groups', 'groups_display', 'last_login',
            'created_at', 'avatar', 'avatar_url', 'ai_enabled',
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        if request and request.user:
            # Scope assignable locations to the admin's own spatial boundary.
            # DRF uses this queryset for both dropdown data and payload
            # validation, so out-of-scope location IDs are rejected server-side.
            self.fields['assigned_locations'].queryset = self._assignable_locations_for_request_user()

    def _assignable_locations_for_request_user(self):
        request = self.context.get('request')
        if not request or not request.user or not request.user.is_authenticated:
            return Location.objects.none()
        if request.user.is_superuser:
            return Location.objects.filter(is_active=True)

        try:
            return request.user.profile.get_assignable_locations_for_user_management()
        except UserProfile.DoesNotExist:
            return Location.objects.none()

    def _request_user_has_global_location_scope(self):
        request = self.context.get('request')
        if not request or not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_superuser:
            return True
        try:
            return request.user.profile.has_root_user_management_scope()
        except UserProfile.DoesNotExist:
            return False

    def _request_user_has_permission(self, codename):
        request = self.context.get('request')
        if not request or not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_superuser:
            return True
        permission_name = codename if "." in codename else f"user_management.{codename}"
        return request.user.has_perm(permission_name)

    def _request_user_can_manage_django_privileges(self):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        return bool(user and user.is_authenticated and user.is_superuser)

    def get_avatar_url(self, obj):
        avatar = getattr(getattr(obj, 'profile', None), 'avatar', None)
        if not avatar:
            return None
        request = self.context.get('request')
        url = avatar.url
        return request.build_absolute_uri(url) if request else url

    def _validate_django_privilege_flags(self, validated_data, instance=None):
        if self._request_user_can_manage_django_privileges():
            return

        errors = {}
        for field in ('is_superuser', 'is_staff'):
            if field not in validated_data:
                continue
            current_value = getattr(instance, field, False) if instance else False
            if bool(validated_data[field]) != bool(current_value):
                errors[field] = 'Only superusers can manage Django privilege flags.'

        if errors:
            raise serializers.ValidationError(errors)

    def _has_stock_entry_create_permission(self, groups, user_permissions):
        for group in groups or []:
            if group.permissions.filter(
                content_type__app_label='inventory',
                codename='create_stock_entries',
            ).exists():
                return True

        for permission in user_permissions or []:
            if (
                permission.content_type.app_label == 'inventory'
                and permission.codename == 'create_stock_entries'
            ):
                return True
        return False

    def _validate_stock_entry_creator_store_assignment(self, groups, user_permissions, locations):
        if not self._has_stock_entry_create_permission(groups, user_permissions):
            return

        if any(getattr(location, 'is_store', False) and getattr(location, 'is_active', True) for location in locations or []):
            return

        raise serializers.ValidationError({
            'assigned_locations': (
                "Users with stock-entry create permission must be assigned "
                "at least one store location."
            ),
        })

    def validate_assigned_locations(self, locations):
        request = self.context.get('request')
        if not request or not request.user or not request.user.is_authenticated:
            return locations
        if request.user.is_superuser:
            return locations

        allowed_ids = set(
            self._assignable_locations_for_request_user().values_list('id', flat=True)
        )

        invalid = [location for location in locations if location.id not in allowed_ids]
        if invalid:
            raise serializers.ValidationError(
                "You can only assign users to your assigned locations and their sub-locations."
            )
        return locations

    def validate_avatar(self, avatar):
        """Enforce size and content-type limits on avatar uploads.

        Pillow's ImageField.to_internal_value() only checks that the bytes
        decode as a known image; without this a user can upload a 50 MiB
        PNG or a decompression bomb with correct magic bytes.
        """
        if avatar in (None, ''):
            return avatar
        # String URLs are not uploads; let the view strip them elsewhere.
        if isinstance(avatar, str):
            return avatar

        size = getattr(avatar, 'size', None)
        if size is not None and size > _AVATAR_MAX_BYTES:
            raise serializers.ValidationError(
                f"Avatar image must be at most {_AVATAR_MAX_BYTES // (1024*1024)} MiB."
            )
        content_type = getattr(avatar, 'content_type', None)
        if content_type and content_type not in _AVATAR_ALLOWED_CONTENT_TYPES:
            raise serializers.ValidationError(
                "Only JPEG, PNG, or WebP avatars are allowed."
            )
        name = getattr(avatar, 'name', '') or ''
        lower = name.lower()
        if lower and not any(lower.endswith(ext) for ext in _AVATAR_ALLOWED_EXTENSIONS):
            raise serializers.ValidationError(
                "Avatar filename must end in .jpg, .jpeg, .png, or .webp."
            )
        return avatar

    def _validate_assignable_permission_scope(self, groups, user_permissions, field_labels):
        """Refuse to grant a Permission the caller does not hold.

        Prevents an admin with `assign_user_roles` from handing out roles or
        direct permissions that exceed their own privileges. Superusers are
        unaffected. The check compares the UNION of all permissions reachable
        through `groups` plus the direct `user_permissions` set against the
        caller's own effective permission set.
        """
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        if actor is None or not actor.is_authenticated:
            return
        if actor.is_superuser:
            return

        held = _actor_permission_codenames(actor)
        incoming = _group_permission_codenames(groups) | _permissions_to_codenames(user_permissions)
        extra = incoming - held
        if not extra:
            return
        raise serializers.ValidationError({
            field_labels['groups']: (
                "You cannot grant permissions you do not hold: "
                + ", ".join(sorted(extra))
            ),
        })

    def _validate_reserved_role_membership(self, before, after):
        """Only administrators may add or remove reserved-role membership (audit C-1).

        Membership of "System Admin" grants global scope by *name*, so the
        "cannot grant permissions you do not hold" check above does not cover
        it: the role can carry few or no permissions and still confer admin.
        """
        request = self.context.get('request')
        if can_manage_reserved_roles(getattr(request, 'user', None)):
            return
        changed = changed_reserved_roles(before, after)
        if changed:
            raise serializers.ValidationError({
                'groups': RESERVED_MEMBERSHIP_MESSAGE.format(names=", ".join(changed)),
            })

    def _validate_target_not_more_privileged(self, instance):
        """Non-superuser admins may not write to more-privileged accounts.

        Previously a scoped admin could rewrite the password / email / active
        flag of any account visible through their location scope, including
        users holding permissions the admin lacks, then log in as them
        (audit H-2). See ``target_account_block_reason``.
        """
        request = self.context.get('request')
        reason = target_account_block_reason(getattr(request, 'user', None), instance)
        if reason:
            raise serializers.ValidationError({'detail': reason})

    def create(self, validated_data):
        profile_data = validated_data.pop('profile', {})
        user_permissions = validated_data.pop('user_permissions', [])
        groups = validated_data.pop('groups', [])
        password = validated_data.pop('password', None)
        validated_data.pop('current_password', None)

        self._validate_django_privilege_flags(validated_data)

        if 'assigned_locations' in profile_data and not self._request_user_has_permission('assign_user_locations'):
            raise serializers.ValidationError({
                'assigned_locations': "You do not have permission to assign locations to users.",
            })

        if groups and not self._request_user_has_permission('assign_user_roles'):
            raise serializers.ValidationError({
                'groups': "You do not have permission to assign roles to users.",
            })

        if user_permissions and not self._request_user_has_permission('assign_user_roles'):
            raise serializers.ValidationError({
                'user_permissions_list': "You do not have permission to assign direct permissions to users.",
            })

        self._validate_reserved_role_membership(before=[], after=groups)

        # Refuse to grant Permissions the caller doesn't hold (prevents an
        # admin with assign_user_roles from handing out roles that exceed
        # their own privileges).
        self._validate_assignable_permission_scope(
            groups,
            user_permissions,
            field_labels={'groups': 'groups'},
        )

        # Enforce AUTH_PASSWORD_VALIDATORS on admin-created users.
        if password is not None:
            _run_django_password_validators(
                password,
                user=User(
                    username=validated_data.get('username', ''),
                    email=validated_data.get('email', ''),
                    first_name=validated_data.get('first_name', ''),
                    last_name=validated_data.get('last_name', ''),
                ),
            )

        self._validate_stock_entry_creator_store_assignment(
            groups,
            user_permissions,
            profile_data.get('assigned_locations', []),
        )

        setup_errors = {}
        if not groups:
            setup_errors['groups'] = "Assign at least one role to this user."

        if not profile_data.get('assigned_locations'):
            setup_errors['assigned_locations'] = (
                "Select at least one location to assign to this user."
            )

        if setup_errors:
            raise serializers.ValidationError(setup_errors)
        
        # Create user using create_user to hash password
        user = User.objects.create_user(
            username=validated_data.get('username'),
            email=validated_data.get('email', ''),
            password=password,
            first_name=validated_data.get('first_name', ''),
            last_name=validated_data.get('last_name', ''),
            is_superuser=validated_data.get('is_superuser', False),
            is_staff=validated_data.get('is_staff', False)
        )

        if user_permissions:
            user.user_permissions.set(user_permissions)
        
        if groups:
            user.groups.set(groups)

        # Profile is created by signal, so we update it
        profile = user.profile
        if 'employee_id' in profile_data:
            # Only honor a non-empty admin-provided id; blank -> let
            # UserProfile.save() auto-generate the next EMP-#### sequence.
            incoming_eid = profile_data['employee_id']
            if incoming_eid:
                profile.employee_id = incoming_eid
        if 'avatar' in profile_data:
            profile.avatar = profile_data['avatar']
        if 'ai_enabled' in profile_data:
            profile.ai_enabled = profile_data['ai_enabled']
        if 'is_active' in profile_data:
            profile.is_active = profile_data['is_active']
            user.is_active = profile_data['is_active']
            user.save(update_fields=['is_active'])
        if 'assigned_locations' in profile_data:
            profile.assigned_locations.set(profile_data['assigned_locations'])
        
        profile.save()
        return user

    def update(self, instance, validated_data):
        profile_data = validated_data.pop('profile', {})
        password = validated_data.pop('password', None)
        current_password = validated_data.pop('current_password', '')
        request = self.context.get('request')
        editing_self = (
            request is not None
            and request.user is not None
            and request.user.is_authenticated
            and instance.pk == request.user.pk
            and not request.user.is_superuser
        )
        password_change_for_self = (
            request is not None
            and request.user is not None
            and request.user.is_authenticated
            and instance.pk == request.user.pk
        )
        editing_own_account = password_change_for_self

        # Refuse to let a non-superuser admin edit a superuser/staff account.
        # Without this, any admin whose location scope happens to include a
        # superuser could reset that superuser's password / email.
        self._validate_target_not_more_privileged(instance)

        self._validate_django_privilege_flags(validated_data, instance)

        if editing_own_account and profile_data.get('is_active') is False:
            raise serializers.ValidationError({
                'is_active': "You cannot disable your own account.",
            })

        if password_change_for_self and password is not None and not instance.check_password(current_password):
            raise serializers.ValidationError({
                'current_password': "Enter your current password to change your password.",
            })

        # For any non-self password change, require the admin to re-enter
        # their OWN password. Blocks silent password rewrites by a
        # compromised admin session.
        if password is not None and not password_change_for_self:
            actor = getattr(request, 'user', None) if request else None
            if actor is None or not actor.is_authenticated or not actor.check_password(current_password):
                raise serializers.ValidationError({
                    'current_password': "Enter your current password to reset another user's password.",
                })

        # Run AUTH_PASSWORD_VALIDATORS on any password write (self or admin).
        if password is not None:
            _run_django_password_validators(password, user=instance)

        if editing_self and 'assigned_locations' in profile_data:
            incoming_ids = {loc.pk for loc in profile_data['assigned_locations']}
            current_ids = set(
                instance.profile.assigned_locations.values_list('pk', flat=True)
            )
            if incoming_ids != current_ids:
                raise serializers.ValidationError({
                    'assigned_locations': (
                        "You cannot change locations on your own profile. "
                        "Ask an admin with broader scope to update them."
                    ),
                })

        if editing_self and 'groups' in validated_data:
            incoming_ids = {group.pk for group in validated_data['groups']}
            current_ids = set(instance.groups.values_list('pk', flat=True))
            if incoming_ids != current_ids:
                raise serializers.ValidationError({
                    'groups': (
                        "You cannot change roles on your own profile. "
                        "Ask an admin with broader scope to update them."
                    ),
                })

        if editing_self and 'user_permissions' in validated_data:
            incoming_ids = {perm.pk for perm in validated_data['user_permissions']}
            current_ids = set(instance.user_permissions.values_list('pk', flat=True))
            if incoming_ids != current_ids:
                raise serializers.ValidationError({
                    'user_permissions_list': (
                        "You cannot change permissions on your own profile. "
                        "Ask an admin with broader scope to update them."
                    ),
                })

        if (
            not editing_self
            and not self._request_user_has_global_location_scope()
            and 'assigned_locations' in profile_data
            and not profile_data['assigned_locations']
        ):
            raise serializers.ValidationError({
                'assigned_locations': (
                    "Select at least one location within your assigned scope."
                ),
            })

        if 'assigned_locations' in profile_data and not self._request_user_has_permission('assign_user_locations'):
            raise serializers.ValidationError({
                'assigned_locations': "You do not have permission to assign locations to users.",
            })

        if 'groups' in validated_data and not self._request_user_has_permission('assign_user_roles'):
            raise serializers.ValidationError({
                'groups': "You do not have permission to assign roles to users.",
            })

        if 'user_permissions' in validated_data and not self._request_user_has_permission('assign_user_roles'):
            raise serializers.ValidationError({
                'user_permissions_list': "You do not have permission to assign direct permissions to users.",
            })

        if 'groups' in validated_data:
            self._validate_reserved_role_membership(
                before=list(instance.groups.all()), after=validated_data['groups'],
            )

        # Block editing one's own employee_id even for admins: EMP-#### is an
        # operational identifier and users should not be able to change their
        # own without broader admin review.
        if (
            instance.pk == getattr(getattr(request, 'user', None), 'pk', None)
            and 'employee_id' in profile_data
            and profile_data['employee_id']
            and profile_data['employee_id'] != instance.profile.employee_id
            and not getattr(request.user, 'is_superuser', False)
        ):
            raise serializers.ValidationError({
                'employee_id': (
                    "You cannot change your own employee ID. "
                    "Ask an administrator."
                ),
            })

        # Refuse to grant Permissions the caller doesn't hold on UPDATE too
        # (the same gap existed on create — mirrored here).
        if 'groups' in validated_data or 'user_permissions' in validated_data:
            effective_groups = (
                validated_data.get('groups')
                if 'groups' in validated_data
                else list(instance.groups.all())
            )
            effective_user_perms = (
                validated_data.get('user_permissions')
                if 'user_permissions' in validated_data
                else list(instance.user_permissions.select_related('content_type'))
            )
            self._validate_assignable_permission_scope(
                effective_groups,
                effective_user_perms,
                field_labels={'groups': 'groups'},
            )

        final_groups = (
            validated_data['groups']
            if 'groups' in validated_data
            else list(instance.groups.all())
        )
        final_user_permissions = (
            validated_data['user_permissions']
            if 'user_permissions' in validated_data
            else list(instance.user_permissions.select_related('content_type'))
        )
        final_locations = (
            profile_data['assigned_locations']
            if 'assigned_locations' in profile_data
            else list(instance.profile.assigned_locations.all())
        )
        self._validate_stock_entry_creator_store_assignment(
            final_groups,
            final_user_permissions,
            final_locations,
        )

        # Update User fields
        instance.username = validated_data.get('username', instance.username)
        instance.email = validated_data.get('email', instance.email)
        instance.first_name = validated_data.get('first_name', instance.first_name)
        instance.last_name = validated_data.get('last_name', instance.last_name)
        instance.is_superuser = validated_data.get('is_superuser', instance.is_superuser)
        instance.is_staff = validated_data.get('is_staff', instance.is_staff)
        if password is not None:
            instance.set_password(password)
            # Invalidate every outstanding refresh token for this user so a
            # leaked session cannot survive the reset. (SimpleJWT access
            # cookies are stateless and will expire on their own lifetime.)
            _blacklist_user_refresh_tokens(instance)

        if 'user_permissions' in validated_data:
            instance.user_permissions.set(validated_data['user_permissions'])

        if 'groups' in validated_data:
            instance.groups.set(validated_data['groups'])

        instance.save()

        # Update Profile fields
        profile = instance.profile
        if 'employee_id' in profile_data:
            # Non-empty values are admin overrides and win. Blank values do
            # NOT clear an already-assigned id (would regenerate a new one on
            # save() and change a visible operational identifier); they only
            # take effect when no id has been assigned yet, in which case
            # save() will auto-generate the next EMP-#### sequence.
            incoming_eid = profile_data['employee_id']
            if incoming_eid:
                profile.employee_id = incoming_eid
        if 'avatar' in profile_data:
            profile.avatar = profile_data['avatar']
        if 'ai_enabled' in profile_data:
            profile.ai_enabled = profile_data['ai_enabled']
        if 'is_active' in profile_data:
            profile.is_active = profile_data['is_active']
            instance.is_active = profile_data['is_active']
        if 'assigned_locations' in profile_data:
            profile.assigned_locations.set(profile_data['assigned_locations'])

        profile.save()
        if 'is_active' in profile_data:
            instance.save(update_fields=['is_active'])
        return instance

class UserProfileSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    assigned_locations_display = serializers.StringRelatedField(source='assigned_locations', many=True, read_only=True)

    class Meta:
        model = UserProfile
        fields = ('id', 'user', 'employee_id', 'avatar', 'assigned_locations', 'assigned_locations_display', 'is_active', 'ai_enabled', 'created_at', 'updated_at')

    def update(self, instance, validated_data):
        # Reuse the management contract, including assignment permissions,
        # self-edit restrictions, active-user sync and scoped location checks.
        manager = UserManagementSerializer(
            instance.user, data=self.initial_data, partial=self.partial,
            context=self.context,
        )
        manager.is_valid(raise_exception=True)
        manager.save()
        instance.refresh_from_db()
        return instance

class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)
    employee_id = serializers.CharField(required=False, write_only=True)
    assigned_locations = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Location.objects.all(), required=False, write_only=True
    )

    class Meta:
        model = User
        fields = ('username', 'password', 'email', 'first_name', 'last_name', 'employee_id', 'assigned_locations')

    def create(self, validated_data):
        employee_id = validated_data.pop('employee_id', None)
        assigned_locations = validated_data.pop('assigned_locations', [])
        
        user = User.objects.create_user(
            username=validated_data['username'],
            email=validated_data.get('email', ''),
            password=validated_data['password'],
            first_name=validated_data.get('first_name', ''),
            last_name=validated_data.get('last_name', '')
        )
        
        # Profile is created by signal, so we catch it and update
        profile, created = UserProfile.objects.get_or_create(user=user)
        if employee_id:
            profile.employee_id = employee_id
        if assigned_locations:
            profile.assigned_locations.set(assigned_locations)
        profile.save()
        
        return user

class GroupSerializer(serializers.ModelSerializer):
    """Role serializer backed by the capability manifest.

    Input (preferred): `module_selections`, a dict like
        {"users": "manage", "roles": "view"}
    which is resolved via apply_module_selections() into the underlying perms.

    Input (fallback, legacy / superuser escape hatch): `permissions`, a flat
    list of Permission IDs. Kept so raw assignment still works from the Django
    admin and tests.

    Output always includes both `module_selections` (derived) and
    `permissions_details` so the UI can choose its representation.
    """

    permissions_details = serializers.SerializerMethodField()
    module_selections = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(source='role_metadata.created_at', read_only=True, allow_null=True)
    created_by_name = serializers.CharField(source='role_metadata.created_by.username', read_only=True, allow_null=True)
    permission_count = serializers.SerializerMethodField()
    user_count = serializers.SerializerMethodField()
    permissions = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Permission.objects.all(),
        required=False,
    )

    class Meta:
        model = Group
        fields = (
            'id', 'name',
            'permissions', 'permissions_details',
            'module_selections', 'inspection_stages',
            'permission_count', 'user_count', 'created_at', 'created_by_name',
        )

    def validate_name(self, value):
        """Reserved role names confer privileges by name (audit C-1).

        Non-administrators may not mint one (create / rename to it) or retire
        one (rename it away). Resubmitting a role's current name is not a
        rename and stays allowed.
        """
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        if can_manage_reserved_roles(actor):
            return value
        instance = self.instance
        if instance is not None and value == instance.name:
            return value
        if is_reserved_role_name(value) or (
            instance is not None and is_reserved_role_name(instance.name)
        ):
            raise serializers.ValidationError(RESERVED_ROLE_MESSAGE)
        return value

    def get_permissions_details(self, obj):
        perms = getattr(obj, 'prefetched_permissions', None)
        if perms is None:
            perms = obj.permissions.select_related('content_type')
        return [
            {
                'id': p.id,
                'name': p.name,
                'codename': p.codename,
                'model': p.content_type.model
            }
            for p in perms
        ]

    def get_permission_count(self, obj):
        return getattr(obj, 'permission_count', obj.permissions.count())

    def get_user_count(self, obj):
        return getattr(obj, 'user_count', obj.user_set.count())

    inspection_stages = serializers.SerializerMethodField()

    def get_module_selections(self, obj):
        """Back-compute the highest matching level per module for this group."""
        from ams.permissions_manifest import LEVEL_ORDER
        perms = getattr(obj, 'prefetched_permissions', None)
        if perms is None:
            perms = obj.permissions.select_related('content_type')
        held = {f"{p.content_type.app_label}.{p.codename}" for p in perms}
        out: dict[str, str | None] = {}
        for module, levels in MODULES.items():
            current: str | None = None
            for level_name in LEVEL_ORDER:
                if level_name not in levels:
                    continue
                if set(levels[level_name]["perms"]).issubset(held):
                    current = level_name
            out[module] = current
        return out

    def get_inspection_stages(self, obj):
        """Return stage keys this group holds for the inspections module."""
        return compute_inspection_stages_for_group(obj)

    def _pop_module_selections(self):
        """Extract module_selections and inspection_stages from raw request.data."""
        request = self.context.get('request')
        if request is None:
            return None, None
        raw = request.data.get('module_selections')
        if raw is None:
            return None, None
        if not isinstance(raw, dict):
            raise serializers.ValidationError({'module_selections': 'Must be an object mapping module -> level.'})
        from ams.permissions_manifest import READ_PERMS
        for module, level in raw.items():
            if module not in MODULES and module in READ_PERMS:
                if level not in (None, 'none', 'view'):
                    raise serializers.ValidationError({'module_selections': f"Unknown level {level!r} for module {module!r}"})
                continue
            if module not in MODULES:
                raise serializers.ValidationError({'module_selections': f"Unknown module: {module!r}"})
            if level not in (None, 'none') and level not in MODULES[module]:
                raise serializers.ValidationError({'module_selections': f"Unknown level {level!r} for module {module!r}"})

        inspection_stages = request.data.get('inspection_stages')
        if inspection_stages is not None:
            if not isinstance(inspection_stages, list):
                raise serializers.ValidationError({'inspection_stages': 'Must be a list of stage keys.'})
            valid_keys = set(INSPECTION_STAGE_PERMS.keys())
            for key in inspection_stages:
                if key not in valid_keys:
                    raise serializers.ValidationError({'inspection_stages': f"Unknown stage: {key!r}"})

        return raw, inspection_stages

    def _enforce_actor_can_grant(self, module_selections, inspection_stages, permissions):
        """Refuse to let a non-superuser grant permissions they do not hold.

        Covers BOTH the module_selections path (resolved to codenames via the
        manifest) and the raw `permissions` IDs escape hatch. Without this
        check a role designer with just `create_roles` + `assign_permissions_to_roles`
        could mint a role that includes permissions they themselves lack and
        then self-assign it — a classic vertical privilege escalation.
        """
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        if actor is None or not actor.is_authenticated or actor.is_superuser:
            return

        incoming: set[str] = set()
        if module_selections is not None:
            incoming |= set(resolve_selections_to_codenames(module_selections, inspection_stages))
        if permissions is not None and permissions is not serializers.empty:
            for perm in permissions or []:
                incoming.add(f"{perm.content_type.app_label}.{perm.codename}")

        held = set(actor.get_all_permissions())
        extra = incoming - held
        if extra:
            raise serializers.ValidationError({
                'permissions': (
                    "You cannot grant permissions you do not hold: "
                    + ", ".join(sorted(extra))
                ),
            })

    def create(self, validated_data):
        module_selections, inspection_stages = self._pop_module_selections()
        permissions = validated_data.pop('permissions', None)
        self._enforce_actor_can_grant(module_selections, inspection_stages, permissions)
        group = Group.objects.create(name=validated_data['name'])

        request = self.context.get('request')
        if request and request.user and request.user.is_authenticated:
            RoleMetadata.objects.update_or_create(
                group=group,
                defaults={'created_by': request.user},
            )
        else:
            RoleMetadata.objects.get_or_create(group=group)

        if module_selections is not None:
            apply_module_selections(group, module_selections, inspection_stages)
        elif permissions:
            group.permissions.set(permissions)
        return group

    def update(self, instance, validated_data):
        module_selections, inspection_stages = self._pop_module_selections()
        permissions = validated_data.pop('permissions', serializers.empty)
        self._enforce_actor_can_grant(module_selections, inspection_stages, permissions)
        RoleMetadata.objects.get_or_create(group=instance)
        if 'name' in validated_data:
            instance.name = validated_data['name']
            instance.save()
        if module_selections is not None:
            apply_module_selections(instance, module_selections, inspection_stages)
        elif permissions is not serializers.empty:
            instance.permissions.set(permissions or [])
        return instance
