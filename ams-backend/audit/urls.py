from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import AuditEventViewSet, AuditFacetsView

router = DefaultRouter()
router.register(r'events', AuditEventViewSet, basename='audit-event')

urlpatterns = [
    path('facets/', AuditFacetsView.as_view(), name='audit-facets'),
    path('', include(router.urls)),
]
