from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from django.db import models, transaction
from django.utils import timezone
from ..models.inspection_model import InspectionCertificate, InspectionItem, InspectionStage, InspectionDocument
from ..models.stockentry_model import StockEntry
from ..models import Item, ItemBatch
from .uniqueness import reject_case_duplicate

ALLOWED_MIME_TYPES = {
    'application/pdf',
    'image/jpeg',
    'image/png',
    'image/gif',
    'image/webp',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
}

ALLOWED_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png', '.gif', '.webp', '.docx'}

MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024  # 20 MB


# ---- Stage ownership and per-stage editable fields (audit H-6 / H-7) --------

# The permission that owns each open stage; return_to_previous_stage uses the
# same mapping.
STAGE_OWNER_PERMISSIONS = {
    InspectionStage.DRAFT: 'inventory.initiate_inspection',
    InspectionStage.STOCK_DETAILS: 'inventory.fill_stock_details',
    InspectionStage.CENTRAL_REGISTER: 'inventory.fill_central_register',
    InspectionStage.FINANCE_REVIEW: 'inventory.review_finance',
}

# Stages whose data can still be edited through PATCH/PUT. A signed, completed
# or rejected certificate is a closed audit record.
EDITABLE_STAGES = frozenset({
    InspectionStage.DRAFT,
    InspectionStage.STOCK_DETAILS,
    InspectionStage.CENTRAL_REGISTER,
    InspectionStage.FINANCE_REVIEW,
})

# After DRAFT, the header is fixed except for what finance records.
STAGE_EDITABLE_HEADER_FIELDS = {
    InspectionStage.STOCK_DETAILS: frozenset(),
    InspectionStage.CENTRAL_REGISTER: frozenset(),
    InspectionStage.FINANCE_REVIEW: frozenset({'finance_check_date'}),
}

# Line fields each stage owner fills in (mirrors the stage forms). The line's
# rejection remarks stay editable in every open stage.
STAGE_EDITABLE_ITEM_FIELDS = {
    InspectionStage.STOCK_DETAILS: frozenset({
        'remarks', 'stock_register', 'stock_register_no', 'stock_register_page_no', 'stock_entry_date',
    }),
    InspectionStage.CENTRAL_REGISTER: frozenset({
        'remarks', 'item', 'central_register', 'central_register_no', 'central_register_page_no',
        'batch_number', 'manufactured_date', 'expiry_date',
    }),
    InspectionStage.FINANCE_REVIEW: frozenset({
        'remarks', 'depreciation_asset_class', 'capitalization_cost', 'capitalization_date',
    }),
}


def user_owns_inspection_stage(user, instance) -> bool:
    """Does `user` own the stage `instance` is currently in?

    Stage 5 (SIGNED_CERTIFICATE) is owned by a person, not a role; see
    InspectionCertificate.can_act_signed_certificate.
    """
    if user.is_superuser:
        return True
    if instance.stage == InspectionStage.SIGNED_CERTIFICATE:
        return instance.can_act_signed_certificate(user)
    codename = STAGE_OWNER_PERMISSIONS.get(instance.stage)
    return bool(codename) and user.has_perm(codename)


def _comparable(model_obj, field_name, value):
    """Normalise a stored value and an incoming value so they can be compared.

    Stage forms re-send the whole line, with blanks as null; the database may
    hold '' for the same blank. Foreign keys compare by primary key.
    """
    field = model_obj._meta.get_field(field_name)
    if field.is_relation:
        return getattr(value, 'pk', value)
    if value == '':
        return None
    return value


def _changed_fields(model_obj, data):
    changed = set()
    for name, incoming in data.items():
        field = model_obj._meta.get_field(name)
        stored = getattr(model_obj, field.attname if field.is_relation else name)
        if _comparable(model_obj, name, incoming) != _comparable(model_obj, name, stored):
            changed.add(name)
    return changed


