"""Regression tests for the low-severity audit findings (L-1 onward)."""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Category, CategoryType, Item, Location, LocationType, TrackingType

ITEMS = '/api/inventory/items/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class TierThreeItemListTests(TestCase):
    """L-1: the item list raised FieldError (500) for users with no assigned location.

    The Tier-3 filter joined ``allocations__allocated_to_person__user``, but
    Person has no link to a login user, so the lookup could never resolve.
    Such users now get an empty list, which is what "only items allocated to
    you" means when no person record can be tied to the account.
    """

    @classmethod
    def setUpTestData(cls):
        category = Category.objects.create(
            name='L1 Supplies', category_type=CategoryType.CONSUMABLE, tracking_type=TrackingType.QUANTITY,
        )
        cls.item = Item.objects.create(name='L1 Item', code='L1-0001', category=category)
        cls.root = Location.objects.create(name='L1 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_user_without_assignment_gets_empty_list_not_500(self):
        user = User.objects.create_user(username='l1-tier3', password='pw')
        user.user_permissions.add(_perm('view_items'))
        resp = self._client(user).get(ITEMS)
        self.assertEqual(resp.status_code, 200)
        rows = resp.data['results'] if isinstance(resp.data, dict) else resp.data
        self.assertEqual(list(rows), [])

    def test_user_without_assignment_cannot_open_an_item(self):
        user = User.objects.create_user(username='l1-tier3-detail', password='pw')
        user.user_permissions.add(_perm('view_items'))
        resp = self._client(user).get(f'{ITEMS}{self.item.pk}/')
        self.assertEqual(resp.status_code, 404)

    def test_assigned_user_still_sees_the_catalogue(self):
        user = User.objects.create_user(username='l1-tier1', password='pw')
        user.profile.assigned_locations.add(self.root)
        user.user_permissions.add(_perm('view_items'))
        resp = self._client(user).get(ITEMS)
        self.assertEqual(resp.status_code, 200)
        rows = resp.data['results'] if isinstance(resp.data, dict) else resp.data
        self.assertIn(self.item.pk, [row['id'] for row in rows])


class HistoricalRatesTests(TestCase):
    """L-2: ``historical_rates`` compared a datetime with a date and raised TypeError (500)."""

    @classmethod
    def setUpTestData(cls):
        from datetime import datetime, timezone as dt_timezone
        from decimal import Decimal

        from inventory.models import CategoryRateHistory

        cls.category = Category.objects.create(
            name='L2 Fixed', category_type=CategoryType.FIXED_ASSET, tracking_type=TrackingType.INDIVIDUAL,
            default_depreciation_rate=Decimal('20.00'),
        )
        for rate, when in ((Decimal('10.00'), datetime(2024, 1, 15, 9, 30, tzinfo=dt_timezone.utc)),
                           (Decimal('15.00'), datetime(2025, 6, 1, 14, 0, tzinfo=dt_timezone.utc))):
            row = CategoryRateHistory.objects.create(category=cls.category, rate=rate)
            CategoryRateHistory.objects.filter(pk=row.pk).update(changed_at=when)
        cls.admin = User.objects.create_superuser(username='l2-admin', password='pw', email='')

    def _rate_on(self, day):
        client = APIClient()
        client.force_authenticate(self.admin)
        resp = client.get('/api/inventory/categories/historical_rates/', {'date': day})
        self.assertEqual(resp.status_code, 200, resp.data)
        row = next(r for r in resp.data if r['id'] == self.category.pk)
        return str(row['effective_rate'])

    def test_rate_resolves_from_history(self):
        self.assertEqual(self._rate_on('2024-12-31'), '10.00')
        self.assertEqual(self._rate_on('2025-07-01'), '15.00')

    def test_change_applies_from_its_own_day(self):
        self.assertEqual(self._rate_on('2025-06-01'), '15.00')

    def test_before_any_history_falls_back_to_current_rate(self):
        self.assertEqual(self._rate_on('2023-01-01'), '20.00')

    def test_bad_date_is_400(self):
        client = APIClient()
        client.force_authenticate(self.admin)
        self.assertEqual(client.get('/api/inventory/categories/historical_rates/', {'date': '2025-13-45'}).status_code, 400)


class MalformedIdParameterTests(TestCase):
    """L-3: malformed ids in query strings and payloads returned 500.

    ``?item=abc`` went straight into ``filter(item_id=...)``; Django raised
    ValueError. The acknowledge quantity and the copilot ``limit`` were
    passed to ``int()`` unchecked. Each is now a 400.
    """

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(username='l3-admin', password='pw', email='')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_malformed_filter_ids_are_400(self):
        cases = [
            ('/api/inventory/movement-history/', 'item'),
            ('/api/inventory/movement-history/', 'location'),
            ('/api/inventory/movement-history/', 'batch'),
            ('/api/inventory/movement-history/', 'instance'),
            ('/api/inventory/item-batches/', 'item'),
            ('/api/inventory/distribution/', 'item'),
            ('/api/inventory/distribution/', 'location'),
            ('/api/inventory/distribution/hierarchical/', 'batch'),
            ('/api/inventory/item-instances/', 'location'),
            ('/api/inventory/item-instances/', 'stock_entry_ids'),
            ('/api/inventory/stock-allocations/', 'person'),
            ('/api/inventory/stock-allocations/', 'source_location'),
            ('/api/inventory/stock-registers/', 'store'),
            ('/api/inventory/stock-entries/', 'reference_entry'),
            ('/api/inventory/items/', 'category'),
        ]
        for path, param in cases:
            with self.subTest(path=path, param=param):
                query = {param: 'abc'}
                if path.endswith('hierarchical/'):
                    query['item'] = '1'
                resp = self.client.get(path, query)
                self.assertEqual(resp.status_code, 400, (path, param, resp.status_code))
                self.assertIn(param, resp.data)

    def test_valid_and_blank_ids_still_filter(self):
        self.assertEqual(self.client.get('/api/inventory/movement-history/', {'item': '999999'}).status_code, 200)
        self.assertEqual(self.client.get('/api/inventory/movement-history/', {'item': ''}).status_code, 200)
        self.assertEqual(self.client.get('/api/inventory/item-instances/', {'stock_entry_ids': '1, 2'}).status_code, 200)

    def test_copilot_limit_is_validated(self):
        resp = self.client.post('/api/inventory/items/copilot-search/', {'item_name': 'chair', 'limit': 'ten'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('limit', resp.data)


class AcknowledgeQuantityValidationTests(TestCase):
    """L-3: ``acknowledge`` passed the accepted quantity to ``int()`` unchecked (500)."""

    def setUp(self):
        from inventory.models import StockRecord, StockRegister
        from inventory.tests_stock_concurrency import _make_fixture

        root, store, child_store, item = _make_fixture('L3 Ack')
        user = User.objects.create_user(username='l3-ack', password='pw')
        user.profile.assigned_locations.add(root, store)
        user.user_permissions.add(
            _perm('view_stock_entries'), _perm('create_stock_entries'), _perm('acknowledge_stockentry'),
        )
        StockRecord.objects.create(item=item, batch=None, location=store, quantity=10)
        self.client = APIClient()
        self.client.force_authenticate(user)
        resp = self.client.post('/api/inventory/stock-entries/', {
            'entry_type': 'ISSUE', 'from_location': store.id, 'to_location': child_store.id,
            'status': 'DRAFT', 'purpose': 'L3 transfer', 'remarks': '',
            'items': [{
                'item': item.id, 'batch': None, 'quantity': 4, 'instances': [],
                'stock_register': None, 'page_number': None, 'ack_stock_register': None, 'ack_page_number': None,
            }],
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        from inventory.models import StockEntry
        self.receipt = StockEntry.objects.get(reference_entry_id=resp.data['id'], entry_type='RECEIPT')
        self.receipt_item = self.receipt.items.get()
        self.register = StockRegister.objects.create(register_number='L3-ACK', store=child_store)

    def _ack(self, quantity):
        return self.client.post(f'/api/inventory/stock-entries/{self.receipt.id}/acknowledge/', {'items': [{
            'id': self.receipt_item.id, 'quantity': quantity, 'instances': [],
            'ack_stock_register': self.register.id, 'ack_page_number': 1,
        }]}, format='json')

    def test_non_numeric_quantity_is_400(self):
        resp = self._ack('four')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('whole number', resp.data['detail'])
        self.receipt.refresh_from_db()
        self.assertEqual(self.receipt.status, 'PENDING_ACK')

    def test_valid_quantity_still_acknowledges(self):
        self.assertEqual(self._ack(4).status_code, 200)


class CapitalisedReceiptReversalTests(TestCase):
    """L-4: cancelling a capitalised originating receipt.

    * INDIVIDUAL: the unit's register entry is PROTECT, so deleting the unit
      during the reversal raised ProtectedError (500).
    * LOT: the stock was removed but the batch's register entry stayed
      ACTIVE and kept depreciating.

    Both are now reversal blockers; the asset must be disposed first.
    """

    def setUp(self):
        from datetime import date
        from decimal import Decimal

        from inventory.models import (
            DepreciationAssetClass, FixedAssetRegisterEntry, InstanceStatus, ItemBatch, ItemInstance,
            StockEntry, StockEntryItem, StockRecord,
        )
        from inventory.tests_depreciation import DepreciationTestDataMixin

        fixture = DepreciationTestDataMixin()
        DepreciationTestDataMixin.setUp(fixture)
        self.fixture = fixture
        self.store = fixture.department.auto_created_store
        self.asset_class = DepreciationAssetClass.objects.create(
            name='L4 Class', code='L4', category=fixture.fixed_parent, created_by=fixture.user,
        )
        self.FixedAssetRegisterEntry = FixedAssetRegisterEntry
        self.asset_kwargs = dict(
            asset_class=self.asset_class, original_cost=Decimal('5000.00'),
            capitalization_date=date(2025, 7, 1), depreciation_start_date=date(2025, 7, 1), created_by=fixture.user,
        )

        # INDIVIDUAL receipt with one unit.
        self.unit_receipt = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='DRAFT', purpose='L4 unit')
        self.unit = ItemInstance.objects.create(
            item=fixture.laptop, serial_number='L4-SN-1', current_location=self.store, status=InstanceStatus.AVAILABLE,
        )
        line = StockEntryItem.objects.create(stock_entry=self.unit_receipt, item=fixture.laptop, quantity=1)
        line.instances.add(self.unit)
        StockRecord.objects.create(item=fixture.laptop, location=self.store, quantity=1)

        # LOT receipt into one batch.
        self.batch = ItemBatch.objects.create(item=fixture.chair, batch_number='L4-LOT', created_by=fixture.user)
        self.lot_receipt = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='DRAFT', purpose='L4 lot')
        StockEntryItem.objects.create(stock_entry=self.lot_receipt, item=fixture.chair, batch=self.batch, quantity=5)
        StockRecord.objects.create(item=fixture.chair, batch=self.batch, location=self.store, quantity=5)

        StockEntry.objects.filter(pk__in=[self.unit_receipt.pk, self.lot_receipt.pk]).update(status='COMPLETED')
        self.admin = User.objects.create_superuser(username='l4-admin', password='pw', email='')
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def _cancel(self, entry):
        return self.client.post(f'/api/inventory/stock-entries/{entry.pk}/cancel/', {'reason': 'Wrong supplier'}, format='json')

    def test_capitalised_unit_blocks_reversal_instead_of_500(self):
        self.FixedAssetRegisterEntry.objects.create(
            item=self.fixture.laptop, instance=self.unit, target_type='INSTANCE', **self.asset_kwargs,
        )
        resp = self._cancel(self.unit_receipt)
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(any('fixed asset' in b for b in resp.data['blockers']), resp.data)
        self.unit_receipt.refresh_from_db()
        self.assertEqual(self.unit_receipt.status, 'COMPLETED')

    def test_active_lot_asset_blocks_reversal(self):
        asset = self.FixedAssetRegisterEntry.objects.create(
            item=self.fixture.chair, batch=self.batch, target_type='LOT',
            original_quantity=5, remaining_quantity=5, **self.asset_kwargs,
        )
        resp = self._cancel(self.lot_receipt)
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(any('fixed asset' in b for b in resp.data['blockers']), resp.data)
        asset.refresh_from_db()
        self.assertEqual(asset.status, 'ACTIVE')

    def test_disposed_lot_asset_does_not_block(self):
        self.FixedAssetRegisterEntry.objects.create(
            item=self.fixture.chair, batch=self.batch, target_type='LOT', status='DISPOSED',
            original_quantity=5, remaining_quantity=0, **self.asset_kwargs,
        )
        self.assertEqual(self._cancel(self.lot_receipt).status_code, 200)

    def test_uncapitalised_receipts_still_reverse(self):
        self.assertEqual(self._cancel(self.unit_receipt).status_code, 200)
        self.assertEqual(self._cancel(self.lot_receipt).status_code, 200)


class InspectionPdfFilenameTests(TestCase):
    """L-5: the PDF filename was put into Content-Disposition unescaped.

    A contract number with a quote broke the header parameter, a newline made
    Django raise BadHeaderError (500), and non-ASCII text was mangled.
    """

    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(name='L5 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.admin = User.objects.create_superuser(username='l5-admin', password='pw', email='')

    def _certificate(self, contract_no):
        from django.utils import timezone

        from inventory.models import InspectionCertificate
        today = timezone.now().date()
        return InspectionCertificate.objects.create(
            date=today, contract_no=contract_no, contract_date=today, contractor_name='L5 Supplier',
            contractor_address='L5 Block', indenter='L5', indent_no=f'IND-{contract_no}', department=self.root,
            date_of_delivery=today, delivery_type='FULL', inspected_by='L5', date_of_inspection=today,
            consignee_name='L5', consignee_designation='Manager', initiated_by=self.admin,
        )

    def _disposition(self, contract_no):
        from unittest import mock
        cert = self._certificate(contract_no)
        client = APIClient()
        client.force_authenticate(self.admin)
        with mock.patch('inventory.utils.pdf_generator.InspectionPDFGenerator.generate',
                        lambda self, buffer: buffer.write(b'%PDF-1.4')):
            resp = client.get(f'/api/inventory/inspections/{cert.pk}/view_pdf/')
        self.assertEqual(resp.status_code, 200)
        return resp['Content-Disposition']

    def test_plain_contract_number_is_unchanged(self):
        self.assertEqual(self._disposition('NED/2026/001'), 'inline; filename="Inspection_Certificate_NED/2026/001.pdf"')

    def test_quote_is_escaped(self):
        header = self._disposition('C-1"; evil=1')
        self.assertEqual(header, 'inline; filename="Inspection_Certificate_C-1\\"; evil=1.pdf"')

    def test_newline_does_not_500(self):
        header = self._disposition('C-2\r\nSet-Cookie: a=b')
        self.assertNotIn('\n', header)
        self.assertNotIn('\r', header)

    def test_non_ascii_uses_rfc5987(self):
        header = self._disposition('معاہدہ-3')
        self.assertTrue(header.startswith("inline; filename*=utf-8''"), header)


class InspectionItemClientIdTests(TestCase):
    """L-6: a client-supplied inspection line id became the new row's primary key.

    On create the id went straight into ``InspectionItem.objects.create``, so
    a client could pick any PK (and later inserts collided with it once the
    sequence caught up). On update, an id belonging to another certificate
    raised IntegrityError (500).
    """

    def setUp(self):
        from inventory.tests_inspection_quantity_bounds import InspectionQuantityBoundsTests
        self.base = InspectionQuantityBoundsTests()
        self.base.setUp()
        self.client = self.base.client

    def _payload(self, contract_no, line_id=None):
        payload = self.base._payload(contract_no, 2, 2, 0)
        if line_id is not None:
            payload['items'][0]['id'] = line_id
        return payload

    def test_create_ignores_client_line_id(self):
        from inventory.models import InspectionItem
        resp = self.client.post('/api/inventory/inspections/', self._payload('L6-CREATE', 987654), format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertFalse(InspectionItem.objects.filter(pk=987654).exists())
        self.assertEqual(InspectionItem.objects.filter(inspection_certificate_id=resp.data['id']).count(), 1)

    def test_update_with_foreign_line_id_adds_a_new_line(self):
        from inventory.models import InspectionItem
        other = self.client.post('/api/inventory/inspections/', self._payload('L6-OTHER'), format='json')
        mine = self.client.post('/api/inventory/inspections/', self._payload('L6-MINE'), format='json')
        foreign_line = InspectionItem.objects.get(inspection_certificate_id=other.data['id'])
        my_line = InspectionItem.objects.get(inspection_certificate_id=mine.data['id'])

        items = [
            {**self._payload('x')['items'][0], 'id': my_line.pk},
            {**self._payload('x')['items'][0], 'id': foreign_line.pk, 'item_description': 'L6 added'},
        ]
        resp = self.client.patch(f"/api/inventory/inspections/{mine.data['id']}/", {'items': items}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)

        foreign_line.refresh_from_db()
        self.assertEqual(foreign_line.inspection_certificate_id, other.data['id'])
        mine_lines = InspectionItem.objects.filter(inspection_certificate_id=mine.data['id'])
        self.assertEqual(mine_lines.count(), 2)
        self.assertTrue(mine_lines.filter(item_description='L6 added').exclude(pk=foreign_line.pk).exists())


class SwallowedDatabaseErrorTests(TestCase):
    """L-7: SQL errors were caught without a savepoint.

    Requests run inside one transaction (ATOMIC_REQUESTS). When one of these
    helpers' SQL failed, the error was logged and swallowed, but PostgreSQL
    had already aborted the transaction, so every later query in the same
    request failed with "current transaction is aborted". TestCase wraps
    each test in a transaction, which reproduces that.
    """

    def _assert_transaction_still_usable(self):
        self.assertGreaterEqual(Item.objects.count(), 0)

    def test_refresh_tsvector_failure_leaves_transaction_usable(self):
        from inventory.signals import _refresh_tsvector
        _refresh_tsvector('not-an-id')
        self._assert_transaction_still_usable()

    def test_has_embedding_failure_leaves_transaction_usable(self):
        from inventory.signals import _has_embedding
        self.assertFalse(_has_embedding('not-an-id'))
        self._assert_transaction_still_usable()

    def test_write_embedding_failure_leaves_transaction_usable(self):
        from inventory.signals import _write_embedding
        self.assertFalse(_write_embedding('not-an-id', [0.0]))
        self._assert_transaction_still_usable()

    def test_hybrid_search_sql_failure_leaves_transaction_usable(self):
        from inventory.services.item_search import _run_sql
        result = _run_sql(
            bm25_query='chair', query_vec=None, have_semantic=False, tracking_type=None, category_type=None,
            bm25_top=30, semantic_top=30, rrf_k=60, min_semantic_score=0.0, limit=-1,
        )
        self.assertIsNone(result)
        self._assert_transaction_still_usable()


class GeneratedCodeCollisionTests(TestCase):
    """L-8: record codes were worked out from the last row and saved with no retry.

    Two requests computing the same code at once got an IntegrityError (500)
    on the unique column. ``StockEntry.entry_number`` and ``Category.code``
    also never checked whether the code was free, so an existing row with
    that code failed every time.
    """

    @classmethod
    def setUpTestData(cls):
        cls.category = Category.objects.create(
            name='L8 Supplies', category_type=CategoryType.CONSUMABLE, tracking_type=TrackingType.QUANTITY,
        )
        cls.root = Location.objects.create(name='L8 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.store = Location.objects.create(
            name='L8 Store', location_type=LocationType.STORE, parent_location=cls.root, is_store=True, is_main_store=True,
        )

    def _race(self, model, method, taken, make):
        """The first generated code is already taken (another request won the race)."""
        from unittest import mock
        real = getattr(model, method)
        calls = []

        def fake(instance):
            calls.append(1)
            return taken if len(calls) == 1 else real(instance)

        with mock.patch.object(model, method, fake):
            obj = make()
        self.assertGreaterEqual(len(calls), 2)
        return obj

    def test_stock_entry_skips_a_number_already_in_use(self):
        from django.utils import timezone

        from inventory.models import StockEntry
        first = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, purpose='L8')
        day = timezone.now().strftime('%Y%m%d')
        StockEntry.objects.create(
            entry_type='RECEIPT', to_location=self.store, purpose='L8', entry_number=f'SE-{day}-{first.id + 2:04d}',
        )
        third = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, purpose='L8')
        self.assertNotEqual(third.entry_number, f'SE-{day}-{first.id + 2:04d}')

    def test_category_skips_a_code_already_in_use(self):
        last = Category.objects.order_by('-id').first()
        Category.objects.create(name='L8 Manual', code=f'CAT-{last.id + 2:04d}', category_type=CategoryType.CONSUMABLE)
        created = Category.objects.create(name='L8 Auto', category_type=CategoryType.CONSUMABLE)
        self.assertNotEqual(created.code, f'CAT-{last.id + 2:04d}')

    def test_stock_entry_retries_after_losing_a_race(self):
        from inventory.models import StockEntry
        winner = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, purpose='L8 winner')
        entry = self._race(StockEntry, 'generate_entry_number', winner.entry_number, lambda: StockEntry.objects.create(
            entry_type='RECEIPT', to_location=self.store, purpose='L8 loser'))
        self.assertNotEqual(entry.entry_number, winner.entry_number)

    def test_item_retries_after_losing_a_race(self):
        winner = Item.objects.create(name='L8 Winner', category=self.category)
        item = self._race(Item, 'generate_item_code', winner.code,
                          lambda: Item.objects.create(name='L8 Loser', category=self.category))
        self.assertNotEqual(item.code, winner.code)

    def test_vendor_retries_after_losing_a_race(self):
        from inventory.models import Vendor
        winner = Vendor.objects.create(name='L8 Vendor A')
        vendor = self._race(Vendor, '_generate_code', winner.code, lambda: Vendor.objects.create(name='L8 Vendor B'))
        self.assertNotEqual(vendor.code, winner.code)

    def test_category_retries_after_losing_a_race(self):
        winner = Category.objects.create(name='L8 Cat A', category_type=CategoryType.CONSUMABLE)
        cat = self._race(Category, '_next_code', winner.code,
                         lambda: Category.objects.create(name='L8 Cat B', category_type=CategoryType.CONSUMABLE))
        self.assertNotEqual(cat.code, winner.code)

    def test_location_retry_rebuilds_the_path_from_the_new_code(self):
        winner = Location.objects.create(name='L8 Room A', location_type=LocationType.ROOM, parent_location=self.root)
        room = self._race(Location, 'generate_location_code', winner.code, lambda: Location.objects.create(
            name='L8 Room B', location_type=LocationType.ROOM, parent_location=self.root))
        self.assertNotEqual(room.code, winner.code)
        room.refresh_from_db()
        self.assertEqual(room.hierarchy_path, f'{self.root.hierarchy_path}/{room.code}')


class CaseInsensitiveUniquenessTests(TestCase):
    """L-9: uniqueness was case-sensitive, so "NED/001" and "ned/001" could both
    exist and the ``contract_no__iexact`` lookup raised MultipleObjectsReturned.
    Top-level category names were not unique at all (NULL parents).
    """

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(username='l9-admin', password='pw', email='')
        cls.root = Location.objects.create(name='L9 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_database_rejects_case_variants(self):
        from django.db import IntegrityError, transaction

        from inventory.models import Vendor
        Vendor.objects.create(name='Acme Traders')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Vendor.objects.create(name='ACME TRADERS')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Location.objects.create(name='l9 root', location_type=LocationType.ROOM, parent_location=self.root)

    def test_top_level_category_names_are_unique(self):
        from django.db import IntegrityError, transaction
        Category.objects.create(name='L9 Furniture', category_type=CategoryType.FIXED_ASSET)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Category.objects.create(name='l9 furniture', category_type=CategoryType.FIXED_ASSET)

    def test_subcategories_may_share_a_name_under_different_parents(self):
        a = Category.objects.create(name='L9 Parent A', category_type=CategoryType.CONSUMABLE)
        b = Category.objects.create(name='L9 Parent B', category_type=CategoryType.CONSUMABLE)
        Category.objects.create(name='Misc', parent_category=a, tracking_type=TrackingType.QUANTITY)
        Category.objects.create(name='Misc', parent_category=b, tracking_type=TrackingType.QUANTITY)

    def test_api_returns_400_for_case_variants(self):
        from inventory.models import Vendor
        Vendor.objects.create(name='Acme Traders')
        resp = self.client.post('/api/inventory/vendors/', {'name': 'acme traders'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('name', resp.data)

        Category.objects.create(name='L9 Stationery', category_type=CategoryType.CONSUMABLE)
        resp = self.client.post('/api/inventory/categories/', {
            'name': 'L9 STATIONERY', 'category_type': 'CONSUMABLE',
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('name', resp.data)

    def test_contract_number_case_variant_is_400(self):
        from inventory.tests_inspection_quantity_bounds import InspectionQuantityBoundsTests
        base = InspectionQuantityBoundsTests()
        base.department = self.root
        first = self.client.post('/api/inventory/inspections/', base._payload('NED/L9/001', 1, 1, 0), format='json')
        self.assertEqual(first.status_code, 201, first.data)
        second = self.client.post('/api/inventory/inspections/', base._payload('ned/l9/001', 1, 1, 0), format='json')
        self.assertEqual(second.status_code, 400)
        self.assertIn('contract_no', second.data)

    def test_migration_precheck_lists_existing_duplicates(self):
        import importlib

        from django.apps import apps as global_apps
        from django.db import connection

        from inventory.models import Vendor
        migration = importlib.import_module('inventory.migrations.0081_case_insensitive_uniqueness')
        with connection.cursor() as cur:
            cur.execute('SET CONSTRAINTS ALL IMMEDIATE')
            cur.execute('DROP INDEX vendor_name_ci_unique')
        Vendor.objects.create(name='Duplicate Co')
        Vendor.objects.create(name='DUPLICATE CO')
        with self.assertRaises(RuntimeError) as ctx:
            migration.check_existing_rows(global_apps, None)
        self.assertIn('inventory.vendor.name', str(ctx.exception))
        self.assertIn('duplicate co', str(ctx.exception))
