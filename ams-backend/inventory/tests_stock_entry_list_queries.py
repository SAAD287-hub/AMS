"""Regression test for audit finding P-1: stock-entry list cost per row.

``can_delete`` and ``delete_blockers`` were computed per row with their own
EXISTS queries, so a 500-row page cost thousands of queries. The list must
cost the same number of queries however many entries it returns.
"""
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from inventory.models import Location, LocationType, StockEntry

ENTRIES = '/api/inventory/stock-entries/'


class StockEntryListQueryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(name='P1 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.store = Location.objects.create(
            name='P1 Store', location_type=LocationType.STORE, parent_location=root, is_store=True, is_main_store=True,
        )
        cls.admin = User.objects.create_superuser(username='p1-admin', password='pw', email='')

    def _add_entries(self, count):
        for index in range(count):
            status = 'DRAFT' if index % 2 else 'COMPLETED'
            StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status=status, purpose='P1')

    def _list_queries(self, path):
        client = APIClient()
        client.force_authenticate(self.admin)
        with CaptureQueriesContext(connection) as queries:
            resp = client.get(path)
        self.assertEqual(resp.status_code, 200)
        rows = resp.data['results'] if isinstance(resp.data, dict) else resp.data
        self.assertTrue(all('can_delete' in row and 'delete_blockers' in row for row in rows))
        return len(queries), len(rows)

    def test_list_query_count_does_not_grow_with_the_page(self):
        for path in (f'{ENTRIES}?page_size=100', f'{ENTRIES}movements/'):
            with self.subTest(path=path):
                StockEntry.objects.all().delete()
                self._add_entries(4)
                small, small_rows = self._list_queries(path)
                self._add_entries(8)
                large, large_rows = self._list_queries(path)

                self.assertGreater(large_rows, small_rows)
                self.assertEqual(large, small, f'{small} queries for {small_rows} rows, {large} for {large_rows}')
