"""Regression tests for audit finding M-2: employee data leak across departments.

``transferrable`` and ``allocatable_targets`` loaded the source store with an
unscoped ``Location.objects.get(id=...)``. Anyone with ``view_locations`` could
pass another department's store id and read that department's stores, rooms
and employees (with their issued items). ``allocatable_targets`` also needed no
employee permission at all.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Location, LocationType, Person


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class LocationTargetScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(
            name='Target University', location_type=LocationType.UNIVERSITY, is_standalone=True,
        )
        cls.dept_a = Location.objects.create(
            name='Target Dept A', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.dept_b = Location.objects.create(
            name='Target Dept B', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.store_a = cls.dept_a.auto_created_store
        cls.store_b = cls.dept_b.auto_created_store
        Location.objects.create(name='Target B Room', location_type=LocationType.ROOM, parent_location=cls.dept_b)
        Location.objects.create(name='Target A Room', location_type=LocationType.ROOM, parent_location=cls.dept_a)
        cls.person_a = Person.objects.create(name='Employee A')
        cls.person_a.standalone_locations.add(cls.dept_a)
        cls.person_b = Person.objects.create(name='Employee B')
        cls.person_b.standalone_locations.add(cls.dept_b)

        cls.keeper = User.objects.create_user(username='target-keeper-a', password='pw')
        cls.keeper.user_permissions.add(_perm('view_locations'), _perm('view_employees'))
        cls.keeper.profile.assigned_locations.add(cls.store_a)
        cls.locations_only = User.objects.create_user(username='target-viewer-a', password='pw')
        cls.locations_only.user_permissions.add(_perm('view_locations'))
        cls.locations_only.profile.assigned_locations.add(cls.store_a)

    def setUp(self):
        self.client = APIClient()

    def test_allocatable_targets_for_another_departments_store_is_not_found(self):
        self.client.force_authenticate(self.keeper)

        resp = self.client.get(f'/api/inventory/locations/allocatable_targets/?source_store_id={self.store_b.id}')

        self.assertEqual(resp.status_code, 404)

    def test_transferrable_for_another_departments_store_is_not_found(self):
        self.client.force_authenticate(self.keeper)

        resp = self.client.get(f'/api/inventory/locations/transferrable/?from_location_id={self.store_b.id}')

        self.assertEqual(resp.status_code, 404)

    def test_allocatable_targets_needs_employee_permission(self):
        self.client.force_authenticate(self.locations_only)

        resp = self.client.get(f'/api/inventory/locations/allocatable_targets/?source_store_id={self.store_a.id}')

        self.assertEqual(resp.status_code, 403)

    def test_bad_ids_are_rejected_instead_of_erroring(self):
        self.client.force_authenticate(self.keeper)

        transfer = self.client.get('/api/inventory/locations/transferrable/?from_location_id=abc')
        targets = self.client.get('/api/inventory/locations/allocatable_targets/?source_store_id=abc')

        self.assertEqual(transfer.status_code, 404)
        self.assertEqual(targets.status_code, 404)

    def test_own_store_still_returns_its_department_targets(self):
        self.client.force_authenticate(self.keeper)

        resp = self.client.get(f'/api/inventory/locations/allocatable_targets/?source_store_id={self.store_a.id}')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual({row['id'] for row in resp.data['persons']}, {self.person_a.id})
        self.assertEqual({row['name'] for row in resp.data['locations']}, {'Target A Room'})

    def test_own_store_still_returns_transfer_destinations(self):
        self.client.force_authenticate(self.keeper)

        resp = self.client.get(f'/api/inventory/locations/transferrable/?from_location_id={self.store_a.id}')

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_superuser_can_query_any_store(self):
        admin = User.objects.create_superuser(username='target-admin', password='pw', email='')
        self.client.force_authenticate(admin)

        resp = self.client.get(f'/api/inventory/locations/allocatable_targets/?source_store_id={self.store_b.id}')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual({row['id'] for row in resp.data['persons']}, {self.person_b.id})
