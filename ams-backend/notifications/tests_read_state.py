"""Read/unread state, new-arrival polling and per-item removal for the feed."""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from notifications.models import NotificationEvent, UserNotification


class NotificationReadStateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = User.objects.create_user(username="notify-alice")
        cls.bob = User.objects.create_user(username="notify-bob")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.alice)

    def _notify(self, user, title="Hello", **extra):
        event = NotificationEvent.objects.create(module="inventory", kind="test", title=title)
        return UserNotification.objects.create(user=user, event=event, **extra)

    def _ids(self, response):
        data = response.data
        rows = data["results"] if isinstance(data, dict) and "results" in data else data
        return [row["id"] for row in rows]

    # -- summary ---------------------------------------------------------

    def test_summary_reports_latest_id_and_unread_count(self):
        first = self._notify(self.alice)
        second = self._notify(self.alice, is_read=True)
        self._notify(self.bob)  # someone else's never counts

        data = self.client.get("/api/notifications/summary/").data

        self.assertEqual(data["latest_notification_id"], second.id)
        self.assertEqual(data["unread_notifications"], 1)
        self.assertGreater(second.id, first.id)

    def test_summary_latest_id_is_null_with_an_empty_feed(self):
        self._notify(self.bob)

        data = self.client.get("/api/notifications/summary/").data

        self.assertIsNone(data["latest_notification_id"])
        self.assertEqual(data["unread_notifications"], 0)

    # -- feed filters ----------------------------------------------------

    def test_since_returns_only_newer_notifications(self):
        old = self._notify(self.alice, title="old")
        new = self._notify(self.alice, title="new")

        ids = self._ids(self.client.get(f"/api/notifications/feed/?since={old.id}"))

        self.assertEqual(ids, [new.id])

    def test_bad_since_is_ignored(self):
        a = self._notify(self.alice)

        ids = self._ids(self.client.get("/api/notifications/feed/?since=abc"))

        self.assertEqual(ids, [a.id])

    def test_unread_filter(self):
        unread = self._notify(self.alice)
        self._notify(self.alice, is_read=True)

        ids = self._ids(self.client.get("/api/notifications/feed/?unread=1"))

        self.assertEqual(ids, [unread.id])

    # -- read / unread -----------------------------------------------------

    def test_mark_read_then_unread_round_trip(self):
        item = self._notify(self.alice)

        read = self.client.post(f"/api/notifications/feed/{item.id}/read/")
        self.assertEqual(read.status_code, 200)
        self.assertTrue(read.data["is_read"])
        self.assertIsNotNone(read.data["read_at"])

        unread = self.client.post(f"/api/notifications/feed/{item.id}/unread/")
        self.assertEqual(unread.status_code, 200)
        self.assertFalse(unread.data["is_read"])
        self.assertIsNone(unread.data["read_at"])

        item.refresh_from_db()
        self.assertFalse(item.is_read)
        self.assertEqual(self.client.get("/api/notifications/summary/").data["unread_notifications"], 1)

    def test_cannot_change_someone_elses_notification(self):
        theirs = self._notify(self.bob)

        self.assertEqual(self.client.post(f"/api/notifications/feed/{theirs.id}/read/").status_code, 404)
        self.assertEqual(self.client.post(f"/api/notifications/feed/{theirs.id}/unread/").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/notifications/feed/{theirs.id}/").status_code, 404)
        theirs.refresh_from_db()
        self.assertFalse(theirs.is_read)

    # -- removal -----------------------------------------------------------

    def test_delete_removes_one_notification_for_good(self):
        keep = self._notify(self.alice)
        drop = self._notify(self.alice)

        response = self.client.delete(f"/api/notifications/feed/{drop.id}/")

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self._ids(self.client.get("/api/notifications/feed/")), [keep.id])
        self.assertTrue(NotificationEvent.objects.filter(pk=drop.event_id).exists())

    def test_delete_missing_returns_404(self):
        self.assertEqual(self.client.delete("/api/notifications/feed/999999/").status_code, 404)

    def test_endpoints_require_authentication(self):
        anonymous = APIClient()
        item = self._notify(self.alice)
        for method, url in (
            ("get", "/api/notifications/feed/"),
            ("post", f"/api/notifications/feed/{item.id}/unread/"),
            ("delete", f"/api/notifications/feed/{item.id}/"),
        ):
            self.assertIn(getattr(anonymous, method)(url).status_code, (401, 403), url)
