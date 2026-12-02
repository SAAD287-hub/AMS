from django.urls import path

from notifications.views import (
    NotificationAlertsView,
    NotificationClearFeedView,
    NotificationDetailView,
    NotificationFeedView,
    NotificationReadAllView,
    NotificationReadView,
    NotificationSummaryView,
    NotificationUnreadView,
)

urlpatterns = [
    path("summary/", NotificationSummaryView.as_view(), name="notification-summary"),
    path("alerts/", NotificationAlertsView.as_view(), name="notification-alerts"),
    path("feed/", NotificationFeedView.as_view(), name="notification-feed"),
    path("feed/read-all/", NotificationReadAllView.as_view(), name="notification-read-all"),
    path("feed/clear/", NotificationClearFeedView.as_view(), name="notification-clear-feed"),
    path("feed/<int:pk>/", NotificationDetailView.as_view(), name="notification-detail"),
    path("feed/<int:pk>/read/", NotificationReadView.as_view(), name="notification-read"),
    path("feed/<int:pk>/unread/", NotificationUnreadView.as_view(), name="notification-unread"),
]
