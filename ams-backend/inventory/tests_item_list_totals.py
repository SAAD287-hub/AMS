"""Item list/detail stock totals must not be multiplied by joined rows.

Regression: the items endpoint annotated Count('instances') in the same
SELECT as Sum('stock_records__quantity'). The instances join multiplied each
stock row, so 5 individually-tracked LEDs (5 instances) showed a total of 25.
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    ItemInstance,
    Location,
    LocationType,
    StockRecord,
    TrackingType,
)


class ItemListTotalsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("totals_admin", "t@example.com", "pw")
        cls.root = Location.objects.create(
            name="Totals Root", location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        cls.store = cls.root.auto_created_store
        parent = Category.objects.create(name="Totals IT", category_type=CategoryType.FIXED_ASSET)
        child = Category.objects.create(
            name="Totals Lighting", parent_category=parent, tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.item = Item.objects.create(name="Totals LED", category=child, acct_unit="pcs")
        StockRecord.objects.create(item=cls.item, location=cls.store, quantity=5)
        for n in range(5):
            ItemInstance.objects.create(item=cls.item, current_location=cls.store, serial_number=f"TOT-{n}")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _row(self, response):
        data = response.data
        rows = data["results"] if isinstance(data, dict) and "results" in data else data
        return next(row for row in rows if row["id"] == self.item.id)

    def test_list_total_is_not_multiplied_by_instance_count(self):
        row = self._row(self.client.get("/api/inventory/items/?page_size=500&scope=all"))

        self.assertEqual(row["total_quantity"], 5)
        self.assertEqual(row["available_quantity"], 5)
        self.assertEqual(row["instance_count"], 5)

    def test_detail_total_is_not_multiplied_by_instance_count(self):
        data = self.client.get(f"/api/inventory/items/{self.item.id}/").data

        self.assertEqual(data["total_quantity"], 5)
        self.assertEqual(data["instance_count"], 5)
