import copy

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from rest_framework import serializers
from ..models.category_model import Category, CategoryRateHistory
from ..services.deletion_policy import get_delete_blockers
from .uniqueness import reject_case_duplicate

class RateHistorySerializer(serializers.ModelSerializer):
    changed_by_name = serializers.CharField(source='changed_by.username', read_only=True)
    
    class Meta:
        model = CategoryRateHistory
        fields = ['rate', 'changed_at', 'changed_by_name', 'notes']

class CategorySerializer(serializers.ModelSerializer):
    parent_category_display = serializers.StringRelatedField(source='parent_category', read_only=True)
    resolved_category_type = serializers.CharField(source='get_category_type', read_only=True)
    resolved_tracking_type = serializers.CharField(source='get_tracking_type', read_only=True)
    resolved_depreciation_rate = serializers.DecimalField(source='get_depreciation_rate', max_digits=5, decimal_places=2, read_only=True)
    rate_history = RateHistorySerializer(many=True, read_only=True)
    notes = serializers.CharField(write_only=True, required=False, allow_blank=True)
    can_delete = serializers.SerializerMethodField()
    delete_blockers = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = [
            'id', 'name', 'code', 'parent_category', 'parent_category_display',
            'category_type', 'tracking_type', 'default_depreciation_rate',
            'resolved_category_type', 'resolved_tracking_type', 'resolved_depreciation_rate',
            'rate_history', 'is_active', 'created_at', 'updated_at', 'notes',
            'can_delete', 'delete_blockers',
        ]
        read_only_fields = ('created_by',)

    def _delete_blockers(self, obj):
        # Cache per object: can_delete + delete_blockers are separate fields
        # and would otherwise each recompute the whole blocker set.
        if not hasattr(obj, '_cached_delete_blockers'):
            obj._cached_delete_blockers = get_delete_blockers(obj)
        return obj._cached_delete_blockers

    def get_delete_blockers(self, obj):
        return self._delete_blockers(obj)

    def get_can_delete(self, obj):
        return not self._delete_blockers(obj)

    def validate_parent_category(self, parent):
        # Audit M-7: a parent cycle made the inheritance getters recurse forever.
        if parent is None or self.instance is None:
            return parent
        ancestor, seen = parent, set()
        while ancestor is not None and ancestor.pk not in seen:
            if ancestor.pk == self.instance.pk:
                raise serializers.ValidationError("A category cannot be placed under itself or its own subcategory.")
            seen.add(ancestor.pk)
            ancestor = ancestor.parent_category
        if parent.pk != self.instance.parent_category_id and self.instance.subcategories.exists():
            raise serializers.ValidationError(
                "This category has subcategories, so it cannot become a subcategory (only 2 levels are allowed)."
            )
        return parent

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance

        if 'name' in attrs or 'parent_category' in attrs:
            name = attrs.get('name', getattr(instance, 'name', None))
            parent = attrs['parent_category'] if 'parent_category' in attrs else getattr(instance, 'parent_category', None)
            try:
                reject_case_duplicate(
                    self, Category, 'name', name, 'A category with this name already exists here.',
                    parent_category=parent,
                )
            except serializers.ValidationError as exc:
                raise serializers.ValidationError({'name': exc.detail})

        # Audit M-7: items with no tracking type of their own fall back to the
        # category's, so changing it would silently re-type their stock.
        if instance is not None and 'tracking_type' in attrs and attrs['tracking_type'] != instance.tracking_type:
            from ..models.item_model import Item
            dependants = Item.objects.filter(Q(tracking_type__isnull=True) | Q(tracking_type='')).filter(
                Q(category=instance) | Q(category__parent_category=instance, category__tracking_type__isnull=True)
            )
            if dependants.exists():
                raise serializers.ValidationError({
                    'tracking_type': "Items in this category rely on its tracking type, so it cannot change.",
                })

        # Audit M-7: run the model's own hierarchy rules, which DRF skips.
        candidate = copy.copy(instance) if instance is not None else Category()
        for field, value in attrs.items():
            if field != 'notes':
                setattr(candidate, field, value)
        try:
            candidate.clean()
        except DjangoValidationError as exc:
            if hasattr(exc, 'message_dict'):
                raise serializers.ValidationError(exc.message_dict)
            raise serializers.ValidationError({'non_field_errors': exc.messages})
        return attrs

    def create(self, validated_data):
        request_user = validated_data.pop('request_user', None)
        audit_notes = validated_data.pop('audit_notes', None)
        validated_data.pop('notes', None)
        instance = Category(**validated_data)
        instance.save(request_user=request_user, audit_notes=audit_notes)
        return instance

    def update(self, instance, validated_data):
        request_user = validated_data.pop('request_user', None)
        audit_notes = validated_data.pop('audit_notes', None)
        validated_data.pop('notes', None)

        if (
            'category_type' in validated_data
            and validated_data['category_type'] != instance.category_type
        ):
            raise serializers.ValidationError({
                'category_type': "Category type cannot be changed after category creation.",
            })

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save(request_user=request_user, audit_notes=audit_notes)
        return instance
