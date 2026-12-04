"""Regression tests for audit findings M-22 / D-2 / D-4: history integrity in the database.

* Movement history, stock allocations and stock balances were tied to items,
  units and batches with CASCADE, so deleting an item or unit through the
  admin, a shell or a workflow silently deleted its history. Movement rows
  lost their locations (SET_NULL) when a location tree was deleted.
* Cancelling an originating receipt deleted its units, which cascaded away
  their RECEIVE movement rows.
* The admin could add, edit and delete stock entries, balances and
  allocations directly, skipping every workflow rule.
* Quantity, date, status and either/or rules lived only in ``clean()``,
  which bulk writes, the shell and several code paths never call, so the
  database accepted rows that break them.
"""
from datetime import date
from decimal import Decimal

from django.contrib import admin
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from inventory.models import (
    Category,
    CategoryType,
    DepreciationAssetClass,
    DepreciationRateVersion,
    FixedAssetRegisterEntry,
    InspectionCertificate,
    InspectionItem,
    Item,
    ItemBatch,
    ItemInstance,
    Location,
    LocationType,
    StockEntry,
    StockEntryItem,
    StockRecord,
    TrackingType,
)
from inventory.models.allocation_model import StockAllocation
from inventory.models.history_model import MovementAction, MovementHistory
from inventory.services.deletion_policy import location_delete_blockers
from inventory.services.receipt_reversal import apply_receipt_reversal
from inventory.tests_depreciation import DepreciationTestDataMixin


class HistoryProtectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(name='M22 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.store = Location.objects.create(
            name='M22 Store', location_type=LocationType.STORE, parent_location=cls.root,
            is_store=True, is_main_store=True,
        )
        parent = Category.objects.create(name='M22 Assets', category_type=CategoryType.FIXED_ASSET)
        cls.category = Category.objects.create(
            name='M22 Laptops', parent_category=parent, tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.admin_user = User.objects.create_superuser(username='m22-admin', password='pw', email='')

    def setUp(self):
        self.item = Item.objects.create(name='M22 Laptop', category=self.category, acct_unit='unit')
        self.unit = ItemInstance.objects.create(
            item=self.item, current_location=self.store, authority_store=self.store, status='AVAILABLE',
        )

    def _movement(self, **extra):
        values = dict(item=self.item, action=MovementAction.RECEIVE, to_location=self.store, quantity=1)
        values.update(extra)
        return MovementHistory.objects.create(**values)

    def _assert_protected(self, obj):
        with self.assertRaises(ProtectedError), transaction.atomic():
            obj.delete()

    # ---- deleting the parent no longer deletes the history -------------------------

    def test_item_with_movement_history_cannot_be_deleted(self):
        movement = self._movement()

        self._assert_protected(self.item)

        self.assertTrue(MovementHistory.objects.filter(pk=movement.pk).exists())

    def test_unit_with_movement_history_cannot_be_deleted(self):
        movement = self._movement(instance=self.unit)

        self._assert_protected(self.unit)

        self.assertTrue(MovementHistory.objects.filter(pk=movement.pk, instance=self.unit).exists())

    def test_batch_with_movement_history_cannot_be_deleted(self):
        batch = ItemBatch.objects.create(item=self.item, batch_number='M22-B1')
        self._movement(batch=batch)

        self._assert_protected(batch)

    def test_item_with_a_stock_balance_or_allocation_cannot_be_deleted(self):
        self.unit.delete()  # no history: still deletable
        StockRecord.objects.create(item=self.item, location=self.store, quantity=0)
        self._assert_protected(self.item)

        other = Item.objects.create(name='M22 Other', category=self.category, acct_unit='unit')
        StockAllocation.objects.create(item=other, source_location=self.store, quantity=1, allocated_to_location=self.root)
        self._assert_protected(other)

    def test_location_with_movement_history_keeps_it(self):
        room = Location.objects.create(name='M22 Room', location_type=LocationType.ROOM, parent_location=self.root)
        movement = self._movement(to_location=room)

        # The cascade-delete check now reports it instead of releasing it.
        self.assertTrue(any('movement history' in blocker for blocker in location_delete_blockers(room, cascade=True)))
        self._assert_protected(room)

        movement.refresh_from_db()
        self.assertEqual(movement.to_location, room)

    def test_unit_without_history_can_still_be_deleted(self):
        self.unit.delete()

        self.assertFalse(ItemInstance.objects.filter(pk=self.unit.pk).exists())

    # ---- receipt reversal keeps the receipt's movement rows ------------------------------

    def test_cancelling_an_originating_receipt_keeps_its_movement_rows(self):
        entry = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='DRAFT', purpose='M22')
        line = StockEntryItem.objects.create(stock_entry=entry, item=self.item, quantity=1)
        line.instances.add(self.unit)
        StockRecord.objects.create(item=self.item, location=self.store, quantity=1)
        serial = self.unit.serial_number
        movement = self._movement(instance=self.unit, stock_entry=entry)

        apply_receipt_reversal(entry)

        self.assertFalse(ItemInstance.objects.filter(pk=self.unit.pk).exists())
        movement.refresh_from_db()
        self.assertIsNone(movement.instance_id)
        self.assertEqual(movement.stock_entry, entry)
        self.assertIn(str(serial or self.unit.pk), movement.remarks)
        self.assertEqual(StockRecord.objects.get(item=self.item, location=self.store).quantity, 0)

    # ---- ledger tables are read-only in the admin --------------------------------------

    def test_ledger_tables_are_read_only_in_the_admin(self):
        request = RequestFactory().get('/admin/')
        request.user = self.admin_user

        for model in (StockEntry, StockRecord, StockAllocation):
            model_admin = admin.site._registry[model]
            self.assertTrue(model_admin.has_view_permission(request), model)
            self.assertFalse(model_admin.has_add_permission(request), model)
            self.assertFalse(model_admin.has_change_permission(request), model)
            self.assertFalse(model_admin.has_delete_permission(request), model)


