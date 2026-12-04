from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone
from audit.signals import audited_update
from ..models.allocation_model import StockAllocation, AllocationStatus
from ..models.stock_record_model import StockRecord
from ..serializers.allocation_serializer import StockAllocationSerializer
from ..models.history_model import MovementAction, MovementHistory
from ..permissions import StockAllocationPermission

from .utils import ScopedViewSetMixin, lock_for_update

class StockAllocationViewSet(ScopedViewSetMixin, viewsets.ReadOnlyModelViewSet):
    # Read-only (audit M-10): allocations are created and changed by stock
    # entries, which also keep StockRecord and history in step. A raw write
    # here skipped both.
    queryset = StockAllocation.objects.all().select_related(
        'item', 'item__category', 'batch', 'source_location',
        'allocated_to_person', 'allocated_to_location', 
        'allocated_by', 'stock_entry'
    ).order_by('-allocated_at')
    serializer_class = StockAllocationSerializer
    permission_classes = [permissions.IsAuthenticated, StockAllocationPermission]

    @action(detail=True, methods=['post'])
    def return_to_stock(self, request, pk=None):
        """
        Action to return allocated items back to the source store's available stock.
        """
        instance = lock_for_update(self.get_object())
        
        if instance.status != AllocationStatus.ALLOCATED:
            return Response(
                {'detail': f'This allocation is already in {instance.status} status.'}, 
                status=status.HTTP_400_BAD_REQUEST
            )

        from django.db import transaction
        with transaction.atomic():
            # 1. Update StockRecord: reduce allocated_quantity (this increases available count)
            StockRecord.update_balance(
                item=instance.item,
                location=instance.source_location,
                batch=instance.batch,
                allocated_change=-instance.quantity
            )
            
            # 2. Update instances status if applicable. The allocation does not
            # record which units it holds, so this is only safe when it still
            # covers the whole entry line (audit M-10); otherwise the return
            # has to name its units through a RETURN stock entry.
            returned_instances = []
            if instance.stock_entry:
                from ..models.stockentry_model import StockEntryItem
                entry_item = StockEntryItem.objects.filter(
                    stock_entry=instance.stock_entry,
                    item=instance.item,
                    batch=instance.batch,
                ).first()
                if entry_item is not None:
                    line_instances = list(entry_item.instances.filter(status='ALLOCATED'))
                    if line_instances and len(line_instances) != instance.quantity:
                        transaction.set_rollback(True)
                        return Response(
                            {'detail': 'Only part of this line is still allocated. Record the return as a RETURN stock entry that lists the units.'},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    returned_instances = line_instances
                    audited_update(entry_item.instances.filter(pk__in=[unit.pk for unit in line_instances]), status='AVAILABLE')

            # 3. Update allocation status
            instance.status = AllocationStatus.RETURNED
            instance.return_date = timezone.now()
            instance.remarks = f"{instance.remarks or ''}\nReturned to stock by {request.user.username} on {instance.return_date.strftime('%Y-%m-%d %H:%M')}"
            instance.save()

            # 4. Movement history (audit M-10: this path wrote none).
            from_location = instance.allocated_to_location
            history = dict(
                item=instance.item, batch=instance.batch, action=MovementAction.RETURN,
                from_location=from_location, to_location=instance.source_location,
                stock_entry=instance.stock_entry, allocation=instance, performed_by=request.user,
                remarks='Returned to stock from the allocation.',
            )
            if returned_instances:
                MovementHistory.objects.bulk_create([
                    MovementHistory(instance=unit, quantity=1, **history) for unit in returned_instances
                ])
            else:
                MovementHistory.objects.create(quantity=instance.quantity, **history)

        return Response(self.get_serializer(instance).data)

    def get_queryset(self):
        queryset = super().get_queryset()

        # Stock allocations feed stock-entry return source options. Use the
        # same store scope as stock entries so assigned main-store users can
        # see active allocations they are allowed to receive back.
        user = self.request.user
        if user.is_superuser or user.groups.filter(name='System Admin').exists():
            pass
        elif hasattr(user, 'profile'):
            queryset = queryset.filter(
                source_location__in=user.profile.get_stock_entry_scope_locations(),
            ).distinct()
        else:
            queryset = queryset.none()
                
        # Optional filters
        status_filter = self.request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)
            
        person_id = self.request.query_params.get('person')
        if person_id:
            queryset = queryset.filter(allocated_to_person_id=person_id)
            
        location_id = self.request.query_params.get('location')
        if location_id:
            queryset = queryset.filter(allocated_to_location_id=location_id)
            
        source_loc_id = self.request.query_params.get('source_location')
        if source_loc_id:
            queryset = queryset.filter(source_location_id=source_loc_id)
            
        return queryset
