"""Dashboard stock totals come from /distribution/summary/.

Regression: the dashboard summed the first page of /distribution/ (500 rows),
so totals stopped growing past one page, and it added the low-stock *row*
count into the donut's unit total.
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Category, CategoryType, Item, Location, LocationType, StockRecord
from inventory.views.distribution_views import summarize_stock_records

URL = "/api/inventory/distribution/summary/"


class DistributionSummaryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("summary_admin", "s@example.com", "pw")
        cls.root = Location.objects.create(
            name="Summary Root", location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        cls.store = cls.root.auto_created_store
        parent = Category.objects.create(name="Summary Stores", category_type=CategoryType.CONSUMABLE)
        cls.category = Category.objects.create(name="Summary Stationery", parent_category=parent)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _item(self, name):
        return Item.objects.create(name=name, category=self.category, acct_unit="pcs")

    def test_empty_scope_returns_zeros(self):
        response = self.client.get(URL)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data, {
            "total": 0, "available": 0, "in_transit": 0, "allocated": 0,
            "records": 0, "low_stock_records": 0,
        })

    def test_units_and_low_stock_rows_are_counted_separately(self):
        # healthy: 10 held, 2 allocated, 1 in transit -> 7 available (> 2)
        StockRecord.objects.create(item=self._item("Pens"), location=self.store, quantity=10,
                                   allocated_quantity=2, in_transit_quantity=1)
        # low: 10 held, 8 allocated -> 2 available, at the 20% line
        StockRecord.objects.create(item=self._item("Paper"), location=self.store, quantity=10,
                                   allocated_quantity=8)
        # low: 3 held, 1 available, line is max(1, 0) = 1
        StockRecord.objects.create(item=self._item("Clips"), location=self.store, quantity=3,
                                   allocated_quantity=2)
        # empty rows are never "low"
        StockRecord.objects.create(item=self._item("Tape"), location=self.store, quantity=0)

        data = self.client.get(URL).data

        self.assertEqual(data["total"], 23)
        self.assertEqual(data["allocated"], 12)
        self.assertEqual(data["in_transit"], 1)
        self.assertEqual(data["available"], 10)
        self.assertEqual(data["records"], 4)
        self.assertEqual(data["low_stock_records"], 2)
        self.assertEqual(data["available"] + data["allocated"] + data["in_transit"], data["total"])

    def test_available_never_goes_negative(self):
        StockRecord.objects.create(item=self._item("Odd"), location=self.store, quantity=2,
                                   allocated_quantity=5)

        data = self.client.get(URL).data

        self.assertEqual(data["available"], 0)
        self.assertEqual(data["low_stock_records"], 1)

    def test_over_committed_rows_still_add_up_to_the_total(self):
        # counters drift: more committed than held
        StockRecord.objects.create(item=self._item("Drift A"), location=self.store, quantity=2,
                                   allocated_quantity=3, in_transit_quantity=1)
        StockRecord.objects.create(item=self._item("Drift B"), location=self.store, quantity=1,
                                   in_transit_quantity=4)

        data = self.client.get(URL).data

        self.assertEqual(data["total"], 3)
        self.assertEqual(data["in_transit"], 2)   # 1 + min(4, 1)
        self.assertEqual(data["allocated"], 1)    # min(3, 2 - 1) + 0
        self.assertEqual(data["available"], 0)
        self.assertEqual(data["available"] + data["allocated"] + data["in_transit"], data["total"])

    def test_large_quantities_do_not_overflow(self):
        StockRecord.objects.create(item=self._item("Huge"), location=self.store, quantity=2_000_000_000)

        response = self.client.get(URL)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["total"], 2_000_000_000)
        self.assertEqual(response.data["low_stock_records"], 0)

    def test_totals_cover_more_rows_than_one_list_page(self):
        StockRecord.objects.bulk_create(
            StockRecord(item=self._item(f"Bulk {n}"), location=self.store, quantity=1)
            for n in range(520)
        )

        data = self.client.get(URL).data

        self.assertEqual(data["records"], 520)
        self.assertEqual(data["total"], 520)

    def test_summary_respects_the_callers_location_scope(self):
        other = Location.objects.create(
            name="Summary Other", location_type=LocationType.DEPARTMENT, is_standalone=True,
            parent_location=self.root,
        )
        StockRecord.objects.create(item=self._item("Mine"), location=self.store, quantity=4)
        StockRecord.objects.create(item=self._item("Theirs"), location=other.auto_created_store, quantity=9)

        scoped = self.client.get(URL, {"location": self.store.id}).data
        everything = self.client.get(URL).data

        self.assertEqual(scoped["total"], 4)
        self.assertEqual(everything["total"], 13)

    def test_unauthenticated_request_is_rejected(self):
        response = APIClient().get(URL)

        self.assertIn(response.status_code, (401, 403))

    def test_helper_matches_model_available_quantity(self):
        rows = [
            StockRecord.objects.create(item=self._item(f"Mix {n}"), location=self.store, quantity=q,
                                       allocated_quantity=a, in_transit_quantity=t)
            for n, (q, a, t) in enumerate([(9, 3, 2), (4, 4, 0), (1, 0, 0), (2, 3, 1)])
        ]

        data = summarize_stock_records(StockRecord.objects.filter(pk__in=[r.pk for r in rows]))

        self.assertEqual(data["available"], sum(r.available_quantity for r in rows))
