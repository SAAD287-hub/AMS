"""Unit + integration coverage for the inspection stage-transition workflow.

Covers every custom ``@action`` on :class:`InspectionViewSet` plus the pure
module-level helpers (``previous_stage_for_inspection``,
``validate_department_stock_details``, ``auto_assign_perishable_batch_numbers``).

The upstream module already has scope / PDF / depreciation-capitalization /
finance-complete-permission coverage. This file fills the stage-transition
gap: happy paths, permission denials, invalid-stage rejections, and the
validation-error payloads a storekeeper or inspector would hit in practice.
"""
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    InspectionCertificate,
    InspectionItem,
    Item,
    Location,
    LocationType,
    StockRegister,
    TrackingType,
)
from inventory.models.inspection_model import InspectionStage
from inventory.views.inspection_views import (
    auto_assign_perishable_batch_numbers,
    previous_stage_for_inspection,
    validate_department_stock_details,
)


class InspectionWorkflowFixtureMixin:
    """Shared fixtures for stage-transition tests."""

    @classmethod
    def _make_location(cls, name, *, parent=None, is_standalone=True):
        return Location.objects.create(
            name=name,
            location_type=LocationType.DEPARTMENT,
            parent_location=parent,
            is_standalone=is_standalone,
        )

    @classmethod
    def _make_certificate(cls, contract_no, department, *, stage=InspectionStage.DRAFT,
                          status="DRAFT"):
        today = timezone.now().date()
        return InspectionCertificate.objects.create(
            date=today,
            contract_no=contract_no,
            contract_date=today,
            contractor_name="Workflow Supplier",
            contractor_address="Block B",
            indenter="Workflow Indenter",
            indent_no=f"IND-{contract_no}",
            department=department,
            date_of_delivery=today,
            delivery_type="FULL",
            remarks="",
            inspected_by="Workflow Inspector",
            date_of_inspection=today,
            consignee_name="Workflow Consignee",
            consignee_designation="Manager",
            stage=stage,
            status=status,
        )

    @classmethod
    def _perm(cls, codename):
        return Permission.objects.get(content_type__app_label="inventory", codename=codename)

    @classmethod
    def _make_user(cls, username, *, perms=(), department=None, is_superuser=False):
        user = User.objects.create_user(username=username, password="pw")
        if is_superuser:
            user.is_superuser = True
            user.is_staff = True
            user.save()
        # StrictDjangoModelPermissions needs `view` to read and `change` to
        # run any POST on a detail route (custom @actions included). Workflow
        # @actions then apply the finer per-stage permission check on top.
        # Superuser flag short-circuits all perm checks, so skip the grants.
        if not is_superuser:
            user.user_permissions.add(cls._perm("view_inspectioncertificate"))
            user.user_permissions.add(cls._perm("change_inspectioncertificate"))
        for codename in perms:
            user.user_permissions.add(cls._perm(codename))
        if department is not None:
            user.profile.assigned_locations.add(department)
        return user


