from rest_framework import serializers
from ..models.vendor_model import Vendor
from .uniqueness import reject_case_duplicate


class VendorSerializer(serializers.ModelSerializer):
    def validate_name(self, value):
        return reject_case_duplicate(self, Vendor, 'name', value, 'A vendor with this name already exists.')

    created_by_name = serializers.SerializerMethodField()

    def get_created_by_name(self, obj):
        user = obj.created_by
        if not user:
            return None
        return user.get_full_name() or user.get_username()

    class Meta:
        model = Vendor
        fields = (
            'id', 'name', 'code', 'contact_person', 'phone', 'email', 'address',
            'tax_number', 'notes', 'is_active', 'created_at', 'updated_at',
            'created_by', 'created_by_name',
        )
        read_only_fields = ('created_by', 'created_at', 'updated_at')
