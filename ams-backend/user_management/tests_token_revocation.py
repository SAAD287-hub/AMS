"""Regression tests for audit finding L-10: refresh-token revocation on login.

Login (and password change) looped over every OutstandingToken the user had
ever been issued, expired and already-blacklisted ones included, decoding
each and blacklisting it with several queries. Only live, not yet
blacklisted tokens are now revoked, in one insert.
"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken


class RefreshTokenRevocationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='l10-user', password='pw-L10-secret')

    def _issue(self, count):
        return [RefreshToken.for_user(self.user) for _ in range(count)]

    def test_query_count_does_not_grow_with_token_history(self):
        from ams.auth_views import _blacklist_outstanding_refresh_tokens

        self._issue(40)
        old_ids = list(OutstandingToken.objects.filter(user=self.user).order_by('pk').values_list('pk', flat=True)[:20])
        OutstandingToken.objects.filter(pk__in=old_ids).update(expires_at=timezone.now() - timedelta(days=1))

        with CaptureQueriesContext(connection) as ctx:
            _blacklist_outstanding_refresh_tokens(self.user)
        self.assertLessEqual(len(ctx.captured_queries), 3)
        live = OutstandingToken.objects.filter(user=self.user, expires_at__gt=timezone.now())
        self.assertEqual(BlacklistedToken.objects.filter(token__in=live).count(), 20)

    def test_live_tokens_are_blacklisted_and_already_blacklisted_are_skipped(self):
        from ams.token_revocation import blacklist_live_refresh_tokens

        first, second = self._issue(2)
        first.blacklist()
        self.assertEqual(blacklist_live_refresh_tokens(self.user), 1)
        live_jtis = {first['jti'], second['jti']}
        self.assertEqual(
            set(BlacklistedToken.objects.filter(token__user=self.user).values_list('token__jti', flat=True)), live_jtis,
        )
        self.assertEqual(blacklist_live_refresh_tokens(self.user), 0)

    def test_login_still_ends_older_sessions(self):
        older = self._issue(1)[0]
        resp = APIClient().post('/auth/cookie/login/', {'username': 'l10-user', 'password': 'pw-L10-secret'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=older['jti']).exists())
        new_refresh = resp.cookies['ams_refresh'].value
        self.assertFalse(BlacklistedToken.objects.filter(token__jti=RefreshToken(new_refresh)['jti']).exists())
