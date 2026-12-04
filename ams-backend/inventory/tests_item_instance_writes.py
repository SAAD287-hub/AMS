"""Regression tests for audit finding H-5: item instances freely writable.

The item-instance endpoint was a plain ModelViewSet. A user with `edit_items`
could PATCH any `status`, `current_location`, `item` or `qr_code` without
touching stock records, allocations or movement history (e.g. silently end an
allocation and move the asset to another department). POST created phantom
instances, and DELETE cascaded away the asset's movement history.

The app only ever PATCHes `serial_number` on an instance; status and location
change through stock entries. These tests pin that the other fields are no
longer client-writable, generic create is gone, and an instance with any
history cannot be deleted through the API.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    ItemInstance,
    Location,
    LocationType,
    StockEntry,
    StockEntryItem,
    TrackingType,
)
from inventory.models.history_model import MovementAction, MovementHistory
from inventory.models.instance_model import InstanceStatus

URL = '/api/inventory/item-instances/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class ItemInstanceWriteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(
            name='Inst Root', location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        cls.dept = Location.objects.create(
            name='Inst Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='Inst Store', location_type=LocationType.STORE, parent_location=cls.dept,
            is_store=True, is_main_store=True,
        )
        cls.room = Location.objects.create(
            name='Inst Room', location_type=LocationType.ROOM, parent_location=cls.store, is_store=False,
        )
        cls.other_dept = Location.objects.create(
            name='Inst Other Dept', location_type=LocationType.DEPARTMENT, parent_location=root,
            is_standalone=True,
        )
        parent = Category.objects.create(name='Inst Assets', category_type=CategoryType.FIXED_ASSET)
        sub = Category.objects.create(
            name='Inst Laptops', parent_category=parent,
            category_type=CategoryType.FIXED_ASSET, tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.item = Item.objects.create(name='Inst Laptop', category=sub, acct_unit='unit')
        cls.other_item = Item.objects.create(name='Inst Projector', category=sub, acct_unit='unit')

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='inst-manager', password='pw')
        self.user.profile.assigned_locations.add(self.store)
        self.user.user_permissions.add(
            _perm('view_items'), _perm('create_items'), _perm('edit_items'), _perm('delete_items'),
        )
        self.client.force_authenticate(self.user)

    def _instance(self, status=InstanceStatus.AVAILABLE, location=None, serial=None):
        return ItemInstance.objects.create(
            item=self.item, serial_number=serial, current_location=location or self.store,
            authority_store=self.store, status=status, created_by=self.user,
        )

    # ---- the exploit ---------------------------------------------------------

    def test_status_location_and_item_cannot_be_patched(self):
        instance = self._instance(status=InstanceStatus.ALLOCATED, location=self.room)
        original_qr = instance.qr_code

        resp = self.client.patch(f'{URL}{instance.id}/', {
            'status': 'AVAILABLE', 'current_location': self.other_dept.id, 'item': self.other_item.id,
            'qr_code': 'FORGED-QR', 'is_active': False,
        }, format='json')

        self.assertIn(resp.status_code, (200, 400))
        instance.refresh_from_db()
        self.assertEqual(instance.status, InstanceStatus.ALLOCATED)
        self.assertEqual(instance.current_location_id, self.room.id)
        self.assertEqual(instance.item_id, self.item.id)
        self.assertEqual(instance.qr_code, original_qr)
        self.assertTrue(instance.is_active)

    def test_generic_create_is_not_available(self):
        before = ItemInstance.objects.count()

        resp = self.client.post(URL, {
            'item': self.item.id, 'current_location': self.store.id, 'status': 'AVAILABLE',
        }, format='json')

        self.assertEqual(resp.status_code, 405)
        self.assertEqual(ItemInstance.objects.count(), before)

    def test_instance_with_movement_history_cannot_be_deleted(self):
        instance = self._instance()
        MovementHistory.objects.create(
            item=self.item, instance=instance, action=MovementAction.RECEIVE, to_location=self.store,
        )

        resp = self.client.delete(f'{URL}{instance.id}/')

        self.assertEqual(resp.status_code, 400)
        self.assertTrue(ItemInstance.objects.filter(pk=instance.pk).exists())
        self.assertEqual(MovementHistory.objects.filter(instance=instance).count(), 1)

    def test_instance_on_a_stock_entry_cannot_be_deleted(self):
        instance = self._instance()
        entry = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='DRAFT')
        line = StockEntryItem.objects.create(stock_entry=entry, item=self.item, quantity=1)
        line.instances.add(instance)

        resp = self.client.delete(f'{URL}{instance.id}/')

        self.assertEqual(resp.status_code, 400)
        self.assertTrue(ItemInstance.objects.filter(pk=instance.pk).exists())
        self.assertTrue(line.instances.filter(pk=instance.pk).exists())

    # ---- what must keep working ---------------------------------------------

    def test_serial_number_can_still_be_edited(self):
        instance = self._instance()

        resp = self.client.patch(f'{URL}{instance.id}/', {'serial_number': 'SN-INST-001'}, format='json')

        self.assertEqual(resp.status_code, 200, resp.data)
        instance.refresh_from_db()
        self.assertEqual(instance.serial_number, 'SN-INST-001')

    def test_serial_number_can_be_cleared(self):
        instance = self._instance(serial='SN-INST-OLD')

        resp = self.client.patch(f'{URL}{instance.id}/', {'serial_number': None}, format='json')

        self.assertEqual(resp.status_code, 200, resp.data)
        instance.refresh_from_db()
        self.assertIsNone(instance.serial_number)

    def test_instance_without_any_history_can_still_be_deleted(self):
        instance = self._instance()

        resp = self.client.delete(f'{URL}{instance.id}/')

        self.assertEqual(resp.status_code, 204)
        self.assertFalse(ItemInstance.objects.filter(pk=instance.pk).exists())

    def test_read_shape_is_unchanged(self):
        instance = self._instance()

        resp = self.client.get(f'{URL}{instance.id}/')

        self.assertEqual(resp.status_code, 200)
        for field in ('id', 'item', 'serial_number', 'qr_code', 'qr_code_image', 'current_location',
                      'authority_store', 'status', 'is_active', 'stock_entry_ids', 'depreciation_summary'):
            self.assertIn(field, resp.data)
