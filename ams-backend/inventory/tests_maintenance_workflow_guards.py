"""Regression tests for audit finding M-5: maintenance workflow gaps.

* ``start`` accepted a REQUESTED work order, so anyone with edit rights could
  skip the approval step.
* A completed or cancelled work order could still be edited, and no edit
  wrote a history entry.
* DELETE removed the order and its history at any stage, so an asset in
  MAINTENANCE could be left stuck there with no record of why.
* ``complete`` copied raw request values onto the model: a negative cost was
  saved and an invalid date raised a 500.
"""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from ams.permissions_manifest import MODULES
from inventory.models import (
    InstanceStatus,
    MaintenanceLog,
    MaintenanceLogEvent,
    MaintenanceStatus,
    MaintenanceTargetType,
    MaintenanceWorkOrder,
)
from inventory.tests_maintenance import MaintenanceTestMixin

ORDERS = "/api/inventory/maintenance/work-orders/"
EXTRA_READS = ["inventory.view_items", "inventory.view_locations"]


class MaintenanceWorkflowGuardTests(MaintenanceTestMixin, TestCase):
    def setUp(self):
        self.root, self.store, _, _, self.instance, _ = self._setup_inventory()
        self.full = self._user_with_perms("m5.full", MODULES["maintenance"]["full"]["perms"] + EXTRA_READS)
        self.manager = self._user_with_perms("m5.manage", MODULES["maintenance"]["manage"]["perms"] + EXTRA_READS)
        for user in (self.full, self.manager):
            user.profile.assigned_locations.add(self.root)
        self.client = APIClient()

    def _as(self, user):
        self.client.force_authenticate(user)

    def _order(self):
        self._as(self.full)
        resp = self.client.post(ORDERS, {
            "target_type": MaintenanceTargetType.INSTANCE, "instance": self.instance.id,
            "title": "Replace fan", "maintenance_type": "CORRECTIVE", "trigger_type": "FAILURE",
            "priority": "HIGH", "criticality": "HIGH",
        }, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        return resp.data["id"]

    def _post(self, order_id, action, data=None):
        return self.client.post(f"{ORDERS}{order_id}/{action}/", data or {}, format="json")

    def _started(self):
        order_id = self._order()
        self.assertEqual(self._post(order_id, "start").status_code, 200)
        return order_id

    def _completed(self):
        order_id = self._started()
        self.assertEqual(self._post(order_id, "complete", {"action_taken": "Fixed"}).status_code, 200)
        return order_id

    # ---- start needs approval --------------------------------------------------

    def test_start_without_approval_is_refused_for_a_non_approver(self):
        order_id = self._order()
        self._as(self.manager)

        resp = self._post(order_id, "start")

        self.assertEqual(resp.status_code, 403, resp.data)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, InstanceStatus.IN_USE)
        self.assertEqual(MaintenanceWorkOrder.objects.get(pk=order_id).status, MaintenanceStatus.REQUESTED)

    def test_non_approver_can_start_once_approved(self):
        order_id = self._order()
        self.assertEqual(self._post(order_id, "approve").status_code, 200)
        self._as(self.manager)

        resp = self._post(order_id, "start")

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["status"], MaintenanceStatus.IN_PROGRESS)

    # ---- closed orders are frozen, edits are logged ------------------------------

    def test_completed_order_cannot_be_edited(self):
        order_id = self._completed()

        resp = self.client.patch(f"{ORDERS}{order_id}/", {"title": "Rewritten"}, format="json")

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertEqual(MaintenanceWorkOrder.objects.get(pk=order_id).title, "Replace fan")

    def test_edit_of_an_open_order_is_logged(self):
        order_id = self._order()

        resp = self.client.patch(f"{ORDERS}{order_id}/", {"title": "Replace fan and filter"}, format="json")

        self.assertEqual(resp.status_code, 200, resp.data)
        log = MaintenanceLog.objects.filter(work_order_id=order_id, event_type=MaintenanceLogEvent.UPDATED).get()
        self.assertIn("title", log.notes)
        self.assertEqual(log.performed_by, self.full)

    # ---- delete --------------------------------------------------------------------

    def test_started_order_cannot_be_deleted(self):
        order_id = self._started()

        resp = self.client.delete(f"{ORDERS}{order_id}/")

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertTrue(MaintenanceWorkOrder.objects.filter(pk=order_id).exists())
        self.assertTrue(MaintenanceLog.objects.filter(work_order_id=order_id).exists())
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, InstanceStatus.MAINTENANCE)

    def test_completed_order_cannot_be_deleted(self):
        order_id = self._completed()

        resp = self.client.delete(f"{ORDERS}{order_id}/")

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertTrue(MaintenanceWorkOrder.objects.filter(pk=order_id).exists())

    def test_unstarted_order_can_still_be_deleted(self):
        order_id = self._order()

        resp = self.client.delete(f"{ORDERS}{order_id}/")

        self.assertEqual(resp.status_code, 204)
        self.assertFalse(MaintenanceWorkOrder.objects.filter(pk=order_id).exists())

    # ---- complete validates its input -----------------------------------------------

    def test_complete_rejects_a_negative_cost(self):
        order_id = self._started()

        resp = self._post(order_id, "complete", {"action_taken": "Fixed", "actual_cost": "-50.00"})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn("actual_cost", resp.data)
        order = MaintenanceWorkOrder.objects.get(pk=order_id)
        self.assertEqual(order.status, MaintenanceStatus.IN_PROGRESS)
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.status, InstanceStatus.MAINTENANCE)

    def test_complete_rejects_a_bad_date_instead_of_erroring(self):
        order_id = self._started()

        resp = self._post(order_id, "complete", {"action_taken": "Fixed", "next_due_date": "not-a-date"})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn("next_due_date", resp.data)

    def test_complete_still_saves_valid_closing_details(self):
        order_id = self._started()
        due = (timezone.localdate() + timedelta(days=90)).isoformat()

        resp = self._post(order_id, "complete", {
            "action_taken": "Fixed", "actual_cost": "1250.50", "next_due_date": due,
            "follow_up_required": True, "condition_after": "Operational",
        })

        self.assertEqual(resp.status_code, 200, resp.data)
        order = MaintenanceWorkOrder.objects.get(pk=order_id)
        self.assertEqual(str(order.actual_cost), "1250.50")
        self.assertEqual(order.next_due_date.isoformat(), due)
        self.assertTrue(order.follow_up_required)
        self.assertEqual(order.condition_after, "Operational")
