"""Regression test for audit finding P-2 (pending-acknowledgement report).

The report and its filter dropdowns downloaded every stock entry in scope,
page by page, and kept only PENDING_ACK rows in the browser. The list
endpoint now filters by ``?status=`` in SQL. The ``movements`` action keeps
its own ``status`` meaning (the effective status of an issue/receipt pair).
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Location, LocationType, StockEntry

ENTRIES = '/api/inventory/stock-entries/'


class StockEntryStatusFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(name='P2 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.store = Location.objects.create(
            name='P2 Store', location_type=LocationType.STORE, parent_location=root, is_store=True, is_main_store=True,
        )
        cls.admin = User.objects.create_superuser(username='p2-admin', password='pw', email='')
        for status in ('DRAFT', 'PENDING_ACK', 'PENDING_ACK', 'COMPLETED'):
            StockEntry.objects.create(entry_type='RECEIPT', to_location=cls.store, status=status, purpose='P2')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def _statuses(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200)
        rows = resp.data['results'] if isinstance(resp.data, dict) else resp.data
        return sorted(row['status'] for row in rows)

    def test_list_filters_by_status_in_the_database(self):
        self.assertEqual(self._statuses(f'{ENTRIES}?status=PENDING_ACK'), ['PENDING_ACK', 'PENDING_ACK'])

    def test_list_without_status_is_unchanged(self):
        self.assertEqual(self._statuses(ENTRIES), ['COMPLETED', 'DRAFT', 'PENDING_ACK', 'PENDING_ACK'])

    def test_all_means_no_filter(self):
        self.assertEqual(len(self._statuses(f'{ENTRIES}?status=all')), 4)

    def test_movements_keep_their_own_status_filter(self):
        self.assertEqual(self._statuses(f'{ENTRIES}movements/?status=COMPLETED'), ['COMPLETED'])
