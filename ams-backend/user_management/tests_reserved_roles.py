"""Regression tests for audit finding C-1: reserved (name-identified) roles.

Admin status in AMS is decided by membership of a group *named*
"System Admin" (inventory.permissions._is_system_admin and ~12 other call
sites), and "Central Store Manager" grants a scope bypass by name too. These
tests pin that non-administrators can neither mint such a role (create /
rename), destroy one (rename away / delete), nor hand out or strip its
membership, while ordinary role and user management keeps working.
"""
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Location, LocationType
from inventory.permissions import _is_system_admin


def _perm(dotted):
    app_label, codename = dotted.split('.', 1)
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


class ReservedRoleNameTests(TestCase):
    """Role designers (edit/create/delete_roles) cannot touch reserved role names."""

    def setUp(self):
        self.client = APIClient()
        self.designer_role = Group.objects.create(name='Role Designers')
        self.designer_role.permissions.add(
            _perm('user_management.view_roles'),
            _perm('user_management.create_roles'),
            _perm('user_management.edit_roles'),
            _perm('user_management.delete_roles'),
        )
        self.designer = User.objects.create_user(username='designer', password='pw')
        self.designer.groups.add(self.designer_role)
        self.client.force_authenticate(self.designer)

    def _fresh_designer(self):
        return User.objects.get(pk=self.designer.pk)

    def test_cannot_rename_own_role_to_system_admin_when_none_exists(self):
        resp = self.client.patch(
            f'/api/users/groups/{self.designer_role.pk}/', {'name': 'System Admin'}, format='json',
        )
        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('name', resp.data)
        self.designer_role.refresh_from_db()
        self.assertEqual(self.designer_role.name, 'Role Designers')
        self.assertFalse(_is_system_admin(self._fresh_designer()))

    def test_cannot_rename_existing_system_admin_role_away_then_take_the_name(self):
        """The exact two-request escalation reproduced in the audit."""
        sysadmin = Group.objects.create(name='System Admin')
        first = self.client.patch(
            f'/api/users/groups/{sysadmin.pk}/', {'name': 'Old System Admin'}, format='json',
        )
        second = self.client.patch(
            f'/api/users/groups/{self.designer_role.pk}/', {'name': 'System Admin'}, format='json',
        )
        self.assertEqual(first.status_code, 400, first.data)
        self.assertEqual(second.status_code, 400, second.data)
        sysadmin.refresh_from_db()
        self.assertEqual(sysadmin.name, 'System Admin')
        self.assertFalse(_is_system_admin(self._fresh_designer()))
        self.assertEqual(self.client.get('/api/audit/events/').status_code, 403)

    def test_cannot_create_role_with_reserved_name_or_disguised_variant(self):
        for name in ('System Admin', 'Central Store Manager', '  system   ADMIN ', 'central store manager'):
            with self.subTest(name=name):
                resp = self.client.post('/api/users/groups/', {'name': name}, format='json')
                self.assertEqual(resp.status_code, 400, resp.data)
                self.assertIn('name', resp.data)
        self.assertFalse(Group.objects.filter(name__iexact='system admin').exists())
        self.assertFalse(Group.objects.filter(name__iexact='central store manager').exists())

    def test_cannot_rename_central_store_manager(self):
        csm = Group.objects.create(name='Central Store Manager')
        resp = self.client.patch(f'/api/users/groups/{csm.pk}/', {'name': 'Renamed'}, format='json')
        self.assertEqual(resp.status_code, 400, resp.data)
        csm.refresh_from_db()
        self.assertEqual(csm.name, 'Central Store Manager')

    def test_put_cannot_rename_reserved_role_either(self):
        sysadmin = Group.objects.create(name='System Admin')
        resp = self.client.put(f'/api/users/groups/{sysadmin.pk}/', {'name': 'Gone'}, format='json')
        self.assertEqual(resp.status_code, 400, resp.data)
        sysadmin.refresh_from_db()
        self.assertEqual(sysadmin.name, 'System Admin')

    def test_cannot_delete_reserved_role(self):
        sysadmin = Group.objects.create(name='System Admin')
        resp = self.client.delete(f'/api/users/groups/{sysadmin.pk}/')
        self.assertEqual(resp.status_code, 403, getattr(resp, 'data', None))
        self.assertTrue(Group.objects.filter(pk=sysadmin.pk).exists())

    # ---- behaviour that must keep working ----------------------------------

    def test_can_still_rename_and_delete_ordinary_roles(self):
        ordinary = Group.objects.create(name='Lab Assistants')
        resp = self.client.patch(f'/api/users/groups/{ordinary.pk}/', {'name': 'Lab Staff'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        ordinary.refresh_from_db()
        self.assertEqual(ordinary.name, 'Lab Staff')
        self.assertEqual(self.client.delete(f'/api/users/groups/{ordinary.pk}/').status_code, 204)

    def test_saving_reserved_role_with_unchanged_name_is_not_a_rename(self):
        """A role form that resubmits the current name must not be rejected as a rename."""
        csm = Group.objects.create(name='Central Store Manager')
        admin_member = User.objects.create_user(username='sysadmin-member', password='pw')
        admin_member.groups.add(Group.objects.create(name='System Admin'))
        admin_member.user_permissions.add(
            _perm('user_management.view_roles'), _perm('user_management.edit_roles'),
        )
        self.client.force_authenticate(admin_member)
        resp = self.client.patch(
            f'/api/users/groups/{csm.pk}/', {'name': 'Central Store Manager'}, format='json',
        )
        self.assertEqual(resp.status_code, 200, resp.data)

    def test_superuser_can_create_and_rename_reserved_roles(self):
        root = User.objects.create_superuser(username='root', password='pw', email='')
        self.client.force_authenticate(root)
        created = self.client.post('/api/users/groups/', {'name': 'System Admin'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        renamed = self.client.patch(
            f"/api/users/groups/{created.data['id']}/", {'name': 'Platform Admin'}, format='json',
        )
        self.assertEqual(renamed.status_code, 200, renamed.data)

    def test_system_admin_member_can_create_reserved_role(self):
        admin_member = User.objects.create_user(username='sysadmin-creator', password='pw')
        admin_member.groups.add(Group.objects.create(name='System Admin'))
        admin_member.user_permissions.add(
            _perm('user_management.view_roles'), _perm('user_management.create_roles'),
        )
        self.client.force_authenticate(admin_member)
        resp = self.client.post('/api/users/groups/', {'name': 'Central Store Manager'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)


class ReservedRoleMembershipTests(TestCase):
    """User admins cannot grant or strip reserved-role membership."""

    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Reserved Root', location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        cls.dept = Location.objects.create(
            name='Reserved Dept', location_type=LocationType.DEPARTMENT,
            parent_location=cls.root, is_standalone=True,
        )
        cls.lab = Location.objects.create(
            name='Reserved Lab', location_type=LocationType.LAB,
            parent_location=cls.dept, is_standalone=False,
        )
        # A reserved role that holds no permissions: the pre-existing
        # "cannot grant what you don't hold" check passes trivially for it,
        # yet membership confers global admin scope by name.
        cls.sysadmin_role = Group.objects.create(name='System Admin')
        cls.ordinary_role = Group.objects.create(name='Lab Users')

    def setUp(self):
        self.client = APIClient()
        self.manager = User.objects.create_user(username='dept-user-admin', password='pw')
        self.manager.user_permissions.add(
            _perm('user_management.view_user_accounts'),
            _perm('user_management.create_user_accounts'),
            _perm('user_management.edit_user_accounts'),
            _perm('user_management.assign_user_roles'),
            _perm('user_management.assign_user_locations'),
        )
        self.manager.profile.assigned_locations.add(self.dept)
        self.target = User.objects.create_user(username='lab-person', password='pw')
        self.target.profile.assigned_locations.add(self.lab)
        self.target.groups.add(self.ordinary_role)
        self.client.force_authenticate(self.manager)

    def test_user_admin_cannot_add_someone_to_system_admin(self):
        resp = self.client.patch(
            f'/api/users/management/{self.target.pk}/',
            {'groups': [self.ordinary_role.pk, self.sysadmin_role.pk]}, format='json',
        )
        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('groups', resp.data)
        self.assertFalse(_is_system_admin(User.objects.get(pk=self.target.pk)))

    def test_user_admin_cannot_remove_someone_from_system_admin(self):
        self.target.groups.add(self.sysadmin_role)
        resp = self.client.patch(
            f'/api/users/management/{self.target.pk}/',
            {'groups': [self.ordinary_role.pk]}, format='json',
        )
        # The target is a System Admin, i.e. more privileged than the actor.
        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertTrue(_is_system_admin(User.objects.get(pk=self.target.pk)))

    def test_user_admin_cannot_create_user_directly_in_system_admin(self):
        resp = self.client.post('/api/users/management/', {
            'username': 'new-admin', 'password': 'Very-Strong-Pass-9182',
            'groups': [self.sysadmin_role.pk], 'assigned_locations': [self.lab.pk],
        }, format='json')
        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('groups', resp.data)
        self.assertFalse(User.objects.filter(username='new-admin').exists())

    # ---- behaviour that must keep working ----------------------------------

    def test_user_admin_can_still_assign_ordinary_roles(self):
        other = Group.objects.create(name='Lab Readers')
        resp = self.client.patch(
            f'/api/users/management/{self.target.pk}/',
            {'groups': [self.ordinary_role.pk, other.pk]}, format='json',
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(
            set(self.target.groups.values_list('pk', flat=True)), {self.ordinary_role.pk, other.pk},
        )

    def test_user_admin_resubmitting_unchanged_groups_is_allowed(self):
        resp = self.client.patch(
            f'/api/users/management/{self.target.pk}/',
            {'groups': [self.ordinary_role.pk], 'first_name': 'Renamed'}, format='json',
        )
        self.assertEqual(resp.status_code, 200, resp.data)

    def test_system_admin_member_can_assign_system_admin(self):
        self.manager.groups.add(self.sysadmin_role)
        resp = self.client.patch(
            f'/api/users/management/{self.target.pk}/',
            {'groups': [self.ordinary_role.pk, self.sysadmin_role.pk]}, format='json',
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertTrue(_is_system_admin(User.objects.get(pk=self.target.pk)))
