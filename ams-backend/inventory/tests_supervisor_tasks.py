"""End-to-end verification of the seven supervisor-requested behaviours.

Each class corresponds to one of the Dr Mubashir 13/11/2026 requirements:

    1. Only an admin can create a Category.
    2. AccountingUnit writes are admin-only (so the item-form dropdown is
       non-editable for a normal user); reads work for every authenticated user.
    5. Item creation requires an explicit tracking_type (because tracking_type
       was removed from the subcategory form).
    7. Every new standalone department auto-provisions the three default
       registers (CSR, DSR, FFR) and departmental users cannot create or
       delete registers.

Tasks 3, 4 and 6 are frontend-only behaviours; see
``ams-frontend-next/src/lib/supervisorTasks.spec.ts`` for those.
"""
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    AccountingUnit,
    Category,
    CategoryType,
    Location,
    LocationType,
    StockRegister,
    TrackingType,
)


def _inventory_perm(codename):
    return Permission.objects.get(content_type__app_label="inventory", codename=codename)


class Task1CategoryCreateAdminOnlyTests(TestCase):
    """Create category rights should only be given to the admin."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="task1_admin", email="a@local", password="pw",
        )
        cls.non_admin = User.objects.create_user(username="task1_user", password="pw")
        # Grant every low-tier inventory perm EXCEPT superuser — the backend
        # must still refuse the POST.
        for codename in (
            "view_category", "add_category", "change_category",
            "create_categories",
        ):
            # `create_categories` is a custom perm; the others are the auto
            # Django model perms. Both should still be insufficient.
            try:
                cls.non_admin.user_permissions.add(_inventory_perm(codename))
            except Permission.DoesNotExist:
                pass

    def setUp(self):
        self.client = APIClient()

    def test_admin_can_create_category(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.post(
            "/api/inventory/categories/",
            {
                "name": "Task1 Admin OK Fixed",
                "code": "T1-ADM",
                "category_type": CategoryType.FIXED_ASSET,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(Category.objects.filter(name="Task1 Admin OK Fixed").exists())

    def test_non_admin_cannot_create_category_even_with_model_add_perm(self):
        self.client.force_authenticate(user=self.non_admin)
        resp = self.client.post(
            "/api/inventory/categories/",
            {
                "name": "Task1 Non Admin Denied",
                "code": "T1-NON",
                "category_type": CategoryType.CONSUMABLE,
            },
            format="json",
        )
        self.assertIn(resp.status_code, (401, 403))
        self.assertFalse(
            Category.objects.filter(name="Task1 Non Admin Denied").exists(),
        )

    def test_non_admin_can_still_read_categories(self):
        # Spec: non-admins pick from the pre-seeded list via the UI; the GET
        # endpoint must stay open to them so the dropdown populates.
        self.client.force_authenticate(user=self.non_admin)
        resp = self.client.get("/api/inventory/categories/")
        self.assertEqual(resp.status_code, 200)


class Task2AccountingUnitAdminOnlyWritesTests(TestCase):
    """Accounting units should be non-editable for a normal user (dropdown)."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="task2_admin", email="b@local", password="pw",
        )
        cls.user = User.objects.create_user(username="task2_user", password="pw")
        # Seed migration adds the canonical units at install time; make sure
        # at least one is present for the read-path assertion.
        cls.seeded = AccountingUnit.objects.create(
            code="T2UNIT", name="Task2 Test Unit",
        )

    def setUp(self):
        self.client = APIClient()

    def test_any_authenticated_user_can_list_units(self):
        self.client.force_authenticate(user=self.user)
        # Seed migration populates many canonical units, so paginate /
        # search to the fixture row directly instead of scanning page one.
        resp = self.client.get("/api/inventory/accounting-units/?search=T2UNIT")
        self.assertEqual(resp.status_code, 200)
        rows = resp.data["results"] if isinstance(resp.data, dict) else resp.data
        self.assertTrue(any(row["code"] == "T2UNIT" for row in rows))

    def test_non_admin_cannot_create_unit(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.post(
            "/api/inventory/accounting-units/",
            {"code": "T2DENY", "name": "Should be denied"},
            format="json",
        )
        self.assertIn(resp.status_code, (401, 403))
        self.assertFalse(AccountingUnit.objects.filter(code="T2DENY").exists())

    def test_non_admin_cannot_update_unit(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.patch(
            f"/api/inventory/accounting-units/{self.seeded.id}/",
            {"name": "Overridden"},
            format="json",
        )
        self.assertIn(resp.status_code, (401, 403))
        self.seeded.refresh_from_db()
        self.assertEqual(self.seeded.name, "Task2 Test Unit")

    def test_admin_can_create_unit(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.post(
            "/api/inventory/accounting-units/",
            {"code": "T2OK", "name": "Admin Created"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(AccountingUnit.objects.filter(code="T2OK").exists())


class Task5ItemRequiresTrackingTypeTests(TestCase):
    """Tracking type moved from subcategory to item create — item API must
    reject creates that omit it."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="task5_admin", email="c@local", password="pw",
        )
        parent = Category.objects.create(
            name="Task5 Parent", code="T5-P",
            category_type=CategoryType.CONSUMABLE,
        )
        cls.subcategory = Category.objects.create(
            name="Task5 Sub", code="T5-S",
            parent_category=parent,
            tracking_type=TrackingType.QUANTITY,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_item_create_without_tracking_type_is_rejected(self):
        resp = self.client.post(
            "/api/inventory/items/",
            {
                "name": "Task5 Missing Tracking",
                "category": self.subcategory.id,
                "acct_unit": "Units",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn("tracking_type", resp.data)

    def test_item_create_with_tracking_type_succeeds(self):
        resp = self.client.post(
            "/api/inventory/items/",
            {
                "name": "Task5 With Tracking",
                "category": self.subcategory.id,
                "acct_unit": "Units",
                "tracking_type": TrackingType.QUANTITY,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)


class Task7DefaultRegistersPerDepartmentTests(TestCase):
    """Three default registers (CSR, DSR, FFR) auto-created for each
    department; departmental users cannot create or delete registers."""

    @classmethod
    def setUpTestData(cls):
        # Need a root first so child departments aren't themselves root.
        cls.root = Location.objects.create(
            name="Task7 Root",
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )

    def setUp(self):
        self.client = APIClient()

    def _dept(self, name):
        return Location.objects.create(
            name=name,
            location_type=LocationType.DEPARTMENT,
            parent_location=self.root,
            is_standalone=True,
        )

    def test_new_department_auto_provisions_three_default_registers(self):
        dept = self._dept("Task7 Default Reg Dept")
        store_id = dept.auto_created_store_id
        self.assertIsNotNone(store_id, "Department store signal did not fire.")

        registers = StockRegister.objects.filter(store_id=store_id)
        register_types = set(registers.values_list("register_type", flat=True))
        self.assertEqual(register_types, {"CSR", "DSR", "FFR"})
        # Numbering follows `{code}-{department.code}-0001` pattern.
        for reg in registers:
            self.assertTrue(
                reg.register_number.endswith(f"-{dept.code}-0001"),
                f"Unexpected register_number: {reg.register_number}",
            )
            self.assertTrue(reg.is_active)

    def test_non_admin_cannot_create_register(self):
        dept = self._dept("Task7 Blocked Create Dept")
        store = Location.objects.get(id=dept.auto_created_store_id)

        dept_user = User.objects.create_user(username="task7_dept", password="pw")
        self.client.force_authenticate(user=dept_user)

        resp = self.client.post(
            "/api/inventory/stock-registers/",
            {
                "register_type": "CSR",
                "register_number": "SNEAKY-001",
                "store": store.id,
            },
            format="json",
        )
        self.assertIn(resp.status_code, (401, 403))
        self.assertFalse(
            StockRegister.objects.filter(register_number="SNEAKY-001").exists()
        )

    def test_non_admin_cannot_delete_register(self):
        dept = self._dept("Task7 Blocked Delete Dept")
        reg = StockRegister.objects.filter(
            store_id=dept.auto_created_store_id, register_type="CSR",
        ).first()
        self.assertIsNotNone(reg)

        dept_user = User.objects.create_user(username="task7_dept_del", password="pw")
        self.client.force_authenticate(user=dept_user)

        resp = self.client.delete(f"/api/inventory/stock-registers/{reg.id}/")
        self.assertIn(resp.status_code, (401, 403))
        self.assertTrue(StockRegister.objects.filter(id=reg.id).exists())

    def test_superuser_can_create_register(self):
        dept = self._dept("Task7 Admin Create Dept")
        store = Location.objects.get(id=dept.auto_created_store_id)
        admin = User.objects.create_superuser(
            username="task7_super", email="d@local", password="pw",
        )
        self.client.force_authenticate(user=admin)

        resp = self.client.post(
            "/api/inventory/stock-registers/",
            {
                "register_type": "CSR",
                "register_number": "ADMIN-002",
                "store": store.id,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)

    def test_system_admin_group_can_create_register_without_superuser_flag(self):
        dept = self._dept("Task7 SysAdmin Group Dept")
        store = Location.objects.get(id=dept.auto_created_store_id)
        group, _ = Group.objects.get_or_create(name="System Admin")
        sys_admin = User.objects.create_user(
            username="task7_sysadmin", password="pw",
        )
        sys_admin.groups.add(group)
        self.client.force_authenticate(user=sys_admin)

        resp = self.client.post(
            "/api/inventory/stock-registers/",
            {
                "register_type": "DSR",
                "register_number": "SYSADMIN-003",
                "store": store.id,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
