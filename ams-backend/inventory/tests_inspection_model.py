"""Unit tests for InspectionCertificate / InspectionItem / InspectionDocument
model-layer invariants (defaults, ``clean()`` validation, string representations,
``Meta`` permissions, and the unique-contract-no constraint).

These complement :mod:`tests_inspection_workflow` which focuses on the
viewset-level stage transitions. Tests here never hit the HTTP layer.
"""
from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from inventory.models import (
    InspectionCertificate,
    InspectionDocument,
    InspectionItem,
    Location,
    LocationType,
)
from inventory.models.inspection_model import InspectionStage


class InspectionFixtureMixin:
    """Minimal shared fixtures — no HTTP, no serializers."""

    @classmethod
    def _make_department(cls, name="Model Dept", *, parent=None):
        return Location.objects.create(
            name=name,
            location_type=LocationType.DEPARTMENT,
            parent_location=parent,
            is_standalone=True,
        )

    @classmethod
    def _make_certificate(cls, contract_no, department, **overrides):
        today = timezone.now().date()
        defaults = dict(
            date=today,
            contract_no=contract_no,
            contract_date=today,
            contractor_name="Model Supplier",
            contractor_address="Block C",
            indenter="Model Indenter",
            indent_no=f"IND-{contract_no}",
            department=department,
            date_of_delivery=today,
            delivery_type="FULL",
            remarks="",
            inspected_by="Model Inspector",
            date_of_inspection=today,
            consignee_name="Model Consignee",
            consignee_designation="Manager",
        )
        defaults.update(overrides)
        return InspectionCertificate.objects.create(**defaults)


class InspectionCertificateDefaultsTests(InspectionFixtureMixin, TestCase):
    def setUp(self):
        self.dept = self._make_department()

    def test_fresh_certificate_is_draft(self):
        cert = self._make_certificate("MODEL-DRAFT", self.dept)
        self.assertEqual(cert.stage, InspectionStage.DRAFT)
        self.assertEqual(cert.status, "DRAFT")

    def test_fresh_certificate_sets_initiated_at_via_auto_now_add(self):
        cert = self._make_certificate("MODEL-TS", self.dept)
        self.assertIsNotNone(cert.initiated_at)
        self.assertIsNotNone(cert.created_at)
        self.assertIsNotNone(cert.updated_at)

    def test_delivery_type_defaults_to_full(self):
        cert = self._make_certificate("MODEL-DELIVERY", self.dept)
        self.assertEqual(cert.delivery_type, "FULL")

    def test_contract_no_uniqueness_is_enforced(self):
        self._make_certificate("MODEL-UNIQUE", self.dept)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_certificate("MODEL-UNIQUE", self.dept)

    def test_string_representation_includes_contract_no_and_stage(self):
        cert = self._make_certificate("MODEL-STR", self.dept)
        rendered = str(cert)
        self.assertIn("MODEL-STR", rendered)
        self.assertIn(cert.stage, rendered)


class InspectionItemCleanTests(InspectionFixtureMixin, TestCase):
    """``InspectionItem.clean()`` enforces that the accepted + rejected
    quantities never exceed the tendered quantity. This is the
    ``storekeeper-mistake`` guard and must stay enforced."""

    @classmethod
    def setUpTestData(cls):
        cls.dept = cls._make_department(name="Clean Dept")
        cls.cert = cls._make_certificate.__func__(cls, "CLEAN-TEST", cls.dept)

    def test_clean_allows_exact_tendered_split(self):
        row = InspectionItem(
            inspection_certificate=self.cert,
            item_description="Inkjet toner",
            tendered_quantity=10,
            accepted_quantity=7,
            rejected_quantity=3,
        )
        # Should not raise.
        row.clean()

    def test_clean_allows_less_than_tendered(self):
        row = InspectionItem(
            inspection_certificate=self.cert,
            item_description="Loose change",
            tendered_quantity=10,
            accepted_quantity=5,
            rejected_quantity=1,
        )
        row.clean()  # under-quota is fine (balance is pending / in transit)

    def test_clean_rejects_over_tendered_total(self):
        row = InspectionItem(
            inspection_certificate=self.cert,
            item_description="Over the limit",
            tendered_quantity=10,
            accepted_quantity=8,
            rejected_quantity=5,  # 8 + 5 > 10
        )
        with self.assertRaises(ValidationError):
            row.clean()

    def test_clean_rejects_accepted_only_over_tendered(self):
        row = InspectionItem(
            inspection_certificate=self.cert,
            item_description="Fat finger accepted",
            tendered_quantity=5,
            accepted_quantity=6,
            rejected_quantity=0,
        )
        with self.assertRaises(ValidationError):
            row.clean()


