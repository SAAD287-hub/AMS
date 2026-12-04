"""Regression tests for audit finding H-2: scoped user admins taking over
more-privileged accounts.

A non-superuser admin with ``edit_user_accounts`` was only stopped from writing
to superuser/staff accounts. Any other user visible through the admin's
location scope could have their password reset, email changed or account
disabled, even when that user held permissions the admin does not (a finance
approver, a role designer, a System Admin member). Resetting the password and
logging in as that user is a direct privilege escalation. ``DELETE`` had no
target check at all, not even for superusers.

The rule pinned here matches the existing "you cannot grant permissions you
do not hold" rule on role assignment: a non-superuser admin may only write to
or delete an account whose effective permissions are a subset of their own,
and only System Admin members may write to or delete System Admin members.
"""
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Location, LocationType

ADMIN_PASSWORD = 'Admin-Passphrase-5521'
TARGET_PASSWORD = 'Target-Passphrase-7740'
NEW_PASSWORD = 'Taken-Over-Passphrase-3318'


def _perm(dotted):
    app_label, codename = dotted.split('.', 1)
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


class TargetPrivilegeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(
            name='TP Root', location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        cls.dept = Location.objects.create(
            name='TP Dept', location_type=LocationType.DEPARTMENT,
            parent_location=root, is_standalone=True,
        )
        cls.lab = Location.objects.create(
            name='TP Lab', location_type=LocationType.LAB,
            parent_location=cls.dept, is_standalone=False,
        )
        cls.admin_perms = [
            _perm('user_management.view_user_accounts'),
            _perm('user_management.edit_user_accounts'),
            _perm('user_management.delete_user_accounts'),
        ]
        # A permission the scoped admin does not hold.
        cls.extra_perm = _perm('inventory.create_items')

    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(username='tp-admin', password=ADMIN_PASSWORD)
        self.admin.user_permissions.add(*self.admin_perms)
        self.admin.profile.assigned_locations.add(self.dept)
        self.client.force_authenticate(self.admin)

    # ---- helpers -------------------------------------------------------------

    def _target(self, username, *perms, groups=()):
        user = User.objects.create_user(
            username=username, password=TARGET_PASSWORD, email=f'{username}@example.com',
        )
        user.profile.assigned_locations.add(self.lab)
        if perms:
            user.user_permissions.add(*perms)
        for group in groups:
            user.groups.add(group)
        return user

    def _reset_password(self, target):
        return self.client.patch(f'/api/users/management/{target.id}/', {
            'current_password': ADMIN_PASSWORD, 'password': NEW_PASSWORD,
        }, format='json')

    def _assert_untouched(self, target):
        target.refresh_from_db()
        self.assertTrue(target.check_password(TARGET_PASSWORD))
        self.assertEqual(target.email, f'{target.username}@example.com')
        self.assertTrue(target.profile.is_active)

    # ---- the exploit ---------------------------------------------------------

    def test_cannot_reset_password_of_user_with_permissions_admin_lacks(self):
        target = self._target('tp-approver', self.extra_perm)

        resp = self._reset_password(target)

        self.assertEqual(resp.status_code, 400, resp.data)
        self._assert_untouched(target)

    def test_cannot_change_email_or_disable_more_privileged_user(self):
        target = self._target('tp-approver-2', self.extra_perm)
        for payload in ({'email': 'attacker@example.com'}, {'is_active': False}, {'first_name': 'X'}):
            with self.subTest(payload=payload):
                resp = self.client.patch(f'/api/users/management/{target.id}/', payload, format='json')
                self.assertEqual(resp.status_code, 400, resp.data)
        self._assert_untouched(target)
        self.assertEqual(target.first_name, '')

    def test_profile_endpoint_is_covered_too(self):
        target = self._target('tp-approver-3', self.extra_perm)

        resp = self.client.patch(
            f'/api/users/profiles/{target.profile.pk}/', {'is_active': False}, format='json',
        )

        self.assertEqual(resp.status_code, 400, resp.data)
        self._assert_untouched(target)

    def test_permissions_through_a_role_count(self):
        role = Group.objects.create(name='TP Item Creators')
        role.permissions.add(self.extra_perm)
        target = self._target('tp-role-holder', groups=[role])

        resp = self._reset_password(target)

        self.assertEqual(resp.status_code, 400, resp.data)
        self._assert_untouched(target)

    def test_cannot_take_over_system_admin_member(self):
        system_admin = Group.objects.create(name='System Admin')
        target = self._target('tp-sysadmin', groups=[system_admin])

        resp = self._reset_password(target)

        self.assertEqual(resp.status_code, 400, resp.data)
        self._assert_untouched(target)

    def test_disabled_privileged_user_cannot_be_reactivated_and_taken_over(self):
        target = self._target('tp-disabled-approver', self.extra_perm)
        target.is_active = False
        target.save(update_fields=['is_active'])
        target.profile.is_active = False
        target.profile.save(update_fields=['is_active'])

        resp = self.client.patch(f'/api/users/management/{target.id}/', {
            'current_password': ADMIN_PASSWORD, 'password': NEW_PASSWORD, 'is_active': True,
        }, format='json')

        self.assertEqual(resp.status_code, 400, resp.data)
        target.refresh_from_db()
        self.assertTrue(target.check_password(TARGET_PASSWORD))
        self.assertFalse(target.is_active)

    def test_cannot_delete_more_privileged_user(self):
        target = self._target('tp-approver-del', self.extra_perm)

        resp = self.client.delete(f'/api/users/management/{target.id}/')

        self.assertEqual(resp.status_code, 403, getattr(resp, 'data', None))
        self.assertTrue(User.objects.filter(pk=target.pk).exists())

    def test_cannot_delete_superuser_or_system_admin_member(self):
        superuser = self._target('tp-root-del')
        superuser.is_superuser = True
        superuser.save(update_fields=['is_superuser'])
        sysadmin = self._target('tp-sysadmin-del', groups=[Group.objects.create(name='System Admin')])
        for target in (superuser, sysadmin):
            with self.subTest(target=target.username):
                resp = self.client.delete(f'/api/users/management/{target.id}/')
                self.assertEqual(resp.status_code, 403, getattr(resp, 'data', None))
                self.assertTrue(User.objects.filter(pk=target.pk).exists())

    # ---- legitimate administration that must keep working -------------------

    def test_admin_can_still_manage_user_with_subset_permissions(self):
        target = self._target('tp-viewer', _perm('user_management.view_user_accounts'))

        resp = self._reset_password(target)
        self.assertEqual(resp.status_code, 200, resp.data)
        target.refresh_from_db()
        self.assertTrue(target.check_password(NEW_PASSWORD))

        resp = self.client.patch(f'/api/users/management/{target.id}/', {
            'email': 'viewer.new@example.com', 'is_active': False,
        }, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        target.refresh_from_db()
        self.assertEqual(target.email, 'viewer.new@example.com')
        self.assertFalse(target.profile.is_active)

    def test_admin_holding_the_same_permission_can_manage_target(self):
        self.admin.user_permissions.add(self.extra_perm)
        target = self._target('tp-peer', self.extra_perm)

        resp = self._reset_password(target)

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_admin_can_still_delete_user_with_no_extra_permissions(self):
        target = self._target('tp-plain-del')

        resp = self.client.delete(f'/api/users/management/{target.id}/')

        self.assertEqual(resp.status_code, 204)
        self.assertFalse(User.objects.filter(pk=target.pk).exists())

    def test_superuser_can_manage_privileged_user(self):
        root = User.objects.create_superuser(username='tp-root', password=ADMIN_PASSWORD)
        target = self._target('tp-approver-root', self.extra_perm)
        self.client.force_authenticate(root)

        resp = self._reset_password(target)

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_system_admin_member_can_manage_another_system_admin(self):
        system_admin = Group.objects.create(name='System Admin')
        self.admin.groups.add(system_admin)
        target = self._target('tp-sysadmin-peer', groups=[system_admin])

        resp = self._reset_password(target)

        self.assertEqual(resp.status_code, 200, resp.data)
