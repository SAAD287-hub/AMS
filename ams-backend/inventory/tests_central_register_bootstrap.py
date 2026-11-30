"""The Central Store must come with its default stock registers.

The Central Store stage of an inspection requires a central register. Before
this was fixed, ``auto_create_store_for_standalone`` seeded CSR/DSR/FFR on
every *department's* main store but deliberately skipped the root's Central
Store, so a Central Store Head -- whose stock-register scope is the Central
Store alone -- was shown an empty, required dropdown and could not advance
any inspection.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from inventory.models import Location, LocationType, StockRegister
from inventory.views.stock_register_views import StockRegisterViewSet


class CentralRegisterBootstrapTests(TestCase):
    def setUp(self):
        self.root = Location.objects.create(
            name="NED Test Root",
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )

    def test_root_standalone_gets_default_registers_on_its_central_store(self):
        store = self.root.auto_created_store

        self.assertIsNotNone(store)
        self.assertEqual(
            sorted(
                StockRegister.objects.filter(store=store).values_list(
                    "register_type", flat=True
                )
            ),
            sorted(StockRegister.DEFAULT_REGISTER_CODES),
        )

    def test_department_main_store_still_gets_its_own_registers(self):
        department = Location.objects.create(
            name="Test Department",
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
            parent_location=self.root,
        )

        self.assertEqual(
            StockRegister.objects.filter(store=department.auto_created_store).count(),
            len(StockRegister.DEFAULT_REGISTER_CODES),
        )
        # Registers are numbered per owner, so the central and departmental
        # sets never collide on (register_number, store).
        self.assertNotEqual(
            set(
                StockRegister.objects.filter(
                    store=department.auto_created_store
                ).values_list("register_number", flat=True)
            ),
            set(
                StockRegister.objects.filter(
                    store=self.root.auto_created_store
                ).values_list("register_number", flat=True)
            ),
        )

    def test_central_store_scoped_user_sees_the_central_registers(self):
        """The regression itself: a Central Store Head gets a non-empty list."""
        user = User.objects.create_user(
            username="central_store_head",
            email="central_store_head@example.com",
            password="pw",
        )
        user.user_permissions.add(
            Permission.objects.get(
                codename="view_stock_registers",
                content_type__app_label="inventory",
            )
        )
        user.profile.assigned_locations.set([self.root.auto_created_store])

        request = APIRequestFactory().get(
            "/api/inventory/stock-registers/", {"page_size": "500"}
        )
        force_authenticate(request, user=user)
        response = StockRegisterViewSet.as_view({"get": "list"})(request)

        self.assertEqual(response.status_code, 200)
        rows = (
            response.data["results"]
            if isinstance(response.data, dict) and "results" in response.data
            else response.data
        )
        self.assertEqual(
            sorted(row["register_type"] for row in rows),
            sorted(StockRegister.DEFAULT_REGISTER_CODES),
        )
        self.assertTrue(
            all(row["store"] == self.root.auto_created_store_id for row in rows)
        )
