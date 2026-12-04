"""Regression tests for audit finding M-10: StockAllocation API.

* The viewset was a full ModelViewSet, so anyone holding the Django model
  permissions could create allocations or rewrite ``status`` / ``quantity``
  directly, skipping stock entries and stock records.
* ``StrictDjangoModelPermissions`` let a detail POST through on ``add`` OR
  ``change``, so an add-only user could run ``return_to_stock``.
* ``return_to_stock`` wrote no movement history, and on a partial allocation
  it marked every instance of the entry line AVAILABLE.

No manifest role holds these model permissions today (only the read
dependency), so this was latent; the tests grant them directly.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    ItemBatch,
    ItemInstance,
    Location,
    LocationType,
    Person,
    StockEntry,
    StockRecord,
    TrackingType,
)
from inventory.models.allocation_model import AllocationStatus, StockAllocation
from inventory.models.history_model import MovementAction, MovementHistory

ALLOCATIONS = '/api/inventory/stock-allocations/'
ENTRIES = '/api/inventory/stock-entries/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class StockAllocationApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(name='M10 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.root = root
        cls.dept = Location.objects.create(
            name='M10 Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='M10 Store', location_type=LocationType.STORE, parent_location=cls.dept,
            is_store=True, is_main_store=True,
        )
        cls.person = Person.objects.create(name='M10 Person')
        cls.person.standalone_locations.add(cls.dept)
        parent = Category.objects.create(name='M10 Assets', category_type=CategoryType.FIXED_ASSET)
        cls.qty_category = Category.objects.create(
            name='M10 Chairs', parent_category=parent, tracking_type=TrackingType.QUANTITY,
        )
        cls.ind_category = Category.objects.create(
            name='M10 Laptops', parent_category=parent, tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.chair = Item.objects.create(name='M10 Chair', category=cls.qty_category, acct_unit='unit')
        cls.laptop = Item.objects.create(name='M10 Laptop', category=cls.ind_category, acct_unit='unit')
        cls.batch = ItemBatch.objects.create(item=cls.chair, batch_number='M10-B1')

    def setUp(self):
        self.client = APIClient()
        StockRecord.objects.create(item=self.chair, batch=self.batch, location=self.store, quantity=10)
        self.keeper = self._user('m10-keeper', 'view_stock_entries', 'create_stock_entries', 'edit_stock_entries')

    def _user(self, username, *perms):
        user = User.objects.create_user(username=username, password='pw')
        user.profile.assigned_locations.add(self.root, self.store)
        user.user_permissions.add(*[_perm(codename) for codename in perms])
        return user

    def _issue_to_person(self, item, quantity, batch=None, instances=()):
        self.client.force_authenticate(self.keeper)
        resp = self.client.post(ENTRIES, {
            'entry_type': 'ISSUE', 'from_location': self.store.id, 'to_location': None,
            'issued_to': self.person.id, 'status': 'DRAFT', 'purpose': 'M10', 'remarks': '',
            'items': [{
                'item': item.id, 'batch': batch.id if batch else None, 'quantity': quantity,
                'instances': list(instances), 'stock_register': None, 'page_number': None,
                'ack_stock_register': None, 'ack_page_number': None,
            }],
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        return StockAllocation.objects.get(stock_entry_id=resp.data['id'])

    # ---- no raw writes --------------------------------------------------------------

    def test_model_permissions_no_longer_allow_raw_writes(self):
        allocation = self._issue_to_person(self.chair, 2, batch=self.batch)
        writer = self._user(
            'm10-writer', 'view_stockallocation', 'add_stockallocation',
            'change_stockallocation', 'delete_stockallocation',
        )
        self.client.force_authenticate(writer)

        created = self.client.post(ALLOCATIONS, {
            'item': self.chair.id, 'source_location': self.store.id, 'quantity': 5,
            'allocated_to_person': self.person.id, 'status': 'ALLOCATED',
        }, format='json')
        edited = self.client.patch(f'{ALLOCATIONS}{allocation.id}/', {'quantity': 99, 'status': 'RETURNED'}, format='json')
        deleted = self.client.delete(f'{ALLOCATIONS}{allocation.id}/')

        self.assertIn(created.status_code, {403, 405})
        self.assertIn(edited.status_code, {403, 405})
        self.assertIn(deleted.status_code, {403, 405})
        # Even a superuser finds no write route: the viewset is read-only.
        self.client.force_authenticate(User.objects.create_superuser(username='m10-admin', password='pw', email=''))
        self.assertEqual(self.client.patch(f'{ALLOCATIONS}{allocation.id}/', {'quantity': 99}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(f'{ALLOCATIONS}{allocation.id}/').status_code, 405)
        allocation.refresh_from_db()
        self.assertEqual((allocation.quantity, allocation.status), (2, AllocationStatus.ALLOCATED))

    def test_reading_allocations_still_works(self):
        self._issue_to_person(self.chair, 2, batch=self.batch)
        reader = self._user('m10-reader', 'view_stockallocation')
        self.client.force_authenticate(reader)

        resp = self.client.get(f'{ALLOCATIONS}?status=ALLOCATED')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['count'], 1)

    # ---- return_to_stock ---------------------------------------------------------------

    def test_add_only_user_cannot_return_to_stock(self):
        allocation = self._issue_to_person(self.chair, 2, batch=self.batch)
        adder = self._user('m10-adder', 'view_stockallocation', 'add_stockallocation')
        self.client.force_authenticate(adder)

        resp = self.client.post(f'{ALLOCATIONS}{allocation.id}/return_to_stock/')

        self.assertEqual(resp.status_code, 403)
        allocation.refresh_from_db()
        self.assertEqual(allocation.status, AllocationStatus.ALLOCATED)

    def test_return_to_stock_records_movement_history(self):
        allocation = self._issue_to_person(self.chair, 2, batch=self.batch)
        self.client.force_authenticate(self.keeper)

        resp = self.client.post(f'{ALLOCATIONS}{allocation.id}/return_to_stock/')

        self.assertEqual(resp.status_code, 200, resp.data)
        allocation.refresh_from_db()
        self.assertEqual(allocation.status, AllocationStatus.RETURNED)
        history = MovementHistory.objects.get(allocation=allocation, action=MovementAction.RETURN)
        self.assertEqual(history.quantity, 2)
        self.assertEqual(history.to_location, self.store)
        self.assertEqual(history.performed_by, self.keeper)

    def test_partial_individual_allocation_is_not_returned_wholesale(self):
        laptops = [
            ItemInstance.objects.create(item=self.laptop, current_location=self.store, authority_store=self.store, status='AVAILABLE')
            for _ in range(2)
        ]
        StockRecord.objects.create(item=self.laptop, batch=None, location=self.store, quantity=2)
        allocation = self._issue_to_person(self.laptop, 2, instances=[laptop.id for laptop in laptops])
        # A downward correction leaves the allocation smaller than its entry line.
        StockAllocation.objects.filter(pk=allocation.pk).update(quantity=1)
        self.client.force_authenticate(self.keeper)

        resp = self.client.post(f'{ALLOCATIONS}{allocation.id}/return_to_stock/')

        self.assertEqual(resp.status_code, 400, resp.data)
        for laptop in laptops:
            laptop.refresh_from_db()
            self.assertEqual(laptop.status, 'ALLOCATED')
        self.assertEqual(StockEntry.objects.filter(entry_type='RETURN').count(), 0)
