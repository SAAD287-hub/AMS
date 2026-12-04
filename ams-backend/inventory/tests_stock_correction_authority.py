"""Regression tests for audit finding H-4: corrections bypass source approval
and can create stock.

Three defects:

1. The stock-entry queryset lets the receiving store see the source ISSUE of
   its own auto-receipt. Posting ``request-correction`` on that ISSUE id (not
   the receipt id) skipped the receipt projection and auto-applied the
   correction, so the receiver moved stock out of the source store with no
   approval from the source side.
2. An upward correction on a quantity-tracked item was never checked against
   stock at the source. ``StockRecord.update_balance`` clamps at zero, so the
   generated issue delivered the full quantity to the destination while the
   source only lost what it had: stock created out of nothing.
3. An auto-applied correction recorded the requester as its approver.

These tests pin that only the owning side auto-applies, that increases are
limited to available source stock (at request time and again at apply time),
and that the approver field only ever names a real approver.
"""
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    ItemBatch,
    Location,
    LocationType,
    Person,
    StockEntry,
    StockRecord,
    StockRegister,
    TrackingType,
)
from inventory.models.correction_model import StockCorrectionRequest

ENTRIES = '/api/inventory/stock-entries/'
CORRECTIONS = '/api/inventory/stock-corrections/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class StockCorrectionAuthorityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(
            name='Corr Root', location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        cls.root = root
        cls.dept = Location.objects.create(
            name='Corr Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='Corr Main Store', location_type=LocationType.STORE, parent_location=cls.dept,
            is_store=True, is_main_store=True,
        )
        cls.child_store = Location.objects.create(
            name='Corr Lab Store', location_type=LocationType.STORE, parent_location=cls.store, is_store=True,
        )
        cls.person = Person.objects.create(name='Corr Person', department='Corr Dept')
        cls.person.standalone_locations.add(cls.dept)
        parent = Category.objects.create(name='Corr Hardware', category_type=CategoryType.FIXED_ASSET)
        sub = Category.objects.create(
            name='Corr Mice', parent_category=parent,
            category_type=CategoryType.FIXED_ASSET, tracking_type=TrackingType.QUANTITY,
        )
        cls.item = Item.objects.create(name='Corr Mouse', category=sub, acct_unit='unit')
        cls.batch = ItemBatch.objects.create(item=cls.item, batch_number='CORR-B1')

    def setUp(self):
        self.client = APIClient()
        StockRecord.objects.create(item=self.item, batch=self.batch, location=self.store, quantity=10)
        # The source store's manager: assigned to the main store, so their
        # scope covers the whole unit including the lab store.
        self.sender = User.objects.create_user(username='corr-sender', password='pw')
        self.sender.profile.assigned_locations.add(self.root, self.store)
        self.sender.user_permissions.add(
            _perm('view_scoped_distribution'), _perm('view_stock_entries'), _perm('create_stock_entries'),
            _perm('edit_stock_entries'), _perm('acknowledge_stockentry'), _perm('approve_stock_corrections'),
        )
        # The receiving store's manager: assigned to the lab store only.
        self.receiver = User.objects.create_user(username='corr-receiver', password='pw')
        self.receiver.profile.assigned_locations.add(self.child_store)
        self.receiver.user_permissions.add(
            _perm('view_stock_entries'), _perm('edit_stock_entries'), _perm('approve_stock_corrections'),
        )

    # ---- helpers -------------------------------------------------------------

    def _source_stock(self):
        return StockRecord.objects.get(item=self.item, batch=self.batch, location=self.store)

    def _line(self, quantity):
        return {
            'item': self.item.id, 'batch': self.batch.id, 'quantity': quantity, 'instances': [],
            'stock_register': None, 'page_number': None, 'ack_stock_register': None, 'ack_page_number': None,
        }

    def _completed_transfer(self, quantity=4):
        self.client.force_authenticate(self.sender)
        resp = self.client.post(ENTRIES, {
            'entry_type': 'ISSUE', 'from_location': self.store.id, 'to_location': self.child_store.id,
            'status': 'DRAFT', 'purpose': 'Corr transfer', 'remarks': '', 'items': [self._line(quantity)],
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        issue = StockEntry.objects.get(id=resp.data['id'])
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')
        receipt_item = receipt.items.get()
        register = StockRegister.objects.create(register_number=f'CORR-ACK-{issue.id}', store=self.child_store)
        ack = self.client.post(f'{ENTRIES}{receipt.id}/acknowledge/', {'items': [{
            'id': receipt_item.id, 'quantity': quantity, 'instances': [],
            'ack_stock_register': register.id, 'ack_page_number': 1,
        }]}, format='json')
        self.assertEqual(ack.status_code, 200, ack.data)
        issue.refresh_from_db()
        self.assertEqual(issue.status, 'COMPLETED')
        return issue

    def _person_allocation(self, quantity=2):
        self.client.force_authenticate(self.sender)
        resp = self.client.post(ENTRIES, {
            'entry_type': 'ISSUE', 'from_location': self.store.id, 'to_location': None,
            'issued_to': self.person.id, 'status': 'DRAFT', 'purpose': 'Corr allocation', 'remarks': '',
            'items': [self._line(quantity)],
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        issue = StockEntry.objects.get(id=resp.data['id'])
        self.assertEqual(issue.status, 'COMPLETED')
        return issue

    def _request(self, user, entry, corrected_quantity):
        self.client.force_authenticate(user)
        return self.client.post(f'{ENTRIES}{entry.id}/request-correction/', {
            'reason': 'Recorded quantity was wrong.',
            'lines': [{'id': entry.items.get().id, 'corrected_quantity': corrected_quantity, 'instances': []}],
        }, format='json')

    def _generated(self, issue):
        return StockEntry.objects.filter(reference_entry=issue, reference_purpose='ADDITIONAL_MOVEMENT')

    # ---- 1. receiver cannot auto-apply on the source issue -------------------

    def test_receiver_correction_on_source_issue_id_waits_for_source_approval(self):
        issue = self._completed_transfer(quantity=4)
        before = self._source_stock().available_quantity

        resp = self._request(self.receiver, issue, 6)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'REQUESTED')
        self.assertFalse(self._generated(issue).exists())
        self.assertEqual(self._source_stock().available_quantity, before)

    def test_source_side_can_then_approve_and_apply_the_receiver_request(self):
        issue = self._completed_transfer(quantity=4)
        correction_id = self._request(self.receiver, issue, 6).data['id']

        self.client.force_authenticate(self.sender)
        self.assertEqual(self.client.post(f'{CORRECTIONS}{correction_id}/approve/').status_code, 200)
        applied = self.client.post(f'{CORRECTIONS}{correction_id}/apply/')

        self.assertEqual(applied.status_code, 200, applied.data)
        self.assertEqual(applied.data['status'], 'APPLIED')
        self.assertEqual(applied.data['approved_by'], self.sender.id)
        self.assertEqual(self._generated(issue).get().items.get().quantity, 2)

    def test_receiver_correction_through_its_receipt_still_waits_for_approval(self):
        issue = self._completed_transfer(quantity=4)
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')

        resp = self._request(self.receiver, receipt, 6)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'REQUESTED')
        self.assertEqual(resp.data['original_entry'], issue.id)
        self.assertFalse(self._generated(issue).exists())

    # ---- 2. increases are limited to available source stock -----------------

    def test_transfer_increase_beyond_source_stock_is_blocked(self):
        issue = self._completed_transfer(quantity=4)
        available = self._source_stock().available_quantity
        self.assertEqual(available, 6)

        resp = self._request(self.sender, issue, 4 + available + 10)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'BLOCKED')
        self.assertFalse(self._generated(issue).exists())
        self.assertEqual(self._source_stock().available_quantity, available)
        self.assertFalse(StockRecord.objects.filter(
            item=self.item, batch=self.batch, location=self.child_store, quantity__gt=4,
        ).exists())

    def test_allocation_increase_beyond_source_stock_is_blocked(self):
        issue = self._person_allocation(quantity=2)
        available = self._source_stock().available_quantity
        self.assertEqual(available, 8)

        resp = self._request(self.sender, issue, 2 + available + 5)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'BLOCKED')
        self.assertFalse(self._generated(issue).exists())
        self.assertEqual(self._source_stock().available_quantity, available)

    def test_stock_that_drains_before_apply_blocks_the_apply(self):
        issue = self._completed_transfer(quantity=4)
        correction_id = self._request(self.receiver, issue, 7).data['id']
        record = self._source_stock()
        record.quantity = record.in_transit_quantity + record.allocated_quantity + 1
        record.save()

        self.client.force_authenticate(self.sender)
        self.assertEqual(self.client.post(f'{CORRECTIONS}{correction_id}/approve/').status_code, 200)
        applied = self.client.post(f'{CORRECTIONS}{correction_id}/apply/')

        self.assertEqual(applied.status_code, 400, applied.data)
        self.assertEqual(StockCorrectionRequest.objects.get(id=correction_id).status, 'APPROVED')
        self.assertFalse(self._generated(issue).exists())
        self.assertEqual(self._source_stock().available_quantity, 1)

    # ---- 3. requester is not recorded as approver ----------------------------

    def test_auto_applied_correction_does_not_name_the_requester_as_approver(self):
        issue = self._completed_transfer(quantity=4)

        resp = self._request(self.sender, issue, 6)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'APPLIED')
        self.assertIsNone(resp.data['approved_by'])
        self.assertIsNone(resp.data['approved_at'])
        self.assertIsNotNone(resp.data['applied_at'])

    # ---- audit M-4: self-approval and the group-name bypass ------------------

    def _central_store_manager(self, *perms):
        user = User.objects.create_user(username=f'corr-csm-{User.objects.count()}', password='pw')
        user.groups.add(Group.objects.get_or_create(name='Central Store Manager')[0])
        user.user_permissions.add(*[_perm(codename) for codename in perms])
        return user

    def test_requester_cannot_approve_their_own_correction(self):
        issue = self._completed_transfer(quantity=4)
        requested = self._request(self.receiver, issue, 2)
        self.assertEqual(requested.data['status'], 'REQUESTED', requested.data)

        self.client.force_authenticate(self.receiver)
        resp = self.client.post(f"{CORRECTIONS}{requested.data['id']}/approve/")

        self.assertEqual(resp.status_code, 403, resp.data)
        correction = StockCorrectionRequest.objects.get(pk=requested.data['id'])
        self.assertEqual(correction.status, 'REQUESTED')
        self.assertIsNone(correction.approved_by_id)

    def test_another_approver_in_scope_can_still_approve(self):
        issue = self._completed_transfer(quantity=4)
        correction_id = self._request(self.receiver, issue, 2).data['id']

        self.client.force_authenticate(self.sender)
        resp = self.client.post(f'{CORRECTIONS}{correction_id}/approve/')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['approved_by'], self.sender.id)

    def test_central_store_manager_group_alone_cannot_approve(self):
        issue = self._completed_transfer(quantity=4)
        correction_id = self._request(self.receiver, issue, 6).data['id']
        manager = self._central_store_manager('view_stock_entries')

        self.client.force_authenticate(manager)
        resp = self.client.post(f'{CORRECTIONS}{correction_id}/approve/')

        self.assertEqual(resp.status_code, 403, resp.data)
        self.assertEqual(StockCorrectionRequest.objects.get(pk=correction_id).status, 'REQUESTED')

    def test_central_store_manager_on_the_receiving_side_does_not_auto_apply(self):
        issue = self._completed_transfer(quantity=4)
        manager = self._central_store_manager('view_stock_entries', 'edit_stock_entries')
        manager.profile.assigned_locations.add(self.child_store)

        resp = self._request(manager, issue, 6)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'REQUESTED')
        self.assertFalse(self._generated(issue).exists())

    # ---- what must keep working ---------------------------------------------

    def test_source_side_increase_within_stock_still_auto_applies(self):
        issue = self._completed_transfer(quantity=4)

        resp = self._request(self.sender, issue, 6)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'APPLIED')
        self.assertEqual(self._generated(issue).get().items.get().quantity, 2)
        self.assertEqual(self._source_stock().available_quantity, 4)

    def test_allocation_increase_within_stock_still_auto_applies(self):
        issue = self._person_allocation(quantity=2)

        resp = self._request(self.sender, issue, 3)

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'APPLIED')
        self.assertEqual(self._generated(issue).get().items.get().quantity, 1)