class InspectionItemStringAndCascadeTests(InspectionFixtureMixin, TestCase):
    def setUp(self):
        self.dept = self._make_department(name="Cascade Dept")
        self.cert = self._make_certificate("CASCADE-CERT", self.dept)

    def test_string_representation(self):
        row = InspectionItem.objects.create(
            inspection_certificate=self.cert,
            item_description="Short label",
            tendered_quantity=1,
            accepted_quantity=1,
        )
        self.assertIn("Short label", str(row))
        self.assertIn(self.cert.contract_no, str(row))

    def test_string_representation_truncates_long_description(self):
        row = InspectionItem.objects.create(
            inspection_certificate=self.cert,
            item_description="x" * 100,
            tendered_quantity=1,
            accepted_quantity=1,
        )
        # per the model: description[:50]
        self.assertIn("x" * 50, str(row))

    def test_deleting_certificate_cascades_to_items(self):
        row = InspectionItem.objects.create(
            inspection_certificate=self.cert,
            item_description="Casualty",
            tendered_quantity=1,
            accepted_quantity=1,
        )
        row_id = row.id
        # Direct ORM delete bypasses the viewset DRAFT-only guard.
        self.cert.delete()
        self.assertFalse(InspectionItem.objects.filter(id=row_id).exists())

    def test_deleting_certificate_cascades_to_documents(self):
        doc = InspectionDocument.objects.create(
            inspection_certificate=self.cert,
            file="inspection_docs/sample.pdf",
            label="sample",
        )
        doc_id = doc.id
        self.cert.delete()
        self.assertFalse(InspectionDocument.objects.filter(id=doc_id).exists())


class InspectionCustomPermissionsTests(InspectionFixtureMixin, TestCase):
    """The workflow depends on five custom permissions being installed on
    :class:`InspectionCertificate`. If any of these is accidentally removed
    from ``Meta.permissions``, the viewset actions silently stop working for
    scoped users — guard the installation shape."""

    def test_required_custom_permissions_are_installed(self):
        expected = {
            "initiate_inspection",
            "fill_stock_details",
            "fill_central_register",
            "review_finance",
            "view_all_inspections",
        }
        installed = set(
            Permission.objects.filter(
                content_type__app_label="inventory",
                content_type__model="inspectioncertificate",
            ).values_list("codename", flat=True)
        )
        self.assertTrue(expected.issubset(installed),
                        f"Missing inspection perms: {expected - installed}")


class InspectionCertificateOrderingTests(InspectionFixtureMixin, TestCase):
    def test_default_ordering_is_newest_created_first(self):
        dept = self._make_department(name="Order Dept")
        older = self._make_certificate("ORD-OLD", dept)
        # Force a distinct created_at via update since auto_now_add bypasses
        # on direct assignment at create time on some backends.
        InspectionCertificate.objects.filter(id=older.id).update(
            created_at=older.created_at.replace(year=older.created_at.year - 1),
        )
        newer = self._make_certificate("ORD-NEW", dept)

        ordered_ids = list(
            InspectionCertificate.objects
            .filter(id__in=[older.id, newer.id])
            .values_list("id", flat=True)
        )
        self.assertEqual(ordered_ids, [newer.id, older.id])
