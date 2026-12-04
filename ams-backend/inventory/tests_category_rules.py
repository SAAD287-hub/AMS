"""Regression tests for audit finding M-7: model clean() rules not applied by the API.

``Category.clean()`` and ``Item.clean()`` hold the hierarchy rules, but DRF
never calls them, so the API accepted:

* a category as its own parent or under its own subcategory. The cycle made
  ``get_category_type()`` / ``get_depreciation_rate()`` recurse forever, so
  the category, item and depreciation endpoints returned 500.
* a third level, a top-level category with no type, a depreciation rate on
  a consumable, and a top-level category with subcategories moved under
  another one.
* a category tracking-type change while items still fall back to it.
* an item on a top-level category (items belong on subcategories).
"""
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Category, CategoryType, Item, TrackingType

CATEGORIES = '/api/inventory/categories/'
ITEMS = '/api/inventory/items/'


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class CategoryRuleTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='m7-editor', password='pw')
        self.user.user_permissions.add(
            _perm('view_categories'), _perm('create_categories'), _perm('edit_categories'),
            _perm('view_items'), _perm('create_items'), _perm('edit_items'),
        )
        self.client.force_authenticate(self.user)
        self.assets = Category.objects.create(name='M7 Assets', category_type=CategoryType.FIXED_ASSET)
        self.laptops = Category.objects.create(name='M7 Laptops', parent_category=self.assets)
        self.supplies = Category.objects.create(name='M7 Supplies', category_type=CategoryType.CONSUMABLE)

    def _as_admin(self):
        # Category create is superuser-only (CategoryPermission).
        self.client.force_authenticate(User.objects.create_superuser(username='m7-admin', password='pw', email=''))

    def _patch(self, category, data):
        return self.client.patch(f'{CATEGORIES}{category.id}/', data, format='json')

    # ---- cycles ---------------------------------------------------------------

    def test_category_cannot_be_its_own_parent(self):
        resp = self._patch(self.laptops, {'parent_category': self.laptops.id})

        self.assertEqual(resp.status_code, 400, getattr(resp, 'data', None))
        self.assertIn('parent_category', resp.data)
        self.laptops.refresh_from_db()
        self.assertEqual(self.laptops.parent_category_id, self.assets.id)

    def test_category_cannot_move_under_its_own_subcategory(self):
        resp = self._patch(self.assets, {'parent_category': self.laptops.id})

        self.assertEqual(resp.status_code, 400, getattr(resp, 'data', None))
        self.assets.refresh_from_db()
        self.assertIsNone(self.assets.parent_category_id)

    def test_endpoints_survive_a_cycle_already_in_the_data(self):
        # A cycle written before this fix must not take the endpoints down.
        Category.objects.filter(pk=self.assets.pk).update(parent_category=self.laptops)
        Category.objects.filter(pk=self.laptops.pk).update(category_type=None)

        resp = self.client.get(CATEGORIES)

        self.assertEqual(resp.status_code, 200)

    # ---- hierarchy rules from clean() -----------------------------------------------

    def test_third_level_is_rejected(self):
        self._as_admin()
        resp = self.client.post(CATEGORIES, {'name': 'M7 Gaming Laptops', 'parent_category': self.laptops.id}, format='json')

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertFalse(Category.objects.filter(name='M7 Gaming Laptops').exists())

    def test_top_level_with_subcategories_cannot_become_a_subcategory(self):
        resp = self._patch(self.assets, {'parent_category': self.supplies.id})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assets.refresh_from_db()
        self.assertIsNone(self.assets.parent_category_id)

    def test_top_level_category_needs_a_type(self):
        self._as_admin()
        resp = self.client.post(CATEGORIES, {'name': 'M7 Untyped', 'category_type': None}, format='json')

        self.assertEqual(resp.status_code, 400, resp.data)

    def test_depreciation_rate_only_on_fixed_assets(self):
        resp = self._patch(self.supplies, {'default_depreciation_rate': '10.00'})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.supplies.refresh_from_db()
        self.assertIsNone(self.supplies.default_depreciation_rate)

    # ---- tracking type --------------------------------------------------------------

    def test_tracking_change_is_blocked_while_items_fall_back_to_it(self):
        self.laptops.tracking_type = TrackingType.INDIVIDUAL
        self.laptops.save()
        Item.objects.create(name='M7 Legacy Laptop', category=self.laptops, acct_unit='unit', tracking_type=None)

        resp = self._patch(self.laptops, {'tracking_type': TrackingType.QUANTITY})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('tracking_type', resp.data)
        self.laptops.refresh_from_db()
        self.assertEqual(self.laptops.tracking_type, TrackingType.INDIVIDUAL)

    def test_tracking_change_is_allowed_when_items_carry_their_own(self):
        Item.objects.create(
            name='M7 Laptop', category=self.laptops, acct_unit='unit', tracking_type=TrackingType.INDIVIDUAL,
        )

        resp = self._patch(self.laptops, {'tracking_type': TrackingType.QUANTITY})

        self.assertEqual(resp.status_code, 200, resp.data)

    # ---- items ------------------------------------------------------------------------

    def test_item_cannot_sit_on_a_top_level_category(self):
        resp = self.client.post(ITEMS, {
            'name': 'M7 Loose Item', 'category': self.assets.id, 'acct_unit': 'unit',
            'tracking_type': TrackingType.QUANTITY,
        }, format='json')

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('category', resp.data)

    def test_item_on_a_subcategory_is_still_created(self):
        resp = self.client.post(ITEMS, {
            'name': 'M7 Good Item', 'category': self.laptops.id, 'acct_unit': 'unit',
            'tracking_type': TrackingType.INDIVIDUAL,
        }, format='json')

        self.assertEqual(resp.status_code, 201, resp.data)

    # ---- normal edits keep working -------------------------------------------------------

    def test_edit_form_payload_still_saves(self):
        resp = self._patch(self.laptops, {
            'name': 'M7 Laptops Renamed', 'code': self.laptops.code, 'parent_category': self.assets.id,
            'category_type': None, 'is_active': True, 'notes': '',
        })

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_subcategory_can_still_move_to_another_top_level(self):
        other = Category.objects.create(name='M7 Other Assets', category_type=CategoryType.FIXED_ASSET)

        resp = self._patch(self.laptops, {'parent_category': other.id})

        self.assertEqual(resp.status_code, 200, resp.data)
        self.laptops.refresh_from_db()
        self.assertEqual(self.laptops.parent_category_id, other.id)

    def test_fixed_asset_rate_can_still_be_set(self):
        resp = self._patch(self.assets, {'default_depreciation_rate': '15.00', 'notes': 'FBR circular'})

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assets.refresh_from_db()
        self.assertEqual(self.assets.default_depreciation_rate, Decimal('15.00'))
