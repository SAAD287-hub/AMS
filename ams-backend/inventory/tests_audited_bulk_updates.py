"""Regression tests for audit finding M-13: bulk updates bypassed the audit trail.

Stock workflows move item instances with ``QuerySet.update()``, which skips
model signals, so issuing a laptop to a person, receiving it into another
store or returning it to stock changed its status and location with no
AuditChange row. ``audit.signals.audited_update`` keeps the single UPDATE and
records one change per row.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from audit.models import AuditChange
from audit.signals import audited_update
from inventory.models import (
    Category,
    CategoryType,
    Item,
    ItemInstance,
    Location,
    LocationType,
    Person,
    StockRecord,
    TrackingType,
)
from inventory.models.allocation_model import StockAllocation

ALLOCATIONS = '/api/inventory/stock-allocations/'
ENTRIES = '/api/inventory/stock-entries/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


def _status_changes(instance):
    """(before, after) of every audited status change of ``instance``."""
    pairs = []
    for change in AuditChange.objects.filter(
        model='inventory.iteminstance', object_id=str(instance.pk), operation='update',
    ).order_by('id'):
        for entry in change.fields:
            if entry['field'] == 'status':
                pairs.append((entry['before'], entry['after']))
    return pairs


class AuditedBulkUpdateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(name='M13 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.root = root
        cls.dept = Location.objects.create(
            name='M13 Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='M13 Store', location_type=LocationType.STORE, parent_location=cls.dept,
            is_store=True, is_main_store=True,
        )
        cls.person = Person.objects.create(name='M13 Person')
        cls.person.standalone_locations.add(cls.dept)
        parent = Category.objects.create(name='M13 Assets', category_type=CategoryType.FIXED_ASSET)
        category = Category.objects.create(
            name='M13 Laptops', parent_category=parent, tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.laptop = Item.objects.create(name='M13 Laptop', category=category, acct_unit='unit')

    def setUp(self):
        self.client = APIClient()
        self.units = [
            ItemInstance.objects.create(
                item=self.laptop, current_location=self.store, authority_store=self.store, status='AVAILABLE',
            )
            for _ in range(2)
        ]
        StockRecord.objects.create(item=self.laptop, batch=None, location=self.store, quantity=2)
        self.keeper = User.objects.create_user(username='m13-keeper', password='pw')
        self.keeper.profile.assigned_locations.add(self.root, self.store)
        self.keeper.user_permissions.add(*[
            _perm(codename) for codename in ('view_stock_entries', 'create_stock_entries', 'edit_stock_entries')
        ])
        self.client.force_authenticate(self.keeper)
        AuditChange.objects.all().delete()

    def _issue_units_to_person(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(ENTRIES, {
                'entry_type': 'ISSUE', 'from_location': self.store.id, 'to_location': None,
                'issued_to': self.person.id, 'status': 'DRAFT', 'purpose': 'M13', 'remarks': '',
                'items': [{
                    'item': self.laptop.id, 'batch': None, 'quantity': 2,
                    'instances': [unit.id for unit in self.units], 'stock_register': None, 'page_number': None,
                    'ack_stock_register': None, 'ack_page_number': None,
                }],
            }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        return StockAllocation.objects.get(stock_entry_id=resp.data['id'])

    # ---- the original gap: workflow moves left no audit row ------------------------

    def test_issuing_units_to_a_person_audits_their_status_change(self):
        self._issue_units_to_person()

        for unit in self.units:
            unit.refresh_from_db()
            self.assertEqual(unit.status, 'ALLOCATED')
            self.assertIn(('AVAILABLE', 'ALLOCATED'), _status_changes(unit))

    def test_returning_units_to_stock_audits_their_status_change(self):
        allocation = self._issue_units_to_person()
        AuditChange.objects.all().delete()

        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(f'{ALLOCATIONS}{allocation.id}/return_to_stock/')

        self.assertEqual(resp.status_code, 200, resp.data)
        for unit in self.units:
            unit.refresh_from_db()
            self.assertEqual(unit.status, 'AVAILABLE')
            self.assertIn(('ALLOCATED', 'AVAILABLE'), _status_changes(unit))

    # ---- the helper itself -----------------------------------------------------------

    def test_helper_records_one_change_per_changed_row_and_returns_the_count(self):
        self.units[1].status = 'IN_TRANSIT'
        self.units[1].save()
        AuditChange.objects.all().delete()

        with self.captureOnCommitCallbacks(execute=True):
            count = audited_update(ItemInstance.objects.filter(item=self.laptop), status='IN_TRANSIT')

        self.assertEqual(count, 2)
        # Only the row whose value actually changed is recorded.
        self.assertEqual(_status_changes(self.units[0]), [('AVAILABLE', 'IN_TRANSIT')])
        self.assertEqual(_status_changes(self.units[1]), [])

    def test_helper_shows_foreign_keys_by_name(self):
        with self.captureOnCommitCallbacks(execute=True):
            audited_update(ItemInstance.objects.filter(pk=self.units[0].pk), current_location=self.dept)

        change = AuditChange.objects.get(model='inventory.iteminstance', object_id=str(self.units[0].pk))
        entry = next(entry for entry in change.fields if entry['field'] == 'current_location')
        self.assertIn('M13 Store', str(entry['before']))
        self.assertIn('M13 Dept', str(entry['after']))

    def test_helper_writes_nothing_when_the_audit_log_is_off(self):
        with override_settings(AUDIT_LOG_ENABLED=False), self.captureOnCommitCallbacks(execute=True):
            count = audited_update(ItemInstance.objects.filter(item=self.laptop), status='IN_TRANSIT')

        self.assertEqual(count, 2)
        self.assertFalse(AuditChange.objects.exists())
