import logging

from django.db import models, transaction
from django.core.validators import MinValueValidator
from .item_model import Item
from .batch_model import ItemBatch
from .location_model import Location

logger = logging.getLogger(__name__)


class StockRecord(models.Model):
    """
    Current balance of an Item (and optionally Batch) at a specific Location.
    Summary table for quick inventory lookups.
    """
    # PROTECT (audit M-22): a balance row is ledger history. The location FK
    # stays CASCADE: the location delete policy releases empty balances.
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name='stock_records', db_index=True)
    batch = models.ForeignKey(ItemBatch, on_delete=models.PROTECT, null=True, blank=True, related_name='stock_records', db_index=True)
    location = models.ForeignKey(Location, on_delete=models.CASCADE, related_name='stock_records', db_index=True)
    
    quantity = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Total physical stock held at this location")
    in_transit_quantity = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Stock in-transit from here to another store")
    allocated_quantity = models.IntegerField(default=0, validators=[MinValueValidator(0)], help_text="Stock allocated to persons or non-store locations")
    
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            # One balance row per item, batch and location. nulls_distinct=False
            # makes a NULL batch count as a value; with the old unique_together
            # PostgreSQL let non-batched items get duplicate rows, after which
            # every .get() for that item and store failed (audit H-9).
            models.UniqueConstraint(
                fields=['item', 'batch', 'location'],
                name='stockrecord_item_batch_location_uniq',
                nulls_distinct=False,
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=0)
                & models.Q(in_transit_quantity__gte=0)
                & models.Q(allocated_quantity__gte=0),
                name='stockrecord_quantities_non_negative',
            ),
        ]
        indexes = [
            models.Index(fields=['location', 'item', 'batch'], name='stockrec_loc_item_batch_idx'),
            models.Index(fields=['item', 'location', 'batch'], name='stockrec_item_loc_batch_idx'),
        ]

    def __str__(self):
        batch_str = f" - Batch {self.batch.batch_number}" if self.batch else ""
        return f"{self.item.name}{batch_str} @ {self.location.name}: {self.quantity} (Alloc: {self.allocated_quantity}, Transit: {self.in_transit_quantity})"

    @property
    def available_quantity(self):
        """
        Stock available for new issues/transfers.
        """
        return max(0, self.quantity - self.in_transit_quantity - self.allocated_quantity)

    @classmethod
    def update_balance(cls, item, location, quantity_change=0, batch=None, in_transit_change=0, allocated_change=0):
        """
        Helper method to increment/decrement quantities.
        If batch is None and quantity_change is negative, it will attempt to
        deduct from existing batches (FIFO/Draining) before falling back to the null-batch record.

        Rows are read with SELECT ... FOR UPDATE, so two requests changing the
        same balance run one after the other instead of both writing a value
        computed from the same stale read (audit H-9).
        """
        with transaction.atomic():
            # A. Handle batch-agnostic deductions (DRAIN logic)
            if batch is None and quantity_change < 0:
                remaining_to_deduct = abs(quantity_change)
                # Find all records with stock (batches first)
                stock_records = (
                    cls.objects.select_for_update()
                    .filter(item=item, location=location)
                    .exclude(batch=None)
                    .order_by('-quantity', 'id')
                )

                for record in stock_records:
                    if remaining_to_deduct <= 0: break
                    can_take = min(remaining_to_deduct, record.quantity)
                    if can_take > 0:
                        record.quantity -= can_take
                        record.save()
                        remaining_to_deduct -= can_take

                # If still remaining, apply to the null-batch record
                quantity_change = -remaining_to_deduct

            record, created = cls.objects.get_or_create(
                item=item,
                location=location,
                batch=batch,
                defaults={'quantity': 0, 'in_transit_quantity': 0, 'allocated_quantity': 0}
            )
            if not created:
                record = cls.objects.select_for_update().get(pk=record.pk)

            if quantity_change:
                record.quantity = cls._clamped(record, 'quantity', quantity_change)

            if in_transit_change:
                record.in_transit_quantity = cls._clamped(record, 'in_transit_quantity', in_transit_change)

            if allocated_change:
                record.allocated_quantity = cls._clamped(record, 'allocated_quantity', allocated_change)

            record.save()
            return record

    @staticmethod
    def _clamped(record, field, change):
        """Apply ``change`` to ``field``, keeping the existing floor at zero.

        Going below zero means the books and the movement disagree. The
        balance is still floored as before, but the event is logged so it can
        be found instead of silently hidden (audit H-9).
        """
        current = getattr(record, field)
        result = current + change
        if result < 0:
            logger.warning(
                'StockRecord %s underflow on %s: %s %+d (item=%s batch=%s location=%s); floored at 0',
                record.pk, field, current, change, record.item_id, record.batch_id, record.location_id,
            )
            return 0
        return result

