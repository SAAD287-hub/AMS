"""Stage 5: the signed Inspection Certificate.

Finance approval no longer completes an inspection; it moves it to
SIGNED_CERTIFICATE. Stage 5 is owned by people, not a role: only whoever
initiated the inspection or entered its stock details, or an admin (superuser
or "System Admin" group), may upload the signed certificate, complete, or
return it. An ordinary supporting document does not satisfy the gate, and a
copy signed before a return-to-finance no longer counts.
"""
from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from inventory.models import (
    InspectionCertificate,
    InspectionDocument,
    InspectionDocumentType,
    Location,
    LocationType,
)
from inventory.models.inspection_model import InspectionStage


def _pdf(name="signed.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.4 signed", content_type="application/pdf")


class SignedCertificateStageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name="Gate Root",
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.department = Location.objects.create(
            name="Gate Department",
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )

    def setUp(self):
        self.client = APIClient()
        self.initiator = self._user("gate_initiator", "initiate_inspection")
        self.stock_filler = self._user("gate_stock", "fill_stock_details")
        self.finance = self._user("gate_finance", "review_finance")

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label="inventory", codename=codename)

    def _user(self, username, *extra_codenames):
        user = User.objects.create_user(username=username, password="pw")
        for codename in (
            "view_inspectioncertificate",
            "change_inspectioncertificate",
            "view_all_inspections",
            *extra_codenames,
        ):
            user.user_permissions.add(self._perm(codename))
        user.profile.assigned_locations.add(self.department)
        return user

    def _certificate(self, *, stage, initiated_by=None, stock_filled_by=None):
        today = timezone.now().date()
        return InspectionCertificate.objects.create(
            date=today,
            contract_no=f"IC-GATE-{stage}-{InspectionCertificate.objects.count()}",
            contract_date=today,
            contractor_name="Gate Supplier",
            contractor_address="Block A",
            indenter="Gate Indenter",
            indent_no=f"IND-GATE-{stage}",
            department=self.department,
            date_of_delivery=today,
            delivery_type="FULL",
            remarks="",
            inspected_by="Gate Inspector",
            date_of_inspection=today,
            consignee_name="Gate Consignee",
            consignee_designation="Manager",
            stage=stage,
            status="IN_PROGRESS",
            initiated_by=self.initiator if initiated_by is None else initiated_by,
            stock_filled_by=self.stock_filler if stock_filled_by is None else stock_filled_by,
        )

    def _post(self, user, certificate, action, data=None, fmt=None):
        self.client.force_authenticate(user=user)
        kwargs = {"format": fmt} if fmt else {}
        return self.client.post(
            f"/api/inventory/inspections/{certificate.id}/{action}/", data or {}, **kwargs
        )

    def _upload(self, certificate, user=None):
        return self._post(user or self.initiator, certificate, "signed-certificate", {"file": _pdf()}, "multipart")

    # --- finance approval no longer completes ---------------------------------

    def test_finance_approval_moves_to_stage_five_not_completed(self):
        certificate = self._certificate(stage=InspectionStage.FINANCE_REVIEW)

        response = self._post(self.finance, certificate, "submit_to_signed_certificate")

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.SIGNED_CERTIFICATE)
        self.assertEqual(certificate.status, "IN_PROGRESS")
        self.assertEqual(certificate.finance_reviewed_by, self.finance)
        self.assertIsNotNone(certificate.finance_check_date)
        self.assertIsNone(certificate.completed_at)

    def test_complete_is_refused_from_finance_review(self):
        certificate = self._certificate(stage=InspectionStage.FINANCE_REVIEW)

        response = self._post(self.initiator, certificate, "complete")

        self.assertIn(response.status_code, (400, 403))
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.FINANCE_REVIEW)

    def test_finance_approval_needs_review_finance(self):
        certificate = self._certificate(stage=InspectionStage.FINANCE_REVIEW)

        response = self._post(self.initiator, certificate, "submit_to_signed_certificate")

        self.assertEqual(response.status_code, 403)

    # --- who owns stage 5 --------------------------------------------------------

    def test_initiator_uploads_then_completes(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)

        upload = self._upload(certificate)

        self.assertEqual(upload.status_code, 201, upload.data)
        self.assertTrue(upload.data["can_act_signed_certificate"])
        document = InspectionDocument.objects.get(inspection_certificate=certificate)
        self.assertEqual(document.doc_type, InspectionDocumentType.SIGNED_CERTIFICATE)
        self.assertEqual(document.uploaded_by, self.initiator)

        response = self._post(self.initiator, certificate, "complete")

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.COMPLETED)
        self.assertEqual(certificate.status, "COMPLETED")
        self.assertEqual(certificate.completed_by, self.initiator)
        self.assertIsNotNone(certificate.completed_at)

    def test_stock_details_filler_may_also_act(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)

        self.assertEqual(self._upload(certificate, user=self.stock_filler).status_code, 201)
        self.assertEqual(self._post(self.stock_filler, certificate, "complete").status_code, 200)

    def test_root_inspection_without_stock_details_is_owned_by_the_initiator(self):
        """Root-level inspections skip stock details; the initiator alone owns stage 5."""
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)
        InspectionCertificate.objects.filter(pk=certificate.pk).update(stock_filled_by=None)

        self.assertEqual(self._upload(certificate, user=self.stock_filler).status_code, 403)

        self.assertEqual(self._upload(certificate).status_code, 201)

    def test_finance_and_other_users_cannot_act_even_with_every_permission(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)
        outsider = self._user("gate_outsider", "initiate_inspection", "fill_stock_details",
                              "fill_central_register", "review_finance", "add_inspectioncertificate")

        for user in (self.finance, outsider):
            with self.subTest(user=user.username):
                upload = self._upload(certificate, user=user)
                self.assertEqual(upload.status_code, 403)
                self.assertIn("initiated this inspection", str(upload.data["detail"]))
                self.assertEqual(self._post(user, certificate, "complete").status_code, 403)
                self.assertEqual(
                    self._post(user, certificate, "return_to_previous_stage", {"reason": "x"}).status_code, 403
                )

        self.assertFalse(InspectionDocument.objects.filter(inspection_certificate=certificate).exists())
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.SIGNED_CERTIFICATE)

    def test_admins_can_act(self):
        superuser = User.objects.create_superuser("gate_super", "s@example.com", "pw")
        system_admin = self._user("gate_sysadmin")
        system_admin.groups.add(Group.objects.get_or_create(name="System Admin")[0])

        for admin in (superuser, system_admin):
            with self.subTest(user=admin.username):
                certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)
                self.assertEqual(self._upload(certificate, user=admin).status_code, 201)
                self.assertEqual(self._post(admin, certificate, "complete").status_code, 200)

    def test_serializer_tells_each_user_whether_they_own_stage_five(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)

        for user, expected in ((self.initiator, True), (self.stock_filler, True), (self.finance, False)):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user=user)
                detail = self.client.get(f"/api/inventory/inspections/{certificate.id}/")
                self.assertEqual(detail.data["can_act_signed_certificate"], expected)
                listing = self.client.get("/api/inventory/inspections/")
                rows = listing.data["results"] if isinstance(listing.data, dict) else listing.data
                row = next(r for r in rows if r["id"] == certificate.id)
                self.assertEqual(row["can_act_signed_certificate"], expected)

    # --- the gate itself ----------------------------------------------------------

    def test_complete_is_refused_without_a_signed_certificate(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)

        response = self._post(self.initiator, certificate, "complete")

        self.assertEqual(response.status_code, 400)
        self.assertIn("signed inspection certificate", str(response.data).lower())

    def test_a_supporting_document_does_not_satisfy_the_gate(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)
        InspectionDocument.objects.create(
            inspection_certificate=certificate,
            file=_pdf("invoice.pdf"),
            label="Invoice",
            doc_type=InspectionDocumentType.SUPPORTING,
        )

        self.assertEqual(self._post(self.initiator, certificate, "complete").status_code, 400)

    def test_upload_is_refused_during_finance_review(self):
        certificate = self._certificate(stage=InspectionStage.FINANCE_REVIEW)

        response = self._upload(certificate)

        self.assertIn(response.status_code, (400, 403))
        self.assertFalse(InspectionDocument.objects.filter(inspection_certificate=certificate).exists())

    def test_upload_without_a_file_is_rejected(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)

        response = self._post(self.initiator, certificate, "signed-certificate", {}, "multipart")

        self.assertEqual(response.status_code, 400)

    def test_reupload_keeps_earlier_copies(self):
        certificate = self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)
        self._upload(certificate)
        self._upload(certificate)

        self.assertEqual(
            InspectionDocument.objects.filter(
                inspection_certificate=certificate,
                doc_type=InspectionDocumentType.SIGNED_CERTIFICATE,
            ).count(),
            2,
        )

    def test_stage_five_returns_to_finance_and_undoes_the_approval(self):
        certificate = self._certificate(stage=InspectionStage.FINANCE_REVIEW)
        self._post(self.finance, certificate, "submit_to_signed_certificate")

        response = self._post(self.initiator, certificate, "return_to_previous_stage", {"reason": "Wrong amount"})

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.FINANCE_REVIEW)
        self.assertIsNone(certificate.finance_reviewed_by)
        self.assertEqual(certificate.revision_requested_from_stage, InspectionStage.SIGNED_CERTIFICATE)

    def test_certificate_signed_before_a_return_to_finance_no_longer_counts(self):
        """Figures can change during a second finance review; the old signature
        covered the old figures, so a fresh upload is required."""
        certificate = self._certificate(stage=InspectionStage.FINANCE_REVIEW)
        self._post(self.finance, certificate, "submit_to_signed_certificate")
        self.assertEqual(self._upload(certificate).status_code, 201)

        self._post(self.initiator, certificate, "return_to_previous_stage", {"reason": "Cost was wrong"})
        reapproval = self._post(self.finance, certificate, "submit_to_signed_certificate")
        self.assertEqual(reapproval.status_code, 200, reapproval.data)

        self.assertEqual(self._post(self.initiator, certificate, "complete").status_code, 400)

        self.assertEqual(self._upload(certificate).status_code, 201)
        fresh = self._post(self.initiator, certificate, "complete")
        self.assertEqual(fresh.status_code, 200, fresh.data)

    def test_stage_five_alert_and_notification_go_to_the_owners(self):
        from notifications.services import build_user_alerts

        self._certificate(stage=InspectionStage.SIGNED_CERTIFICATE)

        def has_alert(user):
            return any(a["key"] == "inspections-signed-certificate" for a in build_user_alerts(user))

        self.assertTrue(has_alert(self.initiator))
        self.assertTrue(has_alert(self.stock_filler))
        self.assertFalse(has_alert(self.finance))
