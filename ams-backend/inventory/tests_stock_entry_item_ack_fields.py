"""Regression tests for audit finding H-3: client-writable acknowledgement fields.

`accepted_quantity`, `accepted_instances`, `ack_stock_register` and
`ack_page_number` on a stock-entry line belong to the receiver's
acknowledgement step (`POST /stock-entries/{id}/acknowledge/`). They used to be
writable on the public create/update serializer and were passed straight into
`StockEntryItem.objects.create(**item_data)`. Because entries that are created
already COMPLETED (vendor receipts, returns from a person or non-store
location) post stock from `accepted_quantity` when it is set, a client could
post a line of quantity 1 and have 9,999 units added to a store, or clear more
allocations than were physically returned. A forged `ack_stock_register` also
listed the entry inside another department's register.

These tests pin that the create path ignores those fields, that the posted
quantity is what moves stock, and that the acknowledge action still records
them.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    Location,
    LocationType,
    StockAllocation,
    StockEntry,
    StockRecord,
    StockRegister,
    TrackingType,
    Vendor,
)
from inventory.models.allocation_model import AllocationStatus


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class StockEntryItemAckFieldTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Ack Root', location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        cls.dept_a = Location.objects.create(
            name='Ack Dept A', location_type=LocationType.DEPARTMENT,
            parent_location=cls.root, is_standalone=True,
        )
        cls.store_a = Location.objects.create(
            name='Ack Store A', location_type=LocationType.STORE,
            parent_location=cls.dept_a, is_store=True, is_main_store=True,
        )
        cls.child_store_a = Location.objects.create(
            name='Ack Lab Store A', location_type=LocationType.STORE,
            parent_location=cls.store_a, is_store=True,
        )
        cls.room_a = Location.objects.create(
            name='Ack Room A', location_type=LocationType.ROOM,
            parent_location=cls.store_a, is_store=False,
        )
        cls.dept_b = Location.objects.create(
            name='Ack Dept B', location_type=LocationType.DEPARTMENT,
            parent_location=cls.root, is_standalone=True,
        )
        cls.store_b = Location.objects.create(
            name='Ack Store B', location_type=LocationType.STORE,
            parent_location=cls.dept_b, is_store=True, is_main_store=True,
        )
        parent = Category.objects.create(name='Ack Consumables', category_type=CategoryType.CONSUMABLE)
        sub = Category.objects.create(
            name='Ack Paper', parent_category=parent,
            category_type=CategoryType.CONSUMABLE, tracking_type=TrackingType.QUANTITY,
        )
        cls.item = Item.objects.create(name='Ack A4 Ream', category=sub, acct_unit='ream')
        cls.vendor = Vendor.objects.create(name='Ack Supplies Ltd')
        cls.register_a = StockRegister.objects.create(register_number='ACK-A-1', store=cls.store_a)
        cls.register_child_a = StockRegister.objects.create(register_number='ACK-A-LAB-1', store=cls.child_store_a)
        cls.register_b = StockRegister.objects.create(register_number='ACK-B-1', store=cls.store_b)
        StockRecord.objects.create(item=cls.item, location=cls.store_a, quantity=50)

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='ack-store-a', password='pw')
        self.user.profile.assigned_locations.add(self.store_a)
        self.user.user_permissions.add(
            _perm('view_stock_entries'), _perm('create_stock_entries'),
            _perm('acknowledge_stockentry'), _perm('view_scoped_distribution'),
        )
        self.client.force_authenticate(self.user)

    # ---- helpers -------------------------------------------------------------

    def _line(self, quantity, **extra):
        line = {
            'item': self.item.id, 'batch': None, 'quantity': quantity, 'instances': [],
            'stock_register': None, 'page_number': None,
        }
        line.update(extra)
        return [line]

    def _record(self, location):
        return StockRecord.objects.filter(item=self.item, location=location, batch=None).first()

    def _post(self, payload):
        return self.client.post('/api/inventory/stock-entries/', payload, format='json')

    def _vendor_receipt(self, quantity, **line_extra):
        return self._post({
            'entry_type': 'RECEIPT', 'to_location': self.store_a.id, 'vendor': self.vendor.id,
            'purpose': 'vendor delivery', 'remarks': '', 'items': self._line(quantity, **line_extra),
        })

    # ---- the exploit ---------------------------------------------------------

    def test_vendor_receipt_cannot_inflate_stock_with_accepted_quantity(self):
        before = self._record(self.store_a).quantity

        resp = self._vendor_receipt(1, accepted_quantity=9999)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(self._record(self.store_a).quantity, before + 1)
        line = StockEntry.objects.get(pk=resp.data['id']).items.get()
        self.assertIsNone(line.accepted_quantity)

    def test_return_cannot_clear_more_allocation_than_returned(self):
        issue = self._post({
            'entry_type': 'ISSUE', 'from_location': self.store_a.id, 'to_location': self.room_a.id,
            'purpose': 'room use', 'remarks': '', 'items': self._line(4),
        })
        self.assertEqual(issue.status_code, 201, issue.data)
        self.assertEqual(self._record(self.store_a).allocated_quantity, 4)

        resp = self._post({
            'entry_type': 'RECEIPT', 'from_location': self.room_a.id, 'to_location': self.store_a.id,
            'purpose': 'return', 'remarks': '', 'items': self._line(1, accepted_quantity=4),
        })

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(self._record(self.store_a).allocated_quantity, 3)
        allocation = StockAllocation.objects.get(item=self.item, allocated_to_location=self.room_a)
        self.assertEqual(allocation.status, AllocationStatus.ALLOCATED)
        self.assertEqual(allocation.quantity, 3)

    def test_create_ignores_acknowledgement_register_and_page(self):
        resp = self._vendor_receipt(1, ack_stock_register=self.register_b.id, ack_page_number=7)

        self.assertEqual(resp.status_code, 201, resp.data)
        line = StockEntry.objects.get(pk=resp.data['id']).items.get()
        self.assertIsNone(line.ack_stock_register_id)
        self.assertIsNone(line.ack_page_number)

    def test_create_ignores_accepted_instances(self):
        resp = self._vendor_receipt(1, accepted_instances=[1, 2, 3])

        self.assertEqual(resp.status_code, 201, resp.data)
        line = StockEntry.objects.get(pk=resp.data['id']).items.get()
        self.assertFalse(line.accepted_instances.exists())

    def test_forged_ack_fields_on_transfer_do_not_survive_to_acknowledgement(self):
        resp = self._post({
            'entry_type': 'ISSUE', 'from_location': self.store_a.id, 'to_location': self.child_store_a.id,
            'purpose': 'transfer', 'remarks': '',
            'items': self._line(3, accepted_quantity=1, ack_stock_register=self.register_b.id, ack_page_number=5),
        })

        self.assertEqual(resp.status_code, 201, resp.data)
        issue_line = StockEntry.objects.get(pk=resp.data['id']).items.get()
        self.assertIsNone(issue_line.accepted_quantity)
        self.assertIsNone(issue_line.ack_stock_register_id)
        self.assertIsNone(issue_line.ack_page_number)

    # ---- legitimate flows that must keep working ----------------------------

    def test_acknowledge_still_records_partial_acceptance_and_register(self):
        issue = self._post({
            'entry_type': 'ISSUE', 'from_location': self.store_a.id, 'to_location': self.child_store_a.id,
            'purpose': 'transfer', 'remarks': '', 'items': self._line(3),
        })
        self.assertEqual(issue.status_code, 201, issue.data)
        receipt = StockEntry.objects.get(reference_entry_id=issue.data['id'], entry_type='RECEIPT')
        line = receipt.items.get()

        ack = self.client.post(f'/api/inventory/stock-entries/{receipt.id}/acknowledge/', {'items': [{
            'id': line.id, 'quantity': 2, 'instances': [],
            'ack_stock_register': self.register_child_a.id, 'ack_page_number': 9,
        }]}, format='json')

        self.assertEqual(ack.status_code, 200, ack.data)
        line.refresh_from_db()
        self.assertEqual(line.accepted_quantity, 2)
        self.assertEqual(line.ack_stock_register_id, self.register_child_a.id)
        self.assertEqual(line.ack_page_number, 9)
        self.assertEqual(self._record(self.child_store_a).quantity, 2)

    def test_acknowledgement_fields_are_still_returned_on_read(self):
        resp = self._vendor_receipt(2)
        self.assertEqual(resp.status_code, 201, resp.data)

        detail = self.client.get(f"/api/inventory/stock-entries/{resp.data['id']}/")

        self.assertEqual(detail.status_code, 200)
        line = detail.data['items'][0]
        for field in ('accepted_quantity', 'accepted_instances', 'ack_stock_register',
                      'ack_stock_register_name', 'ack_page_number'):
            self.assertIn(field, line)

    def test_plain_vendor_receipt_posts_its_quantity(self):
        before = self._record(self.store_a).quantity
        resp = self._vendor_receipt(6)
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(self._record(self.store_a).quantity, before + 6)
