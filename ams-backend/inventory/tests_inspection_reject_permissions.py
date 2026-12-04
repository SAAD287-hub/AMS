"""Regression tests for audit finding H-7: inspection `reject` needed no stage permission.

`POST /inspections/{id}/reject/` only went through the generic
`change_inspectioncertificate` check. Any user holding that, and able to see
the certificate, could permanently reject it at any stage (REJECTED cannot be
reopened), e.g. a clerk killing a certificate that is waiting on finance.
`reject` also skipped the provisional-item cleanup that `cancel` performs.

Reject now follows the same stage ownership as `return_to_previous_stage`:
the holder of the current stage's permission (or the stage-5 owner at
SIGNED_CERTIFICATE), plus finance reviewers and superusers, who can already
cancel at any stage.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import Category, CategoryType, Item, TrackingType
from inventory.models.inspection_model import InspectionStage
from inventory.tests_inspection_workflow import InspectionWorkflowFixtureMixin


class InspectionRejectPermissionTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        root = cls._make_location('Reject Root')
        cls.dept = cls._make_location('Reject Dept', parent=root)

    def setUp(self):
        self.client = APIClient()

    def _cert(self, contract_no, stage, status='IN_PROGRESS'):
        return self._make_certificate(contract_no, self.dept, stage=stage, status=status)

    def _reject(self, user, cert):
        self.client.force_authenticate(user)
        return self.client.post(
            f'/api/inventory/inspections/{cert.id}/reject/', {'reason': 'not acceptable'}, format='json',
        )

    # ---- the exploit ---------------------------------------------------------

    def test_change_permission_alone_cannot_reject(self):
        clerk = self._make_user('reject-clerk', department=self.dept)
        for stage in (InspectionStage.DRAFT, InspectionStage.STOCK_DETAILS, InspectionStage.CENTRAL_REGISTER,
                      InspectionStage.FINANCE_REVIEW, InspectionStage.SIGNED_CERTIFICATE):
            with self.subTest(stage=stage):
                cert = self._cert(f'REJ-CLERK-{stage}', stage)
                resp = self._reject(clerk, cert)
                self.assertEqual(resp.status_code, 403, resp.data)
                cert.refresh_from_db()
                self.assertEqual(cert.stage, stage)

    def test_other_stage_permission_cannot_reject_a_later_stage(self):
        stock_filler = self._make_user('reject-stock', perms=['fill_stock_details'], department=self.dept)
        central_clerk = self._make_user('reject-central', perms=['fill_central_register'], department=self.dept)
        cases = [
            (stock_filler, InspectionStage.CENTRAL_REGISTER),
            (stock_filler, InspectionStage.FINANCE_REVIEW),
            (central_clerk, InspectionStage.FINANCE_REVIEW),
            (central_clerk, InspectionStage.STOCK_DETAILS),
        ]
        for user, stage in cases:
            with self.subTest(user=user.username, stage=stage):
                cert = self._cert(f'REJ-{user.username}-{stage}', stage)
                resp = self._reject(user, cert)
                self.assertEqual(resp.status_code, 403, resp.data)
                cert.refresh_from_db()
                self.assertEqual(cert.stage, stage)

    def test_reject_cleans_up_unlinked_provisional_items_like_cancel(self):
        parent = Category.objects.create(name='Reject Parent', category_type=CategoryType.FIXED_ASSET)
        child = Category.objects.create(
            name='Reject Child', parent_category=parent,
            category_type=CategoryType.FIXED_ASSET, tracking_type=TrackingType.INDIVIDUAL,
        )
        cert = self._cert('REJ-PROVISIONAL', InspectionStage.STOCK_DETAILS)
        provisional = Item.objects.create(
            name='Reject Provisional Item', code='REJ-PROV-1', category=child, acct_unit='unit',
            is_provisional=True, provisional_inspection=cert,
        )
        line = cert.items.create(
            item=provisional, item_description='Reject Provisional Item',
            tendered_quantity=1, accepted_quantity=1, rejected_quantity=0, unit_price='5.00',
        )
        filler = self._make_user('reject-stock-owner', perms=['fill_stock_details'], department=self.dept)

        resp = self._reject(filler, cert)

        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertFalse(Item.objects.filter(pk=provisional.pk).exists())
        line.refresh_from_db()
        self.assertIsNone(line.item_id)
        self.assertEqual(line.item_description, 'Reject Provisional Item')

    # ---- stage owners and admins keep the ability ---------------------------

    def test_current_stage_owner_can_reject(self):
        cases = [
            ('initiate_inspection', InspectionStage.DRAFT),
            ('fill_stock_details', InspectionStage.STOCK_DETAILS),
            ('fill_central_register', InspectionStage.CENTRAL_REGISTER),
            ('review_finance', InspectionStage.FINANCE_REVIEW),
        ]
        for codename, stage in cases:
            with self.subTest(stage=stage):
                user = self._make_user(f'reject-owner-{stage}', perms=[codename], department=self.dept)
                cert = self._cert(f'REJ-OWNER-{stage}', stage)
                resp = self._reject(user, cert)
                self.assertEqual(resp.status_code, 200, resp.data)
                cert.refresh_from_db()
                self.assertEqual(cert.stage, InspectionStage.REJECTED)
                self.assertEqual(cert.status, 'REJECTED')
                self.assertEqual(cert.rejection_stage, stage)

    def test_signed_certificate_owner_can_reject(self):
        initiator = self._make_user('reject-initiator', department=self.dept)
        cert = self._cert('REJ-SIGNED', InspectionStage.SIGNED_CERTIFICATE)
        cert.initiated_by = initiator
        cert.save(update_fields=['initiated_by'])

        resp = self._reject(initiator, cert)

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_finance_reviewer_can_reject_at_any_open_stage(self):
        finance = self._make_user('reject-finance', perms=['review_finance'], department=self.dept)
        cert = self._cert('REJ-FIN-STOCK', InspectionStage.STOCK_DETAILS)

        resp = self._reject(finance, cert)

        self.assertEqual(resp.status_code, 200, resp.data)

    def test_superuser_can_reject(self):
        root = self._make_user('reject-root', is_superuser=True)
        cert = self._cert('REJ-ROOT', InspectionStage.CENTRAL_REGISTER)

        resp = self._reject(root, cert)

        self.assertEqual(resp.status_code, 200, resp.data)
