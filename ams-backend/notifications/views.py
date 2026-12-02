from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from notifications.models import UserNotification
from notifications.serializers import NotificationAlertSerializer, UserNotificationSerializer
from notifications.services import build_notification_summary, build_user_alerts


def _own_notification(request, pk):
    return (
        UserNotification.objects.filter(user=request.user, pk=pk)
        .select_related("event", "event__actor")
        .first()
    )


def _not_found():
    return Response({"detail": "Notification not found."}, status=status.HTTP_404_NOT_FOUND)


class NotificationSummaryView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        alerts = build_user_alerts(request.user)
        summary = build_notification_summary(request.user, alerts=alerts)
        summary['alerts'] = NotificationAlertSerializer(alerts, many=True).data
        return Response(summary)


class NotificationAlertsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        alerts = build_user_alerts(request.user)
        serializer = NotificationAlertSerializer(alerts, many=True)
        return Response(serializer.data)


class NotificationFeedView(generics.ListAPIView):
    """The caller's notifications, newest first.

    ?since=<id>  only notifications with a larger id (new arrivals)
    ?unread=1    only unread notifications
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = UserNotificationSerializer

    def get_queryset(self):
        queryset = UserNotification.objects.filter(user=self.request.user).select_related("event", "event__actor")
        since = self.request.query_params.get("since")
        if since not in (None, ""):
            try:
                queryset = queryset.filter(id__gt=int(since))
            except (TypeError, ValueError):
                pass
        if self.request.query_params.get("unread") in ("1", "true", "yes"):
            queryset = queryset.filter(is_read=False)
        return queryset


class NotificationDetailView(APIView):
    """DELETE removes one notification from the caller's feed for good."""
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request, pk: int):
        deleted, _ = UserNotification.objects.filter(user=request.user, pk=pk).delete()
        if not deleted:
            return _not_found()
        return Response(status=status.HTTP_204_NO_CONTENT)


class NotificationReadView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk: int):
        notification = _own_notification(request, pk)
        if not notification:
            return _not_found()

        if not notification.is_read:
            notification.is_read = True
            notification.read_at = timezone.now()
            notification.save(update_fields=["is_read", "read_at"])

        return Response(UserNotificationSerializer(notification).data)


class NotificationUnreadView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk: int):
        notification = _own_notification(request, pk)
        if not notification:
            return _not_found()

        if notification.is_read:
            notification.is_read = False
            notification.read_at = None
            notification.save(update_fields=["is_read", "read_at"])

        return Response(UserNotificationSerializer(notification).data)


class NotificationReadAllView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        now = timezone.now()
        updated = UserNotification.objects.filter(user=request.user, is_read=False).update(is_read=True, read_at=now)
        return Response({"updated": updated})


class NotificationClearFeedView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        queryset = UserNotification.objects.filter(user=request.user)
        deleted = queryset.count()
        queryset.delete()
        return Response({"deleted": deleted})