def validate_uploaded_file(file):
    """
    Validate that an uploaded file is an allowed type (PDF, image, or DOCX)
    and does not exceed the maximum size.
    Raises serializers.ValidationError on failure.
    """
    import os
    ext = os.path.splitext(file.name)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise serializers.ValidationError(
            f"Unsupported file type '{ext}'. Allowed: PDF, JPEG, PNG, GIF, WEBP, DOCX."
        )
    content_type = getattr(file, 'content_type', None)
    if content_type and content_type not in ALLOWED_MIME_TYPES:
        raise serializers.ValidationError(
            f"Unsupported content type '{content_type}'."
        )
    if file.size > MAX_FILE_SIZE_BYTES:
        raise serializers.ValidationError(
            f"File '{file.name}' exceeds the 20 MB size limit."
        )
    # Audit M-9: the extension and the client's content type are both
    # client-chosen, so check that the bytes really are that kind of file.
    file.seek(0)
    head = file.read(16)
    file.seek(0)
    if not _bytes_match_extension(head, ext):
        raise serializers.ValidationError(
            f"File '{file.name}' does not contain {ext.lstrip('.').upper()} data."
        )


def _bytes_match_extension(head, ext):
    if ext == '.pdf':
        return head.startswith(b'%PDF-')
    if ext == '.png':
        return head.startswith(b'\x89PNG\r\n\x1a\n')
    if ext in ('.jpg', '.jpeg'):
        return head.startswith(b'\xff\xd8\xff')
    if ext == '.gif':
        return head.startswith((b'GIF87a', b'GIF89a'))
    if ext == '.webp':
        return head.startswith(b'RIFF') and head[8:12] == b'WEBP'
    if ext == '.docx':
        return head.startswith(b'PK\x03\x04')  # DOCX is a ZIP container
    return False


class InspectionDocumentSerializer(serializers.ModelSerializer):
    uploaded_by_name = serializers.SerializerMethodField()

    class Meta:
        model = InspectionDocument
        fields = ('id', 'file', 'label', 'doc_type', 'uploaded_by_name', 'uploaded_at')

    def get_uploaded_by_name(self, obj):
        user = obj.uploaded_by
        if not user:
            return None
        return user.get_full_name() or user.username

    def to_representation(self, instance):
        # Audit M-9: hand out the authenticated, scope-checked download URL,
        # never the raw /media/ path.
        data = super().to_representation(instance)
        if instance.file:
            path = f'/api/inventory/inspections/{instance.inspection_certificate_id}/documents/{instance.pk}/download/'
            request = self.context.get('request')
            data['file'] = request.build_absolute_uri(path) if request else path
        return data

    def validate_file(self, value):
        validate_uploaded_file(value)
        return value

def _without_id(item_data):
    return {key: value for key, value in item_data.items() if key != 'id'}


class InspectionItemSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    item_name = serializers.CharField(source='item.name', read_only=True)
    item_code = serializers.CharField(source='item.code', read_only=True)
    item_category_type = serializers.CharField(source='item.category.get_category_type', read_only=True)
    item_tracking_type = serializers.CharField(source='item.get_tracking_type', read_only=True)
    central_register_name = serializers.CharField(source='central_register.register_number', read_only=True)
    stock_register_name = serializers.CharField(source='stock_register.register_number', read_only=True)
    depreciation_asset_class_name = serializers.CharField(source='depreciation_asset_class.display_name', read_only=True, allow_null=True)

    class Meta:
        model = InspectionItem
        fields = (
            'id', 'inspection_certificate', 'item', 'item_name', 'item_code',
            'item_category_type', 'item_tracking_type',
            'item_description', 'item_specifications',
            'tendered_quantity', 'accepted_quantity', 'rejected_quantity',
            'unit_price', 'remarks',
            'stock_register', 'stock_register_name', 'stock_register_no', 
            'stock_register_page_no', 'stock_entry_date',
            'central_register', 'central_register_name', 'central_register_no', 
            'central_register_page_no', 'batch_number', 'manufactured_date', 'expiry_date',
            'depreciation_asset_class', 'depreciation_asset_class_name',
            'capitalization_cost', 'capitalization_date'
        )
        read_only_fields = ('inspection_certificate',)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        self._validate_quantities(attrs)
        item = attrs.get('item') or getattr(self.instance, 'item', None)
        has_depreciation_profile = any(
            attrs.get(field) not in (None, '')
            for field in ('depreciation_asset_class', 'capitalization_cost', 'capitalization_date')
        )
        if has_depreciation_profile:
            if not item:
                raise serializers.ValidationError({
                    'item': 'A catalog item is required before fixed asset capitalization details can be set.'
                })
            if item.category.get_category_type() != 'FIXED_ASSET':
                raise serializers.ValidationError({
                    'depreciation_asset_class': 'Depreciation capitalization details are only allowed for fixed assets.'
                })
        return attrs

    def _validate_quantities(self, attrs):
        """Audit M-8: InspectionItem.clean() holds this rule, but DRF never calls it."""
        from django.conf import settings

        existing = self.instance
        if existing is None and attrs.get('id'):
            existing = InspectionItem.objects.filter(pk=attrs['id']).first()

        def current(field):
            if field in attrs:
                return attrs[field] or 0
            return getattr(existing, field, 0) or 0

        tendered = current('tendered_quantity')
        limit = settings.INSPECTION_MAX_LINE_QUANTITY
        if tendered > limit:
            raise serializers.ValidationError({
                'tendered_quantity': f'A single line cannot exceed {limit} units. Split larger deliveries into several lines.'
            })
        if current('accepted_quantity') + current('rejected_quantity') > tendered:
            raise serializers.ValidationError({
                'accepted_quantity': 'Accepted + rejected quantity cannot exceed the tendered quantity.'
            })


class InspectionRelatedStockEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = StockEntry
        fields = ('id', 'entry_number', 'entry_type', 'status', 'entry_date')


class InspectionCertificateListSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source='department.name', read_only=True)
    department_hierarchy_level = serializers.IntegerField(source='department.hierarchy_level', read_only=True)
    initiated_by_name = serializers.CharField(source='initiated_by.username', read_only=True)
    stock_filled_by_name = serializers.CharField(source='stock_filled_by.username', read_only=True, allow_null=True)
    central_store_filled_by_name = serializers.CharField(source='central_store_filled_by.username', read_only=True, allow_null=True)
    finance_reviewed_by_name = serializers.CharField(source='finance_reviewed_by.username', read_only=True, allow_null=True)
    completed_by_name = serializers.CharField(source='completed_by.username', read_only=True, allow_null=True)
    can_act_signed_certificate = serializers.SerializerMethodField()

    def get_can_act_signed_certificate(self, obj):
        """Whether the requesting user owns stage 5 of this inspection.

        Same rule as InspectionCertificate.can_act_signed_certificate, but the
        admin lookup is cached on the (shared) serializer context so a list
        page costs one group query, not one per row.
        """
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        is_admin = self.context.get('_stage5_is_admin')
        if is_admin is None:
            is_admin = user.is_superuser or user.groups.filter(name='System Admin').exists()
            self.context['_stage5_is_admin'] = is_admin
        return is_admin or user.pk in obj.signed_certificate_actor_ids()

    revision_requested_by_name = serializers.CharField(source='revision_requested_by.username', read_only=True, allow_null=True)
    rejected_by_name = serializers.CharField(source='rejected_by.username', read_only=True, allow_null=True)

    class Meta:
        model = InspectionCertificate
        fields = (
            'id', 'date', 'contract_no', 'contract_date',
            'contractor_name', 'contractor_address',
            'indenter', 'indent_no', 'department', 'department_name',
            'department_hierarchy_level',
            'date_of_delivery', 'delivery_type', 'remarks',
            'inspected_by', 'date_of_inspection',
            'consignee_name', 'consignee_designation',
            'stage', 'status',
            'initiated_by', 'initiated_by_name', 'initiated_at',
            'stock_filled_by', 'stock_filled_by_name', 'stock_filled_at',
            'central_store_filled_by', 'central_store_filled_by_name', 'central_store_filled_at',
            'finance_reviewed_at', 'finance_reviewed_by', 'finance_reviewed_by_name', 'finance_check_date',
            'completed_at', 'completed_by', 'completed_by_name',
            'can_act_signed_certificate',
            'revision_requested_by', 'revision_requested_by_name', 'revision_requested_at', 'revision_requested_reason', 'revision_requested_from_stage',
            'rejected_by', 'rejected_by_name', 'rejected_at', 'rejection_reason', 'rejection_stage',
            'created_at', 'updated_at'
        )


