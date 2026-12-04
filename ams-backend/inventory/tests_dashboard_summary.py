"""Regression tests for audit finding H-12 (backend half): dashboard counts.

The dashboard downloaded the first 200 stock entries, inspections and work
orders and counted them in the browser, so every KPI stopped at 200. The
``summary`` actions count in SQL over the caller's full scoped queryset; these
tests pin the counts past one page, the scope, the permission gate and the
monthly activity buckets.
"""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    Item,
    Location,
    LocationType,
    MaintenancePriority,
    MaintenanceStatus,
    MaintenanceTargetType,
    MaintenanceType,
    MaintenanceWorkOrder,
    StockEntry,
    TrackingType,
)
from inventory.models.inspection_model import InspectionCertificate, InspectionStage


def _perm(codename):
    return Permission.objects.get(content_type__app_label='inventory', codename=codename)


class DashboardSummaryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        root = Location.objects.create(name='Dash Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        cls.dept = Location.objects.create(
            name='Dash Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='Dash Store', location_type=LocationType.STORE, parent_location=cls.dept,
            is_store=True, is_main_store=True,
        )
        cls.other_dept = Location.objects.create(
            name='Dash Other Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        cls.other_store = Location.objects.create(
            name='Dash Other Store', location_type=LocationType.STORE, parent_location=cls.other_dept,
            is_store=True, is_main_store=True,
        )
        parent = Category.objects.create(name='Dash Assets', category_type=CategoryType.FIXED_ASSET)
        sub = Category.objects.create(
            name='Dash Laptops', parent_category=parent,
            category_type=CategoryType.FIXED_ASSET, tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.item = Item.objects.create(name='Dash Laptop', category=sub, acct_unit='unit')
        cls.admin = User.objects.create_superuser(username='dash-admin', password='pw', email='')

    def setUp(self):
        self.client = APIClient()

    def _store_user(self, *perms):
        user = User.objects.create_user(username=f'dash-{len(perms)}-{User.objects.count()}', password='pw')
        user.profile.assigned_locations.add(self.store)
        user.user_permissions.add(*[_perm(codename) for codename in perms])
        return user

    # ---- stock entries -------------------------------------------------------

    def test_pending_acknowledgements_count_past_one_page_and_stay_in_scope(self):
        for _ in range(205):
            StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='PENDING_ACK')
        StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='COMPLETED')
        for _ in range(3):
            StockEntry.objects.create(entry_type='RECEIPT', to_location=self.other_store, status='PENDING_ACK')
        self.client.force_authenticate(self._store_user('view_stock_entries'))

        resp = self.client.get('/api/inventory/stock-entries/summary/')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['pending_acknowledgements'], 205)
        self.assertEqual(resp.data['total'], 206)

    def test_stock_entry_activity_is_bucketed_by_month(self):
        StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='COMPLETED')
        old = StockEntry.objects.create(entry_type='RECEIPT', to_location=self.store, status='COMPLETED')
        StockEntry.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=400))
        self.client.force_authenticate(self.admin)

        resp = self.client.get('/api/inventory/stock-entries/summary/?tz=Asia/Karachi')

        self.assertEqual(resp.status_code, 200)
        activity = resp.data['activity']
        self.assertEqual(len(activity), 6)
        self.assertEqual(activity[-1]['month'], timezone.now().astimezone(ZoneInfo('Asia/Karachi')).strftime('%Y-%m'))
        self.assertEqual(sum(row['count'] for row in activity), 1)
        self.assertEqual(activity[-1]['count'], 1)

    def test_stock_entry_summary_requires_view_permission(self):
        self.client.force_authenticate(self._store_user())

        resp = self.client.get('/api/inventory/stock-entries/summary/')

        self.assertEqual(resp.status_code, 403)

    def test_unknown_timezone_falls_back_instead_of_failing(self):
        self.client.force_authenticate(self.admin)

        resp = self.client.get('/api/inventory/stock-entries/summary/?tz=Not/AZone')

        self.assertEqual(resp.status_code, 200)

    # ---- inspections ---------------------------------------------------------

    def _inspection(self, number, stage, status):
        today = timezone.now().date()
        return InspectionCertificate.objects.create(
            date=today, contract_no=f'DASH-{number}', contract_date=today, contractor_name='Supplier',
            contractor_address='Addr', indenter='Indenter', indent_no=f'IND-{number}', department=self.dept,
            date_of_delivery=today, delivery_type='FULL', remarks='', inspected_by='Inspector',
            date_of_inspection=today, consignee_name='Consignee', consignee_designation='Manager',
            stage=stage, status=status,
        )

    def test_inspections_waiting_excludes_draft_finished_and_cancelled(self):
        self._inspection(1, InspectionStage.STOCK_DETAILS, 'IN_PROGRESS')
        self._inspection(2, InspectionStage.CENTRAL_REGISTER, 'IN_PROGRESS')
        self._inspection(3, InspectionStage.SIGNED_CERTIFICATE, 'IN_PROGRESS')
        self._inspection(4, InspectionStage.DRAFT, 'DRAFT')
        self._inspection(5, InspectionStage.COMPLETED, 'COMPLETED')
        self._inspection(6, InspectionStage.REJECTED, 'REJECTED')
        self._inspection(7, InspectionStage.FINANCE_REVIEW, 'CANCELLED')
        self.client.force_authenticate(self.admin)

        resp = self.client.get('/api/inventory/inspections/summary/')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['waiting'], 3)
        self.assertEqual(resp.data['total'], 7)
        self.assertEqual(resp.data['activity'][-1]['count'], 7)

    def test_inspection_summary_requires_view_permission(self):
        self.client.force_authenticate(self._store_user())

        resp = self.client.get('/api/inventory/inspections/summary/')

        self.assertEqual(resp.status_code, 403)

    # ---- maintenance ---------------------------------------------------------

    def _order(self, title, *, due=None, status=MaintenanceStatus.REQUESTED, priority=MaintenancePriority.MEDIUM):
        return MaintenanceWorkOrder.objects.create(
            target_type=MaintenanceTargetType.BATCH, item=self.item, location=self.store, title=title,
            maintenance_type=MaintenanceType.CORRECTIVE, due_date=due, status=status, priority=priority,
        )

    def test_maintenance_overdue_matches_the_dashboard_rule(self):
        today = timezone.now().date()
        self._order('past due', due=today - timedelta(days=2))
        self._order('due today', due=today)
        self._order('undated high', priority=MaintenancePriority.HIGH)
        self._order('due later', due=today + timedelta(days=5))
        self._order('undated low', priority=MaintenancePriority.LOW)
        self._order('done late', due=today - timedelta(days=9), status=MaintenanceStatus.COMPLETED)
        self._order('cancelled late', due=today - timedelta(days=9), status=MaintenanceStatus.CANCELLED)
        self.client.force_authenticate(self.admin)

        resp = self.client.get('/api/inventory/maintenance/work-orders/summary/')

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data['overdue'], 3)
        self.assertEqual(resp.data['total'], 7)

    def test_maintenance_summary_requires_view_permission(self):
        self.client.force_authenticate(self._store_user())

        resp = self.client.get('/api/inventory/maintenance/work-orders/summary/')

        self.assertEqual(resp.status_code, 403)
