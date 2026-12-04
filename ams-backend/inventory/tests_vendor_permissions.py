"""Regression tests for audit finding H-8: vendor CRUD open to every user.

`VendorViewSet` only required authentication, so any logged-in user (even one
with no inventory permissions) could create, rename or delete suppliers.
Renaming a vendor changes the supplier shown on every historical receipt.
Deleting a vendor that receipts reference raised an unhandled ProtectedError
(HTTP 500).

Vendors sit under the Items module in the app (sidebar `module: "items"`), so
writes now need the matching items permission. Reading the vendor list stays
open to authenticated users because the stock-entry form loads it.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Location, LocationType, StockEntry, Vendor

URL = '/api/inventory/vendors/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class VendorPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.vendor = Vendor.objects.create(name='VP Original Supplier')

    def setUp(self):
        self.client = APIClient()
        self.plain = User.objects.create_user(username='vp-plain', password='pw')

    def _user_with(self, username, *codenames):
        user = User.objects.create_user(username=username, password='pw')
        user.user_permissions.add(*[_perm(c) for c in codenames])
        return user

    # ---- the exploit ---------------------------------------------------------

    def test_user_without_item_permissions_cannot_write_vendors(self):
        self.client.force_authenticate(self.plain)

        create = self.client.post(URL, {'name': 'VP Shell Company'}, format='json')
        rename = self.client.patch(f'{URL}{self.vendor.id}/', {'name': 'VP Renamed'}, format='json')
        replace = self.client.put(f'{URL}{self.vendor.id}/', {'name': 'VP Replaced'}, format='json')
        delete = self.client.delete(f'{URL}{self.vendor.id}/')

        self.assertEqual(
            [create.status_code, rename.status_code, replace.status_code, delete.status_code],
            [403, 403, 403, 403],
        )
        self.vendor.refresh_from_db()
        self.assertEqual(self.vendor.name, 'VP Original Supplier')
        self.assertFalse(Vendor.objects.filter(name='VP Shell Company').exists())

    def test_each_write_needs_its_own_permission(self):
        viewer = self._user_with('vp-viewer', 'view_items')
        self.client.force_authenticate(viewer)
        self.assertEqual(self.client.post(URL, {'name': 'VP Viewer Vendor'}, format='json').status_code, 403)

        creator = self._user_with('vp-creator', 'create_items')
        self.client.force_authenticate(creator)
        self.assertEqual(
            self.client.patch(f'{URL}{self.vendor.id}/', {'name': 'VP X'}, format='json').status_code, 403,
        )
        self.assertEqual(self.client.delete(f'{URL}{self.vendor.id}/').status_code, 403)

    def test_deleting_referenced_vendor_is_a_400_not_a_500(self):
        store = Location.objects.create(
            name='VP Store', location_type=LocationType.STORE, is_store=True,
        )
        StockEntry.objects.create(
            entry_type='RECEIPT', to_location=store, vendor=self.vendor, status='DRAFT',
        )
        admin = self._user_with('vp-deleter', 'delete_items')
        self.client.force_authenticate(admin)

        resp = self.client.delete(f'{URL}{self.vendor.id}/')

        self.assertEqual(resp.status_code, 400)
        self.assertTrue(Vendor.objects.filter(pk=self.vendor.pk).exists())

    def test_created_by_cannot_be_forged(self):
        other = User.objects.create_user(username='vp-other', password='pw')
        creator = self._user_with('vp-creator-2', 'create_items')
        self.client.force_authenticate(creator)

        resp = self.client.post(URL, {'name': 'VP Honest Vendor', 'created_by': other.id}, format='json')

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(Vendor.objects.get(pk=resp.data['id']).created_by_id, creator.id)

    # ---- what must keep working ---------------------------------------------

    def test_any_authenticated_user_can_still_list_and_read_vendors(self):
        self.client.force_authenticate(self.plain)

        listing = self.client.get(f'{URL}?page_size=500')
        detail = self.client.get(f'{URL}{self.vendor.id}/')

        self.assertEqual(listing.status_code, 200)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data['name'], 'VP Original Supplier')
        for field in ('id', 'name', 'code', 'contact_person', 'phone', 'email', 'address',
                      'tax_number', 'notes', 'is_active', 'created_at', 'updated_at',
                      'created_by', 'created_by_name'):
            self.assertIn(field, detail.data)

    def test_item_managers_can_create_edit_and_delete_unused_vendors(self):
        manager = self._user_with('vp-manager', 'create_items', 'edit_items', 'delete_items')
        self.client.force_authenticate(manager)

        created = self.client.post(URL, {'name': 'VP New Supplier', 'phone': '021-111'}, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        vendor_id = created.data['id']
        self.assertTrue(created.data['code'].startswith('VEND-'))

        edited = self.client.patch(f'{URL}{vendor_id}/', {'is_active': False}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertFalse(Vendor.objects.get(pk=vendor_id).is_active)

        deleted = self.client.delete(f'{URL}{vendor_id}/')
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(Vendor.objects.filter(pk=vendor_id).exists())

    def test_superuser_keeps_full_access(self):
        root = User.objects.create_superuser(username='vp-root', password='pw')
        self.client.force_authenticate(root)

        resp = self.client.patch(f'{URL}{self.vendor.id}/', {'notes': 'checked'}, format='json')

        self.assertEqual(resp.status_code, 200, resp.data)
