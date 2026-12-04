"""Regression tests for audit finding H-9: no row locking and NULL-batch
StockRecord duplicates.

* ``unique_together`` on (item, batch, location) did not cover a NULL batch on
  PostgreSQL, so two balance rows for the same non-batched item and store
  could exist; every later ``.get()`` then raised MultipleObjectsReturned.
* ``update_balance`` and workflow transitions read, decided and wrote without
  a lock, so two concurrent requests (double-click, retry, two users) could
  both act on the same state.

The thread tests use TransactionTestCase because the race only shows up
between separately committed transactions.
"""
import threading

from django.contrib.auth.models import Permission, User
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    Location,
    LocationType,
    StockEntry,
    StockRecord,
    StockRegister,
    TrackingType,
)

ENTRIES = '/api/inventory/stock-entries/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


def _make_fixture(prefix):
    root = Location.objects.create(name=f'{prefix} Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
    dept = Location.objects.create(
        name=f'{prefix} Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
    )
    store = Location.objects.create(
        name=f'{prefix} Store', location_type=LocationType.STORE, parent_location=dept,
        is_store=True, is_main_store=True,
    )
    child_store = Location.objects.create(
        name=f'{prefix} Lab Store', location_type=LocationType.STORE, parent_location=store, is_store=True,
    )
    parent = Category.objects.create(name=f'{prefix} Supplies', category_type=CategoryType.CONSUMABLE)
    sub = Category.objects.create(
        name=f'{prefix} Paper', parent_category=parent,
        category_type=CategoryType.CONSUMABLE, tracking_type=TrackingType.QUANTITY,
    )
    item = Item.objects.create(name=f'{prefix} Ream', category=sub, acct_unit='ream')
    return root, store, child_store, item


def _run_together(workers):
    """Start every worker at the same moment; return their results in order."""
    barrier = threading.Barrier(len(workers))
    results = [None] * len(workers)

    def run(index, work):
        try:
            barrier.wait(timeout=10)
            results[index] = work()
        except Exception as exc:  # surfaced by the asserting test
            results[index] = exc
        finally:
            close_old_connections()
            connection.close()

    threads = [threading.Thread(target=run, args=(i, w)) for i, w in enumerate(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


class StockRecordConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        _root, cls.store, _child, cls.item = _make_fixture('Uniq')

    def test_second_null_batch_record_for_same_item_and_location_is_rejected(self):
        StockRecord.objects.create(item=self.item, batch=None, location=self.store, quantity=3)

        with self.assertRaises(IntegrityError), transaction.atomic():
            StockRecord.objects.create(item=self.item, batch=None, location=self.store, quantity=2)

        self.assertEqual(StockRecord.objects.filter(item=self.item, location=self.store).count(), 1)

    def test_negative_balance_is_rejected_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockRecord.objects.create(item=self.item, batch=None, location=self.store, quantity=-1)

    def test_update_balance_still_floors_at_zero_and_logs(self):
        StockRecord.objects.create(item=self.item, batch=None, location=self.store, quantity=2)

        with self.assertLogs('inventory.models.stock_record_model', level='WARNING'):
            record = StockRecord.update_balance(self.item, self.store, quantity_change=-5)

        self.assertEqual(record.quantity, 0)

    def test_migration_precheck_refuses_to_run_on_duplicates_and_changes_nothing(self):
        from importlib import import_module

        migration = import_module('inventory.migrations.0078_stockrecord_null_safe_unique')

        class FakeCursor:
            def __init__(self):
                self.results = [[(7, 9, 2)], []]

            def execute(self, sql):
                self.last = sql

            def fetchall(self):
                return self.results.pop(0)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class FakeConnection:
            def cursor(self):
                return FakeCursor()

        class FakeEditor:
            connection = FakeConnection()

        with self.assertRaisesMessage(RuntimeError, 'No data was changed'):
            migration.check_existing_stock_records(None, FakeEditor())


class ConcurrentStockTransitionTests(TransactionTestCase):
    serialized_rollback = True

    def setUp(self):
        root, self.store, self.child_store, self.item = _make_fixture('Race')
        self.user = User.objects.create_user(username='race-manager', password='pw')
        self.user.profile.assigned_locations.add(root, self.store)
        self.user.user_permissions.add(
            _perm('view_stock_entries'), _perm('create_stock_entries'), _perm('acknowledge_stockentry'),
        )

    def test_two_concurrent_acknowledgements_move_stock_once(self):
        StockRecord.objects.create(item=self.item, batch=None, location=self.store, quantity=10)
        client = APIClient()
        client.force_authenticate(self.user)
        resp = client.post(ENTRIES, {
            'entry_type': 'ISSUE', 'from_location': self.store.id, 'to_location': self.child_store.id,
            'status': 'DRAFT', 'purpose': 'Race transfer', 'remarks': '',
            'items': [{
                'item': self.item.id, 'batch': None, 'quantity': 4, 'instances': [],
                'stock_register': None, 'page_number': None, 'ack_stock_register': None, 'ack_page_number': None,
            }],
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        receipt = StockEntry.objects.get(reference_entry_id=resp.data['id'], entry_type='RECEIPT')
        receipt_item = receipt.items.get()
        register = StockRegister.objects.create(register_number='RACE-ACK', store=self.child_store)
        body = {'items': [{
            'id': receipt_item.id, 'quantity': 4, 'instances': [],
            'ack_stock_register': register.id, 'ack_page_number': 1,
        }]}

        def acknowledge():
            thread_client = APIClient()
            thread_client.force_authenticate(self.user)
            return thread_client.post(f'{ENTRIES}{receipt.id}/acknowledge/', body, format='json').status_code

        results = _run_together([acknowledge, acknowledge])

        self.assertEqual(sorted(results), [200, 400], results)
        destination = StockRecord.objects.filter(item=self.item, location=self.child_store)
        self.assertEqual(sum(record.quantity for record in destination), 4)
        self.assertEqual(destination.count(), 1)

    def test_concurrent_first_balances_for_a_non_batched_item_make_one_row(self):
        def add_five():
            with transaction.atomic():
                return StockRecord.update_balance(self.item, self.child_store, quantity_change=5).pk

        results = _run_together([add_five, add_five])

        self.assertFalse([r for r in results if isinstance(r, Exception)], results)
        records = StockRecord.objects.filter(item=self.item, batch=None, location=self.child_store)
        self.assertEqual(records.count(), 1)
        self.assertEqual(records.get().quantity, 10)
