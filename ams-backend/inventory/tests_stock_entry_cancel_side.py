"""Regression tests for audit finding M-3: cancel did not check the actor's side.

``cancel`` only needed ``edit_stock_entries`` and visibility. The stock-entry
list shows an ISSUE's auto-receipt to the sender and the ISSUE to the
receiver, so the receiver could cancel the sender's pending issue, and the
sender could cancel the receiver's auto-receipt on its own, leaving the parent
issue pending with its stock in transit.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    ItemBatch,
    Location,
    LocationType,
    StockEntry,
    StockRecord,
    TrackingType,
)

ENTRIES = '/api/inventory/stock-entries/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class StockEntryCancelSideTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(name='Cancel Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.root = root
        cls.dept = Location.objects.create(
            name='Cancel Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='Cancel Main Store', location_type=LocationType.STORE, parent_location=cls.dept,
            is_store=True, is_main_store=True,
        )
        cls.child_store = Location.objects.create(
            name='Cancel Lab Store', location_type=LocationType.STORE, parent_location=cls.store, is_store=True,
        )
        parent = Category.objects.create(name='Cancel Hardware', category_type=CategoryType.FIXED_ASSET)
        sub = Category.objects.create(
            name='Cancel Mice', parent_category=parent,
            category_type=CategoryType.FIXED_ASSET, tracking_type=TrackingType.QUANTITY,
        )
        cls.item = Item.objects.create(name='Cancel Mouse', category=sub, acct_unit='unit')
        cls.batch = ItemBatch.objects.create(item=cls.item, batch_number='CANCEL-B1')

    def setUp(self):
        self.client = APIClient()
        StockRecord.objects.create(item=self.item, batch=self.batch, location=self.store, quantity=10)
        self.sender = User.objects.create_user(username='cancel-sender', password='pw')
        self.sender.profile.assigned_locations.add(self.root, self.store)
        self.sender.user_permissions.add(
            _perm('view_stock_entries'), _perm('create_stock_entries'), _perm('edit_stock_entries'),
        )
        self.receiver = User.objects.create_user(username='cancel-receiver', password='pw')
        self.receiver.profile.assigned_locations.add(self.child_store)
        self.receiver.user_permissions.add(_perm('view_stock_entries'), _perm('edit_stock_entries'))

    def _pending_issue(self):
        self.client.force_authenticate(self.sender)
        resp = self.client.post(ENTRIES, {
            'entry_type': 'ISSUE', 'from_location': self.store.id, 'to_location': self.child_store.id,
            'status': 'DRAFT', 'purpose': 'Cancel transfer', 'remarks': '', 'items': [{
                'item': self.item.id, 'batch': self.batch.id, 'quantity': 3, 'instances': [],
                'stock_register': None, 'page_number': None, 'ack_stock_register': None, 'ack_page_number': None,
            }],
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        issue = StockEntry.objects.get(id=resp.data['id'])
        self.assertEqual(issue.status, 'PENDING_ACK')
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')
        return issue, receipt

    def _cancel(self, user, entry):
        self.client.force_authenticate(user)
        return self.client.post(f'{ENTRIES}{entry.id}/cancel/', {'reason': 'test'}, format='json')

    def test_receiver_cannot_cancel_the_senders_issue(self):
        issue, _ = self._pending_issue()

        resp = self._cancel(self.receiver, issue)

        self.assertEqual(resp.status_code, 403, resp.data)
        issue.refresh_from_db()
        self.assertEqual(issue.status, 'PENDING_ACK')

    def test_auto_receipt_cannot_be_cancelled_on_its_own(self):
        issue, receipt = self._pending_issue()

        resp = self._cancel(self.sender, receipt)

        self.assertEqual(resp.status_code, 400, resp.data)
        receipt.refresh_from_db()
        issue.refresh_from_db()
        self.assertEqual(receipt.status, 'PENDING_ACK')
        self.assertEqual(issue.status, 'PENDING_ACK')

    def test_cancel_flags_match_the_rule(self):
        issue, receipt = self._pending_issue()

        self.client.force_authenticate(self.receiver)
        receiver_issue = self.client.get(f'{ENTRIES}{issue.id}/')
        receiver_receipt = self.client.get(f'{ENTRIES}{receipt.id}/')
        self.client.force_authenticate(self.sender)
        sender_issue = self.client.get(f'{ENTRIES}{issue.id}/')

        self.assertEqual(receiver_issue.status_code, 200)
        self.assertFalse(receiver_issue.data['can_cancel'])
        self.assertFalse(receiver_receipt.data['can_cancel'])
        self.assertTrue(sender_issue.data['can_cancel'])

    def test_sender_can_still_cancel_their_issue_and_its_receipt_follows(self):
        issue, receipt = self._pending_issue()

        resp = self._cancel(self.sender, issue)

        self.assertEqual(resp.status_code, 200, resp.data)
        issue.refresh_from_db()
        receipt.refresh_from_db()
        self.assertEqual(issue.status, 'CANCELLED')
        self.assertEqual(receipt.status, 'CANCELLED')
        record = StockRecord.objects.get(item=self.item, batch=self.batch, location=self.store)
        self.assertEqual(record.in_transit_quantity, 0)
