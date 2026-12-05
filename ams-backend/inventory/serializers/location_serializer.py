from rest_framework import serializers
from django.core.exceptions import ValidationError as DjangoValidationError
from ..models.location_model import Location, LocationTag, LocationType
from ..services.deletion_policy import get_delete_blockers
from .uniqueness import reject_case_duplicate


class LocationTagSerializer(serializers.ModelSerializer):
    category_display = serializers.CharField(source='get_category_display', read_only=True)
    label = serializers.SerializerMethodField()

    def get_label(self, obj):
        return f"{obj.get_category_display()}: {obj.name}"

    def validate_name(self, value):
        normalized = ' '.join(value.split())
        queryset = LocationTag.objects.filter(name__iexact=normalized)
        if self.instance:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("A tag with this name already exists.")
        return normalized
 
    class Meta:
        model = LocationTag
        fields = '__all__'


class LocationSerializer(serializers.ModelSerializer):
    def validate_name(self, value):
        return reject_case_duplicate(self, Location, 'name', value, 'A location with this name already exists.')

    parent_location_display = serializers.StringRelatedField(source='parent_location', read_only=True)
    tags_display = LocationTagSerializer(source='tags', many=True, read_only=True)
    main_store_name = serializers.CharField(write_only=True, required=False, allow_blank=True, trim_whitespace=True)
    main_store_id = serializers.SerializerMethodField()
    main_store_display = serializers.SerializerMethodField()
    main_store_code = serializers.SerializerMethodField()
    root_main_store_id = serializers.SerializerMethodField()
    root_main_store_display = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()
    delete_blockers = serializers.SerializerMethodField()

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

    def get_main_store_id(self, obj):
        return obj.auto_created_store_id

    def get_main_store_display(self, obj):
        return obj.auto_created_store.name if obj.auto_created_store else None

    def get_main_store_code(self, obj):
        return obj.auto_created_store.code if obj.auto_created_store else None

    def _get_root_location(self, obj):
        # root_main_store_id and root_main_store_display both need this, so
        # resolve it once per object.
        if not hasattr(obj, '_cached_root_location'):
            obj._cached_root_location = self._resolve_root_location(obj)
        return obj._cached_root_location

    def _resolve_root_location(self, obj):
        roots_by_code = self.context.get('root_locations_by_code') or {}
        root_code = (obj.hierarchy_path or obj.code or '').split('/')[0]
        if root_code in roots_by_code:
            return roots_by_code[root_code]

        # hierarchy_path is not guaranteed to begin at a true root — some rows
        # start mid-tree (e.g. 'DEPT-0001/...' where the only root is
        # 'UNI-0001'), so the code lookup above misses and every such row used
        # to walk parent_location through the database. Resolve the chain
        # through the context id map instead, which costs no extra queries.
        parent_ids = self.context.get('location_parent_ids')
        roots_by_id = self.context.get('root_locations_by_id') or {}
        if parent_ids is not None and obj.pk is not None:
            current_id = obj.pk
            seen = set()
            while current_id is not None and current_id not in seen:
                seen.add(current_id)
                parent_id = parent_ids.get(current_id)
                if parent_id is None:
                    return roots_by_id.get(current_id)
                current_id = parent_id
            return None

        # Serialized without that context (single-object use): walk the ORM.
        current = obj
        while getattr(current, 'parent_location', None) is not None:
            current = current.parent_location
        return current

    def get_root_main_store_id(self, obj):
        root = self._get_root_location(obj)
        return root.auto_created_store_id if root and root.auto_created_store_id else None

    def get_root_main_store_display(self, obj):
        root = self._get_root_location(obj)
        return root.auto_created_store.name if root and root.auto_created_store else None

    def _user_can_place_under(self, parent):
        if self.context.get('parent_chosen_by_server'):
            return True
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        profile = getattr(user, 'profile', None)
        if profile is None:
            return False
        return profile.get_location_view_locations().filter(pk=parent.pk).exists()

    def validate_parent_location(self, parent):
        # Audit M-1: the parent decides which department (and so whose scope)
        # a location belongs to, so it must be a location the caller can see.
        instance = self.instance
        if parent is None or (instance is not None and parent.pk == instance.parent_location_id):
            return parent

        if instance is not None:
            if instance.is_main_store or Location.objects.filter(auto_created_store=instance).exists():
                raise serializers.ValidationError("A main store belongs to its unit and cannot be moved.")
            # Walk the parent chain rather than trusting hierarchy_path, which
            # older rows do not always keep in step with the tree.
            ancestor_id, seen = parent.pk, set()
            while ancestor_id is not None and ancestor_id not in seen:
                if ancestor_id == instance.pk:
                    raise serializers.ValidationError(
                        "A location cannot be moved under itself or one of its sub-locations."
                    )
                seen.add(ancestor_id)
                ancestor_id = Location.objects.filter(pk=ancestor_id).values_list(
                    'parent_location_id', flat=True,
                ).first()

        if not self._user_can_place_under(parent):
            raise serializers.ValidationError("You can only place a location under a location in your scope.")
        return parent

    def validate(self, attrs):
        # Audit M-1: these flags shape the hierarchy and scope. They are set by
        # the create workflows (standalone/ and children/), never edited later.
        if self.instance is not None:
            for field in self.LOCKED_AFTER_CREATE:
                attrs.pop(field, None)
        elif not self.context.get('allow_main_store_flags'):
            for field in self.MAIN_STORE_FLAGS:
                attrs.pop(field, None)

        if attrs.get('location_type') == LocationType.STORE and 'is_store' not in attrs:
            attrs['is_store'] = True

        main_store_name = (attrs.get('main_store_name') or '').strip()
        if main_store_name:
            location_name = (attrs.get('name') or getattr(self.instance, 'name', '') or '').strip()
            if location_name and main_store_name.casefold() == location_name.casefold():
                raise serializers.ValidationError({
                    'main_store_name': "Main store name must be different from the location name."
                })
            existing_qs = Location.objects.filter(name__iexact=main_store_name)
            if self.instance:
                existing_qs = existing_qs.exclude(pk=self.instance.pk)
            if existing_qs.exists():
                raise serializers.ValidationError({
                    'main_store_name': "A location with this name already exists."
                })

        candidate = self.instance or Location()
        for field, value in attrs.items():
            if field == 'tags':
                continue
            setattr(candidate, field, value)
        try:
            candidate.clean()
        except DjangoValidationError as exc:
            if hasattr(exc, 'message_dict'):
                raise serializers.ValidationError(exc.message_dict)
            raise serializers.ValidationError({'non_field_errors': exc.messages})
        return attrs

    def create(self, validated_data):
        tags = validated_data.pop('tags', [])
        main_store_name = validated_data.pop('main_store_name', '')
        location = Location(**validated_data)
        location._main_store_name = main_store_name
        location.save()
        if tags:
            location.tags.set(tags)
        return location

    def update(self, instance, validated_data):
        tags = validated_data.pop('tags', None)
        instance = super().update(instance, validated_data)
        if tags is not None:
            instance.tags.set(tags)
        return instance
    
    MAIN_STORE_FLAGS = ('is_main_store', 'is_auto_created')
    LOCKED_AFTER_CREATE = ('is_standalone',) + MAIN_STORE_FLAGS

    class Meta:
        model = Location
        # Explicit list (audit M-1): a new model field must be opted in here.
        fields = (
            'id', 'parent_location_display', 'tags_display', 'main_store_name', 'main_store_id',
            'main_store_display', 'main_store_code', 'root_main_store_id', 'root_main_store_display',
            'can_delete', 'delete_blockers',
            'name', 'code', 'location_type', 'is_store', 'description', 'address', 'in_charge',
            'contact_number', 'is_active', 'is_standalone', 'is_auto_created', 'is_main_store',
            'hierarchy_level', 'hierarchy_path', 'created_at', 'updated_at',
            'parent_location', 'created_by', 'auto_created_store', 'tags',
        )
        read_only_fields = ('created_by', 'hierarchy_level', 'hierarchy_path', 'auto_created_store')


class LocationListSerializer(LocationSerializer):
    """Location rows for filters and selectors.

    Deletion blockers are intentionally excluded from high-volume list
    responses; delete attempts still run the full deletion policy server-side.
    """

    def get_fields(self):
        fields = super().get_fields()
        fields.pop('can_delete', None)
        fields.pop('delete_blockers', None)
        return fields