class PreviousStageHelperTests(TestCase):
    """``previous_stage_for_inspection`` is a pure walkback. Each branch is tested."""

    def setUp(self):
        root = Location.objects.create(
            name="Helper Root", location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        dept = Location.objects.create(
            name="Helper Dept", location_type=LocationType.DEPARTMENT,
            parent_location=root, is_standalone=True,
        )
        self.root_cert = InspectionCertificate(department=root, stage=InspectionStage.DRAFT)
        self.dept_cert = InspectionCertificate(department=dept, stage=InspectionStage.DRAFT)

    def test_finance_review_walks_back_to_central_register(self):
        self.dept_cert.stage = InspectionStage.FINANCE_REVIEW
        self.assertEqual(
            previous_stage_for_inspection(self.dept_cert),
            InspectionStage.CENTRAL_REGISTER,
        )

    def test_central_register_walks_back_to_stock_details_for_departmental(self):
        self.dept_cert.stage = InspectionStage.CENTRAL_REGISTER
        self.assertEqual(
            previous_stage_for_inspection(self.dept_cert),
            InspectionStage.STOCK_DETAILS,
        )

    def test_central_register_walks_back_to_draft_for_root(self):
        self.root_cert.stage = InspectionStage.CENTRAL_REGISTER
        self.assertEqual(
            previous_stage_for_inspection(self.root_cert),
            InspectionStage.DRAFT,
        )

    def test_stock_details_always_walks_back_to_draft(self):
        self.dept_cert.stage = InspectionStage.STOCK_DETAILS
        self.assertEqual(
            previous_stage_for_inspection(self.dept_cert),
            InspectionStage.DRAFT,
        )

    def test_draft_has_no_previous_stage(self):
        self.dept_cert.stage = InspectionStage.DRAFT
        self.assertIsNone(previous_stage_for_inspection(self.dept_cert))

    def test_completed_has_no_previous_stage(self):
        self.dept_cert.stage = InspectionStage.COMPLETED
        self.assertIsNone(previous_stage_for_inspection(self.dept_cert))


class InitiateActionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Initiate Root")
        cls.dept = cls._make_location("Initiate Dept", parent=cls.root)
        cls.root_cert = cls._make_certificate("INIT-ROOT", cls.root)
        cls.dept_cert = cls._make_certificate("INIT-DEPT", cls.dept)

    def setUp(self):
        self.client = APIClient()

    def test_initiate_requires_permission(self):
        user = self._make_user("init_no_perm", department=self.dept)
        self.client.force_authenticate(user=user)
        response = self.client.post(f"/api/inventory/inspections/{self.dept_cert.id}/initiate/")
        self.assertEqual(response.status_code, 403)
        self.dept_cert.refresh_from_db()
        self.assertEqual(self.dept_cert.stage, InspectionStage.DRAFT)

    def test_initiate_rejects_non_draft_inspection(self):
        self.dept_cert.stage = InspectionStage.STOCK_DETAILS
        self.dept_cert.save(update_fields=["stage"])
        user = self._make_user(
            "init_already_moved", perms=["initiate_inspection"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(f"/api/inventory/inspections/{self.dept_cert.id}/initiate/")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Cannot initiate", response.data["detail"])

    @patch("inventory.views.inspection_views.notify_inspection_initiated")
    def test_initiate_for_departmental_goes_to_stock_details(self, notify):
        user = self._make_user(
            "init_dept_ok", perms=["initiate_inspection"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(f"/api/inventory/inspections/{self.dept_cert.id}/initiate/")
        self.assertEqual(response.status_code, 200)
        self.dept_cert.refresh_from_db()
        self.assertEqual(self.dept_cert.stage, InspectionStage.STOCK_DETAILS)
        self.assertEqual(self.dept_cert.status, "IN_PROGRESS")
        self.assertEqual(self.dept_cert.initiated_by_id, user.id)

    @patch("inventory.views.inspection_views.notify_inspection_initiated")
    def test_initiate_for_root_university_skips_to_central_register(self, notify):
        user = self._make_user(
            "init_root_ok", perms=["initiate_inspection"], department=self.root,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(f"/api/inventory/inspections/{self.root_cert.id}/initiate/")
        self.assertEqual(response.status_code, 200)
        self.root_cert.refresh_from_db()
        # Root (hierarchy_level == 0) skips STOCK_DETAILS entirely.
        self.assertEqual(self.root_cert.stage, InspectionStage.CENTRAL_REGISTER)
        self.assertEqual(self.root_cert.status, "IN_PROGRESS")


class SubmitToCentralRegisterActionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Submit CR Root")
        cls.dept = cls._make_location("Submit CR Dept", parent=cls.root)
        cls.dept_cert = cls._make_certificate(
            "SUB-CR-DEPT", cls.dept, stage=InspectionStage.STOCK_DETAILS, status="IN_PROGRESS",
        )
        cls.root_cert = cls._make_certificate(
            "SUB-CR-ROOT", cls.root, stage=InspectionStage.DRAFT, status="DRAFT",
        )

    def setUp(self):
        self.client = APIClient()

    def test_requires_fill_stock_details_perm_for_departmental(self):
        user = self._make_user("sub_cr_no_perm", department=self.dept)
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{self.dept_cert.id}/submit_to_central_register/",
        )
        self.assertEqual(response.status_code, 403)

    def test_rejects_invalid_source_stage(self):
        # Departmental cert in DRAFT cannot skip to CENTRAL_REGISTER (that
        # branch is root-only).
        draft_dept_cert = self._make_certificate(
            "SUB-CR-DRAFT-DEPT", self.dept, stage=InspectionStage.DRAFT, status="DRAFT",
        )
        user = self._make_user(
            "sub_cr_wrong_stage", perms=["fill_stock_details"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{draft_dept_cert.id}/submit_to_central_register/",
        )
        self.assertEqual(response.status_code, 400)

    @patch("inventory.views.inspection_views.notify_inspection_submitted_to_central_register")
    def test_root_can_skip_from_draft_with_initiate_permission(self, notify):
        user = self._make_user(
            "sub_cr_root_ok", perms=["initiate_inspection"], department=self.root,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{self.root_cert.id}/submit_to_central_register/",
        )
        self.assertEqual(response.status_code, 200)
        self.root_cert.refresh_from_db()
        self.assertEqual(self.root_cert.stage, InspectionStage.CENTRAL_REGISTER)

    def test_departmental_without_main_store_returns_validation_error(self):
        # The post_save signal on Location auto-creates a main store for
        # every standalone department. Simulate the "misconfigured dept"
        # case by detaching the FK before running the transition.
        self.dept.auto_created_store = None
        self.dept.save(update_fields=["auto_created_store"])
        user = self._make_user(
            "sub_cr_no_store", perms=["fill_stock_details"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{self.dept_cert.id}/submit_to_central_register/",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("main store", response.data["detail"])


class SubmitToFinanceReviewActionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Fin Root")
        cls.dept = cls._make_location("Fin Dept", parent=cls.root)
        cls.cert = cls._make_certificate(
            "FIN-CERT", cls.dept,
            stage=InspectionStage.CENTRAL_REGISTER, status="IN_PROGRESS",
        )

    def setUp(self):
        self.client = APIClient()

    def test_requires_fill_central_register_perm(self):
        user = self._make_user("fin_no_perm", department=self.dept)
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{self.cert.id}/submit_to_finance_review/",
        )
        self.assertEqual(response.status_code, 403)

    def test_rejects_when_not_in_central_register_stage(self):
        draft_cert = self._make_certificate("FIN-DRAFT", self.dept)
        user = self._make_user(
            "fin_wrong_stage", perms=["fill_central_register"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{draft_cert.id}/submit_to_finance_review/",
        )
        self.assertEqual(response.status_code, 400)

    def test_rejects_unlinked_accepted_item(self):
        InspectionItem.objects.create(
            inspection_certificate=self.cert,
            item=None,  # <-- the unlinked case
            item_description="Loose chair",
            tendered_quantity=5,
            accepted_quantity=5,
            unit_price=1000,
        )
        user = self._make_user(
            "fin_unlinked", perms=["fill_central_register"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{self.cert.id}/submit_to_finance_review/",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("linked", response.data["detail"].lower())


class ReturnToPreviousStageActionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Return Root")
        cls.dept = cls._make_location("Return Dept", parent=cls.root)

    def setUp(self):
        self.client = APIClient()

    def test_requires_reason(self):
        cert = self._make_certificate(
            "RET-NO-REASON", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        user = self._make_user(
            "ret_no_reason", perms=["review_finance"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/return_to_previous_stage/",
            {"reason": ""}, format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("reason", response.data["detail"].lower())

    def test_rejects_when_no_previous_stage_exists(self):
        cert = self._make_certificate("RET-DRAFT", self.dept)
        user = self._make_user(
            "ret_draft", perms=["fill_stock_details"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/return_to_previous_stage/",
            {"reason": "tried to rewind"}, format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("cannot be returned", response.data["detail"].lower())

    def test_finance_return_requires_review_finance_permission(self):
        cert = self._make_certificate(
            "RET-FIN-NO-PERM", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        user = self._make_user(
            "ret_fin_no_perm", perms=["fill_central_register"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/return_to_previous_stage/",
            {"reason": "wrong register"}, format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_happy_path_sets_revision_fields_and_clears_stage_audit(self):
        reviewer = self._make_user(
            "ret_fin_ok", perms=["review_finance"], department=self.dept,
        )
        cert = self._make_certificate(
            "RET-FIN-OK", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        # seed the stage audit so we can assert it gets cleared
        cert.central_store_filled_by = reviewer
        cert.central_store_filled_at = timezone.now()
        cert.finance_reviewed_by = reviewer
        cert.finance_reviewed_at = timezone.now()
        cert.save(update_fields=[
            "central_store_filled_by", "central_store_filled_at",
            "finance_reviewed_by", "finance_reviewed_at",
        ])

        self.client.force_authenticate(user=reviewer)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/return_to_previous_stage/",
            {"reason": "need corrected page numbers"}, format="json",
        )
        self.assertEqual(response.status_code, 200)
        cert.refresh_from_db()
        self.assertEqual(cert.stage, InspectionStage.CENTRAL_REGISTER)
        self.assertEqual(cert.status, "IN_PROGRESS")
        # revision request fields recorded
        self.assertEqual(cert.revision_requested_from_stage, InspectionStage.FINANCE_REVIEW)
        self.assertEqual(cert.revision_requested_reason, "need corrected page numbers")
        self.assertEqual(cert.revision_requested_by_id, reviewer.id)
        self.assertIsNotNone(cert.revision_requested_at)
        # finance-stage audit cleared; central-register audit cleared because
        # finance acceptance was undone.
        self.assertIsNone(cert.finance_reviewed_by_id)
        self.assertIsNone(cert.finance_reviewed_at)
        self.assertIsNone(cert.central_store_filled_by_id)
        self.assertIsNone(cert.central_store_filled_at)


class CancelActionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Cancel Root")
        cls.dept = cls._make_location("Cancel Dept", parent=cls.root)

    def setUp(self):
        self.client = APIClient()

    def test_cancel_requires_reason(self):
        cert = self._make_certificate(
            "CANCEL-NO-REASON", self.dept,
            stage=InspectionStage.CENTRAL_REGISTER, status="IN_PROGRESS",
        )
        user = self._make_user(
            "cancel_no_reason", perms=["review_finance"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/cancel/",
            {"reason": ""}, format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_cancel_rejects_draft_inspections(self):
        cert = self._make_certificate("CANCEL-DRAFT", self.dept)
        user = self._make_user(
            "cancel_draft", perms=["review_finance"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/cancel/",
            {"reason": "wrong contract"}, format="json",
        )
        self.assertEqual(response.status_code, 400)
        # Draft inspections should be deleted, not cancelled.
        self.assertIn("deleted", response.data["detail"].lower())

    def test_cancel_requires_review_finance_or_superuser(self):
        cert = self._make_certificate(
            "CANCEL-NO-PERM", self.dept,
            stage=InspectionStage.CENTRAL_REGISTER, status="IN_PROGRESS",
        )
        user = self._make_user(
            "cancel_no_perm", perms=["fill_central_register"], department=self.dept,
        )
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/cancel/",
            {"reason": "whatever"}, format="json",
        )
        self.assertEqual(response.status_code, 403)

    @patch("inventory.views.inspection_views.notify_inspection_rejected")
    def test_superuser_can_cancel_without_review_finance_perm(self, notify):
        cert = self._make_certificate(
            "CANCEL-SUPER", self.dept,
            stage=InspectionStage.CENTRAL_REGISTER, status="IN_PROGRESS",
        )
        admin = self._make_user("cancel_super", is_superuser=True)
        self.client.force_authenticate(user=admin)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/cancel/",
            {"reason": "superuser kill switch"}, format="json",
        )
        self.assertEqual(response.status_code, 200)
        cert.refresh_from_db()
        self.assertEqual(cert.status, "CANCELLED")
        self.assertEqual(cert.stage, InspectionStage.REJECTED)
        self.assertEqual(cert.rejected_by_id, admin.id)
        self.assertIsNotNone(cert.rejected_at)


class RejectActionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Reject Root")
        cls.dept = cls._make_location("Reject Dept", parent=cls.root)

    def setUp(self):
        self.client = APIClient()

    def test_reject_requires_reason(self):
        cert = self._make_certificate(
            "REJECT-NO-REASON", self.dept,
            stage=InspectionStage.CENTRAL_REGISTER, status="IN_PROGRESS",
        )
        user = self._make_user("reject_no_reason", is_superuser=True)
        self.client.force_authenticate(user=user)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/reject/",
            {"reason": ""}, format="json",
        )
        self.assertEqual(response.status_code, 400)

    @patch("inventory.views.inspection_views.notify_inspection_rejected")
    def test_reject_happy_path_sets_rejected_state(self, notify):
        cert = self._make_certificate(
            "REJECT-OK", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        admin = self._make_user("reject_ok_super", is_superuser=True)
        self.client.force_authenticate(user=admin)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/reject/",
            {"reason": "contract terminated"}, format="json",
        )
        self.assertEqual(response.status_code, 200)
        cert.refresh_from_db()
        self.assertEqual(cert.stage, InspectionStage.REJECTED)
        self.assertEqual(cert.status, "REJECTED")
        self.assertEqual(cert.rejection_reason, "contract terminated")

    def test_reject_refuses_already_completed(self):
        cert = self._make_certificate(
            "REJECT-DONE", self.dept,
            stage=InspectionStage.COMPLETED, status="COMPLETED",
        )
        admin = self._make_user("reject_done_super", is_superuser=True)
        self.client.force_authenticate(user=admin)
        response = self.client.post(
            f"/api/inventory/inspections/{cert.id}/reject/",
            {"reason": "too late"}, format="json",
        )
        self.assertEqual(response.status_code, 400)


class DeleteActionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Delete Root")
        cls.dept = cls._make_location("Delete Dept", parent=cls.root)

    def setUp(self):
        self.client = APIClient()

    def test_delete_rejects_non_draft_stage(self):
        cert = self._make_certificate(
            "DEL-NON-DRAFT", self.dept,
            stage=InspectionStage.STOCK_DETAILS, status="IN_PROGRESS",
        )
        admin = self._make_user("del_non_draft_super", is_superuser=True)
        self.client.force_authenticate(user=admin)
        response = self.client.delete(f"/api/inventory/inspections/{cert.id}/")
        self.assertEqual(response.status_code, 400)
        self.assertTrue(InspectionCertificate.objects.filter(id=cert.id).exists())

    def test_delete_draft_succeeds(self):
        cert = self._make_certificate("DEL-DRAFT", self.dept)
        admin = self._make_user("del_draft_super", is_superuser=True)
        self.client.force_authenticate(user=admin)
        response = self.client.delete(f"/api/inventory/inspections/{cert.id}/")
        self.assertEqual(response.status_code, 204)
        self.assertFalse(InspectionCertificate.objects.filter(id=cert.id).exists())


class AutoAssignPerishableBatchNumbersTests(InspectionWorkflowFixtureMixin, TestCase):
    """``auto_assign_perishable_batch_numbers`` seeds ``batch_number`` only for
    perishable quantity-tracked items that are missing one."""

    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Batch Root")
        cls.dept = cls._make_location("Batch Dept", parent=cls.root)
        perishable_parent = Category.objects.create(
            name="Perishable Parent", code="PER-P",
            category_type=CategoryType.PERISHABLE,
        )
        cls.perishable_sub = Category.objects.create(
            name="Perishable Sub", code="PER-S",
            parent_category=perishable_parent,
            tracking_type=TrackingType.QUANTITY,
        )
        fixed_parent = Category.objects.create(
            name="Fixed Parent", code="FIX-P",
            category_type=CategoryType.FIXED_ASSET,
        )
        cls.fixed_sub = Category.objects.create(
            name="Fixed Sub", code="FIX-S",
            parent_category=fixed_parent,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.perishable_item = Item.objects.create(
            name="Milk Carton", code="MILK",
            category=cls.perishable_sub, acct_unit="ltr",
        )
        cls.fixed_item = Item.objects.create(
            name="Office Chair", code="CHAIR",
            category=cls.fixed_sub, acct_unit="unit",
        )

    def test_assigns_batch_number_when_blank_on_perishable_quantity_item(self):
        cert = self._make_certificate(
            "BATCH-FILL", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        row = InspectionItem.objects.create(
            inspection_certificate=cert, item=self.perishable_item,
            item_description="Milk Carton", tendered_quantity=10,
            accepted_quantity=10, batch_number="",
        )

        auto_assign_perishable_batch_numbers(cert)

        row.refresh_from_db()
        self.assertEqual(row.batch_number, f"{cert.contract_no}-MILK")

    def test_preserves_batch_number_when_already_set(self):
        cert = self._make_certificate(
            "BATCH-KEEP", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        row = InspectionItem.objects.create(
            inspection_certificate=cert, item=self.perishable_item,
            item_description="Milk Carton", tendered_quantity=10,
            accepted_quantity=10, batch_number="LOT-PRESET",
        )

        auto_assign_perishable_batch_numbers(cert)

        row.refresh_from_db()
        self.assertEqual(row.batch_number, "LOT-PRESET")

    def test_skips_non_perishable_categories(self):
        cert = self._make_certificate(
            "BATCH-SKIP-NON-PERI", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        row = InspectionItem.objects.create(
            inspection_certificate=cert, item=self.fixed_item,
            item_description="Office Chair", tendered_quantity=3,
            accepted_quantity=3, batch_number="",
        )

        auto_assign_perishable_batch_numbers(cert)

        row.refresh_from_db()
        # Non-perishable items keep an empty batch_number.
        self.assertEqual(row.batch_number, "")

    def test_skips_items_with_zero_accepted_quantity(self):
        cert = self._make_certificate(
            "BATCH-SKIP-ZERO", self.dept,
            stage=InspectionStage.FINANCE_REVIEW, status="IN_PROGRESS",
        )
        row = InspectionItem.objects.create(
            inspection_certificate=cert, item=self.perishable_item,
            item_description="Milk Carton", tendered_quantity=5,
            accepted_quantity=0, rejected_quantity=5, batch_number="",
        )

        auto_assign_perishable_batch_numbers(cert)

        row.refresh_from_db()
        self.assertEqual(row.batch_number, "")


class ValidateDepartmentStockDetailsHelperTests(InspectionWorkflowFixtureMixin, TestCase):
    """``validate_department_stock_details`` is the gatekeeper between
    STOCK_DETAILS and CENTRAL_REGISTER for non-root departments."""

    @classmethod
    def setUpTestData(cls):
        cls.root = cls._make_location("Validate Root")
        cls.dept = cls._make_location("Validate Dept", parent=cls.root)

    def test_root_departments_bypass_departmental_stock_validation(self):
        cert = self._make_certificate("VAL-ROOT", self.root)
        # Root departments do not require departmental stock details.
        self.assertIsNone(validate_department_stock_details(cert))

    def test_rejects_when_department_has_no_main_store(self):
        # The post_save signal auto-creates a main store for every
        # standalone department; detach it to simulate the misconfigured
        # case the helper is meant to protect against.
        self.dept.auto_created_store = None
        self.dept.save(update_fields=["auto_created_store"])
        cert = self._make_certificate("VAL-NO-STORE", self.dept)
        errors = validate_department_stock_details(cert)
        self.assertIsNotNone(errors)
        self.assertIn("main store", errors["detail"].lower())
