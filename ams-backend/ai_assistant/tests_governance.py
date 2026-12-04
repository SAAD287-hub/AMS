"""Regression tests for audit finding M-23: assistant governance.

* Any user could switch the assistant on for themselves, which sends the
  inventory data they can see to an external model provider. Enabling it is
  now an administrator's decision; a user can still switch it off.
* Chat was limited only to 10 requests a minute (about 14,000 a day). A
  daily cap per user now applies, counted in PostgreSQL.
"""
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from user_management.models import AssistantUsage

CHAT = '/api/ai/chat/'
STREAM = '/api/ai/chat/stream/'


def _enabled_user(username):
    user = User.objects.create_user(username=username, password='pw')
    user.profile.ai_enabled = True
    user.profile.save(update_fields=['ai_enabled'])
    return user


@override_settings(AI_CHAT_DAILY_LIMIT=2)
class AssistantDailyQuotaTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = _enabled_user('ai-quota')
        self.client.force_authenticate(self.user)
        patcher = patch('ai_assistant.views.InventoryAssistantService')
        self.service = patcher.start()
        self.addCleanup(patcher.stop)
        self.service.return_value.chat.return_value = MagicMock(mode='text', text='ok', openui_code=None, sql_answer=None)
        self.service.return_value.stream_chat_events.return_value = iter(())

    def test_chat_stops_at_the_daily_limit(self):
        first = self.client.post(CHAT, {'message': 'one'}, format='json')
        second = self.client.post(STREAM, {'message': 'two'}, format='json')
        third = self.client.post(CHAT, {'message': 'three'}, format='json')

        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertEqual(third.status_code, 429)
        # The third chat never reached the provider.
        self.assertEqual(self.service.return_value.chat.call_count, 1)
        self.assertEqual(AssistantUsage.objects.get(user=self.user).daily_count, 2)

    def test_the_count_starts_again_the_next_day(self):
        AssistantUsage.objects.create(user=self.user, day=timezone.localdate() - timedelta(days=1), daily_count=2)

        resp = self.client.post(CHAT, {'message': 'new day'}, format='json')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(AssistantUsage.objects.get(user=self.user).daily_count, 1)

    def test_each_user_has_their_own_count(self):
        AssistantUsage.objects.create(user=self.user, day=timezone.localdate(), daily_count=2)
        other = _enabled_user('ai-quota-other')
        self.client.force_authenticate(other)

        self.assertEqual(self.client.post(CHAT, {'message': 'hi'}, format='json').status_code, 200)

    def test_disabled_users_are_refused_before_counting(self):
        self.user.profile.ai_enabled = False
        self.user.profile.save(update_fields=['ai_enabled'])

        self.assertEqual(self.client.post(CHAT, {'message': 'hi'}, format='json').status_code, 403)
        self.assertFalse(AssistantUsage.objects.filter(user=self.user).exists())


class AssistantEnablementTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='ai-self', password='pw')

    def test_user_cannot_enable_it_through_the_profile_endpoint(self):
        self.client.force_authenticate(self.user)

        resp = self.client.patch(f'/api/users/profiles/{self.user.profile.id}/', {'ai_enabled': True}, format='json')

        self.assertEqual(resp.status_code, 403, resp.data)
        self.user.profile.refresh_from_db()
        self.assertFalse(self.user.profile.ai_enabled)

    def test_user_can_switch_it_off(self):
        self.user.profile.ai_enabled = True
        self.user.profile.save(update_fields=['ai_enabled'])
        self.client.force_authenticate(self.user)

        resp = self.client.patch(f'/api/users/management/{self.user.id}/', {'ai_enabled': 'false'}, format='multipart')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.user.profile.refresh_from_db()
        self.assertFalse(self.user.profile.ai_enabled)

    def test_administrator_can_enable_it_for_a_user(self):
        admin = User.objects.create_superuser(username='ai-admin', password='pw', email='')
        self.client.force_authenticate(admin)

        resp = self.client.patch(f'/api/users/management/{self.user.id}/', {'ai_enabled': True}, format='json')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.user.profile.refresh_from_db()
        self.assertTrue(self.user.profile.ai_enabled)

