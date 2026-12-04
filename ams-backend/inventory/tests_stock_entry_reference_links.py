"""Regression tests for audit finding C-2: client-controlled stock-entry links.

`reference_entry` / `reference_purpose` used to be writable on the public
stock-entry serializer with an unscoped queryset. Because a vendor RECEIPT is
created already COMPLETED, its post_save "bridge" then marked whatever entry
`reference_entry` pointed at (any department, any state) as COMPLETED and
re-posted its stock. These tests pin that:

* only REPLACEMENT links can be set by a client, and only to an entry inside
  the caller's own stock-entry scope;
* system links (AUTO_RECEIPT, REJECTION_RETURN, REVERSAL, ADDITIONAL_MOVEMENT)
  cannot be forged;
* the bridge only completes the parent ISSUE of an AUTO_RECEIPT, so even a
  legitimate replacement receipt never revives the cancelled entry it replaces;
* the normal transfer -> acknowledge -> parent completed flow still works.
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
    StockEntry,
    StockEntryItem,
    StockRecord,
    StockRegister,
    TrackingType,
    Vendor,
)


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class StockEntryReferenceLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Ref Root', location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        # Department A (the attacker's)
        cls.dept_a = Location.objects.create(
            name='Ref Dept A', location_type=LocationType.DEPARTMENT,
            parent_location=cls.root, is_standalone=True,
        )
        cls.store_a = Location.objects.create(
            name='Ref Store A', location_type=LocationType.STORE,
            parent_location=cls.dept_a, is_store=True, is_main_store=True,
        )
        cls.child_store_a = Location.objects.create(
            name='Ref Lab Store A', location_type=LocationType.STORE,
            parent_location=cls.store_a, is_store=True,
        )
        # Department B (the victim)
        cls.dept_b = Location.objects.create(
            name='Ref Dept B', location_type=LocationType.DEPARTMENT,
            parent_location=cls.root, is_standalone=True,
        )
        cls.store_b = Location.objects.create(
            name='Ref Store B', location_type=LocationType.STORE,
            parent_location=cls.dept_b, is_store=True, is_main_store=True,
        )
        cls.child_store_b = Location.objects.create(
            name='Ref Lab Store B', location_type=LocationType.STORE,
            parent_location=cls.store_b, is_store=True,
        )
        parent = Category.objects.create(name='Ref Consumables', category_type=CategoryType.CONSUMABLE)
        sub = Category.objects.create(
            name='Ref Paper', parent_category=parent,
            category_type=CategoryType.CONSUMABLE, tracking_type=TrackingType.QUANTITY,
        )
        cls.item = Item.objects.create(name='Ref A4 Ream', category=sub, acct_unit='ream')
        cls.vendor = Vendor.objects.create(name='Ref Supplies Ltd')
        StockRecord.objects.create(item=cls.item, location=cls.store_a, quantity=50)
        StockRecord.objects.create(item=cls.item, location=cls.store_b, quantity=50)

    def setUp(self):
        self.client = APIClient()
        self.user_a = self._store_user('ref-store-a', self.store_a)
        self.user_b = self._store_user('ref-store-b', self.store_b)

    # ---- helpers -------------------------------------------------------------

    def _store_user(self, username, store):
        user = User.objects.create_user(username=username, password='pw')
        user.profile.assigned_locations.add(store)
        user.user_permissions.add(
            _perm('view_stock_entries'), _perm('create_stock_entries'),
            _perm('acknowledge_stockentry'), _perm('view_scoped_distribution'),
        )
        return user

    def _line(self, quantity):
        return [{
            'item': self.item.id, 'batch': None, 'quantity': quantity, 'instances': [],
            'stock_register': None, 'page_number': None,
        }]

    def _issue(self, user, source, destination, quantity=5):
        self.client.force_authenticate(user)
        resp = self.client.post('/api/inventory/stock-entries/', {
            'entry_type': 'ISSUE', 'from_location': source.id, 'to_location': destination.id,
            'purpose': 'transfer', 'remarks': '', 'items': self._line(quantity),
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        issue = StockEntry.objects.get(pk=resp.data['id'])
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')
        return issue, receipt

    def _vendor_receipt_payload(self, store, **extra):
        payload = {
            'entry_type': 'RECEIPT', 'to_location': store.id, 'vendor': self.vendor.id,
            'purpose': 'vendor delivery', 'remarks': '', 'items': self._line(1),
        }
        payload.update(extra)
        return payload

    def _qty(self, location):
        record = StockRecord.objects.filter(item=self.item, location=location, batch=None).first()
        return (record.quantity, record.in_transit_quantity) if record else (0, 0)

    # ---- the exploit ---------------------------------------------------------

    def test_receipt_cannot_force_complete_another_departments_pending_receipt(self):
        _, victim_receipt = self._issue(self.user_b, self.store_b, self.child_store_b)
        self.assertEqual(victim_receipt.status, 'PENDING_ACK')
        before_child_b = self._qty(self.child_store_b)

        self.client.force_authenticate(self.user_a)
        resp = self.client.post('/api/inventory/stock-entries/', self._vendor_receipt_payload(
            self.store_a, reference_entry=victim_receipt.id,
        ), format='json')

        self.assertEqual(resp.status_code, 400, resp.data)
        victim_receipt.refresh_from_db()
        self.assertEqual(victim_receipt.status, 'PENDING_ACK')
        self.assertEqual(self._qty(self.child_store_b), before_child_b)

    def test_receipt_cannot_revive_another_departments_cancelled_issue(self):
        victim = StockEntry.objects.create(
            entry_type='ISSUE', from_location=self.store_b, to_location=self.child_store_b,
            status='CANCELLED', cancellation_reason='entered twice',
        )
        self.client.force_authenticate(self.user_a)
        for extra in ({'reference_entry': victim.id},
                      {'reference_entry': victim.id, 'reference_purpose': 'REPLACEMENT'}):
            with self.subTest(extra=extra):
                resp = self.client.post(
                    '/api/inventory/stock-entries/', self._vendor_receipt_payload(self.store_a, **extra),
                    format='json',
                )
                self.assertEqual(resp.status_code, 400, resp.data)
                self.assertIn('reference_entry', resp.data)
        victim.refresh_from_db()
        self.assertEqual(victim.status, 'CANCELLED')

    def test_system_link_purposes_cannot_be_forged(self):
        own_issue, _ = self._issue(self.user_a, self.store_a, self.child_store_a)
        self.client.force_authenticate(self.user_a)
        for purpose in ('AUTO_RECEIPT', 'REJECTION_RETURN', 'REVERSAL', 'ADDITIONAL_MOVEMENT'):
            with self.subTest(purpose=purpose):
                resp = self.client.post('/api/inventory/stock-entries/', self._vendor_receipt_payload(
                    self.store_a, reference_entry=own_issue.id, reference_purpose=purpose,
                ), format='json')
                self.assertEqual(resp.status_code, 400, resp.data)
                self.assertIn('reference_purpose', resp.data)
        own_issue.refresh_from_db()
        self.assertEqual(own_issue.status, 'PENDING_ACK')

    def test_forged_auto_receipt_purpose_does_not_expose_other_departments_issue(self):
        victim_issue, _ = self._issue(self.user_b, self.store_b, self.child_store_b)
        self.client.force_authenticate(self.user_a)
        self.client.post('/api/inventory/stock-entries/', self._vendor_receipt_payload(
            self.store_a, reference_entry=victim_issue.id, reference_purpose='AUTO_RECEIPT',
        ), format='json')
        self.assertEqual(self.client.get(f'/api/inventory/stock-entries/{victim_issue.id}/').status_code, 404)

    def test_bridge_ignores_non_auto_receipt_links(self):
        """Defence in depth: even an ORM-created completed RECEIPT linked to a
        cancelled entry must not revive it."""
        cancelled = StockEntry.objects.create(
            entry_type='ISSUE', from_location=self.store_b, to_location=self.child_store_b,
            status='CANCELLED', cancellation_reason='x',
        )
        for purpose in (None, 'REPLACEMENT', 'REVERSAL', 'ADDITIONAL_MOVEMENT'):
            with self.subTest(purpose=purpose):
                StockEntry.objects.create(
                    entry_type='RECEIPT', to_location=self.store_a, vendor=self.vendor,
                    status='COMPLETED', reference_entry=cancelled, reference_purpose=purpose,
                )
                cancelled.refresh_from_db()
                self.assertEqual(cancelled.status, 'CANCELLED')

    # ---- legitimate flows that must keep working ----------------------------

    def test_replacement_of_own_cancelled_vendor_receipt_does_not_revive_it(self):
        self.client.force_authenticate(self.user_a)
        start_qty, _ = self._qty(self.store_a)
        original = self.client.post(
            '/api/inventory/stock-entries/', self._vendor_receipt_payload(self.store_a), format='json',
        )
        self.assertEqual(original.status_code, 201, original.data)
        original_entry = StockEntry.objects.get(pk=original.data['id'])
        self.assertEqual(self._qty(self.store_a)[0], start_qty + 1)
        # Cancel through the model state the cancel action produces.
        original_entry.status = 'CANCELLED'
        original_entry.cancellation_reason = 'wrong quantity'
        original_entry.save()
        self.assertEqual(self._qty(self.store_a)[0], start_qty)

        replacement = self.client.post('/api/inventory/stock-entries/', self._vendor_receipt_payload(
            self.store_a, reference_entry=original_entry.id, reference_purpose='REPLACEMENT',
        ), format='json')

        self.assertEqual(replacement.status_code, 201, replacement.data)
        original_entry.refresh_from_db()
        self.assertEqual(original_entry.status, 'CANCELLED')
        self.assertEqual(self._qty(self.store_a)[0], start_qty + 1)

    def test_replacement_of_own_cancelled_issue_still_allowed(self):
        cancelled = StockEntry.objects.create(
            entry_type='ISSUE', from_location=self.store_a, to_location=self.child_store_a,
            status='CANCELLED', cancellation_reason='wrong destination',
        )
        self.client.force_authenticate(self.user_a)
        resp = self.client.post('/api/inventory/stock-entries/', {
            'entry_type': 'ISSUE', 'from_location': self.store_a.id, 'to_location': self.child_store_a.id,
            'purpose': 'replacement', 'remarks': '', 'items': self._line(2),
            'reference_entry': cancelled.id, 'reference_purpose': 'REPLACEMENT',
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        created = StockEntry.objects.get(pk=resp.data['id'])
        self.assertEqual(created.reference_entry_id, cancelled.id)
        self.assertEqual(created.reference_purpose, 'REPLACEMENT')

    def test_plain_vendor_receipt_without_links_still_works(self):
        self.client.force_authenticate(self.user_a)
        resp = self.client.post(
            '/api/inventory/stock-entries/', self._vendor_receipt_payload(self.store_a), format='json',
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(StockEntry.objects.get(pk=resp.data['id']).status, 'COMPLETED')

    def test_acknowledging_auto_receipt_still_completes_parent_issue(self):
        issue, receipt = self._issue(self.user_a, self.store_a, self.child_store_a, quantity=3)
        register = StockRegister.objects.create(register_number='REF-ACK-1', store=self.child_store_a)
        line = receipt.items.get()
        self.client.force_authenticate(self.user_a)
        resp = self.client.post(f'/api/inventory/stock-entries/{receipt.id}/acknowledge/', {'items': [{
            'id': line.id, 'quantity': line.quantity, 'instances': [],
            'ack_stock_register': register.id, 'ack_page_number': 1,
        }]}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        issue.refresh_from_db()
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, 'COMPLETED')
        self.assertEqual(issue.status, 'COMPLETED')