class DatabaseCheckConstraintTests(DepreciationTestDataMixin, TestCase):
    """Each rule is broken with ``QuerySet.update()``, which skips ``clean()`` and ``save()``."""

    def setUp(self):
        super().setUp()
        self.store = Location.objects.create(
            name='M22C Store', location_type=LocationType.STORE, parent_location=self.department,
            is_store=True,
        )
        self.entry = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='DRAFT', purpose='M22')
        self.unit = ItemInstance.objects.create(item=self.chair, current_location=self.store, status='AVAILABLE')
        self.movement = MovementHistory.objects.create(item=self.chair, action=MovementAction.RECEIVE, quantity=1)
        self.allocation = StockAllocation.objects.create(
            item=self.chair, source_location=self.store, quantity=1, allocated_to_location=self.store,
        )
        today = timezone.now().date()
        certificate = InspectionCertificate.objects.create(
            date=today, contract_no='M22-C', contract_date=today, contractor_name='ACME',
            contractor_address='Addr', indenter='Indenter', indent_no='IND-M22', department=self.store,
            date_of_delivery=today, delivery_type='FULL', remarks='', inspected_by='Inspector',
            date_of_inspection=today, consignee_name='Consignee', consignee_designation='Manager',
        )
        self.inspection_line = InspectionItem.objects.create(
            inspection_certificate=certificate, item_description='Chairs', tendered_quantity=5,
            accepted_quantity=3, rejected_quantity=2,
        )
        self.asset_class = DepreciationAssetClass.objects.create(
            name='M22 Furniture', code='M22F', category=self.asset_lot_category, created_by=self.user,
        )
        self.rate = DepreciationRateVersion.objects.create(
            asset_class=self.asset_class, rate=Decimal('20.00'), effective_from=date(2024, 7, 1), created_by=self.user,
        )
        self.batch = ItemBatch.objects.create(item=self.chair, batch_number='M22-LOT', created_by=self.user)
        self.asset = FixedAssetRegisterEntry.objects.create(
            item=self.chair, batch=self.batch, target_type='LOT', asset_class=self.asset_class,
            original_quantity=10, remaining_quantity=10, original_cost=Decimal('1000.00'),
            capitalization_date=date(2024, 7, 1), depreciation_start_date=date(2024, 7, 1), created_by=self.user,
        )

    def _assert_rejected(self, queryset, **values):
        with self.assertRaises(IntegrityError), transaction.atomic():
            queryset.update(**values)

    def test_unknown_status_and_type_values_are_rejected(self):
        self._assert_rejected(StockEntry.objects.filter(pk=self.entry.pk), status='BOGUS')
        self._assert_rejected(StockEntry.objects.filter(pk=self.entry.pk), entry_type='TRANSFER')
        self._assert_rejected(ItemInstance.objects.filter(pk=self.unit.pk), status='BOGUS')
        self._assert_rejected(StockAllocation.objects.filter(pk=self.allocation.pk), status='BOGUS')
        self._assert_rejected(MovementHistory.objects.filter(pk=self.movement.pk), action='BOGUS')

    def test_inspection_line_cannot_accept_and_reject_more_than_tendered(self):
        self._assert_rejected(InspectionItem.objects.filter(pk=self.inspection_line.pk), accepted_quantity=4)
        self._assert_rejected(InspectionItem.objects.filter(pk=self.inspection_line.pk), tendered_quantity=0)

    def test_rate_version_cannot_end_before_it_starts(self):
        self._assert_rejected(DepreciationRateVersion.objects.filter(pk=self.rate.pk), effective_to=date(2024, 6, 30))

    def test_fixed_asset_rules(self):
        assets = FixedAssetRegisterEntry.objects.filter(pk=self.asset.pk)
        self._assert_rejected(assets, remaining_quantity=11)
        self._assert_rejected(assets, batch=None)                       # a LOT needs its batch
        self._assert_rejected(assets, target_type='INSTANCE')           # an INSTANCE needs a unit, not a batch
        self._assert_rejected(assets, instance=self.unit)               # never both

    def test_valid_values_are_still_accepted(self):
        StockEntry.objects.filter(pk=self.entry.pk).update(status='VOIDED')
        ItemInstance.objects.filter(pk=self.unit.pk).update(status='MAINTENANCE')
        InspectionItem.objects.filter(pk=self.inspection_line.pk).update(accepted_quantity=1, rejected_quantity=4)
        DepreciationRateVersion.objects.filter(pk=self.rate.pk).update(effective_to=date(2024, 7, 1))
        FixedAssetRegisterEntry.objects.filter(pk=self.asset.pk).update(remaining_quantity=0)

    def test_migration_stops_with_a_list_when_existing_rows_break_a_rule(self):
        import importlib

        from django.apps import apps
        from django.db import connection

        migration = importlib.import_module('inventory.migrations.0080_history_protect_and_checks')
        migration.check_existing_rows(apps, None)  # clean data: passes

        # Simulate a database migrated before the constraint existed (rolled back with the test).
        with connection.cursor() as cursor:
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')  # flush deferred FK checks first
            cursor.execute('ALTER TABLE inventory_inspectionitem DROP CONSTRAINT inspectionitem_outcome_within_tendered')
        InspectionItem.objects.filter(pk=self.inspection_line.pk).update(accepted_quantity=9)

        with self.assertRaisesMessage(RuntimeError, f'accepted + rejected above tendered; ids [{self.inspection_line.pk}]'):
            migration.check_existing_rows(apps, None)
        self.inspection_line.refresh_from_db()
        self.assertEqual(self.inspection_line.accepted_quantity, 9)  # reported, not changed
