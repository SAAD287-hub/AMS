# pyright: reportAttributeAccessIssue=false
from django.db.models import ProtectedError
from rest_framework import viewsets, permissions, filters
from rest_framework.exceptions import ValidationError
from ..models.vendor_model import Vendor
from ..permissions import VendorPermission
from ..serializers.vendor_serializer import VendorSerializer


class VendorViewSet(viewsets.ModelViewSet):
    """
    Vendors are external suppliers / parties that sit entirely outside the
    university location hierarchy. They are the canonical source for RECEIPT
    stock entries that bring brand-new inventory in from the outside world.
    """
    serializer_class = VendorSerializer
    permission_classes = [permissions.IsAuthenticated, VendorPermission]
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'code', 'contact_person', 'phone', 'email']

    def get_queryset(self):
        return Vendor.objects.select_related('created_by').order_by('name')

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def perform_destroy(self, instance):
        # Receipts reference vendors with on_delete=PROTECT; report that as a
        # validation error instead of an unhandled 500 (audit H-8).
        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError({
                'detail': "This vendor is used by existing stock entries and cannot be deleted. "
                          "Mark it inactive instead.",
            })
