"""Regression tests for audit finding H-6: inspection certificates editable at any stage.

`PATCH /inspections/{id}/` applied every validated field with `setattr`, with
no stage check. Anyone with `change_inspectioncertificate` could rewrite the
contractor, quantities or unit prices of a certificate that finance had
already reviewed, edit COMPLETED or REJECTED certificates, or send
`items: []` to delete every line.

The rules pinned here follow what the stage forms actually let each stage
owner change:

* DRAFT: anything (unchanged behaviour);
* STOCK_DETAILS (`fill_stock_details`): department stock-register fields;
* CENTRAL_REGISTER (`fill_central_register`): catalog link, central-register
  fields and lot / batch details;
* FINANCE_REVIEW (`review_finance`): finance check date and capitalization;
* every open stage: the line rejection remarks and supporting documents;
* SIGNED_CERTIFICATE, COMPLETED, REJECTED: no edits.

Fields the client re-sends with unchanged values are accepted, because the
stage forms always send the whole line.
"""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    InspectionItem,
    Item,
    Location,
    LocationType,
    StockRegister,
    TrackingType,
)
from inventory.models.inspection_model import InspectionStage
from inventory.tests_inspection_workflow import InspectionWorkflowFixtureMixin


class InspectionStageEditGuardTests(InspectionWorkflowFixtureMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        root = cls._make_location('Guard Root')
        cls.dept = cls._make_location('Guard Dept', parent=root)
        parent = Category.objects.create(name='Guard Parent', category_type=CategoryType.CONSUMABLE)
        cls.category = Category.objects.create(
            name='Guard Child', parent_category=parent,
            category_type=CategoryType.CONSUMABLE, tracking_type=TrackingType.QUANTITY,
        )
        cls.catalog_item = Item.objects.create(
            name='Guard Toner', code='GUARD-TONER', category=cls.category, acct_unit='unit',
        )
        store = Location.objects.create(
            name='Guard Store', location_type=LocationType.STORE, parent_location=root, is_store=True,
        )
        cls.register = StockRegister.objects.create(register_number='GUARD-SR-1', store=store)

    def setUp(self):
        self.client = APIClient()
        self.stock_filler = self._make_user('guard-stock', perms=['fill_stock_details'], department=self.dept)
        self.central_clerk = self._make_user('guard-central', perms=['fill_central_register'], department=self.dept)
        self.finance = self._make_user('guard-finance', perms=['review_finance'], department=self.dept)
        self.initiator = self._make_user('guard-initiator', perms=['initiate_inspection'], department=self.dept)
        self.clerk = self._make_user('guard-clerk', department=self.dept)

    # ---- helpers -------------------------------------------------------------

    def _cert(self, stage, status='IN_PROGRESS', contract_no=None):
        cert = self._make_certificate(contract_no or f'GUARD-{stage}', self.dept, stage=stage, status=status)
        InspectionItem.objects.create(
            inspection_certificate=cert, item_description='Toner cartridge',
            tendered_quantity=3, accepted_quantity=2, rejected_quantity=1,
            unit_price=Decimal('10.00'), remarks='one damaged',
        )
        return cert

    def _line_payload(self, line, **changes):
        """The whole line, as buildStageItemsPayload sends it (blanks as null)."""
        payload = {
            'id': line.id,
            'item': line.item_id,
            'item_description': line.item_description,
            'item_specifications': line.item_specifications or None,
            'tendered_quantity': line.tendered_quantity,
            'accepted_quantity': line.accepted_quantity,
            'rejected_quantity': line.rejected_quantity,
            'unit_price': str(line.unit_price),
            'remarks': line.remarks or None,
            'stock_register': line.stock_register_id,
            'stock_register_no': line.stock_register_no or None,
            'stock_register_page_no': line.stock_register_page_no or None,
            'stock_entry_date': line.stock_entry_date.isoformat() if line.stock_entry_date else None,
        }
        payload.update(changes)
        return payload

    def _patch(self, user, cert, data):
        self.client.force_authenticate(user)
        return self.client.patch(f'/api/inventory/inspections/{cert.id}/', data, format='json')

    def _line(self, cert):
        return cert.items.get()

    # ---- the exploit ---------------------------------------------------------

    def test_header_cannot_be_rewritten_after_draft(self):
        for user, stage in ((self.stock_filler, InspectionStage.STOCK_DETAILS),
                            (self.central_clerk, InspectionStage.CENTRAL_REGISTER),
                            (self.finance, InspectionStage.FINANCE_REVIEW)):
            with self.subTest(stage=stage):
                cert = self._cert(stage)
                resp = self._patch(user, cert, {'contractor_name': 'Shell Supplier', 'department': self.dept.id})
                self.assertEqual(resp.status_code, 400, resp.data)
                cert.refresh_from_db()
                self.assertEqual(cert.contractor_name, 'Workflow Supplier')

    def test_quantities_and_prices_cannot_change_after_draft(self):
        for user, stage in ((self.stock_filler, InspectionStage.STOCK_DETAILS),
                            (self.central_clerk, InspectionStage.CENTRAL_REGISTER),
                            (self.finance, InspectionStage.FINANCE_REVIEW)):
            with self.subTest(stage=stage):
                cert = self._cert(stage)
                line = self._line(cert)
                resp = self._patch(user, cert, {'items': [
                    self._line_payload(line, accepted_quantity=3, rejected_quantity=0, unit_price='99999.00'),
                ]})
                self.assertEqual(resp.status_code, 400, resp.data)
                line.refresh_from_db()
                self.assertEqual((line.accepted_quantity, line.unit_price), (2, Decimal('10.00')))

    def test_earlier_stage_fields_cannot_be_rewritten_by_a_later_stage(self):
        cert = self._cert(InspectionStage.FINANCE_REVIEW)
        line = self._line(cert)

        resp = self._patch(self.finance, cert, {'items': [
            self._line_payload(line, stock_register=self.register.id, stock_register_page_no='77'),
        ]})

        self.assertEqual(resp.status_code, 400, resp.data)
        line.refresh_from_db()
        self.assertIsNone(line.stock_register_id)

    def test_empty_items_list_does_not_delete_lines_after_draft(self):
        for user, stage in ((self.stock_filler, InspectionStage.STOCK_DETAILS),
                            (self.central_clerk, InspectionStage.CENTRAL_REGISTER)):
            with self.subTest(stage=stage):
                cert = self._cert(stage)
                resp = self._patch(user, cert, {'items': []})
                self.assertEqual(resp.status_code, 400, resp.data)
                self.assertEqual(cert.items.count(), 1)

    def test_lines_cannot_be_added_after_draft(self):
        cert = self._cert(InspectionStage.STOCK_DETAILS)
        line = self._line(cert)

        resp = self._patch(self.stock_filler, cert, {'items': [
            self._line_payload(line),
            {'item_description': 'Extra line', 'tendered_quantity': 5, 'accepted_quantity': 5,
             'rejected_quantity': 0, 'unit_price': '1.00'},
        ]})

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertEqual(cert.items.count(), 1)

    def test_user_without_the_current_stage_permission_cannot_edit(self):
        cert = self._cert(InspectionStage.STOCK_DETAILS)
        line = self._line(cert)
        for user in (self.clerk, self.central_clerk, self.finance):
            with self.subTest(user=user.username):
                resp = self._patch(user, cert, {'items': [
                    self._line_payload(line, stock_register=self.register.id, stock_register_page_no='5'),
                ]})
                self.assertEqual(resp.status_code, 403, resp.data)
        line.refresh_from_db()
        self.assertIsNone(line.stock_register_id)

    def test_closed_or_signed_certificates_cannot_be_edited_even_by_superuser(self):
        root = self._make_user('guard-root', is_superuser=True)
        for stage, status in ((InspectionStage.SIGNED_CERTIFICATE, 'IN_PROGRESS'),
                              (InspectionStage.COMPLETED, 'COMPLETED'),
                              (InspectionStage.REJECTED, 'REJECTED')):
            with self.subTest(stage=stage):
                cert = self._cert(stage, status=status)
                resp = self._patch(root, cert, {'remarks': 'edited after the fact'})
                self.assertEqual(resp.status_code, 400, resp.data)
                cert.refresh_from_db()
                self.assertEqual(cert.remarks, '')

    # ---- what each stage owner must still be able to do ---------------------

    def test_draft_can_still_be_edited_freely(self):
        cert = self._cert(InspectionStage.DRAFT, status='DRAFT')
        line = self._line(cert)

        resp = self._patch(self.initiator, cert, {
            'contractor_name': 'Corrected Supplier',
            'items': [
                {**self._line_payload(line), 'accepted_quantity': 3, 'rejected_quantity': 0, 'unit_price': '12.50'},
                {'item_description': 'Second line', 'tendered_quantity': 1, 'accepted_quantity': 1,
                 'rejected_quantity': 0, 'unit_price': '4.00'},
            ],
        })

        self.assertEqual(resp.status_code, 200, resp.data)
        cert.refresh_from_db()
        self.assertEqual(cert.contractor_name, 'Corrected Supplier')
        self.assertEqual(cert.items.count(), 2)

    def test_stock_stage_owner_can_record_stock_register_with_the_full_line(self):
        cert = self._cert(InspectionStage.STOCK_DETAILS)
        line = self._line(cert)

        resp = self._patch(self.stock_filler, cert, {'items': [self._line_payload(
            line, stock_register=self.register.id, stock_register_no='GUARD-SR-1',
            stock_register_page_no='42', stock_entry_date='2026-12-01',
        )]})

        self.assertEqual(resp.status_code, 200, resp.data)
        line.refresh_from_db()
        self.assertEqual((line.stock_register_id, line.stock_register_page_no), (self.register.id, '42'))

    def test_central_stage_owner_can_link_catalog_item_and_central_register(self):
        cert = self._cert(InspectionStage.CENTRAL_REGISTER)
        line = self._line(cert)

        resp = self._patch(self.central_clerk, cert, {'items': [self._line_payload(
            line, item=self.catalog_item.id, central_register=self.register.id,
            central_register_no='GUARD-SR-1', central_register_page_no='156',
            batch_number=None, manufactured_date=None, expiry_date=None,
        )]})

        self.assertEqual(resp.status_code, 200, resp.data)
        line.refresh_from_db()
        self.assertEqual((line.item_id, line.central_register_page_no), (self.catalog_item.id, '156'))

    def test_finance_owner_can_set_check_date_and_capitalization(self):
        cert = self._cert(InspectionStage.FINANCE_REVIEW)
        line = self._line(cert)

        resp = self._patch(self.finance, cert, {
            'finance_check_date': '2026-12-02',
            'items': [self._line_payload(
                line, central_register=None, central_register_no=None, central_register_page_no=None,
                batch_number=None, manufactured_date=None, expiry_date=None,
                depreciation_asset_class=None, capitalization_cost=None, capitalization_date=None,
            )],
        })

        self.assertEqual(resp.status_code, 200, resp.data)
        cert.refresh_from_db()
        self.assertEqual(cert.finance_check_date.isoformat(), '2026-12-02')

    def test_stage_owner_can_edit_rejection_remarks(self):
        cert = self._cert(InspectionStage.STOCK_DETAILS)
        line = self._line(cert)

        resp = self._patch(self.stock_filler, cert, {'items': [
            self._line_payload(line, remarks='one cartridge cracked'),
        ]})

        self.assertEqual(resp.status_code, 200, resp.data)
        line.refresh_from_db()
        self.assertEqual(line.remarks, 'one cartridge cracked')

    def test_superuser_can_still_correct_an_open_stage(self):
        root = self._make_user('guard-root-open', is_superuser=True)
        cert = self._cert(InspectionStage.FINANCE_REVIEW)

        resp = self._patch(root, cert, {'contractor_name': 'Admin Correction'})

        self.assertEqual(resp.status_code, 200, resp.data)