class InspectionCertificateSerializer(serializers.ModelSerializer):
    def validate_contract_no(self, value):
        return reject_case_duplicate(
            self, InspectionCertificate, 'contract_no', value,
            'An inspection certificate with this contract number already exists.',
        )

    items = InspectionItemSerializer(many=True)
    documents = InspectionDocumentSerializer(many=True, read_only=True)
    stock_entries = InspectionRelatedStockEntrySerializer(many=True, read_only=True)
    department_name = serializers.CharField(source='department.name', read_only=True)
    department_hierarchy_level = serializers.IntegerField(source='department.hierarchy_level', read_only=True)
    initiated_by_name = serializers.CharField(source='initiated_by.username', read_only=True)
    stock_filled_by_name = serializers.CharField(source='stock_filled_by.username', read_only=True, allow_null=True)
    central_store_filled_by_name = serializers.CharField(source='central_store_filled_by.username', read_only=True, allow_null=True)
    finance_reviewed_by_name = serializers.CharField(source='finance_reviewed_by.username', read_only=True, allow_null=True)
    completed_by_name = serializers.CharField(source='completed_by.username', read_only=True, allow_null=True)
    can_act_signed_certificate = serializers.SerializerMethodField()

    def get_can_act_signed_certificate(self, obj):
        """Whether the requesting user owns stage 5 of this inspection.

        Same rule as InspectionCertificate.can_act_signed_certificate, but the
        admin lookup is cached on the (shared) serializer context so a list
        page costs one group query, not one per row.
        """
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        is_admin = self.context.get('_stage5_is_admin')
        if is_admin is None:
            is_admin = user.is_superuser or user.groups.filter(name='System Admin').exists()
            self.context['_stage5_is_admin'] = is_admin
        return is_admin or user.pk in obj.signed_certificate_actor_ids()

    revision_requested_by_name = serializers.CharField(source='revision_requested_by.username', read_only=True, allow_null=True)
    rejected_by_name = serializers.CharField(source='rejected_by.username', read_only=True, allow_null=True)
    is_initiated = serializers.BooleanField(write_only=True, required=False, default=False)
    
    class Meta:
        model = InspectionCertificate
        fields = (
            'id', 'date', 'contract_no', 'contract_date',
            'contractor_name', 'contractor_address',
            'indenter', 'indent_no', 'department', 'department_name',
            'department_hierarchy_level',
            'date_of_delivery', 'delivery_type', 'remarks',
            'inspected_by', 'date_of_inspection',
            'consignee_name', 'consignee_designation',
            'stage', 'status', 'items', 'documents', 'stock_entries', 'is_initiated',
            'initiated_by', 'initiated_by_name', 'initiated_at',
            'stock_filled_by', 'stock_filled_by_name', 'stock_filled_at',
            'central_store_filled_by', 'central_store_filled_by_name', 'central_store_filled_at',
            'finance_reviewed_at', 'finance_reviewed_by', 'finance_reviewed_by_name', 'finance_check_date',
            'completed_at', 'completed_by', 'completed_by_name',
            'can_act_signed_certificate',
            'revision_requested_by', 'revision_requested_by_name', 'revision_requested_at', 'revision_requested_reason', 'revision_requested_from_stage',
            'rejected_by', 'rejected_by_name', 'rejected_at', 'rejection_reason', 'rejection_stage',
            'created_at', 'updated_at'
        )
        read_only_fields = (
            'stage', 'status', 'initiated_by', 'initiated_at',
            'stock_filled_by', 'stock_filled_at',
            'central_store_filled_by', 'central_store_filled_at',
            'finance_reviewed_at', 'finance_reviewed_by',
            'completed_at', 'completed_by',
            'revision_requested_by', 'revision_requested_at', 'revision_requested_reason', 'revision_requested_from_stage',
            'rejected_by', 'rejected_at', 'rejection_reason', 'rejection_stage',
            'created_at', 'updated_at'
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        if request is None:
            return
        if not request.user or not request.user.is_authenticated:
            self.fields['department'].queryset = self.fields['department'].queryset.none()
            return
        if request.user.is_superuser:
            return
        if hasattr(request.user, 'profile'):
            queryset = request.user.profile.get_creatable_inspection_department_locations()
            if self.instance and getattr(self.instance, 'department_id', None):
                queryset = queryset.model.objects.filter(
                    models.Q(id__in=queryset.values_list('id', flat=True))
                    | models.Q(id=self.instance.department_id)
                ).distinct()
            self.fields['department'].queryset = queryset
        else:
            self.fields['department'].queryset = self.fields['department'].queryset.none()

    def validate(self, attrs):
        attrs = super().validate(attrs)
        current_inspection_id = self.instance.id if self.instance else None
        for item_data in attrs.get('items', []) or []:
            catalog_item = item_data.get('item')
            if not catalog_item or not getattr(catalog_item, 'is_provisional', False):
                continue
            if catalog_item.provisional_inspection_id != current_inspection_id:
                raise serializers.ValidationError({
                    'items': (
                        f"Item '{catalog_item.name}' is reserved for another inspection workflow and cannot be linked here."
                    )
                })
        return attrs

    def to_internal_value(self, data):
        # When using FormData (multipart/form-data), nested lists/dicts like 'items'
        # are often sent as JSON strings. We need to parse them before validation.
        if isinstance(data, dict) or hasattr(data, 'getlist'):
            if hasattr(data, 'lists'):
                # QueryDict.copy() deep-copies values and crashes on uploaded files.
                # Validation only needs form fields; files are handled from request.FILES.
                data = {
                    key: values if len(values) > 1 else values[0]
                    for key, values in data.lists()
                    if not key.startswith('documents[') and key != 'file'
                }
            else:
                data = data.copy()
            
            if 'items' in data and isinstance(data['items'], str):
                try:
                    import json
                    data['items'] = json.loads(data['items'])
                except (ValueError, TypeError):
                    pass
        
        return super().to_internal_value(data)

    @staticmethod
    def _initial_stage_for_department(department):
        if department and department.hierarchy_level == 0:
            return InspectionStage.CENTRAL_REGISTER
        return InspectionStage.STOCK_DETAILS

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        is_initiated = validated_data.pop('is_initiated', False)
        
        request = self.context.get('request')
        if is_initiated and request and request.user and not request.user.has_perm('inventory.initiate_inspection'):
            raise serializers.ValidationError({
                'is_initiated': 'You do not have permission to initiate inspections.'
            })
        if request and request.user:
            validated_data['initiated_by'] = request.user
        
        if is_initiated:
            validated_data['status'] = 'IN_PROGRESS'
            validated_data['initiated_at'] = timezone.now()
            validated_data['stage'] = self._initial_stage_for_department(validated_data.get('department'))
        else:
            validated_data['status'] = 'DRAFT'
            validated_data['stage'] = InspectionStage.DRAFT

        with transaction.atomic():
            certificate = InspectionCertificate.objects.create(**validated_data)
            for item_data in items_data:
                # A client-sent id never becomes the new row's key (audit L-6).
                InspectionItem.objects.create(inspection_certificate=certificate, **_without_id(item_data))
            
            # Handle document uploads from request.FILES
            if request and request.FILES:
                for file_key in request.FILES:
                    if file_key.startswith('documents[') or file_key == 'file':
                        file = request.FILES[file_key]
                        validate_uploaded_file(file)
                        InspectionDocument.objects.create(
                            inspection_certificate=certificate,
                            file=file,
                            label=file.name
                        )
        
        return certificate

    def _validate_stage_edit(self, instance, validated_data, items_data):
        """Only the current stage's owner may edit, and only that stage's fields (audit H-6).

        DRAFT keeps its existing rules. Values re-sent unchanged are ignored,
        because the stage forms always send the whole certificate line.
        """
        if instance.stage not in EDITABLE_STAGES:
            raise serializers.ValidationError({
                'detail': f'Inspections in the {instance.stage} stage can no longer be edited.',
            })
        if instance.stage == InspectionStage.DRAFT:
            return

        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            raise PermissionDenied()
        if user.is_superuser:
            return
        if not user_owns_inspection_stage(user, instance):
            raise PermissionDenied('You do not have permission to edit inspections at this stage.')

        header_changes = _changed_fields(instance, validated_data) - STAGE_EDITABLE_HEADER_FIELDS[instance.stage]
        if header_changes:
            raise serializers.ValidationError({
                name: 'This field cannot be changed at this stage.' for name in sorted(header_changes)
            })

        if items_data is None:
            return
        existing = {line.id: line for line in instance.items.all()}
        incoming_ids = [line.get('id') for line in items_data]
        if any(line_id not in existing for line_id in incoming_ids):
            raise serializers.ValidationError({'items': 'Lines cannot be added after the draft stage.'})
        if set(incoming_ids) != set(existing):
            raise serializers.ValidationError({'items': 'Lines cannot be removed after the draft stage.'})

        editable = STAGE_EDITABLE_ITEM_FIELDS[instance.stage]
        for line_data in items_data:
            line = existing[line_data['id']]
            changed = _changed_fields(line, {k: v for k, v in line_data.items() if k != 'id'}) - editable
            if changed:
                raise serializers.ValidationError({
                    'items': f"Line {line.id}: {', '.join(sorted(changed))} cannot be changed at this stage.",
                })

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        is_initiated = validated_data.pop('is_initiated', False)
        self._validate_stage_edit(instance, validated_data, items_data)

        request = self.context.get('request')
        if is_initiated and instance.stage == InspectionStage.DRAFT:
            if request and request.user and not request.user.has_perm('inventory.initiate_inspection'):
                raise serializers.ValidationError({
                    'is_initiated': 'You do not have permission to initiate inspections.'
                })
        
        if is_initiated and instance.stage == InspectionStage.DRAFT:
             instance.status = 'IN_PROGRESS'
             instance.initiated_at = timezone.now()
             if request and request.user:
                 instance.initiated_by = request.user
             
             instance.stage = self._initial_stage_for_department(
                 validated_data.get('department', instance.department)
             )

        with transaction.atomic():
            # Update main fields
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()
            
            # Handle document uploads
            if request and request.FILES:
                for file_key in request.FILES:
                    if file_key.startswith('documents[') or file_key == 'file':
                        file = request.FILES[file_key]
                        validate_uploaded_file(file)
                        InspectionDocument.objects.create(
                            inspection_certificate=instance,
                            file=file,
                            label=file.name
                        )

            # Update nested items if provided
            if items_data is not None:
                if instance.stage in [
                    InspectionStage.DRAFT,
                    InspectionStage.STOCK_DETAILS,
                    InspectionStage.CENTRAL_REGISTER,
                    InspectionStage.FINANCE_REVIEW,
                ]:
                    existing_items = {item.id: item for item in instance.items.all()}
                    
                    new_item_ids = []
                    for item_data in items_data:
                        item_id = item_data.get('id')
                        if item_id and item_id in existing_items:
                            # Update existing
                            item_instance = existing_items[item_id]
                            for attr, value in item_data.items():
                                setattr(item_instance, attr, value)
                            item_instance.save()
                            new_item_ids.append(item_id)
                        elif instance.stage != InspectionStage.FINANCE_REVIEW:
                            # Create new. An id that is not one of this
                            # certificate's lines is ignored rather than used
                            # as the primary key (audit L-6).
                            new_item = InspectionItem.objects.create(inspection_certificate=instance, **_without_id(item_data))
                            new_item_ids.append(new_item.id)
                    
                    # Delete removed
                    if instance.stage != InspectionStage.FINANCE_REVIEW:
                        instance.items.exclude(id__in=new_item_ids).delete()
        
        return instance
