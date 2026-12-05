from rest_framework import viewsets, permissions, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone
from django.db import transaction, models
from audit.signals import audited_update
from .utils import ScopedViewSetMixin, lock_for_update
from ..services.dashboard_summary import monthly_counts, request_timezone, scoped
from .distribution_views import build_hierarchical_distribution
from ..models.category_model import CategoryType, TrackingType
from ..models.inspection_model import (
    InspectionCertificate,
    InspectionDocument,
    InspectionDocumentType,
    InspectionItem,
    InspectionStage,
)
from ..models.stock_register_model import StockRegister
from ..models.batch_model import ItemBatch
from ..models.item_model import Item
from rest_framework.exceptions import ValidationError as DRFValidationError
from ..serializers.inspection_serializer import (
    InspectionCertificateListSerializer,
    InspectionCertificateSerializer,
    InspectionItemSerializer,
    user_owns_inspection_stage,
    validate_uploaded_file,
)
from ams.permissions import StrictDjangoModelPermissions
from notifications.services import (
    notify_inspection_awaiting_signed_certificate,
    notify_inspection_completed,
    notify_inspection_initiated,
    notify_inspection_rejected,
    notify_inspection_submitted_to_central_register,
    notify_inspection_submitted_to_finance_review,
)


def previous_stage_for_inspection(instance: InspectionCertificate):
    if instance.stage == InspectionStage.SIGNED_CERTIFICATE:
        return InspectionStage.FINANCE_REVIEW
    if instance.stage == InspectionStage.FINANCE_REVIEW:
        return InspectionStage.CENTRAL_REGISTER
    if instance.stage == InspectionStage.CENTRAL_REGISTER:
        return InspectionStage.DRAFT if instance.department and instance.department.hierarchy_level == 0 else InspectionStage.STOCK_DETAILS
    if instance.stage == InspectionStage.STOCK_DETAILS:
        return InspectionStage.DRAFT
    return None


def validate_department_stock_details(instance: InspectionCertificate):
    if not instance.department or instance.department.hierarchy_level == 0:
        return None

    department_store_id = getattr(instance.department, 'auto_created_store_id', None)
    if not department_store_id:
        return {
            'detail': 'Departmental stock details cannot be submitted because this department has no main store.',
        }

    has_department_register = StockRegister.objects.filter(
        store_id=department_store_id,
        is_active=True,
    ).exists()

    item_errors = []
    has_errors = False
    ordered_items = instance.items.all().order_by('id')
    for item in ordered_items:
        errors = {}
        if item.accepted_quantity <= 0:
            item_errors.append(errors)
            continue

        if not has_department_register:
            errors['stock_register'] = [
                f'No active stock register exists for {instance.department.name}. Create a stock register before submitting Stock Details.'
            ]
        elif not item.stock_register_id:
            errors['stock_register'] = ['Select a departmental stock register.']
        elif not item.stock_register.is_active:
            errors['stock_register'] = ['Select an active departmental stock register.']
        elif item.stock_register.store_id != department_store_id:
            errors['stock_register'] = [
                f'Select a stock register that belongs to {instance.department.name}.'
            ]

        if not (item.stock_register_page_no or '').strip():
            errors['stock_register_page_no'] = ['Enter a stock register page number.']

        if not item.stock_entry_date:
            errors['stock_entry_date'] = ['Enter a stock recording date.']

        item_errors.append(errors)
        has_errors = has_errors or bool(errors)

    if not has_errors:
        return None

    return {
        'detail': 'All accepted items must have valid departmental stock register details before submitting to Central Register.',
        'items': item_errors,
    }


def finalize_provisional_items_for_completion(instance: InspectionCertificate):
    linked_item_ids = list(
        instance.items.filter(
            item__isnull=False,
            item__is_provisional=True,
            item__provisional_inspection=instance,
        ).values_list('item_id', flat=True).distinct()
    )
    if linked_item_ids:
        audited_update(
            Item.objects.filter(
                id__in=linked_item_ids,
                is_provisional=True,
                provisional_inspection=instance,
            ),
            is_provisional=False,
            provisional_inspection=None,
            updated_at=timezone.now(),
        )

    orphaned_items = Item.objects.filter(
        is_provisional=True,
        provisional_inspection=instance,
    ).exclude(id__in=linked_item_ids)
    for item in orphaned_items:
        if item.inspection_items.exclude(inspection_certificate=instance).exists():
            continue
        item.delete()


