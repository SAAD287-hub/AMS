"""Regression tests for audit finding M-1: location mass assignment.

``LocationSerializer`` used ``fields='__all__'`` and checked nothing about
``parent_location``. A department-scoped user with create/edit rights could
create or move a location under another department, flip ``is_main_store`` /
``is_standalone`` on an existing location, or make a location the child of its
own sub-location. Moving a location also left its sub-locations with their old
``hierarchy_path``, so they stayed inside the old department's scope.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Location, LocationType


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class LocationWriteScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Scope University', location_type=LocationType.UNIVERSITY, is_standalone=True,
        )
        cls.dept_a = Location.objects.create(
            name='Scope Dept A', location_type=LocationType.DEPARTMENT,
            parent_location=cls.root, is_standalone=True,
        )
        cls.room = Location.objects.create(
            name='Scope A Room', location_type=LocationType.ROOM, parent_location=cls.dept_a,
        )
        cls.lab = Location.objects.create(
            name='Scope A Lab', location_type=LocationType.LAB, parent_location=cls.room,
        )
        cls.dept_b = Location.objects.create(
            name='Scope Dept B', location_type=LocationType.DEPARTMENT,
            parent_location=cls.root, is_standalone=True,
        )
        cls.head = User.objects.create_user(username='scope-head-a', password='pw')
        cls.head.user_permissions.add(
            _perm('view_locations'), _perm('create_locations'), _perm('edit_locations'),
        )
        cls.head.profile.assigned_locations.add(cls.dept_a)
        cls.admin = User.objects.create_superuser(username='scope-admin', password='pw', email='')

    def setUp(self):
        self.client = APIClient()

    def _as(self, user):
        self.client.force_authenticate(user)

    def _visible_ids(self):
        resp = self.client.get('/api/inventory/locations/?page_size=500')
        self.assertEqual(resp.status_code, 200)
        return {row['id'] for row in resp.data['results']}

    # ---- the original holes --------------------------------------------------

    def test_create_under_another_department_is_rejected(self):
        self._as(self.head)

        resp = self.client.post('/api/inventory/locations/', {
            'name': 'Planted Store', 'location_type': LocationType.STORE,
            'parent_location': self.dept_b.id, 'is_store': True, 'is_main_store': True,
        }, format='json')

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('parent_location', resp.data)
        self.assertFalse(Location.objects.filter(name='Planted Store').exists())

    def test_move_into_another_department_is_rejected(self):
        self._as(self.head)

        resp = self.client.patch(
            f'/api/inventory/locations/{self.room.id}/', {'parent_location': self.dept_b.id}, format='json',
        )

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('parent_location', resp.data)
        self.room.refresh_from_db()
        self.assertEqual(self.room.parent_location_id, self.dept_a.id)

    def test_hierarchy_flags_cannot_be_changed_by_patch(self):
        self._as(self.head)

        room_resp = self.client.patch(
            f'/api/inventory/locations/{self.room.id}/',
            {'is_store': True, 'is_main_store': True, 'is_auto_created': True}, format='json',
        )
        dept_resp = self.client.patch(
            f'/api/inventory/locations/{self.dept_a.id}/', {'is_standalone': False}, format='json',
        )

        self.assertEqual(room_resp.status_code, 200, room_resp.data)
        self.assertEqual(dept_resp.status_code, 200, dept_resp.data)
        self.room.refresh_from_db()
        self.dept_a.refresh_from_db()
        self.assertTrue(self.room.is_store)  # is_store stays editable, as in the edit form
        self.assertFalse(self.room.is_main_store)
        self.assertFalse(self.room.is_auto_created)
        self.assertTrue(self.dept_a.is_standalone)

    def test_generic_create_cannot_mint_a_main_store(self):
        self._as(self.head)

        resp = self.client.post('/api/inventory/locations/', {
            'name': 'Side Store', 'location_type': LocationType.STORE, 'parent_location': self.dept_a.id,
            'is_store': True, 'is_main_store': True, 'is_auto_created': True,
        }, format='json')

        self.assertEqual(resp.status_code, 201, resp.data)
        store = Location.objects.get(pk=resp.data['id'])
        self.assertTrue(store.is_store)
        self.assertFalse(store.is_main_store)
        self.assertFalse(store.is_auto_created)

    def test_location_cannot_be_moved_under_itself_or_a_sub_location(self):
        self._as(self.admin)

        self_resp = self.client.patch(
            f'/api/inventory/locations/{self.room.id}/', {'parent_location': self.room.id}, format='json',
        )
        child_resp = self.client.patch(
            f'/api/inventory/locations/{self.dept_a.id}/', {'parent_location': self.lab.id}, format='json',
        )

        self.assertEqual(self_resp.status_code, 400, self_resp.data)
        self.assertEqual(child_resp.status_code, 400, child_resp.data)
        self.dept_a.refresh_from_db()
        self.assertEqual(self.dept_a.parent_location_id, self.root.id)

    def test_main_store_cannot_be_moved_out_of_its_unit(self):
        store = self.dept_a.auto_created_store
        self._as(self.admin)

        resp = self.client.patch(
            f'/api/inventory/locations/{store.id}/', {'parent_location': self.dept_b.id}, format='json',
        )

        self.assertEqual(resp.status_code, 400, resp.data)
        store.refresh_from_db()
        self.assertEqual(store.parent_location_id, self.dept_a.id)

    def test_moving_a_location_moves_its_sub_locations_out_of_the_old_scope(self):
        self._as(self.admin)

        resp = self.client.patch(
            f'/api/inventory/locations/{self.room.id}/', {'parent_location': self.dept_b.id}, format='json',
        )

        self.assertEqual(resp.status_code, 200, resp.data)
        self.room.refresh_from_db()
        self.lab.refresh_from_db()
        self.assertEqual(self.room.hierarchy_path, f'{self.dept_b.hierarchy_path}/{self.room.code}')
        self.assertEqual(self.lab.hierarchy_path, f'{self.room.hierarchy_path}/{self.lab.code}')
        self.assertEqual(self.lab.hierarchy_level, self.room.hierarchy_level + 1)
        self._as(self.head)
        visible = self._visible_ids()
        self.assertNotIn(self.room.id, visible)
        self.assertNotIn(self.lab.id, visible)

    # ---- existing flows keep working -------------------------------------------

    def test_scoped_user_can_still_edit_inside_their_department(self):
        self._as(self.head)

        resp = self.client.patch(f'/api/inventory/locations/{self.lab.id}/', {
            'name': 'Scope A Lab Renamed', 'parent_location': self.dept_a.id, 'is_active': False,
            'description': 'moved up',
        }, format='json')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.name, 'Scope A Lab Renamed')
        self.assertEqual(self.lab.parent_location_id, self.dept_a.id)
        self.assertFalse(self.lab.is_active)

    def test_edit_form_payload_with_unchanged_parent_is_accepted(self):
        self._as(self.head)

        resp = self.client.patch(f'/api/inventory/locations/{self.room.id}/', {
            'name': 'Scope A Room', 'code': self.room.code, 'main_store_name': '',
            'parent_location': self.dept_a.id, 'tags': [], 'location_type': LocationType.ROOM,
            'create_main_store': False, 'is_store': False, 'is_active': True,
            'description': None, 'address': None, 'in_charge': None, 'contact_number': None,
        }, format='json')

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_sub_location_and_main_store_creation_still_work(self):
        self._as(self.head)

        child = self.client.post(
            f'/api/inventory/locations/{self.dept_a.id}/children/',
            {'name': 'Scope A Office', 'location_type': LocationType.OFFICE}, format='json',
        )
        self.assertEqual(child.status_code, 201, child.data)

        self._as(self.admin)
        self.dept_b.auto_created_store.delete()
        self.dept_b.refresh_from_db()
        store = self.client.post(
            f'/api/inventory/locations/{self.dept_b.id}/children/',
            {'name': 'Scope B Main Store', 'create_main_store': True}, format='json',
        )
        self.assertEqual(store.status_code, 201, store.data)
        created = Location.objects.get(pk=store.data['id'])
        self.assertTrue(created.is_main_store)
        self.assertTrue(created.is_auto_created)

    def test_standalone_creation_under_the_root_still_works(self):
        self._as(self.head)

        resp = self.client.post(
            '/api/inventory/locations/standalone/',
            {'name': 'Scope Dept C', 'location_type': LocationType.DEPARTMENT}, format='json',
        )

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(Location.objects.get(pk=resp.data['id']).parent_location_id, self.root.id)
