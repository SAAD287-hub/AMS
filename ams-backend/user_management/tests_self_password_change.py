"""Regression tests for audit finding H-1: self password change was a silent no-op.

The topbar "Change password" dialog sends
``PATCH /api/users/management/{own id}/ {current_password, password}``. For a
user without ``edit_user_accounts`` the view stripped every key outside
``SELF_EDIT_ALLOWED_FIELDS`` before the serializer ran, so the request
answered 200 while the password stayed the same: the user believed a
possibly compromised password had been replaced.

The serializer already verifies the current password, runs the configured
password validators and revokes refresh tokens; these tests pin that a
self-service change now reaches it, and that the self-edit path still cannot be
used to change anything else.
"""
from django.contrib.auth.models import Group, User
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

OLD_PASSWORD = 'Old-Passphrase-4821'
NEW_PASSWORD = 'New-Passphrase-9317'


class SelfPasswordChangeTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='self-pw-user', password=OLD_PASSWORD)
        self.client.force_authenticate(self.user)
        self.url = f'/api/users/management/{self.user.id}/'

    def _patch(self, data, fmt='json'):
        return self.client.patch(self.url, data, format=fmt)

    # ---- the defect ----------------------------------------------------------

    def test_user_can_change_own_password_with_current_password(self):
        resp = self._patch({'current_password': OLD_PASSWORD, 'password': NEW_PASSWORD})

        self.assertEqual(resp.status_code, 200, resp.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertFalse(self.user.check_password(OLD_PASSWORD))

    def test_multipart_self_password_change_also_applies(self):
        resp = self._patch({'current_password': OLD_PASSWORD, 'password': NEW_PASSWORD}, fmt='multipart')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))

    def test_wrong_current_password_is_rejected_not_silently_ignored(self):
        resp = self._patch({'current_password': 'not-my-password', 'password': NEW_PASSWORD})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('current_password', resp.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))

    def test_missing_current_password_is_rejected(self):
        resp = self._patch({'password': NEW_PASSWORD})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('current_password', resp.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))

    def test_weak_new_password_is_rejected_by_validators(self):
        resp = self._patch({'current_password': OLD_PASSWORD, 'password': '1234'})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))

    def test_change_revokes_existing_refresh_tokens(self):
        refresh = RefreshToken.for_user(self.user)
        outstanding = OutstandingToken.objects.get(jti=refresh['jti'])

        resp = self._patch({'current_password': OLD_PASSWORD, 'password': NEW_PASSWORD})

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertTrue(BlacklistedToken.objects.filter(token=outstanding).exists())

    # ---- self-edit must stay narrow -----------------------------------------

    def test_password_change_cannot_carry_privilege_fields(self):
        group = Group.objects.create(name='Self PW Escalation Target')

        resp = self._patch({
            'current_password': OLD_PASSWORD, 'password': NEW_PASSWORD,
            'is_superuser': True, 'is_staff': True, 'groups': [group.id], 'username': 'renamed',
        })

        self.assertEqual(resp.status_code, 200, resp.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertFalse(self.user.is_superuser)
        self.assertFalse(self.user.is_staff)
        self.assertEqual(self.user.username, 'self-pw-user')
        self.assertFalse(self.user.groups.exists())

    def test_cannot_change_another_users_password_through_self_edit(self):
        other = User.objects.create_user(username='self-pw-other', password=OLD_PASSWORD)

        resp = self.client.patch(
            f'/api/users/management/{other.id}/',
            {'current_password': OLD_PASSWORD, 'password': NEW_PASSWORD}, format='json',
        )

        self.assertIn(resp.status_code, (403, 404))
        other.refresh_from_db()
        self.assertTrue(other.check_password(OLD_PASSWORD))

    def test_profile_name_edit_without_password_still_works(self):
        resp = self._patch({'first_name': 'Ayesha', 'last_name': 'Khan'})

        self.assertEqual(resp.status_code, 200, resp.data)
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.last_name), ('Ayesha', 'Khan'))
        self.assertTrue(self.user.check_password(OLD_PASSWORD))