def cleanup_provisional_items_for_cancellation(instance: InspectionCertificate):
    provisional_items = Item.objects.filter(
        is_provisional=True,
        provisional_inspection=instance,
    )
    for item in provisional_items:
        has_external_links = (
            item.inspection_items.exclude(inspection_certificate=instance).exists()
            or item.stock_records.exists()
            or item.instances.exists()
            or item.batches.exists()
            or item.fixed_asset_entries.exists()
        )
        if has_external_links:
            continue
        audited_update(instance.items.filter(item=item), item=None)
        item.delete()


def auto_assign_perishable_batch_numbers(instance: InspectionCertificate):
    for inspection_item in instance.items.filter(
        accepted_quantity__gt=0,
    ).filter(
        models.Q(batch_number__isnull=True) | models.Q(batch_number='')
    ).select_related('item__category'):
        item = inspection_item.item
        if (
            not item
            or item.category.get_category_type() != CategoryType.PERISHABLE
            or item.get_tracking_type() != TrackingType.QUANTITY
        ):
            continue
        item_code = (item.code or f"ITEM-{item.id}").strip()
        inspection_item.batch_number = f"{instance.contract_no}-{item_code}"
        inspection_item.save(update_fields=['batch_number'])


STAGE_FIVE_ACTIONS = {'signed_certificate', 'complete', 'return_to_previous_stage'}


class InspectionWorkflowPermissions(StrictDjangoModelPermissions):
    """Allow inspection stage permissions to drive inspection workflow actions."""

    def has_permission(self, request, view):
        user = request.user
        action_name = getattr(view, 'action', None)

        if request.method == 'POST' and action_name == 'create':
            if user.has_perm('inventory.initiate_inspection'):
                return True

        if request.method in ('PUT', 'PATCH') and action_name in ('update', 'partial_update'):
            pk = getattr(view, 'kwargs', {}).get(getattr(view, 'lookup_url_kwarg', None) or view.lookup_field)
            if pk and user.has_perm('inventory.initiate_inspection'):
                if view.get_queryset().filter(pk=pk, stage=InspectionStage.DRAFT).exists():
                    return True

        if request.method == 'POST' and action_name == 'initiate':
            if user.has_perm('inventory.initiate_inspection'):
                return True

        # Stage 5 is owned by a person (the initiator / stock-details filler)
        # or an admin, not by a role permission. Let those actions through to
        # the view, which enforces InspectionCertificate.can_act_signed_certificate
        # on the object; get_queryset still limits which objects are reachable.
        if request.method == 'POST' and action_name in STAGE_FIVE_ACTIONS:
            pk = getattr(view, 'kwargs', {}).get(getattr(view, 'lookup_url_kwarg', None) or view.lookup_field)
            if pk and view.get_queryset().filter(pk=pk, stage=InspectionStage.SIGNED_CERTIFICATE).exists():
                return True

        return super().has_permission(request, view)


