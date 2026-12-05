"""Regression tests for audit findings L-11 and L-3 (profile on access-token use).

* L-11: a deactivated profile (user.is_active still true) kept API access
  until its access token expired; only the refresh endpoint checked it.
* L-3: a user whose profile had gone missing got 500s from every view that
  reads request.user.profile without a guard.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from user_management.models import UserProfile

ALLOCATIONS = '/api/inventory/stock-allocations/'


class AccessTokenProfileTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='l11-user', password='pw')
        self.user.user_permissions.add(
            Permission.objects.get(content_type__app_label='inventory', codename='view_stockallocation'),
        )

    def _client(self):
        client = APIClient()
        client.cookies['ams_access'] = str(RefreshToken.for_user(self.user).access_token)
        return client

    def test_active_profile_keeps_access(self):
        self.assertEqual(self._client().get(ALLOCATIONS).status_code, 200)

    def test_deactivated_profile_is_refused_with_the_access_token(self):
        client = self._client()
        UserProfile.objects.filter(user=self.user).update(is_active=False)
        self.assertEqual(client.get(ALLOCATIONS).status_code, 401)

    def test_bearer_header_is_checked_too(self):
        token = str(RefreshToken.for_user(self.user).access_token)
        UserProfile.objects.filter(user=self.user).update(is_active=False)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(client.get(ALLOCATIONS).status_code, 401)

    def test_missing_profile_is_recreated_instead_of_500(self):
        client = self._client()
        UserProfile.objects.filter(user=self.user).delete()
        resp = client.get(ALLOCATIONS)
        self.assertEqual(resp.status_code, 200)
        profile = UserProfile.objects.get(user=self.user)
        self.assertTrue(profile.is_active)
        self.assertFalse(profile.assigned_locations.exists())