class InspectionViewSet(ScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = InspectionCertificate.objects.all().select_related(
        'department', 'initiated_by', 'stock_filled_by',
        'central_store_filled_by', 'finance_reviewed_by', 'completed_by', 'revision_requested_by', 'rejected_by'
    ).prefetch_related(
        models.Prefetch(
            'items',
            queryset=InspectionItem.objects.select_related(
                'item',
                'item__category',
                'item__category__parent_category',
                'central_register',
                'stock_register',
                'depreciation_asset_class',
            ),
        ),
        models.Prefetch('documents', queryset=InspectionDocument.objects.select_related('uploaded_by')),
        'stock_entries',
    )
    serializer_class = InspectionCertificateSerializer
    permission_classes = [permissions.IsAuthenticated, InspectionWorkflowPermissions]
    filter_backends = [filters.SearchFilter]
    search_fields = ['contract_no', 'contractor_name', 'indenter']

    def get_serializer_class(self):
        if self.action == 'list':
            return InspectionCertificateListSerializer
        return super().get_serializer_class()

    def perform_create(self, serializer):
        instance = serializer.save()
        if instance.stage != InspectionStage.DRAFT:
            transaction.on_commit(lambda: notify_inspection_initiated(instance, self.request.user))

    def perform_update(self, serializer):
        previous_stage = serializer.instance.stage
        instance = serializer.save()
        if previous_stage == InspectionStage.DRAFT and instance.stage != InspectionStage.DRAFT:
            transaction.on_commit(lambda: notify_inspection_initiated(instance, self.request.user))

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.stage != InspectionStage.DRAFT:
            return Response(
                {'detail': f'Cannot delete an inspection that has progressed beyond Draft stage (Current: {instance.stage}).'}, 
                status=status.HTTP_400_BAD_REQUEST
            )
        with transaction.atomic():
            return super().destroy(request, *args, **kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()
        # The list serializer (InspectionCertificateListSerializer) does not
        # read items/documents/stock_entries; drop the heavy prefetches on
        # list to avoid loading and joining all nested rows per page.
        if getattr(self, 'action', None) == 'list':
            queryset = queryset.prefetch_related(None).select_related(
                'department', 'initiated_by', 'stock_filled_by',
                'central_store_filled_by', 'finance_reviewed_by', 'completed_by',
                'revision_requested_by', 'rejected_by',
            )
        user = self.request.user
        raw_location_ids = self.request.query_params.getlist('location') or self.request.query_params.getlist('location_id')
        selected_ids = []
        for raw in raw_location_ids:
            for piece in str(raw).split(','):
                try:
                    selected_ids.append(int(piece))
                except (TypeError, ValueError):
                    continue

        if user.is_superuser or user.has_perm('inventory.view_all_inspections'):
            if selected_ids:
                return queryset.filter(department_id__in=selected_ids).distinct()
            return queryset
        if not hasattr(user, 'profile'):
            return queryset.none()

        accessible_locations = user.profile.get_inspection_department_locations()
        queryset = queryset.filter(department__in=accessible_locations).distinct()

        if selected_ids:
            queryset = queryset.filter(
                department_id__in=accessible_locations.filter(id__in=selected_ids).values_list('id', flat=True)
            )

        return queryset

    def _apply_terminal_state(self, instance, *, actor, reason, status_value):
        if not reason:
            return Response({'detail': 'A reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

        if instance.stage == InspectionStage.COMPLETED:
            return Response({'detail': 'Completed inspections cannot be cancelled or rejected.'}, status=status.HTTP_400_BAD_REQUEST)

        if instance.stage == InspectionStage.REJECTED:
            return Response({'detail': 'Inspection is already closed.'}, status=status.HTTP_400_BAD_REQUEST)

        # Both terminal states end the workflow, so drop provisional catalog
        # items nothing else uses (audit H-7: reject used to skip this).
        cleanup_provisional_items_for_cancellation(instance)

        instance.rejection_stage = instance.stage
        instance.stage = InspectionStage.REJECTED
        instance.status = status_value
        instance.rejection_reason = reason
        instance.rejected_by = actor
        instance.rejected_at = timezone.now()
        instance.save()
        transaction.on_commit(lambda: notify_inspection_rejected(instance, actor))
        return Response(self.get_serializer(instance).data)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Dashboard counts over every inspection the caller can see (audit H-12).

        "Waiting" is every inspection past initiation that is not finished:
        not a draft, not completed or rejected, and not cancelled.
        """
        tz = request_timezone(request)
        inspections = scoped(InspectionCertificate, self.get_queryset())
        waiting = inspections.exclude(
            stage__in=[InspectionStage.DRAFT, InspectionStage.COMPLETED, InspectionStage.REJECTED],
        ).exclude(status__in=['COMPLETED', 'CANCELLED', 'REJECTED'])
        return Response({
            'total': inspections.count(),
            'waiting': waiting.count(),
            'activity': monthly_counts(inspections, models.F('updated_at'), tz),
        })

    @action(detail=True, methods=['post'])
    def initiate(self, request, pk=None):
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            if not request.user.has_perm('inventory.initiate_inspection'):
                return Response({'detail': 'You do not have permission to initiate inspections.'}, status=status.HTTP_403_FORBIDDEN)
                
            if instance.stage != InspectionStage.DRAFT:
                return Response({'detail': f'Cannot initiate an inspection that is in {instance.stage} stage.'}, status=status.HTTP_400_BAD_REQUEST)
            
            # When initiating, go directly to STOCK_DETAILS or CENTRAL_REGISTER
            if instance.department.hierarchy_level == 0:
                instance.stage = InspectionStage.CENTRAL_REGISTER
            else:
                instance.stage = InspectionStage.STOCK_DETAILS
                
            instance.status = 'IN_PROGRESS'
            instance.initiated_by = request.user
            instance.save()
            transaction.on_commit(lambda: notify_inspection_initiated(instance, request.user))
            return Response(self.get_serializer(instance).data)

    @action(detail=True, methods=['post'])
    def submit_to_stock_details(self, request, pk=None):
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            
            # Level 0 locations skip STOCK_DETAILS
            if instance.department.hierarchy_level == 0:
                return Response({'detail': 'Main University inspections skip Stock Details stage.'}, status=status.HTTP_400_BAD_REQUEST)

            if not request.user.has_perm('inventory.fill_stock_details'):
                return Response({'detail': 'You do not have permission to fill stock details.'}, status=status.HTTP_403_FORBIDDEN)

            # This action is now redundant if we initiate directly to STOCK_DETAILS,
            # but kept for compatibility or manual transitions.
            if instance.stage != InspectionStage.DRAFT:
                return Response({'detail': f'Cannot transition from {instance.stage} to STOCK_DETAILS (Must be in Draft).'}, status=status.HTTP_400_BAD_REQUEST)
            
            instance.stage = InspectionStage.STOCK_DETAILS
            instance.status = 'IN_PROGRESS'
            instance.save()
            return Response(self.get_serializer(instance).data)

    @action(detail=True, methods=['post'])
    def submit_to_central_register(self, request, pk=None):
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            if (not request.user.has_perm('inventory.fill_stock_details') and 
                not (instance.department.hierarchy_level == 0 and request.user.has_perm('inventory.initiate_inspection'))):
                return Response({'detail': 'You do not have permission to submit to central register (requires fill_stock_details).'}, status=status.HTTP_403_FORBIDDEN)

            allowed_stages = [InspectionStage.STOCK_DETAILS]
            if instance.department.hierarchy_level == 0:
                allowed_stages.append(InspectionStage.DRAFT)

            if instance.stage not in allowed_stages:
                return Response({'detail': f'Cannot transition from {instance.stage} to CENTRAL_REGISTER.'}, status=status.HTTP_400_BAD_REQUEST)

            stock_detail_errors = validate_department_stock_details(instance)
            if stock_detail_errors:
                return Response(stock_detail_errors, status=status.HTTP_400_BAD_REQUEST)
            
            instance.stage = InspectionStage.CENTRAL_REGISTER
            instance.stock_filled_by = request.user
            instance.stock_filled_at = timezone.now()
            instance.save()
            transaction.on_commit(lambda: notify_inspection_submitted_to_central_register(instance, request.user))
            return Response(self.get_serializer(instance).data)

    @action(detail=True, methods=['post'])
    def submit_to_finance_review(self, request, pk=None):
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            # Stage 3 submission is performed by the person filling the register
            if not request.user.has_perm('inventory.fill_central_register'):
                return Response({'detail': 'You do not have permission to submit inspections to finance (requires fill_central_register).'}, status=status.HTTP_403_FORBIDDEN)

            if instance.stage != InspectionStage.CENTRAL_REGISTER:
                return Response({'detail': f'Cannot transition from {instance.stage} to FINANCE_REVIEW.'}, status=status.HTTP_400_BAD_REQUEST)
            
            # Validation: All items with accepted quantity must be linked to a system item
            # AND have central register info recorded.
            unlinked = instance.items.filter(accepted_quantity__gt=0, item__isnull=True)
            if unlinked.exists():
                return Response({'detail': 'All items with accepted quantity must be linked to a system item before finance review.'}, status=status.HTTP_400_BAD_REQUEST)

            missing_register = instance.items.filter(
                accepted_quantity__gt=0, 
                central_register__isnull=True
            )
            if missing_register.exists():
                return Response({'detail': 'All accepted items must have a Central Register assigned.'}, status=status.HTTP_400_BAD_REQUEST)

            missing_page = instance.items.filter(
                accepted_quantity__gt=0, 
                central_register_page_no__isnull=True
            ).exclude(central_register_page_no__gt='') # check if empty string or null
            
            # Validation: Ensure Central Register info is recorded (all workflows reach here)
            if instance.items.filter(accepted_quantity__gt=0).filter(
                models.Q(central_register__isnull=True) | 
                models.Q(central_register_page_no__isnull=True) | 
                models.Q(central_register_page_no='')
            ).exists():
                 return Response({'detail': 'All accepted items must have Central Register and Page Number recorded.'}, status=status.HTTP_400_BAD_REQUEST)

            # Validation: Ensure Stage 2 (Departmental) info is recorded if department is not Main University
            # Check if department code is 'NED-UET' or name contains 'university'
            if instance.department.hierarchy_level != 0:
                if instance.items.filter(accepted_quantity__gt=0).filter(
                    models.Q(stock_register__isnull=True) | 
                    models.Q(stock_register_page_no__isnull=True) | 
                    models.Q(stock_register_page_no='')
                ).exists():
                    return Response({'detail': 'All accepted items must have Departmental Stock Register and Page Number recorded.'}, status=status.HTTP_400_BAD_REQUEST)

            instance.stage = InspectionStage.FINANCE_REVIEW
            instance.central_store_filled_by = request.user
            instance.central_store_filled_at = timezone.now()
            instance.save()
            transaction.on_commit(lambda: notify_inspection_submitted_to_finance_review(instance, request.user))
            return Response(self.get_serializer(instance).data)

    @action(detail=True, methods=['post'])
    def submit_to_signed_certificate(self, request, pk=None):
        """Finance approval: FINANCE_REVIEW -> SIGNED_CERTIFICATE (stage 5).

        Every register/stock check that used to gate completion runs here,
        because this is the last point anyone can still edit the line items.
        Stage 5 only collects the signed certificate and closes the record.
        """
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            if not request.user.has_perm('inventory.review_finance'):
                return Response({'detail': 'You do not have permission to approve finance reviews.'}, status=status.HTTP_403_FORBIDDEN)

            if instance.stage != InspectionStage.FINANCE_REVIEW:
                return Response({'detail': f'Cannot transition from {instance.stage} to SIGNED_CERTIFICATE.'}, status=status.HTTP_400_BAD_REQUEST)

            # Read-only checks first: a 400 returned from inside this atomic
            # block does not roll back, so nothing may be written before them.
            if instance.items.filter(accepted_quantity__gt=0).filter(
                models.Q(central_register__isnull=True) |
                models.Q(central_register_page_no__isnull=True) |
                models.Q(central_register_page_no='')
            ).exists():
                return Response({'detail': 'All accepted items must have Central Register and Page Number recorded before finance approval.'}, status=status.HTTP_400_BAD_REQUEST)

            if instance.department.hierarchy_level != 0:
                if instance.items.filter(accepted_quantity__gt=0).filter(
                    models.Q(stock_register__isnull=True) |
                    models.Q(stock_register_page_no__isnull=True) |
                    models.Q(stock_register_page_no='')
                ).exists():
                    return Response({'detail': 'All accepted items must have Departmental Stock Register and Page Number recorded before finance approval.'}, status=status.HTTP_400_BAD_REQUEST)

            auto_assign_perishable_batch_numbers(instance)

            if not instance.finance_check_date:
                instance.finance_check_date = timezone.localdate()

            instance.stage = InspectionStage.SIGNED_CERTIFICATE
            instance.finance_reviewed_by = request.user
            instance.finance_reviewed_at = timezone.now()
            instance.save()
            transaction.on_commit(lambda: notify_inspection_awaiting_signed_certificate(instance, request.user))
            return Response(self.get_serializer(instance).data)

    # Types a browser may show inline; anything else downloads.
    INLINE_DOCUMENT_TYPES = {
        '.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.gif': 'image/gif', '.webp': 'image/webp',
    }

    @action(detail=True, methods=['get'], url_path=r'documents/(?P<document_id>\d+)/download')
    def document_download(self, request, pk=None, document_id=None):
        """Serve one of this certificate's documents (audit M-9).

        get_object() applies the inspection permission and department scope,
        so a document is only reachable by people who can open its
        certificate. Raw /media/inspection_docs/ URLs are no longer handed out.
        """
        import os
        from django.http import FileResponse, Http404

        certificate = self.get_object()
        document = certificate.documents.filter(pk=document_id).first()
        if document is None or not document.file:
            raise Http404
        try:
            handle = document.file.open('rb')
        except FileNotFoundError:
            raise Http404

        extension = os.path.splitext(document.file.name)[1].lower()
        content_type = self.INLINE_DOCUMENT_TYPES.get(extension)
        filename = document.label or os.path.basename(document.file.name)
        if not filename.lower().endswith(extension):
            filename = f'{filename}{extension}'
        response = FileResponse(
            handle,
            as_attachment=content_type is None,
            filename=filename,
            content_type=content_type or 'application/octet-stream',
        )
        response['X-Content-Type-Options'] = 'nosniff'
        response['Content-Security-Policy'] = 'sandbox'
        response['Cache-Control'] = 'private, no-store'
        return response

    @action(detail=True, methods=['post'], url_path='signed-certificate')
    def signed_certificate(self, request, pk=None):
        """Attach the signed Inspection Certificate (stage 5).

        Re-uploading keeps the earlier copies rather than overwriting them: a
        corrected certificate should not silently erase the one it replaces.
        """
        with transaction.atomic():
            instance = lock_for_update(self.get_object())

            if not instance.can_act_signed_certificate(request.user):
                return Response(
                    {'detail': 'Only the person who initiated this inspection or entered its stock details, or an admin, can upload the signed Inspection Certificate.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            if instance.stage != InspectionStage.SIGNED_CERTIFICATE:
                return Response(
                    {'detail': 'The signed Inspection Certificate can only be uploaded once finance review is approved.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            uploaded = request.FILES.get('file')
            if not uploaded:
                return Response({'detail': 'No file was supplied.'}, status=status.HTTP_400_BAD_REQUEST)

            try:
                validate_uploaded_file(uploaded)
            except DRFValidationError as exc:
                return Response({'detail': exc.detail}, status=status.HTTP_400_BAD_REQUEST)

            label = str(request.data.get('label') or '').strip() or uploaded.name
            InspectionDocument.objects.create(
                inspection_certificate=instance,
                file=uploaded,
                label=label,
                doc_type=InspectionDocumentType.SIGNED_CERTIFICATE,
                uploaded_by=request.user,
            )

            instance.refresh_from_db()
            return Response(self.get_serializer(instance).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        """Stage 5 -> COMPLETED. Requires the signed certificate on file."""
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            if not instance.can_act_signed_certificate(request.user):
                return Response(
                    {'detail': 'Only the person who initiated this inspection or entered its stock details, or an admin, can complete it.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            if instance.stage != InspectionStage.SIGNED_CERTIFICATE:
                return Response({'detail': f'Cannot transition from {instance.stage} to COMPLETED.'}, status=status.HTTP_400_BAD_REQUEST)

            # Only a certificate uploaded after the *current* finance approval
            # counts. If the inspection was returned to finance and the figures
            # changed, a copy signed for the old figures must not close it.
            signed = instance.documents.filter(doc_type=InspectionDocumentType.SIGNED_CERTIFICATE)
            if instance.finance_reviewed_at:
                signed = signed.filter(uploaded_at__gte=instance.finance_reviewed_at)
            if not signed.exists():
                return Response(
                    {'detail': 'Upload the signed Inspection Certificate before completing this inspection.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            finalize_provisional_items_for_completion(instance)
            instance.stage = InspectionStage.COMPLETED
            instance.status = 'COMPLETED'
            instance.completed_by = request.user
            instance.completed_at = timezone.now()
            instance.save()
            transaction.on_commit(lambda: notify_inspection_completed(instance, request.user))
            return Response(self.get_serializer(instance).data)

    @action(detail=True, methods=['post'])
    def return_to_previous_stage(self, request, pk=None):
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            reason = str(request.data.get('reason') or '').strip()
            if not reason:
                return Response({'detail': 'Return reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

            target_stage = previous_stage_for_inspection(instance)
            if not target_stage:
                return Response({'detail': 'This inspection cannot be returned to a previous stage.'}, status=status.HTTP_400_BAD_REQUEST)

            if instance.stage == InspectionStage.SIGNED_CERTIFICATE and not instance.can_act_signed_certificate(request.user):
                return Response({'detail': 'Only the person who initiated this inspection or entered its stock details, or an admin, can return it from this stage.'}, status=status.HTTP_403_FORBIDDEN)

            if instance.stage == InspectionStage.FINANCE_REVIEW and not request.user.has_perm('inventory.review_finance'):
                return Response({'detail': 'You do not have permission to return finance reviews.'}, status=status.HTTP_403_FORBIDDEN)

            if instance.stage == InspectionStage.CENTRAL_REGISTER and not request.user.has_perm('inventory.fill_central_register'):
                return Response({'detail': 'You do not have permission to return central-register inspections.'}, status=status.HTTP_403_FORBIDDEN)

            if instance.stage == InspectionStage.STOCK_DETAILS and not request.user.has_perm('inventory.fill_stock_details'):
                return Response({'detail': 'You do not have permission to return stock-detail inspections.'}, status=status.HTTP_403_FORBIDDEN)

            if instance.stage == InspectionStage.SIGNED_CERTIFICATE:
                # Back to finance for another look; the approval is undone.
                instance.finance_reviewed_by = None
                instance.finance_reviewed_at = None
            elif instance.stage == InspectionStage.FINANCE_REVIEW:
                instance.finance_reviewed_by = None
                instance.finance_reviewed_at = None
                instance.central_store_filled_by = None
                instance.central_store_filled_at = None
            elif instance.stage == InspectionStage.CENTRAL_REGISTER:
                instance.central_store_filled_by = None
                instance.central_store_filled_at = None
                if target_stage == InspectionStage.STOCK_DETAILS:
                    instance.stock_filled_by = None
                    instance.stock_filled_at = None
            elif instance.stage == InspectionStage.STOCK_DETAILS:
                instance.stock_filled_by = None
                instance.stock_filled_at = None

            instance.revision_requested_from_stage = instance.stage
            instance.revision_requested_reason = reason
            instance.revision_requested_by = request.user
            instance.revision_requested_at = timezone.now()
            instance.stage = target_stage
            instance.status = 'DRAFT' if target_stage == InspectionStage.DRAFT else 'IN_PROGRESS'
            instance.save()
            return Response(self.get_serializer(instance).data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            reason = request.data.get('reason')
            if not reason:
                return Response({'detail': 'Cancellation reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

            if instance.stage == InspectionStage.DRAFT:
                return Response({'detail': 'Draft inspections should be deleted instead of cancelled.'}, status=status.HTTP_400_BAD_REQUEST)

            if not request.user.is_superuser and not request.user.has_perm('inventory.review_finance'):
                return Response({'detail': 'You do not have permission to cancel inspections.'}, status=status.HTTP_403_FORBIDDEN)

            return self._apply_terminal_state(
                instance,
                actor=request.user,
                reason=reason,
                status_value='CANCELLED',
            )

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        with transaction.atomic():
            instance = lock_for_update(self.get_object())
            reason = request.data.get('reason')
            if not reason:
                return Response({'detail': 'Rejection reason is required.'}, status=status.HTTP_400_BAD_REQUEST)

            # REJECTED cannot be reopened, so only the owner of the current
            # stage may reject, plus finance reviewers and admins who may
            # already cancel at any stage (audit H-7).
            if not (
                request.user.has_perm('inventory.review_finance')
                or user_owns_inspection_stage(request.user, instance)
            ):
                return Response(
                    {'detail': 'You do not have permission to reject inspections at this stage.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            return self._apply_terminal_state(
                instance,
                actor=request.user,
                reason=reason,
                status_value='REJECTED',
            )

    @action(detail=True, methods=['get'], url_path=r'items/(?P<item_id>[^/.]+)/distribution')
    def item_distribution(self, request, pk=None, item_id=None):
        instance = self.get_object()
        inspection_item = instance.items.select_related('item__category').filter(pk=item_id).first()
        if not inspection_item:
            return Response({'detail': 'Inspection item not found for this certificate.'}, status=status.HTTP_404_NOT_FOUND)

        if not inspection_item.item:
            return Response({'detail': 'Inspection item is not linked to a catalog item.'}, status=status.HTTP_400_BAD_REQUEST)

        if inspection_item.item.get_tracking_type() != TrackingType.QUANTITY:
            return Response({'detail': 'Distribution tracing is available only for quantity-tracked inspection items.'}, status=status.HTTP_400_BAD_REQUEST)

        if not inspection_item.batch_number:
            return Response({'detail': 'No tracking lot exists for this inspection item yet.'}, status=status.HTTP_400_BAD_REQUEST)

        batch = ItemBatch.objects.filter(
            item=inspection_item.item,
            batch_number=inspection_item.batch_number,
        ).first()
        if not batch:
            return Response({'detail': 'Tracking lot not found for this inspection item.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'inspection': {
                'id': instance.id,
                'contract_no': instance.contract_no,
                'department_id': instance.department_id,
                'department_name': instance.department.name if instance.department else None,
                'stage': instance.stage,
                'status': instance.status,
            },
            'inspection_item': {
                'id': inspection_item.id,
                'item_id': inspection_item.item_id,
                'item_name': inspection_item.item.name,
                'item_code': inspection_item.item.code,
                'accepted_quantity': inspection_item.accepted_quantity,
                'tracking_type': inspection_item.item.get_tracking_type(),
                'tracking_lot': inspection_item.batch_number,
                'manufactured_date': inspection_item.manufactured_date,
                'expiry_date': inspection_item.expiry_date,
            },
            'batch': {
                'id': batch.id,
                'batch_number': batch.batch_number,
                'manufactured_date': batch.manufactured_date,
                'expiry_date': batch.expiry_date,
            },
            'units': build_hierarchical_distribution(
                request.user,
                inspection_item.item_id,
                batch_id=batch.id,
            ),
        })

    @action(detail=True, methods=['get'])
    def view_pdf(self, request, pk=None):
        instance = self.get_object()
        from io import BytesIO
        from django.http import HttpResponse
        from ..utils.pdf_generator import InspectionPDFGenerator
        
        buffer = BytesIO()
        generator = InspectionPDFGenerator(instance)
        generator.generate(buffer)
        
        buffer.seek(0)
        import re
        from django.utils.http import content_disposition_header

        # The contract number is user text: drop control characters and let
        # Django quote it (quotes escaped, non-ASCII as filename*). It used to
        # be pasted in raw, so a newline raised BadHeaderError (audit L-5).
        contract_no = re.sub(r'[\x00-\x1f\x7f]+', ' ', instance.contract_no or '').strip()
        filename = f"Inspection_Certificate_{contract_no}.pdf"

        # Use inline Content-Disposition so it opens in the browser's PDF viewer
        response = HttpResponse(buffer, content_type='application/pdf')
        response['Content-Disposition'] = content_disposition_header(False, filename)
        return response
