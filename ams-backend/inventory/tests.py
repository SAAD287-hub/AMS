# pyright: reportAttributeAccessIssue=false
import json
from datetime import timedelta

import fitz
from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.http import QueryDict
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from inventory.models import (
    Category,
    CategoryType,
    InspectionCertificate,
    InspectionItem,
    InspectionStage,
    Item,
    ItemBatch,
    ItemInstance,
    Location,
    LocationTag,
    LocationType,
    Person,
    AllocationStatus,
    StockAllocation,
    StockRecord,
    StockCorrectionRequest,
    StockEntry,
    StockEntryItem,
    StockRegister,
    TrackingType,
)
from inventory.serializers.inspection_serializer import InspectionCertificateSerializer

from ams.permissions_manifest import MODULES, READ_PERMS
from user_management.services.capability_service import resolve_selections_to_codenames
from user_management.signals import EXPLICIT_PERMISSION_IMPLICATIONS


def _complete_through_signed_certificate(client, user, certificate):
    """Drive a FINANCE_REVIEW inspection to COMPLETED the way the UI does.

    Finance approval moves it to stage 5 (Signed Certificate); the signed copy
    is attached; then stage 5 completes it. Tests here are about *other*
    completion effects (batch numbering, finance dates, provisional items), so
    the upload itself is done directly.
    """
    from django.core.files.uploadedfile import SimpleUploadedFile
    from inventory.models import InspectionDocument, InspectionDocumentType

    approve = client.post(f'/api/inventory/inspections/{certificate.id}/submit_to_signed_certificate/')
    assert approve.status_code == 200, approve.data

    # Stage 5 belongs to the initiator / stock-details filler (or an admin).
    # Make the test's user the initiator if they aren't already an owner.
    certificate.refresh_from_db()
    if not certificate.can_act_signed_certificate(user):
        type(certificate).objects.filter(pk=certificate.pk).update(initiated_by=user)

    InspectionDocument.objects.create(
        inspection_certificate=certificate,
        file=SimpleUploadedFile('signed.pdf', b'%PDF-1.4 test', content_type='application/pdf'),
        label='Signed Inspection Certificate',
        doc_type=InspectionDocumentType.SIGNED_CERTIFICATE,
    )
    return client.post(f'/api/inventory/inspections/{certificate.id}/complete/')


class CategoryDomainPermissionBootstrapTests(TestCase):
    def test_category_domain_permissions_exist(self):
        perms = set(
            Permission.objects.filter(content_type__app_label='inventory').values_list('codename', flat=True)
        )

        self.assertTrue(
            {
                'view_categories',
                'create_categories',
                'edit_categories',
                'delete_categories',
            }.issubset(perms)
        )


class ItemDomainPermissionBootstrapTests(TestCase):
    def test_item_domain_permissions_exist(self):
        perms = set(
            Permission.objects.filter(content_type__app_label='inventory').values_list('codename', flat=True)
        )

        self.assertTrue(
            {
                'view_items',
                'create_items',
                'edit_items',
                'delete_items',
            }.issubset(perms)
        )


class ItemTrackingTypeResolverTests(TestCase):
    """Item.get_tracking_type() is the source of truth that signals, services,
    and views consult. Verify the three-level preference order."""

    def _make_item(self, item_tt, cat_tt, parent_tt=None):
        parent = Category.objects.create(
            name=f'TTR Parent {item_tt or "N"}-{cat_tt or "N"}-{parent_tt or "N"}',
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=parent_tt,
        )
        child = Category.objects.create(
            name=f'TTR Child {item_tt or "N"}-{cat_tt or "N"}-{parent_tt or "N"}',
            parent_category=parent,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=cat_tt,
        )
        return Item.objects.create(
            name=f'TTR Item {item_tt or "N"}-{cat_tt or "N"}-{parent_tt or "N"}',
            category=child,
            tracking_type=item_tt,
            acct_unit='unit',
            description='Resolver test item.',
        )

    def test_item_tracking_type_wins_over_category(self):
        item = self._make_item(
            item_tt=TrackingType.QUANTITY,
            cat_tt=TrackingType.INDIVIDUAL,
        )
        self.assertEqual(item.get_tracking_type(), TrackingType.QUANTITY)

    def test_falls_back_to_category_when_item_blank(self):
        item = self._make_item(item_tt=None, cat_tt=TrackingType.INDIVIDUAL)
        self.assertEqual(item.get_tracking_type(), TrackingType.INDIVIDUAL)

    def test_walks_to_parent_category_when_child_and_item_blank(self):
        item = self._make_item(
            item_tt=None,
            cat_tt=None,
            parent_tt=TrackingType.QUANTITY,
        )
        self.assertEqual(item.get_tracking_type(), TrackingType.QUANTITY)

    def test_returns_none_when_nothing_is_set(self):
        item = self._make_item(item_tt=None, cat_tt=None)
        self.assertIsNone(item.get_tracking_type())


class StockEntryDomainPermissionBootstrapTests(TestCase):
    def test_stock_entry_domain_permissions_exist(self):
        perms = set(
            Permission.objects.filter(content_type__app_label='inventory').values_list('codename', flat=True)
        )

        self.assertTrue(
            {
                'view_stock_entries',
                'create_stock_entries',
                'edit_stock_entries',
                'delete_stock_entries',
                'approve_stock_corrections',
            }.issubset(perms)
        )

    def test_stock_entries_manifest_declares_dependencies(self):
        resolved = resolve_selections_to_codenames({'stock-entries': 'manage'})

        self.assertIn('inventory.view_stock_entries', resolved)
        self.assertIn('inventory.create_stock_entries', resolved)
        self.assertIn('inventory.edit_stock_entries', resolved)
        self.assertIn('inventory.acknowledge_stockentry', resolved)
        self.assertIn('inventory.view_items', resolved)
        self.assertIn('inventory.view_locations', resolved)
        self.assertIn('inventory.view_employees', resolved)
        self.assertIn('inventory.view_stockregister', resolved)
        self.assertIn('inventory.view_stockallocation', resolved)
        self.assertNotIn('inventory.delete_stock_entries', resolved)
        self.assertNotIn('inventory.approve_stock_corrections', resolved)

        full_resolved = resolve_selections_to_codenames({'stock-entries': 'full'})
        self.assertIn('inventory.approve_stock_corrections', full_resolved)

    def test_stock_entries_read_perm_declared(self):
        self.assertIn('stock-entries', MODULES)
        self.assertEqual(READ_PERMS.get('stock-entries'), ['inventory.view_stock_entries'])

    def test_stock_entry_permission_implications_declared(self):
        self.assertEqual(EXPLICIT_PERMISSION_IMPLICATIONS.get('create_stock_entries'), ['view_stock_entries'])
        self.assertEqual(EXPLICIT_PERMISSION_IMPLICATIONS.get('edit_stock_entries'), ['view_stock_entries'])
        self.assertEqual(EXPLICIT_PERMISSION_IMPLICATIONS.get('delete_stock_entries'), ['view_stock_entries'])
        self.assertEqual(EXPLICIT_PERMISSION_IMPLICATIONS.get('approve_stock_corrections'), ['view_stock_entries'])


class InspectionCertificateSerializerContractTests(TestCase):
    def test_multipart_create_data_with_file_does_not_deepcopy_upload(self):
        department = Location.objects.create(
            name='Inspection Multipart Department',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        upload = TemporaryUploadedFile('delivery.pdf', 'application/pdf', 0, 'utf-8')

        data = QueryDict('', mutable=True)
        data.update({
            'date': timezone.now().date().isoformat(),
            'contract_no': 'IC-MULTIPART-001',
            'contract_date': timezone.now().date().isoformat(),
            'contractor_name': 'Multipart Supplier',
            'contractor_address': 'Block B',
            'indenter': 'Multipart Indenter',
            'indent_no': 'IND-MULTI-1',
            'department': str(department.id),
            'date_of_delivery': timezone.now().date().isoformat(),
            'delivery_type': 'FULL',
            'remarks': 'Multipart contract',
            'inspected_by': 'Multipart Inspector',
            'date_of_inspection': timezone.now().date().isoformat(),
            'consignee_name': 'Multipart Consignee',
            'consignee_designation': 'Manager',
            'items': json.dumps([
                {
                    'item': None,
                    'item_description': 'Multipart line item',
                    'item_specifications': 'Specs',
                    'tendered_quantity': 1,
                    'accepted_quantity': 0,
                    'rejected_quantity': 0,
                    'unit_price': '0.00',
                    'remarks': '',
                }
            ]),
        })
        data.setlist('documents[0]', [upload])

        try:
            serializer = InspectionCertificateSerializer(data=data)

            self.assertTrue(serializer.is_valid(), serializer.errors)
        finally:
            upload.close()

    def test_serializer_exposes_named_workflow_actors_and_related_stock_entries(self):
        department = Location.objects.create(
            name='Inspection Serializer Department',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        stock_user = User.objects.create_user(username='stock.actor', password='pw')
        central_user = User.objects.create_user(username='central.actor', password='pw')
        finance_user = User.objects.create_user(username='finance.actor', password='pw')
        initiated_user = User.objects.create_user(username='initiated.actor', password='pw')
        revision_user = User.objects.create_user(username='revision.actor', password='pw')

        certificate = InspectionCertificate.objects.create(
            date=timezone.now().date(),
            contract_no='IC-SERIALIZER-001',
            contract_date=timezone.now().date(),
            contractor_name='Serializer Supplier',
            contractor_address='Block A',
            indenter='Serializer Indenter',
            indent_no='IND-SER-1',
            department=department,
            date_of_delivery=timezone.now().date(),
            delivery_type='FULL',
            remarks='Serializer contract',
            inspected_by='QA Inspector',
            date_of_inspection=timezone.now().date(),
            consignee_name='Serializer Consignee',
            consignee_designation='Manager',
            stage=InspectionStage.FINANCE_REVIEW,
            status='IN_PROGRESS',
            initiated_by=initiated_user,
            stock_filled_by=stock_user,
            central_store_filled_by=central_user,
            finance_reviewed_by=finance_user,
            revision_requested_by=revision_user,
            revision_requested_at=timezone.now(),
            revision_requested_reason='Please revise the stock details before resubmission.',
            revision_requested_from_stage=InspectionStage.CENTRAL_REGISTER,
        )

        StockEntry.objects.create(
            entry_type='RECEIPT',
            status='COMPLETED',
            inspection_certificate=certificate,
            created_by=finance_user,
        )

        data = InspectionCertificateSerializer(certificate).data

        self.assertEqual(data['initiated_by_name'], 'initiated.actor')
        self.assertEqual(data['stock_filled_by_name'], 'stock.actor')
        self.assertEqual(data['central_store_filled_by_name'], 'central.actor')
        self.assertEqual(data['finance_reviewed_by_name'], 'finance.actor')
        self.assertEqual(data['revision_requested_by_name'], 'revision.actor')
        self.assertEqual(data['revision_requested_reason'], 'Please revise the stock details before resubmission.')
        self.assertEqual(data['revision_requested_from_stage'], InspectionStage.CENTRAL_REGISTER)
        self.assertIsNone(data['rejected_by_name'])
        self.assertEqual(len(data['stock_entries']), 1)
        self.assertEqual(data['stock_entries'][0]['entry_type'], 'RECEIPT')
        self.assertIn('entry_number', data['stock_entries'][0])

    def test_initiated_create_starts_at_stock_details_for_non_root_departments(self):
        root = Location.objects.create(
            name='Inspection Initiated Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        department = Location.objects.create(
            name='Inspection Initiated Department',
            location_type=LocationType.DEPARTMENT,
            parent_location=root,
            is_standalone=True,
        )

        serializer = InspectionCertificateSerializer(data={
            'date': timezone.now().date().isoformat(),
            'contract_no': 'IC-INIT-001',
            'contract_date': timezone.now().date().isoformat(),
            'contractor_name': 'Initiated Supplier',
            'contractor_address': 'Block C',
            'indenter': 'Initiated Indenter',
            'indent_no': 'IND-INIT-1',
            'department': department.id,
            'date_of_delivery': timezone.now().date().isoformat(),
            'delivery_type': 'FULL',
            'remarks': '',
            'inspected_by': 'Initiated Inspector',
            'date_of_inspection': timezone.now().date().isoformat(),
            'consignee_name': 'Initiated Consignee',
            'consignee_designation': 'Manager',
            'is_initiated': True,
            'items': [
                {
                    'item': None,
                    'item_description': 'Initiated line item',
                    'item_specifications': '',
                    'tendered_quantity': 1,
                    'accepted_quantity': 1,
                    'rejected_quantity': 0,
                    'unit_price': '10.00',
                    'remarks': '',
                }
            ],
        })

        self.assertTrue(serializer.is_valid(), serializer.errors)
        certificate = serializer.save()

        self.assertEqual(certificate.stage, InspectionStage.STOCK_DETAILS)
        self.assertEqual(certificate.status, 'IN_PROGRESS')

    def test_initiated_create_skips_stock_details_for_root_departments(self):
        department = Location.objects.create(
            name='Inspection Root Department',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )

        serializer = InspectionCertificateSerializer(data={
            'date': timezone.now().date().isoformat(),
            'contract_no': 'IC-INIT-ROOT-001',
            'contract_date': timezone.now().date().isoformat(),
            'contractor_name': 'Root Supplier',
            'contractor_address': 'Block R',
            'indenter': 'Root Indenter',
            'indent_no': 'IND-INIT-ROOT-1',
            'department': department.id,
            'date_of_delivery': timezone.now().date().isoformat(),
            'delivery_type': 'FULL',
            'remarks': '',
            'inspected_by': 'Root Inspector',
            'date_of_inspection': timezone.now().date().isoformat(),
            'consignee_name': 'Root Consignee',
            'consignee_designation': 'Manager',
            'is_initiated': True,
            'items': [
                {
                    'item': None,
                    'item_description': 'Root line item',
                    'item_specifications': '',
                    'tendered_quantity': 1,
                    'accepted_quantity': 1,
                    'rejected_quantity': 0,
                    'unit_price': '10.00',
                    'remarks': '',
                }
            ],
        })

        self.assertTrue(serializer.is_valid(), serializer.errors)
        certificate = serializer.save()

        self.assertEqual(certificate.stage, InspectionStage.CENTRAL_REGISTER)
        self.assertEqual(certificate.status, 'IN_PROGRESS')

    def test_non_initiated_create_stays_draft(self):
        department = Location.objects.create(
            name='Inspection Draft Department',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )

        serializer = InspectionCertificateSerializer(data={
            'date': timezone.now().date().isoformat(),
            'contract_no': 'IC-DRAFT-001',
            'contract_date': timezone.now().date().isoformat(),
            'contractor_name': 'Draft Supplier',
            'contractor_address': 'Block D',
            'indenter': 'Draft Indenter',
            'indent_no': 'IND-DRAFT-1',
            'department': department.id,
            'date_of_delivery': timezone.now().date().isoformat(),
            'delivery_type': 'FULL',
            'remarks': '',
            'inspected_by': 'Draft Inspector',
            'date_of_inspection': timezone.now().date().isoformat(),
            'consignee_name': 'Draft Consignee',
            'consignee_designation': 'Manager',
            'items': [
                {
                    'item': None,
                    'item_description': 'Draft line item',
                    'item_specifications': '',
                    'tendered_quantity': 1,
                    'accepted_quantity': 1,
                    'rejected_quantity': 0,
                    'unit_price': '10.00',
                    'remarks': '',
                }
            ],
        })

        self.assertTrue(serializer.is_valid(), serializer.errors)
        certificate = serializer.save()

        self.assertEqual(certificate.stage, InspectionStage.DRAFT)
        self.assertEqual(certificate.status, 'DRAFT')


class InspectionWorkflowPermissionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department = Location.objects.create(
            name='Inspection Permission Department',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        self.user = User.objects.create_user(username='stage.one.initiator', password='pw')
        self.user.profile.assigned_locations.add(self.department)
        self.user.user_permissions.add(self._perm('initiate_inspection'))
        self.client.force_authenticate(user=self.user)

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _payload(self, contract_no='IC-STAGE-ONE-001'):
        today = timezone.now().date().isoformat()
        return {
            'date': today,
            'contract_no': contract_no,
            'contract_date': today,
            'contractor_name': 'Stage One Supplier',
            'contractor_address': 'Block S',
            'indenter': 'Stage One Indenter',
            'indent_no': f'IND-{contract_no}',
            'department': self.department.id,
            'date_of_delivery': today,
            'delivery_type': 'FULL',
            'remarks': '',
            'inspected_by': 'Stage One Inspector',
            'date_of_inspection': today,
            'consignee_name': 'Stage One Consignee',
            'consignee_designation': 'Manager',
            'items': [
                {
                    'item': None,
                    'item_description': 'Stage one line item',
                    'item_specifications': '',
                    'tendered_quantity': 1,
                    'accepted_quantity': 1,
                    'rejected_quantity': 0,
                    'unit_price': '10.00',
                    'remarks': '',
                }
            ],
        }

    def test_stage_one_permission_can_create_draft_without_generated_add_permission(self):
        response = self.client.post('/api/inventory/inspections/', self._payload(), format='json')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        certificate = InspectionCertificate.objects.get(contract_no='IC-STAGE-ONE-001')
        self.assertEqual(certificate.stage, InspectionStage.DRAFT)

    def test_stage_one_permission_can_patch_and_initiate_draft_without_generated_change_permission(self):
        certificate = InspectionCertificate.objects.create(
            date=timezone.now().date(),
            contract_no='IC-STAGE-ONE-002',
            contract_date=timezone.now().date(),
            contractor_name='Stage One Supplier',
            contractor_address='Block S',
            indenter='Stage One Indenter',
            indent_no='IND-STAGE-ONE-002',
            department=self.department,
            date_of_delivery=timezone.now().date(),
            delivery_type='FULL',
            remarks='Draft',
            inspected_by='Stage One Inspector',
            date_of_inspection=timezone.now().date(),
            consignee_name='Stage One Consignee',
            consignee_designation='Manager',
        )
        InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=None,
            item_description='Stage one line item',
            item_specifications='',
            tendered_quantity=1,
            accepted_quantity=1,
            rejected_quantity=0,
            unit_price='10.00',
            remarks='',
        )

        patch_response = self.client.patch(
            f'/api/inventory/inspections/{certificate.id}/',
            {'remarks': 'Reviewed draft'},
            format='json',
        )
        self.assertEqual(patch_response.status_code, status.HTTP_200_OK, patch_response.data)

        initiate_response = self.client.post(f'/api/inventory/inspections/{certificate.id}/initiate/')

        self.assertEqual(initiate_response.status_code, status.HTTP_200_OK, initiate_response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.CENTRAL_REGISTER)
        self.assertEqual(certificate.initiated_by, self.user)


class InspectionCertificateApiScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Inspection Scope Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.electrical = Location.objects.create(
            name='Inspection Scope Electrical',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.csit = Location.objects.create(
            name='Inspection Scope CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.electrical_certificate = cls._certificate('IC-SCOPE-EE', cls.electrical)
        cls.csit_certificate = cls._certificate('IC-SCOPE-CSIT', cls.csit)

    @classmethod
    def _certificate(cls, contract_no, department):
        return InspectionCertificate.objects.create(
            date=timezone.now().date(),
            contract_no=contract_no,
            contract_date=timezone.now().date(),
            contractor_name='Scope Supplier',
            contractor_address='Block A',
            indenter='Scope Indenter',
            indent_no=f'IND-{contract_no}',
            department=department,
            date_of_delivery=timezone.now().date(),
            delivery_type='FULL',
            remarks='',
            inspected_by='Scope Inspector',
            date_of_inspection=timezone.now().date(),
            consignee_name='Scope Consignee',
            consignee_designation='Manager',
        )

    def setUp(self):
        self.client = APIClient()

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _make_user(self, username, assigned_location):
        user = User.objects.create_user(username=username, password='pw')
        user.user_permissions.add(self._perm('view_inspectioncertificate'))
        user.profile.assigned_locations.add(assigned_location)
        return user

    def _rows(self, response):
        data = response.data
        if isinstance(data, dict) and 'results' in data:
            return data['results']
        return data

    def test_root_assigned_user_sees_all_inspections_without_distribution_permissions(self):
        user = self._make_user('inspection_root_scope', self.root)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/inspections/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.electrical_certificate.id, returned_ids)
        self.assertIn(self.csit_certificate.id, returned_ids)

    def test_root_assigned_user_can_filter_inspections_by_multiple_standalones(self):
        user = self._make_user('inspection_root_multi_filter', self.root)

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/inspections/?location={self.electrical.id}&location={self.csit.id}')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.electrical_certificate.id, returned_ids)
        self.assertIn(self.csit_certificate.id, returned_ids)

        single_resp = self.client.get(f'/api/inventory/inspections/?location={self.electrical.id}')
        self.assertEqual(single_resp.status_code, 200)
        single_ids = {row['id'] for row in self._rows(single_resp)}
        self.assertIn(self.electrical_certificate.id, single_ids)
        self.assertNotIn(self.csit_certificate.id, single_ids)

    def test_standalone_assigned_user_sees_only_own_location_inspections(self):
        user = self._make_user('inspection_standalone_scope', self.electrical)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/inspections/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.electrical_certificate.id, returned_ids)
        self.assertNotIn(self.csit_certificate.id, returned_ids)

    def test_finance_reviewer_stays_within_assigned_inspection_scope(self):
        user = self._make_user('inspection_finance_global_scope', self.electrical)
        user.user_permissions.add(self._perm('review_finance'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/inspections/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.electrical_certificate.id, returned_ids)
        self.assertNotIn(self.csit_certificate.id, returned_ids)

    def test_root_assigned_user_cannot_create_for_unassigned_standalones(self):
        user = self._make_user('inspection_root_create_limited', self.root)
        user.user_permissions.add(self._perm('initiate_inspection'))
        today = timezone.now().date().isoformat()

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/inspections/',
            {
                'date': today,
                'contract_no': 'IC-SCOPE-ROOT-BLOCKED',
                'contract_date': today,
                'contractor_name': 'Scope Supplier',
                'contractor_address': 'Block A',
                'indenter': 'Scope Indenter',
                'indent_no': 'IND-SCOPE-ROOT-BLOCKED',
                'department': self.electrical.id,
                'date_of_delivery': today,
                'delivery_type': 'FULL',
                'remarks': '',
                'inspected_by': 'Scope Inspector',
                'date_of_inspection': today,
                'consignee_name': 'Scope Consignee',
                'consignee_designation': 'Manager',
                'items': [
                    {
                        'item': None,
                        'item_description': 'Scoped line item',
                        'item_specifications': '',
                        'tendered_quantity': 1,
                        'accepted_quantity': 1,
                        'rejected_quantity': 0,
                        'unit_price': '10.00',
                        'remarks': '',
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn('department', resp.data)

    def test_create_rejects_out_of_scope_inspection_department(self):
        user = self._make_user('inspection_create_out_of_scope', self.electrical)
        user.user_permissions.add(self._perm('initiate_inspection'))
        today = timezone.now().date().isoformat()

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/inspections/',
            {
                'date': today,
                'contract_no': 'IC-SCOPE-BLOCKED',
                'contract_date': today,
                'contractor_name': 'Scope Supplier',
                'contractor_address': 'Block A',
                'indenter': 'Scope Indenter',
                'indent_no': 'IND-SCOPE-BLOCKED',
                'department': self.csit.id,
                'date_of_delivery': today,
                'delivery_type': 'FULL',
                'remarks': '',
                'inspected_by': 'Scope Inspector',
                'date_of_inspection': today,
                'consignee_name': 'Scope Consignee',
                'consignee_designation': 'Manager',
                'items': [
                    {
                        'item': None,
                        'item_description': 'Scoped line item',
                        'item_specifications': '',
                        'tendered_quantity': 1,
                        'accepted_quantity': 1,
                        'rejected_quantity': 0,
                        'unit_price': '10.00',
                        'remarks': '',
                    }
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn('department', resp.data)


class InspectionRootWorkflowTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.root = Location.objects.create(
            name='Root Campus',
            code='ROOT-CAMPUS',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        self.central_register = StockRegister.objects.create(
            register_number='ROOT-CENTRAL-1',
            store=self.root.auto_created_store,
            register_type='CSR',
        )

        asset_parent = Category.objects.create(
            name='Root Workflow Assets',
            code='ROOT-WF-ASSET',
            category_type=CategoryType.FIXED_ASSET,
        )
        asset_child = Category.objects.create(
            name='Root Workflow Individual Assets',
            code='ROOT-WF-IND',
            parent_category=asset_parent,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        self.item = Item.objects.create(
            name='Root Workflow Laptop',
            category=asset_child,
            acct_unit='Nos',
        )

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _make_user(self, username, *perm_codenames):
        user = User.objects.create_user(username=username, password='pw')
        user.profile.assigned_locations.add(self.root)
        for codename in perm_codenames:
            user.user_permissions.add(self._perm(codename))
        return user

    def _make_certificate(self, stage):
        certificate = InspectionCertificate.objects.create(
            date=timezone.now().date(),
            contract_no=f'IC-ROOT-WF-{stage}',
            contract_date=timezone.now().date(),
            contractor_name='Root Workflow Supplier',
            contractor_address='Block A',
            indenter='Root Workflow Indenter',
            indent_no=f'IND-ROOT-WF-{stage}',
            department=self.root,
            date_of_delivery=timezone.now().date(),
            delivery_type='FULL',
            remarks='',
            inspected_by='Root Workflow Inspector',
            date_of_inspection=timezone.now().date(),
            consignee_name='Root Workflow Consignee',
            consignee_designation='Manager',
            stage=stage,
            status='IN_PROGRESS',
        )
        InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.item,
            item_description='Root workflow line item',
            tendered_quantity=1,
            accepted_quantity=1,
            rejected_quantity=0,
            unit_price='10.00',
            central_register=self.central_register,
            central_register_no=self.central_register.register_number,
            central_register_page_no='11',
        )
        return certificate

    def test_root_departments_can_submit_to_finance_without_stock_details_register(self):
        certificate = self._make_certificate(InspectionStage.CENTRAL_REGISTER)
        user = self._make_user(
            'root.workflow.central',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_central_register',
        )

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/submit_to_finance_review/'
        )

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.FINANCE_REVIEW)

    def test_root_departments_can_complete_without_stock_details_register(self):
        certificate = self._make_certificate(InspectionStage.FINANCE_REVIEW)
        user = self._make_user(
            'root.workflow.finance',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'review_finance',
        )

        self.client.force_authenticate(user=user)
        response = _complete_through_signed_certificate(self.client, user, certificate)

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.COMPLETED)
        self.assertEqual(certificate.status, 'COMPLETED')


class InspectionWorkflowReturnAndCancellationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create_user(username='inspection.workflow.owner', password='pw')
        self.root = Location.objects.create(
            name='Workflow Return Root',
            code='WF-ROOT',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
            created_by=self.owner,
        )
        self.department = Location.objects.create(
            name='Workflow Return Department',
            code='WF-DEPT',
            location_type=LocationType.DEPARTMENT,
            parent_location=self.root,
            is_standalone=True,
            created_by=self.owner,
        )
        self.root_register = StockRegister.objects.create(
            register_number='WF-ROOT-CSR',
            store=self.root.auto_created_store,
            register_type='CSR',
            created_by=self.owner,
        )
        self.department_register = StockRegister.objects.create(
            register_number='WF-DEPT-DSR',
            store=self.department.auto_created_store,
            register_type='DSR',
            created_by=self.owner,
        )
        self.parent_category = Category.objects.create(
            name='Workflow Supplies',
            code='WF-SUP',
            category_type=CategoryType.CONSUMABLE,
        )
        self.child_category = Category.objects.create(
            name='Workflow Stationery',
            code='WF-STAT',
            parent_category=self.parent_category,
            tracking_type=TrackingType.QUANTITY,
        )
        self.existing_item = Item.objects.create(
            name='Workflow Existing Item',
            code='WF-ITEM-001',
            category=self.child_category,
            acct_unit='unit',
            created_by=self.owner,
        )

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _rows(self, response):
        data = response.data
        if isinstance(data, dict) and 'results' in data:
            return data['results']
        return data

    def _make_user(self, username, *perm_codenames, assigned_location=None):
        user = User.objects.create_user(username=username, password='pw')
        user.profile.assigned_locations.add(assigned_location or self.root)
        for codename in perm_codenames:
            user.user_permissions.add(self._perm(codename))
        return user

    def _make_certificate(self, contract_no, department, stage, *, item=None):
        now = timezone.now()
        item = item or self.existing_item
        certificate = InspectionCertificate.objects.create(
            date=now.date(),
            contract_no=contract_no,
            contract_date=now.date(),
            contractor_name='Workflow Supplier',
            contractor_address='Workflow Block',
            indenter='Workflow Indenter',
            indent_no=f'IND-{contract_no}',
            department=department,
            date_of_delivery=now.date(),
            delivery_type='FULL',
            remarks='Workflow fixture',
            inspected_by='Workflow Inspector',
            date_of_inspection=now.date(),
            consignee_name='Workflow Consignee',
            consignee_designation='Manager',
            stage=stage,
            status='IN_PROGRESS',
            initiated_by=self.owner,
            stock_filled_by=self.owner if department != self.root and stage in {InspectionStage.CENTRAL_REGISTER, InspectionStage.FINANCE_REVIEW, InspectionStage.COMPLETED} else None,
            stock_filled_at=now - timedelta(hours=2) if department != self.root and stage in {InspectionStage.CENTRAL_REGISTER, InspectionStage.FINANCE_REVIEW, InspectionStage.COMPLETED} else None,
            central_store_filled_by=self.owner if stage in {InspectionStage.FINANCE_REVIEW, InspectionStage.COMPLETED} else None,
            central_store_filled_at=now - timedelta(hours=1) if stage in {InspectionStage.FINANCE_REVIEW, InspectionStage.COMPLETED} else None,
        )
        inspection_item = InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=item,
            item_description=item.name,
            tendered_quantity=1,
            accepted_quantity=1,
            rejected_quantity=0,
            unit_price='10.00',
            central_register=self.root_register,
            central_register_no=self.root_register.register_number,
            central_register_page_no='11',
            stock_register=None if department == self.root else self.department_register,
            stock_register_no='' if department == self.root else self.department_register.register_number,
            stock_register_page_no='' if department == self.root else '7',
        )
        return certificate, inspection_item

    def test_return_to_previous_stage_requires_reason(self):
        certificate, _ = self._make_certificate('IC-RET-REQ-001', self.department, InspectionStage.CENTRAL_REGISTER)
        user = self._make_user(
            'workflow.central.return.missing.reason',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_central_register',
        )

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/return_to_previous_stage/',
            {},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['detail'], 'Return reason is required.')

    def test_return_from_finance_review_preserves_finance_inputs_and_records_revision_request(self):
        certificate, inspection_item = self._make_certificate('IC-RET-FIN-001', self.department, InspectionStage.FINANCE_REVIEW)
        finance_reviewed_at = timezone.now()
        certificate.finance_check_date = timezone.localdate()
        certificate.finance_reviewed_by = self.owner
        certificate.finance_reviewed_at = finance_reviewed_at
        certificate.save(update_fields=['finance_check_date', 'finance_reviewed_by', 'finance_reviewed_at'])
        inspection_item.capitalization_cost = '1250.00'
        inspection_item.capitalization_date = timezone.localdate()
        inspection_item.save(update_fields=['capitalization_cost', 'capitalization_date'])
        user = self._make_user(
            'workflow.finance.return',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'review_finance',
        )
        reason = 'Please revise the central registry mapping before finance review.'

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/return_to_previous_stage/',
            {'reason': reason},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        inspection_item.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.CENTRAL_REGISTER)
        self.assertEqual(certificate.finance_check_date, timezone.localdate())
        self.assertIsNone(certificate.finance_reviewed_by)
        self.assertIsNone(certificate.finance_reviewed_at)
        self.assertIsNone(certificate.central_store_filled_by)
        self.assertIsNone(certificate.central_store_filled_at)
        self.assertEqual(str(inspection_item.capitalization_cost), '1250.00')
        self.assertEqual(certificate.revision_requested_reason, reason)
        self.assertEqual(certificate.revision_requested_from_stage, InspectionStage.FINANCE_REVIEW)
        self.assertEqual(certificate.revision_requested_by, user)
        self.assertIsNotNone(certificate.revision_requested_at)
        self.assertEqual(certificate.status, 'IN_PROGRESS')

    def test_return_from_central_register_moves_departmental_certificate_back_to_stock_details_without_unlinking_items(self):
        certificate, inspection_item = self._make_certificate('IC-RET-CENT-001', self.department, InspectionStage.CENTRAL_REGISTER)
        user = self._make_user(
            'workflow.central.return',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_central_register',
        )
        reason = 'Correct the department stock register page reference.'

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/return_to_previous_stage/',
            {'reason': reason},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        inspection_item.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.STOCK_DETAILS)
        self.assertIsNone(certificate.stock_filled_by)
        self.assertIsNone(certificate.stock_filled_at)
        self.assertIsNone(certificate.central_store_filled_by)
        self.assertIsNone(certificate.central_store_filled_at)
        self.assertEqual(inspection_item.item_id, self.existing_item.id)
        self.assertEqual(inspection_item.central_register_id, self.root_register.id)
        self.assertEqual(inspection_item.central_register_page_no, '11')
        self.assertEqual(certificate.revision_requested_reason, reason)

    def test_return_from_stock_details_moves_back_to_draft_without_clearing_saved_register_fields(self):
        certificate, inspection_item = self._make_certificate('IC-RET-STOCK-001', self.department, InspectionStage.STOCK_DETAILS)
        user = self._make_user(
            'workflow.stock.return',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_stock_details',
        )
        reason = 'Update the certificate line details before re-submission.'

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/return_to_previous_stage/',
            {'reason': reason},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        inspection_item.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.DRAFT)
        self.assertIsNone(certificate.stock_filled_by)
        self.assertIsNone(certificate.stock_filled_at)
        self.assertEqual(inspection_item.stock_register_id, self.department_register.id)
        self.assertEqual(inspection_item.stock_register_page_no, '7')
        self.assertEqual(certificate.revision_requested_reason, reason)

    def test_stock_details_submit_requires_department_stock_register(self):
        certificate, inspection_item = self._make_certificate('IC-STOCK-MISSING-001', self.department, InspectionStage.STOCK_DETAILS)
        inspection_item.stock_register = None
        inspection_item.stock_register_no = ''
        inspection_item.stock_register_page_no = ''
        inspection_item.stock_entry_date = None
        inspection_item.save(update_fields=[
            'stock_register',
            'stock_register_no',
            'stock_register_page_no',
            'stock_entry_date',
        ])
        user = self._make_user(
            'workflow.stock.missing.register',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_stock_details',
        )

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/submit_to_central_register/'
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('items', response.data)
        self.assertIn('stock_register', response.data['items'][0])
        self.assertIn('stock_register_page_no', response.data['items'][0])
        self.assertIn('stock_entry_date', response.data['items'][0])
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.STOCK_DETAILS)

    def test_stock_details_submit_rejects_register_from_another_department(self):
        certificate, inspection_item = self._make_certificate('IC-STOCK-WRONG-001', self.department, InspectionStage.STOCK_DETAILS)
        inspection_item.stock_register = self.root_register
        inspection_item.stock_register_no = self.root_register.register_number
        inspection_item.stock_register_page_no = '7'
        inspection_item.stock_entry_date = timezone.localdate()
        inspection_item.save(update_fields=[
            'stock_register',
            'stock_register_no',
            'stock_register_page_no',
            'stock_entry_date',
        ])
        user = self._make_user(
            'workflow.stock.wrong.register',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_stock_details',
        )

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/submit_to_central_register/'
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('stock_register', response.data['items'][0])
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.STOCK_DETAILS)

    def test_stock_details_submit_accepts_valid_department_register(self):
        certificate, inspection_item = self._make_certificate('IC-STOCK-VALID-001', self.department, InspectionStage.STOCK_DETAILS)
        inspection_item.stock_entry_date = timezone.localdate()
        inspection_item.save(update_fields=['stock_entry_date'])
        user = self._make_user(
            'workflow.stock.valid.register',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_stock_details',
        )

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/submit_to_central_register/'
        )

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.CENTRAL_REGISTER)

    def test_return_from_root_central_register_moves_back_to_draft_and_marks_revision_requested(self):
        certificate, _ = self._make_certificate('IC-RET-ROOT-001', self.root, InspectionStage.CENTRAL_REGISTER)
        user = self._make_user(
            'workflow.root.central.return',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_central_register',
            assigned_location=self.root,
        )
        reason = 'Please re-check the root inspection details.'

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/return_to_previous_stage/',
            {'reason': reason},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.DRAFT)
        self.assertEqual(certificate.status, 'DRAFT')
        self.assertEqual(certificate.revision_requested_reason, reason)
        self.assertEqual(certificate.revision_requested_from_stage, InspectionStage.CENTRAL_REGISTER)

    def test_complete_defaults_missing_finance_check_date_to_today(self):
        certificate, _ = self._make_certificate('IC-FIN-DATE-001', self.root, InspectionStage.FINANCE_REVIEW)
        user = self._make_user(
            'workflow.finance.complete',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'review_finance',
            assigned_location=self.root,
        )

        self.client.force_authenticate(user=user)
        response = _complete_through_signed_certificate(self.client, user, certificate)

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.COMPLETED)
        self.assertEqual(certificate.status, 'COMPLETED')
        self.assertEqual(certificate.finance_check_date, timezone.localdate())

    def test_cancel_marks_certificate_cancelled_and_removes_provisional_items(self):
        certificate, inspection_item = self._make_certificate('IC-CANCEL-001', self.department, InspectionStage.FINANCE_REVIEW)
        provisional_item = Item.objects.create(
            name='Workflow Provisional Item',
            code='WF-PROV-001',
            category=self.child_category,
            acct_unit='unit',
            created_by=self.owner,
            is_provisional=True,
            provisional_inspection=certificate,
        )
        inspection_item.item = provisional_item
        inspection_item.item_description = provisional_item.name
        inspection_item.save(update_fields=['item', 'item_description'])

        user = self._make_user(
            'workflow.finance.cancel',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'review_finance',
        )

        self.client.force_authenticate(user=user)
        response = self.client.post(
            f'/api/inventory/inspections/{certificate.id}/cancel/',
            {'reason': 'Finance cancelled this inspection.'},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        certificate.refresh_from_db()
        inspection_item.refresh_from_db()
        self.assertEqual(certificate.stage, InspectionStage.REJECTED)
        self.assertEqual(certificate.status, 'CANCELLED')
        self.assertEqual(certificate.rejection_reason, 'Finance cancelled this inspection.')
        self.assertIsNone(inspection_item.item_id)
        self.assertFalse(Item.objects.filter(pk=provisional_item.pk).exists())

    def test_provisional_items_stay_hidden_until_certificate_completion(self):
        certificate, inspection_item = self._make_certificate('IC-PROV-001', self.root, InspectionStage.CENTRAL_REGISTER, item=self.existing_item)
        user = self._make_user(
            'workflow.provisional.creator',
            'view_items',
            'create_items',
            'view_inspectioncertificate',
            'change_inspectioncertificate',
            'fill_central_register',
            'review_finance',
            assigned_location=self.root,
        )

        self.client.force_authenticate(user=user)
        create_response = self.client.post(
            '/api/inventory/items/',
            {
                'name': 'Workflow Provisional API Item',
                'category': self.child_category.id,
                'tracking_type': 'INDIVIDUAL',
                'acct_unit': 'unit',
                'low_stock_threshold': 1,
                'description': 'Inspection-created provisional item',
                'specifications': 'Temporary until inspection completes',
                'is_active': True,
                'is_provisional': True,
                'provisional_inspection': certificate.id,
            },
            format='json',
        )

        self.assertEqual(create_response.status_code, 201, create_response.data)
        provisional_item_id = create_response.data['id']

        hidden_response = self.client.get('/api/inventory/items/')
        hidden_ids = {row['id'] for row in self._rows(hidden_response)}
        self.assertNotIn(provisional_item_id, hidden_ids)

        inspection_item.item_id = provisional_item_id
        inspection_item.item_description = 'Workflow Provisional API Item'
        inspection_item.save(update_fields=['item', 'item_description'])
        certificate.stage = InspectionStage.FINANCE_REVIEW
        certificate.central_store_filled_by = user
        certificate.central_store_filled_at = timezone.now()
        certificate.save(update_fields=['stage', 'central_store_filled_by', 'central_store_filled_at'])

        complete_response = _complete_through_signed_certificate(self.client, user, certificate)

        self.assertEqual(complete_response.status_code, 200, complete_response.data)
        certificate.refresh_from_db()
        provisional_item = Item.objects.get(pk=provisional_item_id)
        self.assertFalse(provisional_item.is_provisional)
        self.assertIsNone(provisional_item.provisional_inspection_id)

        visible_response = self.client.get('/api/inventory/items/')
        visible_ids = {row['id'] for row in self._rows(visible_response)}
        self.assertIn(provisional_item_id, visible_ids)


class InspectionTrackingIntakeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Tracking Intake University',
            code='TRACK-ROOT',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.department = Location.objects.create(
            name='Tracking Intake Department',
            code='TRACK-DEPT',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.user = User.objects.create_superuser(username='tracking.intake', password='pw')
        cls.user.user_permissions.add(
            Permission.objects.get(content_type__app_label='inventory', codename='view_inspectioncertificate'),
            Permission.objects.get(content_type__app_label='inventory', codename='review_finance'),
        )
        cls.user.profile.assigned_locations.add(cls.root)
        cls.register = StockRegister.objects.create(
            register_number='TRACK-REG-1',
            store=cls.root.auto_created_store,
            register_type='CSR',
            created_by=cls.user,
        )

        cls.asset_parent = Category.objects.create(
            name='Tracking Intake Assets',
            code='TRACK-ASSET',
            category_type=CategoryType.FIXED_ASSET,
        )
        cls.asset_child = Category.objects.create(
            name='Tracking Intake Individual Assets',
            code='TRACK-IND',
            parent_category=cls.asset_parent,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.asset_item = Item.objects.create(
            name='Tracked Processor',
            code='TRACK-CPU',
            category=cls.asset_child,
            acct_unit='unit',
        )

        cls.perishable_parent = Category.objects.create(
            name='Tracking Intake Perishables',
            code='TRACK-PER',
            category_type=CategoryType.PERISHABLE,
        )
        cls.perishable_child = Category.objects.create(
            name='Tracking Intake Chemicals',
            code='TRACK-CHEM',
            parent_category=cls.perishable_parent,
            category_type=CategoryType.PERISHABLE,
            tracking_type=TrackingType.QUANTITY,
        )
        cls.perishable_item = Item.objects.create(
            name='Tracked Chemical',
            code='TRACK-CHEM-ITM',
            category=cls.perishable_child,
            acct_unit='bottle',
        )

        cls.consumable_parent = Category.objects.create(
            name='Tracking Intake Consumables',
            code='TRACK-CON',
            category_type=CategoryType.CONSUMABLE,
        )
        cls.consumable_child = Category.objects.create(
            name='Tracking Intake Stationery',
            code='TRACK-STAPLE',
            parent_category=cls.consumable_parent,
            category_type=CategoryType.CONSUMABLE,
            tracking_type=TrackingType.QUANTITY,
        )
        cls.consumable_item = Item.objects.create(
            name='Tracked Stapler Box',
            code='TRACK-STAPLER',
            category=cls.consumable_child,
            acct_unit='box',
        )

    def _certificate(self, contract_no):
        return InspectionCertificate.objects.create(
            date=timezone.now().date(),
            contract_no=contract_no,
            contract_date=timezone.now().date(),
            contractor_name='Tracking Supplier',
            contractor_address='Block T',
            indenter='Tracking Indenter',
            indent_no=f'IND-{contract_no}',
            department=self.department,
            date_of_delivery=timezone.now().date(),
            delivery_type='FULL',
            remarks='Tracking intake',
            inspected_by='Tracking Inspector',
            date_of_inspection=timezone.now().date(),
            consignee_name='Tracking Consignee',
            consignee_designation='Manager',
            stage=InspectionStage.FINANCE_REVIEW,
            status='IN_PROGRESS',
            initiated_by=self.user,
            stock_filled_by=self.user,
            central_store_filled_by=self.user,
        )

    def test_individual_inspection_intake_creates_batchless_instances(self):
        certificate = self._certificate('TRACK-IC-IND-001')
        InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.asset_item,
            item_description='Processors',
            tendered_quantity=2,
            accepted_quantity=2,
            rejected_quantity=0,
            unit_price=100,
            central_register=self.register,
            central_register_page_no='1',
            stock_register=self.register,
            stock_register_page_no='2',
            batch_number='IGNORED-FOR-INDIVIDUAL',
            expiry_date=timezone.now().date(),
        )

        certificate.status = 'COMPLETED'
        certificate.stage = InspectionStage.COMPLETED
        certificate.finance_reviewed_by = self.user
        certificate.finance_reviewed_at = timezone.now()
        certificate.save()

        instances = ItemInstance.objects.filter(item=self.asset_item)
        self.assertEqual(instances.count(), 2)
        self.assertTrue(
            instances.filter(authority_store=self.department.auto_created_store).count(),
            2,
        )
        self.assertNotIn('batch', {field.name for field in ItemInstance._meta.get_fields()})
        self.assertFalse(ItemBatch.objects.filter(item=self.asset_item).exists())
        receipt_item = StockEntryItem.objects.get(
            stock_entry__inspection_certificate=certificate,
            stock_entry__entry_type='RECEIPT',
            stock_entry__from_location__isnull=True,
            item=self.asset_item,
        )
        self.assertEqual(receipt_item.accepted_quantity, 2)
        self.assertEqual(receipt_item.stock_register, self.register)
        self.assertEqual(receipt_item.page_number, 1)
        self.assertEqual(receipt_item.accepted_instances.count(), 2)
        generated_entries = StockEntry.objects.filter(inspection_certificate=certificate)
        self.assertEqual(generated_entries.filter(status='COMPLETED').count(), 3)
        self.assertFalse(generated_entries.filter(status='PENDING_ACK').exists())

    def test_perishable_quantity_inspection_persists_manufactured_and_expiry_dates_to_batch(self):
        certificate = self._certificate('TRACK-IC-PER-002')
        manufactured_date = timezone.now().date() - timedelta(days=30)
        expiry_date = timezone.now().date() + timedelta(days=180)
        InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.perishable_item,
            item_description='Chemicals',
            tendered_quantity=3,
            accepted_quantity=3,
            rejected_quantity=0,
            unit_price=10,
            central_register=self.register,
            central_register_page_no='1',
            stock_register=self.register,
            stock_register_page_no='2',
            batch_number='TRACK-BATCH-001',
            manufactured_date=manufactured_date,
            expiry_date=expiry_date,
        )

        certificate.status = 'COMPLETED'
        certificate.stage = InspectionStage.COMPLETED
        certificate.finance_reviewed_by = self.user
        certificate.finance_reviewed_at = timezone.now()
        certificate.save()

        batch = ItemBatch.objects.get(item=self.perishable_item, batch_number='TRACK-BATCH-001')
        self.assertEqual(batch.manufactured_date, manufactured_date)
        self.assertEqual(batch.expiry_date, expiry_date)

    def test_completion_auto_assigns_missing_perishable_batch_number(self):
        certificate = self._certificate('TRACK-IC-PER-AUTO')
        InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.perishable_item,
            item_description='Auto batch chemicals',
            tendered_quantity=3,
            accepted_quantity=3,
            rejected_quantity=0,
            unit_price=10,
            central_register=self.register,
            central_register_page_no='1',
            stock_register=self.register,
            stock_register_page_no='2',
        )

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = _complete_through_signed_certificate(client, self.user, certificate)

        self.assertEqual(response.status_code, 200, response.data)
        inspection_item = certificate.items.get()
        self.assertEqual(inspection_item.batch_number, 'TRACK-IC-PER-AUTO-TRACK-CHEM-ITM')
        self.assertTrue(ItemBatch.objects.filter(item=self.perishable_item, batch_number='TRACK-IC-PER-AUTO-TRACK-CHEM-ITM').exists())

    def test_batch_listing_exposes_quantity_for_item_and_location_scopes(self):
        batch = ItemBatch.objects.create(
            item=self.perishable_item,
            batch_number='TRACK-BATCH-003',
            created_by=self.user,
        )
        StockRecord.objects.create(
            item=self.perishable_item,
            batch=batch,
            location=self.root.auto_created_store,
            quantity=2,
        )
        StockRecord.objects.create(
            item=self.perishable_item,
            batch=batch,
            location=self.department.auto_created_store,
            quantity=3,
        )

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.get('/api/inventory/item-batches/', {
            'item': self.perishable_item.id,
        })

        self.assertEqual(response.status_code, 200)
        payload = response.data['results'] if isinstance(response.data, dict) and 'results' in response.data else response.data
        batch_row = next(row for row in payload if row['batch_number'] == 'TRACK-BATCH-003')
        self.assertEqual(batch_row['quantity'], 5)
        self.assertEqual(batch_row['available_quantity'], 5)
        self.assertEqual(batch_row['allocated_quantity'], 0)
        self.assertEqual(batch_row['in_transit_quantity'], 0)

        scoped_response = client.get('/api/inventory/item-batches/', {
            'item': self.perishable_item.id,
            'location': self.department.auto_created_store.id,
        })

        self.assertEqual(scoped_response.status_code, 200)
        scoped_payload = scoped_response.data['results'] if isinstance(scoped_response.data, dict) and 'results' in scoped_response.data else scoped_response.data
        scoped_batch_row = next(row for row in scoped_payload if row['batch_number'] == 'TRACK-BATCH-003')
        self.assertEqual(scoped_batch_row['quantity'], 3)
        self.assertEqual(scoped_batch_row['available_quantity'], 3)

    def test_perishable_quantity_inspection_auto_generates_missing_batch_number(self):
        certificate = self._certificate('TRACK-IC-PER-001')
        InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.perishable_item,
            item_description='Chemicals',
            tendered_quantity=3,
            accepted_quantity=3,
            rejected_quantity=0,
            unit_price=10,
            central_register=self.register,
            central_register_page_no='1',
            stock_register=self.register,
            stock_register_page_no='2',
        )

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = _complete_through_signed_certificate(client, self.user, certificate)

        self.assertEqual(response.status_code, 200, response.data)
        inspection_item = certificate.items.get()
        self.assertEqual(inspection_item.batch_number, 'TRACK-IC-PER-001-TRACK-CHEM-ITM')
        self.assertTrue(ItemBatch.objects.filter(item=self.perishable_item, batch_number='TRACK-IC-PER-001-TRACK-CHEM-ITM').exists())

    def test_consumable_quantity_inspection_auto_generates_tracking_lot(self):
        certificate = self._certificate('TRACK-IC-CON-001')
        inspection_item = InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.consumable_item,
            item_description='Staplers',
            tendered_quantity=10,
            accepted_quantity=10,
            rejected_quantity=0,
            unit_price=10,
            central_register=self.register,
            central_register_page_no='1',
            stock_register=self.register,
            stock_register_page_no='2',
        )

        certificate.status = 'COMPLETED'
        certificate.stage = InspectionStage.COMPLETED
        certificate.finance_reviewed_by = self.user
        certificate.finance_reviewed_at = timezone.now()
        certificate.save()

        inspection_item.refresh_from_db()
        self.assertEqual(inspection_item.batch_number, f'{certificate.contract_no}-L{inspection_item.id}')

        batch = ItemBatch.objects.get(item=self.consumable_item, batch_number=inspection_item.batch_number)
        self.assertTrue(
            StockEntryItem.objects.filter(
                stock_entry__inspection_certificate=certificate,
                item=self.consumable_item,
                batch=batch,
            ).exists()
        )
        receipt_item = StockEntryItem.objects.get(
            stock_entry__inspection_certificate=certificate,
            stock_entry__entry_type='RECEIPT',
            stock_entry__from_location__isnull=True,
            item=self.consumable_item,
            batch=batch,
        )
        self.assertEqual(receipt_item.accepted_quantity, 10)
        self.assertEqual(receipt_item.stock_register, self.register)
        self.assertEqual(receipt_item.page_number, 1)

    def test_inspection_item_distribution_endpoint_returns_quantity_lot_breakdown(self):
        certificate = self._certificate('TRACK-IC-CON-002')
        inspection_item = InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.consumable_item,
            item_description='Staplers',
            tendered_quantity=10,
            accepted_quantity=10,
            rejected_quantity=0,
            unit_price=10,
            central_register=self.register,
            central_register_page_no='1',
            stock_register=self.register,
            stock_register_page_no='2',
        )

        certificate.status = 'COMPLETED'
        certificate.stage = InspectionStage.COMPLETED
        certificate.finance_reviewed_by = self.user
        certificate.finance_reviewed_at = timezone.now()
        certificate.save()

        inspection_item.refresh_from_db()
        batch = ItemBatch.objects.get(item=self.consumable_item, batch_number=inspection_item.batch_number)

        StockRecord.objects.filter(item=self.consumable_item, batch=batch).delete()
        StockAllocation.objects.filter(item=self.consumable_item, batch=batch).delete()

        StockRecord.objects.create(
            item=self.consumable_item,
            batch=batch,
            location=self.root.auto_created_store,
            quantity=4,
            allocated_quantity=0,
            in_transit_quantity=1,
        )
        StockRecord.objects.create(
            item=self.consumable_item,
            batch=batch,
            location=self.department.auto_created_store,
            quantity=6,
            allocated_quantity=2,
            in_transit_quantity=0,
        )
        person = Person.objects.create(name='Lab Attendant', designation='Attendant')
        person.standalone_locations.add(self.department)
        allocation = StockAllocation.objects.create(
            item=self.consumable_item,
            batch=batch,
            source_location=self.department.auto_created_store,
            quantity=2,
            allocated_to_person=person,
            status=AllocationStatus.ALLOCATED,
            allocated_by=self.user,
        )

        client = APIClient()
        client.force_authenticate(user=self.user)
        response = client.get(
            f'/api/inventory/inspections/{certificate.id}/items/{inspection_item.id}/distribution/'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['inspection']['id'], certificate.id)
        self.assertEqual(response.data['inspection_item']['id'], inspection_item.id)
        self.assertEqual(response.data['inspection_item']['tracking_lot'], inspection_item.batch_number)
        self.assertEqual(response.data['batch']['id'], batch.id)
        self.assertEqual(response.data['batch']['batch_number'], inspection_item.batch_number)

        root_unit = next(unit for unit in response.data['units'] if unit['id'] == self.root.id)
        self.assertEqual(root_unit['totalQuantity'], 4)
        self.assertEqual(root_unit['inTransitQuantity'], 1)
        self.assertEqual(root_unit['stores'][0]['batchId'], batch.id)
        self.assertEqual(root_unit['stores'][0]['batchNumber'], inspection_item.batch_number)

        department_unit = next(unit for unit in response.data['units'] if unit['id'] == self.department.id)
        self.assertEqual(department_unit['totalQuantity'], 6)
        self.assertEqual(department_unit['allocatedQuantity'], 2)
        self.assertEqual(department_unit['allocations'][0]['id'], allocation.id)
        self.assertEqual(department_unit['allocations'][0]['targetName'], 'Lab Attendant')
        self.assertEqual(department_unit['allocations'][0]['batchId'], batch.id)


class StockRegisterDomainPermissionBootstrapTests(TestCase):
    def test_stock_register_domain_permissions_exist(self):
        perms = set(
            Permission.objects.filter(content_type__app_label='inventory').values_list('codename', flat=True)
        )

        self.assertTrue(
            {
                'view_stock_registers',
                'create_stock_registers',
                'edit_stock_registers',
                'delete_stock_registers',
            }.issubset(perms)
        )


class StockEntryStoreHierarchyRulesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Hierarchy Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.root.refresh_from_db()
        cls.central_store = cls.root.auto_created_store

        cls.csit = Location.objects.create(
            name='Hierarchy CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.csit.refresh_from_db()
        cls.csit_main_store = cls.csit.auto_created_store

        cls.root_regular_store = Location.objects.create(
            name='Hierarchy White House Store',
            location_type=LocationType.STORE,
            parent_location=cls.root,
            is_store=True,
        )
        cls.root_regular_annex_store = Location.objects.create(
            name='Hierarchy Admin Store',
            location_type=LocationType.STORE,
            parent_location=cls.root,
            is_store=True,
        )

        cls.electrical = Location.objects.create(
            name='Hierarchy Electrical',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.electrical.refresh_from_db()
        cls.electrical_main_store = cls.electrical.auto_created_store

        cls.csit_lab = Location.objects.create(
            name='Hierarchy CSIT Lab',
            location_type=LocationType.LAB,
            parent_location=cls.csit,
            is_standalone=False,
        )
        cls.csit_lab_store = Location.objects.create(
            name='Hierarchy CSIT Lab Store',
            location_type=LocationType.STORE,
            parent_location=cls.csit_lab,
            is_store=True,
        )
        cls.csit_lab_two_store = Location.objects.create(
            name='Hierarchy CSIT Lab Two Store',
            location_type=LocationType.STORE,
            parent_location=cls.csit_main_store,
            is_store=True,
        )
        cls.electrical_lab_store = Location.objects.create(
            name='Hierarchy Electrical Lab Store',
            location_type=LocationType.STORE,
            parent_location=cls.electrical_main_store,
            is_store=True,
        )

        cls.user = User.objects.create_user(username='hierarchy_rules', password='pw')

    def transferrable_ids(self, source):
        return set(self.user.profile.get_transferrable_locations(source).values_list('id', flat=True))

    def test_central_store_transfers_to_root_level_stores_and_standalone_main_stores(self):
        ids = self.transferrable_ids(self.central_store)

        self.assertIn(self.root_regular_store.id, ids)
        self.assertIn(self.root_regular_annex_store.id, ids)
        self.assertIn(self.csit_main_store.id, ids)
        self.assertIn(self.electrical_main_store.id, ids)
        self.assertNotIn(self.central_store.id, ids)
        self.assertNotIn(self.csit_lab_store.id, ids)

    def test_model_validation_allows_central_store_to_root_level_regular_store(self):
        entry = StockEntry(
            entry_type='ISSUE',
            from_location=self.central_store,
            to_location=self.root_regular_store,
            status='DRAFT',
            created_by=self.user,
        )

        entry.clean()

    def test_standalone_main_store_transfers_to_central_and_same_scope_regular_stores(self):
        ids = self.transferrable_ids(self.csit_main_store)

        self.assertIn(self.central_store.id, ids)
        self.assertIn(self.csit_lab_store.id, ids)
        self.assertIn(self.csit_lab_two_store.id, ids)
        self.assertNotIn(self.electrical_main_store.id, ids)
        self.assertNotIn(self.electrical_lab_store.id, ids)

    def test_regular_store_transfers_to_own_main_store_and_same_scope_peer_regular_stores(self):
        ids = self.transferrable_ids(self.csit_lab_store)

        self.assertIn(self.csit_main_store.id, ids)
        self.assertIn(self.csit_lab_two_store.id, ids)
        self.assertNotIn(self.central_store.id, ids)
        self.assertNotIn(self.electrical_lab_store.id, ids)

    def test_root_regular_store_transfers_to_central_and_peer_root_regular_stores(self):
        ids = self.transferrable_ids(self.root_regular_store)

        self.assertIn(self.central_store.id, ids)
        self.assertIn(self.root_regular_annex_store.id, ids)
        self.assertNotIn(self.csit_main_store.id, ids)
        self.assertNotIn(self.csit_lab_store.id, ids)

    def test_model_validation_allows_main_store_to_same_scope_regular_store(self):
        entry = StockEntry(
            entry_type='ISSUE',
            from_location=self.csit_main_store,
            to_location=self.csit_lab_store,
            status='DRAFT',
            created_by=self.user,
        )

        entry.clean()

    def test_model_validation_blocks_regular_store_to_central_store(self):
        entry = StockEntry(
            entry_type='ISSUE',
            from_location=self.csit_lab_store,
            to_location=self.central_store,
            status='DRAFT',
            created_by=self.user,
        )

        with self.assertRaises(ValidationError):
            entry.clean()

    def test_model_validation_allows_regular_store_to_peer_regular_store(self):
        entry = StockEntry(
            entry_type='ISSUE',
            from_location=self.csit_lab_store,
            to_location=self.csit_lab_two_store,
            status='DRAFT',
            created_by=self.user,
        )

        entry.clean()

    def test_model_validation_allows_root_regular_store_to_peer_root_regular_store(self):
        entry = StockEntry(
            entry_type='ISSUE',
            from_location=self.root_regular_store,
            to_location=self.root_regular_annex_store,
            status='DRAFT',
            created_by=self.user,
        )

        entry.clean()


class LocationApiPermissionAndScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='University Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.dept_a = Location.objects.create(
            name='Dept A',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.dept_a_room = Location.objects.create(
            name='Dept A Room',
            location_type=LocationType.ROOM,
            parent_location=cls.dept_a,
            is_standalone=False,
        )
        cls.dept_a_lab = Location.objects.create(
            name='Dept A Lab',
            location_type=LocationType.LAB,
            parent_location=cls.dept_a_room,
            is_standalone=False,
        )
        cls.dept_b = Location.objects.create(
            name='Dept B',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )

    def setUp(self):
        self.client = APIClient()

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _user_mgmt_perm(self, codename):
        return Permission.objects.get(content_type__app_label='user_management', codename=codename)

    def _make_user(self, username):
        return User.objects.create_user(username=username, password='pw')

    def _rows(self, response):
        data = response.data
        if isinstance(data, dict) and 'results' in data:
            return data['results']
        return data

    def test_list_requires_domain_view_locations_perm(self):
        user = self._make_user('no_domain_view')
        user.user_permissions.add(self._perm('view_location'))
        user.profile.assigned_locations.add(self.root)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/locations/')

        self.assertEqual(resp.status_code, 403)

    def test_scoped_list_returns_assigned_standalone_and_descendants_only(self):
        user = self._make_user('scoped_viewer')
        user.user_permissions.add(self._perm('view_locations'))
        user.user_permissions.add(self._perm('view_location'))
        user.profile.assigned_locations.add(self.dept_a)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/locations/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.dept_a.id, returned_ids)
        self.assertIn(self.dept_a_room.id, returned_ids)
        self.assertNotIn(self.dept_b.id, returned_ids)

    def test_store_assigned_user_views_parent_standalone_and_descendants_only(self):
        user = self._make_user('store_scoped_viewer')
        user.user_permissions.add(self._perm('view_locations'))
        dept_a_store = self.dept_a.auto_created_store
        user.profile.assigned_locations.add(dept_a_store)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/locations/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.dept_a.id, returned_ids)
        self.assertIn(dept_a_store.id, returned_ids)
        self.assertIn(self.dept_a_room.id, returned_ids)
        self.assertIn(self.dept_a_lab.id, returned_ids)
        self.assertNotIn(self.root.id, returned_ids)
        self.assertNotIn(self.dept_b.id, returned_ids)

    def test_create_requires_domain_create_locations_perm(self):
        user = self._make_user('loc_view_only')
        user.user_permissions.add(self._perm('view_locations'))
        user.user_permissions.add(self._perm('view_location'))
        user.profile.assigned_locations.add(self.root)

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/locations/',
            {
                'name': 'Dept C',
                'location_type': LocationType.DEPARTMENT,
                'parent_location': self.root.id,
                'is_standalone': True,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_assignable_returns_assigned_location_descendants_only_for_scoped_user(self):
        user = self._make_user('assignable_scoped')
        user.user_permissions.add(self._perm('view_locations'))
        user.user_permissions.add(self._perm('view_location'))
        user.profile.assigned_locations.add(self.dept_a)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/locations/assignable/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.dept_a.id, returned_ids)
        self.assertIn(self.dept_a_room.id, returned_ids)
        self.assertIn(self.dept_a_lab.id, returned_ids)
        self.assertNotIn(self.dept_b.id, returned_ids)

    def test_assignable_ignores_view_all_user_accounts_for_non_root_assigned_user(self):
        user = self._make_user('assignable_view_all_scoped')
        user.user_permissions.add(self._perm('view_locations'))
        user.user_permissions.add(self._perm('view_location'))
        user.user_permissions.add(self._user_mgmt_perm('view_all_user_accounts'))
        user.profile.assigned_locations.add(self.dept_a)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/locations/assignable/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.dept_a.id, returned_ids)
        self.assertIn(self.dept_a_room.id, returned_ids)
        self.assertIn(self.dept_a_lab.id, returned_ids)
        self.assertNotIn(self.dept_b.id, returned_ids)

    def test_assignable_ignores_system_admin_role_for_non_root_assigned_user(self):
        user = self._make_user('assignable_system_admin_scoped')
        group = Group.objects.create(name='System Admin')
        user.groups.add(group)
        user.user_permissions.add(self._perm('view_locations'))
        user.user_permissions.add(self._perm('view_location'))
        user.profile.assigned_locations.add(self.dept_a)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/locations/assignable/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.dept_a.id, returned_ids)
        self.assertIn(self.dept_a_room.id, returned_ids)
        self.assertIn(self.dept_a_lab.id, returned_ids)
        self.assertNotIn(self.dept_b.id, returned_ids)

    def test_assignable_root_assigned_user_can_assign_all_active_locations(self):
        user = self._make_user('assignable_root')
        user.user_permissions.add(self._perm('view_locations'))
        user.user_permissions.add(self._perm('view_location'))
        user.profile.assigned_locations.add(self.root)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/locations/assignable/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.root.id, returned_ids)
        self.assertIn(self.dept_a.id, returned_ids)
        self.assertIn(self.dept_a_room.id, returned_ids)
        self.assertIn(self.dept_a_lab.id, returned_ids)
        self.assertIn(self.dept_b.id, returned_ids)

    def test_serializer_enforces_model_clean_invariant_for_root_creation(self):
        user = self._make_user('loc_creator')
        user.user_permissions.add(self._perm('view_locations'))
        user.user_permissions.add(self._perm('create_locations'))
        user.user_permissions.add(self._perm('view_location'))
        user.profile.assigned_locations.add(self.root)

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/locations/',
            {
                'name': 'Invalid Extra Root',
                'location_type': LocationType.DEPARTMENT,
                'parent_location': None,
                'is_standalone': True,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn('parent_location', resp.data)


class LocationStandaloneWorkflowTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_superuser(
            username='location_admin',
            email='location_admin@example.com',
            password='pw',
        )
        self.client.force_authenticate(user=self.user)

    def _rows(self, response):
        data = response.data
        if isinstance(data, dict) and 'results' in data:
            return data['results']
        return data

    def test_standalone_create_endpoint_creates_first_root_and_central_store(self):
        resp = self.client.post(
            '/api/inventory/locations/standalone/',
            {
                'name': 'NED University',
                'location_type': LocationType.DEPARTMENT,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        root = Location.objects.get(pk=resp.data['id'])
        self.assertIsNone(root.parent_location)
        self.assertTrue(root.is_standalone)
        self.assertEqual(root.hierarchy_level, 0)
        self.assertIsNotNone(root.auto_created_store)
        self.assertEqual(root.auto_created_store.name, 'Central Store')
        self.assertTrue(root.auto_created_store.is_main_store)
        self.assertEqual(root.auto_created_store.parent_location, root)

    def test_standalone_create_endpoint_locks_child_to_root_and_uses_main_store_name(self):
        root = Location.objects.create(
            name='NED University',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )

        resp = self.client.post(
            '/api/inventory/locations/standalone/',
            {
                'name': 'CSIT',
                'location_type': LocationType.DEPARTMENT,
                'parent_location': None,
                'is_standalone': False,
                'main_store_name': 'CSIT Main Inventory',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        csit = Location.objects.get(pk=resp.data['id'])
        self.assertEqual(csit.parent_location, root)
        self.assertTrue(csit.is_standalone)
        self.assertEqual(csit.auto_created_store.name, 'CSIT Main Inventory')
        self.assertEqual(csit.auto_created_store.parent_location, csit)

    def test_standalone_list_endpoint_returns_only_standalone_locations(self):
        root = Location.objects.create(
            name='NED University',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        csit = Location.objects.create(
            name='CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=root,
            is_standalone=True,
        )
        room = Location.objects.create(
            name='CSIT Room 101',
            location_type=LocationType.ROOM,
            parent_location=csit,
            is_standalone=False,
        )

        resp = self.client.get('/api/inventory/locations/standalone/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(root.id, returned_ids)
        self.assertIn(csit.id, returned_ids)
        self.assertNotIn(root.auto_created_store.id, returned_ids)
        self.assertNotIn(csit.auto_created_store.id, returned_ids)
        self.assertNotIn(room.id, returned_ids)

    def test_children_endpoint_returns_immediate_children_and_root_excludes_standalones(self):
        root = Location.objects.create(
            name='NED University',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        csit = Location.objects.create(
            name='CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=root,
            is_standalone=True,
        )
        root_lab = Location.objects.create(
            name='Root Lab',
            location_type=LocationType.LAB,
            parent_location=root,
            is_standalone=False,
        )
        csit_room = Location.objects.create(
            name='CSIT Room 101',
            location_type=LocationType.ROOM,
            parent_location=csit,
            is_standalone=False,
        )
        nested_room = Location.objects.create(
            name='Nested Room',
            location_type=LocationType.ROOM,
            parent_location=csit_room,
            is_standalone=False,
        )

        root_resp = self.client.get(f'/api/inventory/locations/{root.id}/children/')
        csit_resp = self.client.get(f'/api/inventory/locations/{csit.id}/children/')

        self.assertEqual(root_resp.status_code, 200)
        root_ids = {row['id'] for row in self._rows(root_resp)}
        self.assertIn(root_lab.id, root_ids)
        self.assertIn(root.auto_created_store.id, root_ids)
        self.assertNotIn(csit.id, root_ids)

        self.assertEqual(csit_resp.status_code, 200)
        csit_ids = {row['id'] for row in self._rows(csit_resp)}
        self.assertIn(csit_room.id, csit_ids)
        self.assertIn(csit.auto_created_store.id, csit_ids)
        self.assertNotIn(nested_room.id, csit_ids)

    def test_children_create_endpoint_locks_parent_and_marks_child_non_standalone(self):
        root = Location.objects.create(
            name='NED University',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        csit = Location.objects.create(
            name='CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=root,
            is_standalone=True,
        )

        resp = self.client.post(
            f'/api/inventory/locations/{csit.id}/children/',
            {
                'name': 'CSIT Lab 1',
                'location_type': LocationType.LAB,
                'parent_location': root.id,
                'is_standalone': True,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        child = Location.objects.get(pk=resp.data['id'])
        self.assertEqual(child.parent_location, csit)
        self.assertFalse(child.is_standalone)

    def test_children_create_endpoint_marks_store_type_as_store(self):
        root = Location.objects.create(
            name='Store Type Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        csit = Location.objects.create(
            name='Store Type CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=root,
            is_standalone=True,
        )

        resp = self.client.post(
            f'/api/inventory/locations/{csit.id}/children/',
            {
                'name': 'CSIT Lab Store',
                'location_type': LocationType.STORE,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        child = Location.objects.get(pk=resp.data['id'])
        self.assertTrue(child.is_store)
        self.assertFalse(child.is_standalone)

    def test_children_create_endpoint_allows_store_capability_separate_from_type(self):
        root = Location.objects.create(
            name='Explicit Store Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        csit = Location.objects.create(
            name='Explicit Store CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=root,
            is_standalone=True,
        )

        resp = self.client.post(
            f'/api/inventory/locations/{csit.id}/children/',
            {
                'name': 'CSIT Lab Inventory Room',
                'location_type': LocationType.LAB,
                'is_store': True,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        child = Location.objects.get(pk=resp.data['id'])
        self.assertEqual(child.location_type, LocationType.LAB)
        self.assertTrue(child.is_store)
        self.assertFalse(child.is_standalone)


class CategoryApiDomainPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.category = Category.objects.create(
            name='Existing Category',
            category_type=CategoryType.FIXED_ASSET,
        )

    def setUp(self):
        self.client = APIClient()

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _make_user(self, username):
        return User.objects.create_user(username=username, password='pw')

    def test_list_requires_domain_view_categories_perm(self):
        user = self._make_user('category_legacy_view')
        user.user_permissions.add(self._perm('view_category'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/categories/')

        self.assertEqual(resp.status_code, 403)

    def test_list_allows_domain_view_categories_perm(self):
        user = self._make_user('category_domain_view')
        user.user_permissions.add(self._perm('view_categories'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/categories/')

        self.assertEqual(resp.status_code, 200)

    def test_create_requires_domain_create_categories_perm(self):
        user = self._make_user('category_legacy_add')
        user.user_permissions.add(self._perm('add_category'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/categories/',
            {
                'name': 'Posted Category',
                'category_type': CategoryType.CONSUMABLE,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_create_rejects_non_admin_with_create_categories_perm(self):
        """Category creation is admin-only; the domain perm alone is not enough."""
        user = self._make_user('category_domain_create')
        user.user_permissions.add(self._perm('create_categories'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/categories/',
            {
                'name': 'Domain Created Category',
                'category_type': CategoryType.CONSUMABLE,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_create_allows_superuser(self):
        user = self._make_user('category_admin_create')
        user.is_superuser = True
        user.save()

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/categories/',
            {
                'name': 'Admin Created Category',
                'category_type': CategoryType.CONSUMABLE,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)

    def test_patch_requires_domain_edit_categories_perm(self):
        user = self._make_user('category_legacy_change')
        user.user_permissions.add(self._perm('change_category'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/categories/{self.category.id}/',
            {'name': 'Renamed Category'},
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_patch_allows_domain_edit_categories_perm(self):
        user = self._make_user('category_domain_edit')
        user.user_permissions.add(self._perm('edit_categories'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/categories/{self.category.id}/',
            {'name': 'Domain Edited Category'},
            format='json',
        )

        self.assertEqual(resp.status_code, 200)

    def test_delete_requires_domain_delete_categories_perm(self):
        user = self._make_user('category_legacy_delete')
        user.user_permissions.add(self._perm('delete_category'))

        self.client.force_authenticate(user=user)
        resp = self.client.delete(f'/api/inventory/categories/{self.category.id}/')

        self.assertEqual(resp.status_code, 403)

    def test_delete_allows_domain_delete_categories_perm(self):
        user = self._make_user('category_domain_delete')
        user.user_permissions.add(self._perm('delete_categories'))

        category = Category.objects.create(
            name='Domain Deletable Category',
            category_type=CategoryType.CONSUMABLE,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.delete(f'/api/inventory/categories/{category.id}/')

        self.assertEqual(resp.status_code, 204)

    def test_create_with_notes_succeeds_without_invalid_model_kwargs(self):
        user = self._make_user('category_notes_create')
        user.is_superuser = True
        user.save()

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/categories/',
            {
                'name': 'Category With Notes',
                'category_type': CategoryType.CONSUMABLE,
                'notes': 'created from category form',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        created = Category.objects.get(id=resp.data['id'])
        self.assertEqual(created.name, 'Category With Notes')
        self.assertEqual(created.category_type, CategoryType.CONSUMABLE)

    def test_patch_with_notes_succeeds_without_invalid_model_kwargs(self):
        user = self._make_user('category_notes_patch')
        user.user_permissions.add(self._perm('edit_categories'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/categories/{self.category.id}/',
            {
                'name': 'Existing Category (Updated With Notes)',
                'notes': 'edited from category form',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.category.refresh_from_db()
        self.assertEqual(self.category.name, 'Existing Category (Updated With Notes)')

    def test_patch_allows_subcategory_tracking_type_change(self):
        """Category-level tracking_type is now an optional fallback, freely mutable
        by an authorized editor; the per-item lock sits on Item instead."""
        user = self._make_user('category_tracking_patch')
        user.user_permissions.add(self._perm('edit_categories'))
        parent = Category.objects.create(
            name='Fixed Asset Parent',
            category_type=CategoryType.FIXED_ASSET,
            default_depreciation_rate=12,
        )
        child = Category.objects.create(
            name='Fixed Asset Child',
            parent_category=parent,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.INDIVIDUAL,
            default_depreciation_rate=12,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/categories/{child.id}/',
            {'tracking_type': TrackingType.QUANTITY},
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        child.refresh_from_db()
        self.assertEqual(child.tracking_type, TrackingType.QUANTITY)


class ItemApiDomainPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='University Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.csit = Location.objects.create(
            name='CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='CSIT Store',
            location_type=LocationType.STORE,
            parent_location=cls.csit,
            is_store=True,
        )
        cls.ee = Location.objects.create(
            name='Electrical Engineering',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.ee_store = Location.objects.create(
            name='EE Store',
            location_type=LocationType.STORE,
            parent_location=cls.ee,
            is_store=True,
        )
        cls.parent_category = Category.objects.create(
            name='Computing Hardware',
            category_type=CategoryType.FIXED_ASSET,
        )
        cls.subcategory = Category.objects.create(
            name='Processors',
            parent_category=cls.parent_category,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        cls.item = Item.objects.create(
            name='Core i5 Processor',
            category=cls.subcategory,
            acct_unit='unit',
            specifications='Intel Core i5',
        )
        cls.batch = ItemBatch.objects.create(
            item=cls.item,
            batch_number='B-001',
        )
        cls.instance = ItemInstance.objects.create(
            item=cls.item,
            current_location=cls.store,
            serial_number='CPU-001',
        )
        StockRecord.objects.create(
            item=cls.item,
            batch=cls.batch,
            location=cls.store,
            quantity=5,
            allocated_quantity=2,
        )
        StockRecord.objects.create(
            item=cls.item,
            batch=None,
            location=cls.ee_store,
            quantity=2,
            allocated_quantity=0,
        )

    def setUp(self):
        self.client = APIClient()

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _make_user(self, username):
        user = User.objects.create_user(username=username, password='pw')
        user.profile.assigned_locations.add(self.root, self.store)
        user.user_permissions.add(self._perm('view_scoped_distribution'))
        return user

    def test_list_requires_domain_view_items_perm(self):
        user = self._make_user('item_legacy_view')
        user.user_permissions.add(self._perm('view_item'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/items/')

        self.assertEqual(resp.status_code, 403)

    def test_list_allows_domain_view_items_perm(self):
        user = self._make_user('item_domain_view')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/items/')

        self.assertEqual(resp.status_code, 200)

    def test_create_requires_domain_create_items_perm(self):
        user = self._make_user('item_legacy_add')
        user.user_permissions.add(self._perm('add_item'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/items/',
            {
                'name': 'Blocked Item',
                'category': self.subcategory.id,
                'acct_unit': 'unit',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_create_allows_domain_create_items_perm(self):
        user = self._make_user('item_domain_create')
        user.user_permissions.add(self._perm('create_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/items/',
            {
                'name': 'Domain Created Item',
                'category': self.subcategory.id,
                'tracking_type': 'INDIVIDUAL',
                'acct_unit': 'unit',
                'low_stock_threshold': 4,
                'description': 'A domain-created test item.',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['low_stock_threshold'], 4)
        self.assertEqual(resp.data['tracking_type'], 'INDIVIDUAL')
        self.assertEqual(resp.data['resolved_tracking_type'], 'INDIVIDUAL')

    def test_create_requires_tracking_type(self):
        """New items must explicitly carry their own tracking_type."""
        user = self._make_user('item_requires_tracking')
        user.user_permissions.add(self._perm('create_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/items/',
            {
                'name': 'Trackingless Item',
                'category': self.subcategory.id,
                'acct_unit': 'unit',
                'low_stock_threshold': 1,
                'description': 'This should be rejected.',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('tracking_type', resp.data)

    def test_patch_rejects_tracking_type_change_after_instances_exist(self):
        """Once ItemInstance rows exist, the per-item tracking_type is locked."""
        user = self._make_user('item_tracking_lock')
        user.user_permissions.add(self._perm('edit_items'))
        # self.item already has self.instance (INDIVIDUAL) in setUpTestData.
        self.item.tracking_type = TrackingType.INDIVIDUAL
        self.item.save(update_fields=['tracking_type'])

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/items/{self.item.id}/',
            {'tracking_type': TrackingType.QUANTITY},
            format='json',
        )

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertIn('tracking_type', resp.data)
        self.item.refresh_from_db()
        self.assertEqual(self.item.tracking_type, TrackingType.INDIVIDUAL)

    def test_patch_allows_tracking_type_change_with_no_instances_or_batches(self):
        """Without instances or batches, the per-item tracking_type is free to change."""
        user = self._make_user('item_tracking_free')
        user.user_permissions.add(self._perm('edit_items'))
        # Fresh item with no dependents.
        fresh = Item.objects.create(
            name='Fresh Item',
            category=self.subcategory,
            tracking_type=TrackingType.INDIVIDUAL,
            acct_unit='unit',
            description='Fresh enough to flip.',
        )

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/items/{fresh.id}/',
            {'tracking_type': TrackingType.QUANTITY},
            format='json',
        )

        self.assertEqual(resp.status_code, 200, resp.data)
        fresh.refresh_from_db()
        self.assertEqual(fresh.tracking_type, TrackingType.QUANTITY)

    def test_list_exposes_instance_and_batch_counts(self):
        """The item form reads these counts to disable the tracking_type dropdown."""
        user = self._make_user('item_counts_view')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/items/{self.item.id}/')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['instance_count'], 1)
        self.assertEqual(resp.data['batch_count'], 1)

    def test_list_exposes_low_stock_threshold_and_flag(self):
        self.item.low_stock_threshold = 10
        self.item.save(update_fields=['low_stock_threshold'])
        user = self._make_user('item_low_stock_view')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/items/')

        self.assertEqual(resp.status_code, 200)
        row = next(record for record in resp.data['results'] if record['id'] == self.item.id)
        self.assertEqual(row['low_stock_threshold'], 10)
        self.assertTrue(row['is_low_stock'])
        self.assertEqual(row['standalone_location_count'], 2)

    def test_root_assigned_user_sees_university_wide_item_aggregates_without_distribution_permission(self):
        user = User.objects.create_user(username='item_root_scope_no_distribution', password='pw')
        user.profile.assigned_locations.add(self.root)
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/items/')

        self.assertEqual(resp.status_code, 200)
        row = next(record for record in resp.data['results'] if record['id'] == self.item.id)
        self.assertEqual(row['total_quantity'], 7)
        self.assertEqual(row['available_quantity'], 5)

    def test_level_one_standalone_user_sees_only_own_item_aggregates(self):
        user = User.objects.create_user(username='item_level_one_scope', password='pw')
        user.profile.assigned_locations.add(self.csit)
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/items/')

        self.assertEqual(resp.status_code, 200)
        row = next(record for record in resp.data['results'] if record['id'] == self.item.id)
        self.assertEqual(row['total_quantity'], 5)
        self.assertEqual(row['available_quantity'], 3)
        self.assertEqual(row['standalone_location_count'], 1)

    def test_item_scope_filter_limits_aggregates_to_selected_assigned_store(self):
        user = User.objects.create_user(username='item_store_filter_scope', password='pw')
        user.profile.assigned_locations.add(self.csit, self.store)
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/items/?scope=store:{self.store.id}')

        self.assertEqual(resp.status_code, 200)
        row = next(record for record in resp.data['results'] if record['id'] == self.item.id)
        self.assertEqual(row['total_quantity'], 5)
        self.assertEqual(row['available_quantity'], 3)

    def test_update_allows_domain_edit_items_perm(self):
        user = self._make_user('item_domain_edit')
        user.user_permissions.add(self._perm('edit_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/items/{self.item.id}/',
            {
                'low_stock_threshold': 2,
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual(self.item.low_stock_threshold, 2)

    def test_distribution_hierarchical_allows_domain_view_items_perm(self):
        user = self._make_user('item_distribution_view')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/distribution/hierarchical/?item={self.item.id}')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in resp.data}
        self.assertIn(self.csit.id, returned_ids)

    def test_distribution_hierarchical_aggregates_store_rows_across_batches_for_same_location(self):
        user = self._make_user('item_distribution_aggregate')
        user.user_permissions.add(self._perm('view_items'))
        StockRecord.objects.create(
            item=self.item,
            batch=None,
            location=self.store,
            quantity=4,
            allocated_quantity=1,
            in_transit_quantity=1,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/distribution/hierarchical/?item={self.item.id}')

        self.assertEqual(resp.status_code, 200)
        unit = next(row for row in resp.data if row['id'] == self.csit.id)

        self.assertEqual(unit['totalQuantity'], 9)
        self.assertEqual(unit['availableQuantity'], 5)
        self.assertEqual(unit['allocatedQuantity'], 3)
        self.assertEqual(unit['inTransitQuantity'], 1)

    def test_distribution_hierarchical_breaks_store_totals_down_by_batch_and_allocation(self):
        user = self._make_user('item_distribution_nested_batches')
        user.user_permissions.add(self._perm('view_items'))
        second_batch = ItemBatch.objects.create(
            item=self.item,
            batch_number='B-002',
        )
        lab = Location.objects.create(
            name='CSIT Lab 1',
            location_type=LocationType.LAB,
            parent_location=self.csit,
        )
        employee = Person.objects.create(name='Dr. A. Khan')
        StockRecord.objects.create(
            item=self.item,
            batch=second_batch,
            location=self.store,
            quantity=4,
            allocated_quantity=1,
        )
        StockAllocation.objects.create(
            item=self.item,
            batch=self.batch,
            source_location=self.store,
            allocated_to_person=employee,
            quantity=2,
            status=AllocationStatus.ALLOCATED,
        )
        StockAllocation.objects.create(
            item=self.item,
            batch=second_batch,
            source_location=self.store,
            allocated_to_location=lab,
            quantity=1,
            status=AllocationStatus.ALLOCATED,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/distribution/hierarchical/?item={self.item.id}')

        self.assertEqual(resp.status_code, 200)
        unit = next(row for row in resp.data if row['id'] == self.csit.id)
        store = next(row for row in unit['stores'] if row['locationId'] == self.store.id)
        batches = {row['batchNumber']: row for row in store['batches']}

        self.assertEqual(store['quantity'], 9)
        self.assertEqual(store['allocatedTotal'], 3)
        self.assertEqual(batches['B-001']['quantity'], 5)
        self.assertEqual(batches['B-001']['allocatedTotal'], 2)
        self.assertEqual(batches['B-001']['allocations'][0]['targetName'], 'Dr. A. Khan')
        self.assertEqual(batches['B-001']['allocations'][0]['targetType'], 'PERSON')
        self.assertEqual(batches['B-001']['allocations'][0]['quantity'], 2)
        self.assertEqual(batches['B-002']['quantity'], 4)
        self.assertEqual(batches['B-002']['allocatedTotal'], 1)
        self.assertEqual(batches['B-002']['allocations'][0]['targetName'], 'CSIT Lab 1')
        self.assertEqual(batches['B-002']['allocations'][0]['targetType'], 'LOCATION')
        self.assertEqual(batches['B-002']['allocations'][0]['quantity'], 1)

    def test_distribution_hierarchical_respects_selected_scope_filter(self):
        user = User.objects.create_user(username='item_distribution_store_filter', password='pw')
        user.profile.assigned_locations.add(self.root, self.store)
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/distribution/hierarchical/?item={self.item.id}&scope=store:{self.store.id}')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in resp.data}
        self.assertIn(self.csit.id, returned_ids)
        self.assertNotIn(self.ee.id, returned_ids)

    def test_batch_listing_respects_selected_scope_filter(self):
        user = User.objects.create_user(username='item_batch_store_filter', password='pw')
        user.profile.assigned_locations.add(self.root, self.store)
        user.user_permissions.add(self._perm('view_items'))
        StockRecord.objects.create(
            item=self.item,
            batch=self.batch,
            location=self.ee_store,
            quantity=4,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/item-batches/?item={self.item.id}&scope=store:{self.store.id}')

        self.assertEqual(resp.status_code, 200)
        payload = resp.data['results'] if isinstance(resp.data, dict) and 'results' in resp.data else resp.data
        row = next(record for record in payload if record['id'] == self.batch.id)
        self.assertEqual(row['quantity'], 5)

    def test_instance_listing_respects_selected_scope_filter(self):
        user = User.objects.create_user(username='item_instance_store_filter', password='pw')
        user.profile.assigned_locations.add(self.root, self.store)
        user.user_permissions.add(self._perm('view_items'))
        outside_instance = ItemInstance.objects.create(
            item=self.item,
            current_location=self.ee_store,
            serial_number='CPU-EE-001',
        )

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/item-instances/?item={self.item.id}&scope=store:{self.store.id}')

        self.assertEqual(resp.status_code, 200)
        payload = resp.data['results'] if isinstance(resp.data, dict) and 'results' in resp.data else resp.data
        returned_ids = {record['id'] for record in payload}
        self.assertIn(self.instance.id, returned_ids)
        self.assertNotIn(outside_instance.id, returned_ids)

    def test_distribution_scope_options_expose_default_and_assigned_store_filters(self):
        user = User.objects.create_user(username='item_distribution_scope_options', password='pw')
        user.profile.assigned_locations.add(self.csit, self.store)
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/distribution/scope-options/')

        self.assertEqual(resp.status_code, 200)
        option_ids = {row['id'] for row in resp.data['options']}
        self.assertEqual(resp.data['default'], [f'standalone:{self.csit.id}'])
        self.assertIn(f'standalone:{self.csit.id}', option_ids)
        self.assertIn(f'store:{self.store.id}', option_ids)
        self.assertNotIn(f'standalone:{self.ee.id}', option_ids)

    def test_distribution_scope_options_expose_standalones_for_root_user(self):
        user = User.objects.create_superuser(
            username='item_distribution_scope_root',
            password='pw',
            email='root@example.com',
        )

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/distribution/scope-options/')

        self.assertEqual(resp.status_code, 200)
        option_ids = {row['id'] for row in resp.data['options']}
        self.assertIn('all', option_ids)
        self.assertIn(f'root:{self.root.id}', option_ids)
        self.assertIn(f'standalone:{self.csit.id}', option_ids)
        self.assertIn(f'standalone:{self.ee.id}', option_ids)

    def test_distribution_rows_include_parent_standalone_tags_for_reporting_filters(self):
        tag = LocationTag.objects.create(name='Engineering Faculty', category='DEAN_FACULTY')
        self.csit.tags.add(tag)
        user = self._make_user('item_distribution_standalone_tag')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/distribution/')

        self.assertEqual(resp.status_code, 200)
        payload = resp.data['results'] if isinstance(resp.data, dict) and 'results' in resp.data else resp.data
        csit_store_row = next(row for row in payload if row['location'] == self.store.id)
        self.assertIn(tag.id, csit_store_row['location_tags'])
        self.assertIn('Dean Faculty: Engineering Faculty', [
            row['label'] for row in csit_store_row['location_tags_display']
        ])

    def test_distribution_tag_options_include_parent_standalone_tags(self):
        tag = LocationTag.objects.create(name='Engineering Faculty', category='DEAN_FACULTY')
        self.csit.tags.add(tag)
        user = self._make_user('item_distribution_tag_options')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/distribution/tag-options/')

        self.assertEqual(resp.status_code, 200)
        self.assertIn('Dean Faculty: Engineering Faculty', [row['label'] for row in resp.data])

    def test_distribution_rows_expose_report_subcategory_and_contract_number(self):
        certificate = InspectionCertificate.objects.create(
            contract_no='IC-REPORT-001',
            contractor_name='Report Supplier',
            indenter='CSIT',
            indent_no='IND-REPORT-001',
            department=self.csit,
            stage=InspectionStage.COMPLETED,
            status='COMPLETED',
        )
        InspectionItem.objects.create(
            inspection_certificate=certificate,
            item=self.item,
            item_description='Processor shipment',
            tendered_quantity=5,
            accepted_quantity=5,
            batch_number=self.batch.batch_number,
        )
        user = self._make_user('item_distribution_report_fields')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/distribution/')

        self.assertEqual(resp.status_code, 200)
        payload = resp.data['results'] if isinstance(resp.data, dict) and 'results' in resp.data else resp.data
        csit_store_row = next(row for row in payload if row['location'] == self.store.id)
        self.assertEqual(csit_store_row['subcategory_name'], self.subcategory.name)
        self.assertIn('IC-REPORT-001', csit_store_row['source_inspection_contracts'])

    def test_batches_allow_domain_view_items_perm(self):
        user = self._make_user('item_batch_view')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/item-batches/?item={self.item.id}')

        self.assertEqual(resp.status_code, 200)

    def test_instances_require_domain_view_items_perm(self):
        user = self._make_user('item_instance_no_view')

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/item-instances/?item={self.item.id}')

        self.assertEqual(resp.status_code, 403)

    def test_instances_allow_domain_view_items_perm(self):
        user = self._make_user('item_instance_view')
        user.user_permissions.add(self._perm('view_items'))

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/item-instances/?item={self.item.id}')

        self.assertEqual(resp.status_code, 200)

    def test_serial_import_preview_matches_blank_scoped_instances(self):
        user = self._make_user('item_instance_serial_preview')
        user.user_permissions.add(self._perm('view_items'), self._perm('change_item_instance'))
        certificate = InspectionCertificate.objects.create(
            contract_no='CN-SERIAL-BASIC-001',
            contract_date=timezone.now().date(),
            contractor_name='Serial Vendor',
            indenter='CSIT',
            department=self.csit,
        )
        first_blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )
        second_blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/item-instances/serial-import-preview/',
            {
                'item': self.item.id,
                'inspection_contract_no': 'CN-SERIAL-BASIC-001',
                'store_ids': [self.store.id],
                'serial_numbers': '1. CPU-101\n2. CPU-102\n',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data['can_apply'])
        self.assertEqual(resp.data['available_instance_count'], 2)
        self.assertEqual(
            [(line['serial_number'], line['instance'], line['status']) for line in resp.data['lines']],
            [('CPU-101', first_blank.id, 'MATCHED'), ('CPU-102', second_blank.id, 'MATCHED')],
        )

    def test_serial_import_preview_scopes_by_inspection_contract_number(self):
        user = self._make_user('item_instance_serial_contract_preview')
        user.user_permissions.add(self._perm('view_items'), self._perm('change_item_instance'))
        certificate = InspectionCertificate.objects.create(
            contract_no='CN-SERIAL-001',
            contract_date=timezone.now().date(),
            contractor_name='Serial Vendor',
            indenter='CSIT',
            department=self.csit,
        )
        first_blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )
        second_blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )
        ItemInstance.objects.create(item=self.item, current_location=self.store)

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/item-instances/serial-import-preview/',
            {
                'item': self.item.id,
                'inspection_contract_no': 'CN-SERIAL-001',
                'store_ids': [self.store.id],
                'serial_numbers': 'CPU-CN-001\nCPU-CN-002',
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['inspection_certificate'], certificate.id)
        self.assertEqual(resp.data['inspection_contract_no'], 'CN-SERIAL-001')
        self.assertEqual(resp.data['available_instance_count'], 2)
        self.assertEqual(
            [line['instance'] for line in resp.data['lines']],
            [first_blank.id, second_blank.id],
        )

    def test_serial_import_apply_requires_assignments_from_selected_contract(self):
        user = self._make_user('item_instance_serial_contract_apply')
        user.user_permissions.add(self._perm('view_items'), self._perm('change_item_instance'))
        certificate = InspectionCertificate.objects.create(
            contract_no='CN-SERIAL-002',
            contract_date=timezone.now().date(),
            contractor_name='Serial Vendor',
            indenter='CSIT',
            department=self.csit,
        )
        matching_blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )
        other_blank = ItemInstance.objects.create(item=self.item, current_location=self.store)

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/item-instances/serial-import-apply/',
            {
                'item': self.item.id,
                'inspection_contract_no': 'CN-SERIAL-002',
                'store_ids': [self.store.id],
                'assignments': [
                    {'instance': matching_blank.id, 'serial_number': 'CPU-CN-101'},
                    {'instance': other_blank.id, 'serial_number': 'CPU-CN-102'},
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn('not available in your scope', str(resp.data))

    def test_serial_import_apply_updates_matched_blank_instances(self):
        user = self._make_user('item_instance_serial_apply')
        user.user_permissions.add(self._perm('view_items'), self._perm('change_item_instance'))
        certificate = InspectionCertificate.objects.create(
            contract_no='CN-SERIAL-BASIC-002',
            contract_date=timezone.now().date(),
            contractor_name='Serial Vendor',
            indenter='CSIT',
            department=self.csit,
        )
        first_blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )
        second_blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/item-instances/serial-import-apply/',
            {
                'item': self.item.id,
                'inspection_contract_no': 'CN-SERIAL-BASIC-002',
                'store_ids': [self.store.id],
                'assignments': [
                    {'instance': first_blank.id, 'serial_number': 'CPU-201'},
                    {'instance': second_blank.id, 'serial_number': 'CPU-202'},
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['applied_count'], 2)
        first_blank.refresh_from_db()
        second_blank.refresh_from_db()
        self.assertEqual(first_blank.serial_number, 'CPU-201')
        self.assertEqual(second_blank.serial_number, 'CPU-202')

    def test_serial_import_apply_rejects_existing_serial_number(self):
        user = self._make_user('item_instance_serial_duplicate')
        user.user_permissions.add(self._perm('view_items'), self._perm('change_item_instance'))
        certificate = InspectionCertificate.objects.create(
            contract_no='CN-SERIAL-BASIC-003',
            contract_date=timezone.now().date(),
            contractor_name='Serial Vendor',
            indenter='CSIT',
            department=self.csit,
        )
        blank = ItemInstance.objects.create(
            item=self.item,
            current_location=self.store,
            inspection_certificate=certificate,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/item-instances/serial-import-apply/',
            {
                'item': self.item.id,
                'inspection_contract_no': 'CN-SERIAL-BASIC-003',
                'store_ids': [self.store.id],
                'assignments': [
                    {'instance': blank.id, 'serial_number': 'CPU-001'},
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn('already assigned', str(resp.data))


class StockEntryApiDomainPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Stock Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.csit = Location.objects.create(
            name='Stock CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.store = Location.objects.create(
            name='Stock CSIT Store',
            location_type=LocationType.STORE,
            parent_location=cls.csit,
            is_store=True,
            is_main_store=True,
        )
        cls.child_store = Location.objects.create(
            name='Stock CSIT Lab Store',
            location_type=LocationType.STORE,
            parent_location=cls.store,
            is_store=True,
        )
        cls.non_store_location = Location.objects.create(
            name='Stock CSIT Lab',
            location_type=LocationType.LAB,
            parent_location=cls.csit,
            is_standalone=False,
        )
        cls.person = Person.objects.create(
            name='Stock Entry Person',
            department='Stock CSIT',
        )
        cls.person.standalone_locations.add(cls.csit)
        cls.parent_category = Category.objects.create(
            name='Stock Entry Hardware',
            category_type=CategoryType.FIXED_ASSET,
        )
        cls.subcategory = Category.objects.create(
            name='Stock Entry Mouse',
            parent_category=cls.parent_category,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.QUANTITY,
        )
        cls.item = Item.objects.create(
            name='USB Mouse',
            category=cls.subcategory,
            acct_unit='unit',
        )
        cls.consumable_parent_category = Category.objects.create(
            name='Stock Entry Office Supplies',
            category_type=CategoryType.CONSUMABLE,
        )
        cls.consumable_subcategory = Category.objects.create(
            name='Stock Entry Staplers',
            parent_category=cls.consumable_parent_category,
            category_type=CategoryType.CONSUMABLE,
            tracking_type=TrackingType.QUANTITY,
        )
        cls.consumable_item = Item.objects.create(
            name='Stapler Box',
            category=cls.consumable_subcategory,
            acct_unit='box',
        )
        cls.batch = ItemBatch.objects.create(
            item=cls.item,
            batch_number='MOUSE-B1',
        )
        cls.consumable_batch_a = ItemBatch.objects.create(
            item=cls.consumable_item,
            batch_number='STAPLER-B1',
        )
        cls.consumable_batch_b = ItemBatch.objects.create(
            item=cls.consumable_item,
            batch_number='STAPLER-B2',
        )
        cls.source_stock = StockRecord.objects.create(
            item=cls.item,
            batch=cls.batch,
            location=cls.store,
            quantity=10,
        )
        cls.consumable_stock_a = StockRecord.objects.create(
            item=cls.consumable_item,
            batch=cls.consumable_batch_a,
            location=cls.store,
            quantity=4,
        )
        cls.consumable_stock_b = StockRecord.objects.create(
            item=cls.consumable_item,
            batch=cls.consumable_batch_b,
            location=cls.store,
            quantity=6,
        )
        cls.entry = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=cls.store,
            to_location=cls.child_store,
            status='DRAFT',
        )
        StockEntryItem.objects.create(
            stock_entry=cls.entry,
            item=cls.item,
            batch=cls.batch,
            quantity=3,
        )

    def setUp(self):
        self.client = APIClient()

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _make_user(self, username):
        user = User.objects.create_user(username=username, password='pw')
        user.profile.assigned_locations.add(self.root, self.store)
        user.user_permissions.add(self._perm('view_scoped_distribution'))
        return user

    def _payload(self, purpose='Created from domain permission test'):
        return {
            'entry_type': 'ISSUE',
            'from_location': self.store.id,
            'to_location': self.child_store.id,
            'status': 'DRAFT',
            'purpose': purpose,
            'remarks': '',
            'items': [
                {
                    'item': self.item.id,
                    'batch': self.batch.id,
                    'quantity': 1,
                    'instances': [],
                    'stock_register': None,
                    'page_number': None,
                    'ack_stock_register': None,
                    'ack_page_number': None,
                }
            ],
        }

    def _consumable_payload(self, *, quantity=1, to_location=None, issued_to=None, purpose='Consumable movement'):
        return {
            'entry_type': 'ISSUE',
            'from_location': self.store.id,
            'to_location': to_location,
            'issued_to': issued_to,
            'status': 'DRAFT',
            'purpose': purpose,
            'remarks': '',
            'items': [
                {
                    'item': self.consumable_item.id,
                    'batch': None,
                    'quantity': quantity,
                    'instances': [],
                    'stock_register': None,
                    'page_number': None,
                    'ack_stock_register': None,
                    'ack_page_number': None,
                }
            ],
        }

    def _register(self, store, number):
        return StockRegister.objects.create(register_number=number, store=store)

    def _inspection_certificate(self, contract_no):
        return InspectionCertificate.objects.create(
            date=timezone.now().date(),
            contract_no=contract_no,
            contract_date=timezone.now().date(),
            contractor_name='Stock Detail Supplier',
            contractor_address='Block D',
            indenter='Stock Detail Indenter',
            indent_no=f'IND-{contract_no}',
            department=self.csit,
            date_of_delivery=timezone.now().date(),
            delivery_type='FULL',
            remarks='Stock detail link check',
            inspected_by='Inspector',
            date_of_inspection=timezone.now().date(),
            consignee_name='Consignee',
            consignee_designation='Manager',
            stage=InspectionStage.FINANCE_REVIEW,
            status='IN_PROGRESS',
        )

    def _completed_transfer(self, user, *, quantity=4, purpose='Completed transfer'):
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('acknowledge_stockentry'))
        ack_register = self._register(self.child_store, f'ACK-{purpose[:16].upper()}')
        payload = self._payload(purpose)
        payload['items'][0]['quantity'] = quantity

        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')
        self.assertEqual(create_resp.status_code, 201)
        issue = StockEntry.objects.get(id=create_resp.data['id'])
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')
        receipt_item = receipt.items.get()

        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{receipt.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': receipt_item.id,
                        'quantity': receipt_item.quantity,
                        'instances': [],
                        'ack_stock_register': ack_register.id,
                        'ack_page_number': 1,
                    }
                ]
            },
            format='json',
        )
        self.assertEqual(ack_resp.status_code, 200, ack_resp.data)
        issue.refresh_from_db()
        return issue

    def _completed_person_return(self, user, *, allocated_quantity=4, returned_quantity=2, purpose='Completed person return'):
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('acknowledge_stockentry'))

        issue_payload = self._payload(f'{purpose} issue')
        issue_payload['to_location'] = None
        issue_payload['issued_to'] = self.person.id
        issue_payload['items'][0]['quantity'] = allocated_quantity
        issue_resp = self.client.post('/api/inventory/stock-entries/', issue_payload, format='json')
        self.assertEqual(issue_resp.status_code, 201)

        return_payload = {
            'entry_type': 'RECEIPT',
            'from_location': None,
            'to_location': self.store.id,
            'issued_to': self.person.id,
            'status': 'DRAFT',
            'purpose': purpose,
            'remarks': '',
            'items': [
                {
                    'item': self.item.id,
                    'batch': self.batch.id,
                    'quantity': returned_quantity,
                    'instances': [],
                    'stock_register': None,
                    'page_number': None,
                    'ack_stock_register': None,
                    'ack_page_number': None,
                }
            ],
        }
        return_resp = self.client.post('/api/inventory/stock-entries/', return_payload, format='json')
        self.assertEqual(return_resp.status_code, 201)
        return_entry = StockEntry.objects.get(id=return_resp.data['id'])
        return_item = return_entry.items.get()
        if return_entry.status == 'PENDING_ACK':
            ack_register = self._register(self.store, f'ACK-RET-{return_entry.id}')
            ack_resp = self.client.post(
                f'/api/inventory/stock-entries/{return_entry.id}/acknowledge/',
                {
                    'items': [
                        {
                            'id': return_item.id,
                            'quantity': return_item.quantity,
                            'instances': [],
                            'ack_stock_register': ack_register.id,
                            'ack_page_number': 1,
                        }
                    ]
                },
                format='json',
            )
            self.assertEqual(ack_resp.status_code, 200, ack_resp.data)
        else:
            self.assertEqual(return_entry.status, 'COMPLETED')
        return_entry.refresh_from_db()
        return return_entry

    def _allocation(self, *, person=None, location=None, quantity=1, status=AllocationStatus.ALLOCATED):
        return StockAllocation.objects.create(
            item=self.item,
            batch=self.batch,
            source_location=self.store,
            quantity=quantity,
            allocated_to_person=person,
            allocated_to_location=location,
            status=status,
        )

    def test_list_requires_domain_view_stock_entries_perm(self):
        user = self._make_user('stock_entry_legacy_view')
        user.user_permissions.add(self._perm('view_stockentry'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-entries/')

        self.assertEqual(resp.status_code, 403)

    def test_list_allows_domain_view_stock_entries_perm(self):
        user = self._make_user('stock_entry_domain_view')
        user.user_permissions.add(self._perm('view_stock_entries'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-entries/')

        self.assertEqual(resp.status_code, 200)

    def test_scope_stores_returns_only_directly_assigned_source_stores(self):
        user = User.objects.create_user(username='stock_entry_source_store_options', password='pw')
        user.profile.assigned_locations.add(self.csit, self.child_store)
        user.user_permissions.add(self._perm('view_stock_entries'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-entries/scope-stores/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in resp.data}
        self.assertEqual(returned_ids, {self.child_store.id})

    def test_allocations_use_stock_entry_scope_for_assigned_main_store_user(self):
        user = User.objects.create_user(username='stock_entry_allocation_scope', password='pw')
        user.profile.assigned_locations.add(self.store)
        user.user_permissions.add(self._perm('view_stockallocation'))
        allocation = self._allocation(location=self.non_store_location)

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-allocations/?status=ALLOCATED')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in resp.data['results']} if 'results' in resp.data else {row['id'] for row in resp.data}
        self.assertIn(allocation.id, returned_ids)

    def test_create_rejects_source_store_derived_only_from_assigned_standalone(self):
        user = User.objects.create_user(username='stock_entry_standalone_source_blocked', password='pw')
        user.profile.assigned_locations.add(self.csit)
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Standalone without direct store')

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('from_location', resp.data)
        self.assertFalse(StockEntry.objects.filter(purpose='Standalone without direct store').exists())

    def test_create_allows_directly_assigned_source_store(self):
        user = User.objects.create_user(username='stock_entry_direct_store_source', password='pw')
        user.profile.assigned_locations.add(self.store)
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Direct source store')

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201, resp.data)

    def test_list_scopes_entries_by_stock_entry_workflow_without_distribution_permission(self):
        issue_to_child = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.store,
            to_location=self.child_store,
            status='COMPLETED',
        )
        receipt_to_child = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=self.store,
            to_location=self.child_store,
            status='PENDING_ACK',
            reference_entry=issue_to_child,
        )
        issue_to_store = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.child_store,
            to_location=self.store,
            status='COMPLETED',
        )
        receipt_to_store = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=self.child_store,
            to_location=self.store,
            status='PENDING_ACK',
            reference_entry=issue_to_store,
        )
        return_to_store = StockEntry.objects.create(
            entry_type='RETURN',
            from_location=self.child_store,
            to_location=self.store,
            status='PENDING_ACK',
            reference_entry=receipt_to_child,
        )

        store_user = User.objects.create_user(username='stock_entry_store_scope', password='pw')
        store_user.profile.assigned_locations.add(self.store)
        store_user.user_permissions.add(self._perm('view_stock_entries'))

        child_store_user = User.objects.create_user(username='stock_entry_child_scope', password='pw')
        child_store_user.profile.assigned_locations.add(self.child_store)
        child_store_user.user_permissions.add(self._perm('view_stock_entries'))

        self.client.force_authenticate(user=store_user)
        store_resp = self.client.get('/api/inventory/stock-entries/')
        self.assertEqual(store_resp.status_code, 200)
        store_numbers = {row['entry_number'] for row in store_resp.data['results']}
        self.assertIn(issue_to_child.entry_number, store_numbers)
        self.assertIn(receipt_to_child.entry_number, store_numbers)
        self.assertIn(issue_to_store.entry_number, store_numbers)
        self.assertIn(receipt_to_store.entry_number, store_numbers)
        self.assertIn(return_to_store.entry_number, store_numbers)

        self.client.force_authenticate(user=child_store_user)
        child_resp = self.client.get('/api/inventory/stock-entries/')
        self.assertEqual(child_resp.status_code, 200)
        child_numbers = {row['entry_number'] for row in child_resp.data['results']}
        self.assertIn(receipt_to_child.entry_number, child_numbers)
        self.assertIn(issue_to_store.entry_number, child_numbers)
        self.assertNotIn(issue_to_child.entry_number, child_numbers)
        self.assertNotIn(receipt_to_store.entry_number, child_numbers)
        self.assertNotIn(return_to_store.entry_number, child_numbers)

    def test_main_store_assigned_user_sees_workflow_entries_for_entire_standalone(self):
        peer_store = Location.objects.create(
            name='Stock CSIT Peer Store',
            location_type=LocationType.STORE,
            parent_location=self.csit,
            is_store=True,
        )
        ee = Location.objects.create(
            name='Stock EE Scope',
            location_type=LocationType.DEPARTMENT,
            parent_location=self.root,
            is_standalone=True,
        )
        ee_store = ee.auto_created_store
        issue_from_peer = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=peer_store,
            to_location=self.child_store,
            status='COMPLETED',
        )
        receipt_to_child = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=peer_store,
            to_location=self.child_store,
            status='PENDING_ACK',
            reference_entry=issue_from_peer,
        )
        outside_issue = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=ee_store,
            to_location=self.store,
            status='COMPLETED',
        )
        user = User.objects.create_user(username='stock_entry_main_store_scope', password='pw')
        user.profile.assigned_locations.add(self.store)
        user.user_permissions.add(self._perm('view_stock_entries'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-entries/')

        self.assertEqual(resp.status_code, 200)
        entry_numbers = {row['entry_number'] for row in resp.data['results']}
        self.assertIn(issue_from_peer.entry_number, entry_numbers)
        self.assertIn(receipt_to_child.entry_number, entry_numbers)
        self.assertNotIn(outside_issue.entry_number, entry_numbers)

    def test_central_manager_role_does_not_leak_source_issue_to_destination_store_user(self):
        central_store = Location.objects.create(
            name='Stock Central Store',
            location_type=LocationType.STORE,
            parent_location=self.root,
            is_store=True,
            is_main_store=True,
        )
        white_house_store = Location.objects.create(
            name='Stock White House Store',
            location_type=LocationType.STORE,
            parent_location=self.root,
            is_store=True,
        )
        issue_to_white_house = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=central_store,
            to_location=white_house_store,
            status='COMPLETED',
        )
        receipt_for_white_house = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=central_store,
            to_location=white_house_store,
            status='PENDING_ACK',
            reference_entry=issue_to_white_house,
        )
        central_group = Group.objects.create(name='Central Store Manager')
        destination_user = User.objects.create_user(username='stock_entry_white_house_scope', password='pw')
        destination_user.groups.add(central_group)
        destination_user.profile.assigned_locations.add(white_house_store)
        destination_user.user_permissions.add(self._perm('view_stock_entries'))

        self.client.force_authenticate(user=destination_user)
        resp = self.client.get('/api/inventory/stock-entries/')

        self.assertEqual(resp.status_code, 200)
        entry_numbers = {row['entry_number'] for row in resp.data['results']}
        self.assertIn(receipt_for_white_house.entry_number, entry_numbers)
        self.assertNotIn(issue_to_white_house.entry_number, entry_numbers)

    def test_central_store_manager_defaults_to_assigned_main_store_standalone_and_can_filter_store(self):
        central_store = Location.objects.create(
            name='Stock Root Central Store',
            location_type=LocationType.STORE,
            parent_location=self.root,
            is_store=True,
            is_main_store=True,
        )
        white_house_store = Location.objects.create(
            name='Stock Root White House Store',
            location_type=LocationType.STORE,
            parent_location=self.root,
            is_store=True,
        )
        central_issue = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=central_store,
            to_location=white_house_store,
            status='COMPLETED',
        )
        white_house_receipt = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=central_store,
            to_location=white_house_store,
            status='PENDING_ACK',
            reference_entry=central_issue,
        )
        unrelated_issue = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.store,
            to_location=self.child_store,
            status='COMPLETED',
        )
        central_group = Group.objects.create(name='Central Store Manager')
        central_user = User.objects.create_user(username='stock_entry_central_scope', password='pw')
        central_user.groups.add(central_group)
        central_user.profile.assigned_locations.add(central_store)
        central_user.user_permissions.add(self._perm('view_stock_entries'))

        self.client.force_authenticate(user=central_user)
        default_resp = self.client.get('/api/inventory/stock-entries/')
        self.assertEqual(default_resp.status_code, 200)
        default_numbers = {row['entry_number'] for row in default_resp.data['results']}
        self.assertIn(central_issue.entry_number, default_numbers)
        self.assertIn(white_house_receipt.entry_number, default_numbers)
        self.assertNotIn(unrelated_issue.entry_number, default_numbers)

        central_store_resp = self.client.get(f'/api/inventory/stock-entries/?store={central_store.id}')
        self.assertEqual(central_store_resp.status_code, 200)
        central_store_numbers = {row['entry_number'] for row in central_store_resp.data['results']}
        self.assertIn(central_issue.entry_number, central_store_numbers)
        self.assertNotIn(white_house_receipt.entry_number, central_store_numbers)
        self.assertNotIn(unrelated_issue.entry_number, central_store_numbers)

    def test_multi_store_user_defaults_to_all_assigned_stores_and_can_filter_one_store(self):
        issue_to_child = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.store,
            to_location=self.child_store,
            status='COMPLETED',
        )
        receipt_to_child = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=self.store,
            to_location=self.child_store,
            status='PENDING_ACK',
            reference_entry=issue_to_child,
        )
        issue_to_store = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.child_store,
            to_location=self.store,
            status='COMPLETED',
        )
        receipt_to_store = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=self.child_store,
            to_location=self.store,
            status='PENDING_ACK',
            reference_entry=issue_to_store,
        )
        user = User.objects.create_user(username='stock_entry_multi_store_scope', password='pw')
        user.profile.assigned_locations.add(self.store, self.child_store)
        user.user_permissions.add(self._perm('view_stock_entries'))

        self.client.force_authenticate(user=user)
        default_resp = self.client.get('/api/inventory/stock-entries/')
        self.assertEqual(default_resp.status_code, 200)
        default_numbers = {row['entry_number'] for row in default_resp.data['results']}
        self.assertIn(issue_to_child.entry_number, default_numbers)
        self.assertIn(receipt_to_child.entry_number, default_numbers)
        self.assertIn(issue_to_store.entry_number, default_numbers)
        self.assertIn(receipt_to_store.entry_number, default_numbers)

        store_resp = self.client.get(f'/api/inventory/stock-entries/?store={self.store.id}')
        self.assertEqual(store_resp.status_code, 200)
        store_numbers = {row['entry_number'] for row in store_resp.data['results']}
        self.assertIn(issue_to_child.entry_number, store_numbers)
        self.assertIn(receipt_to_store.entry_number, store_numbers)
        self.assertNotIn(receipt_to_child.entry_number, store_numbers)
        self.assertNotIn(issue_to_store.entry_number, store_numbers)

        child_store_resp = self.client.get(f'/api/inventory/stock-entries/?store={self.child_store.id}')
        self.assertEqual(child_store_resp.status_code, 200)
        child_store_numbers = {row['entry_number'] for row in child_store_resp.data['results']}
        self.assertIn(receipt_to_child.entry_number, child_store_numbers)
        self.assertIn(issue_to_store.entry_number, child_store_numbers)
        self.assertNotIn(issue_to_child.entry_number, child_store_numbers)
        self.assertNotIn(receipt_to_store.entry_number, child_store_numbers)

    def test_create_requires_domain_create_stock_entries_perm(self):
        user = self._make_user('stock_entry_legacy_add')
        user.user_permissions.add(self._perm('add_stockentry'))

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', self._payload(), format='json')

        self.assertEqual(resp.status_code, 403)

    def test_create_allows_domain_create_stock_entries_perm(self):
        user = self._make_user('stock_entry_domain_create')
        user.user_permissions.add(self._perm('create_stock_entries'))

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', self._payload(), format='json')

        self.assertEqual(resp.status_code, 201, resp.data)

    def test_create_issue_auto_splits_consumable_quantity_across_internal_batches(self):
        user = self._make_user('stock_entry_consumable_batchless_transfer')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._consumable_payload(
            quantity=7,
            to_location=self.child_store.id,
            purpose='Consumable transfer without explicit batch',
        )

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'PENDING_ACK')

        issue = StockEntry.objects.get(id=resp.data['id'])
        issue_items = list(issue.items.order_by('batch_id'))
        self.assertEqual(
            [(item.batch.batch_number if item.batch else None, item.quantity) for item in issue_items],
            [('STAPLER-B1', 4), ('STAPLER-B2', 3)],
        )

        linked_receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')
        linked_items = list(linked_receipt.items.order_by('batch_id'))
        self.assertEqual(
            [(item.batch.batch_number if item.batch else None, item.quantity) for item in linked_items],
            [('STAPLER-B1', 4), ('STAPLER-B2', 3)],
        )

        self.consumable_stock_a.refresh_from_db()
        self.consumable_stock_b.refresh_from_db()
        self.assertEqual(self.consumable_stock_a.in_transit_quantity, 4)
        self.assertEqual(self.consumable_stock_b.in_transit_quantity, 3)

    def test_create_issue_auto_splits_quantity_item_across_available_stock_records(self):
        user = self._make_user('stock_entry_quantity_batchless_transfer')
        user.user_permissions.add(self._perm('create_stock_entries'))
        second_batch = ItemBatch.objects.create(
            item=self.item,
            batch_number='MOUSE-B2',
        )
        second_stock = StockRecord.objects.create(
            item=self.item,
            batch=second_batch,
            location=self.store,
            quantity=6,
        )
        payload = self._payload('Quantity item transfer without explicit batch')
        payload['items'][0]['batch'] = None
        payload['items'][0]['quantity'] = 12

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201)
        issue = StockEntry.objects.get(id=resp.data['id'])
        issue_items = list(issue.items.order_by('batch_id'))
        self.assertEqual(
            [(item.batch.batch_number if item.batch else None, item.quantity) for item in issue_items],
            [('MOUSE-B1', 10), ('MOUSE-B2', 2)],
        )

        self.source_stock.refresh_from_db()
        second_stock.refresh_from_db()
        self.assertEqual(self.source_stock.in_transit_quantity, 10)
        self.assertEqual(second_stock.in_transit_quantity, 2)

    def test_create_issue_rejects_duplicate_item_lines(self):
        user = self._make_user('stock_entry_duplicate_item_lines')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Duplicate item issue')
        payload['items'].append({
            **payload['items'][0],
            'quantity': 2,
        })

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('Each item can only be added once', str(resp.data))
        self.source_stock.refresh_from_db()
        self.assertEqual(self.source_stock.in_transit_quantity, 0)

    def test_create_issue_rejects_quantity_above_available_stock(self):
        user = self._make_user('stock_entry_over_issue')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Over issue item')
        payload['items'][0]['quantity'] = 11

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('exceeds available stock', str(resp.data))
        self.source_stock.refresh_from_db()
        self.assertEqual(self.source_stock.in_transit_quantity, 0)

    def test_reconciliation_voids_pending_quantity_issue_that_exceeds_source_stock(self):
        from inventory.services.stock_reconciliation_service import StockReconciliationService

        StockRecord.objects.filter(id=self.source_stock.id).update(
            quantity=15,
            in_transit_quantity=0,
            allocated_quantity=0,
        )
        issue = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.store,
            to_location=self.child_store,
            status='PENDING_ACK',
            purpose='Invalid duplicate quantity issue',
        )
        StockEntryItem.objects.create(
            stock_entry=issue,
            item=self.item,
            batch=self.batch,
            quantity=5,
        )
        StockEntryItem.objects.create(
            stock_entry=issue,
            item=self.item,
            batch=self.batch,
            quantity=11,
        )
        self.source_stock.refresh_from_db()
        self.assertEqual(self.source_stock.in_transit_quantity, 16)

        dry_run = StockReconciliationService.run(
            item_id=self.item.id,
            location_id=self.store.id,
            apply=False,
        )
        self.assertTrue(
            dry_run.findings.filter(finding_type='QUANTITY_PENDING_OVER_ISSUE').exists()
        )

        applied_run = StockReconciliationService.run(
            item_id=self.item.id,
            location_id=self.store.id,
            apply=True,
            reason='Repair invalid duplicate quantity issue',
        )

        issue.refresh_from_db()
        self.source_stock.refresh_from_db()
        self.assertEqual(issue.status, 'VOIDED')
        self.assertEqual(self.source_stock.in_transit_quantity, 0)
        self.assertTrue(
            applied_run.findings.filter(
                finding_type='QUANTITY_PENDING_OVER_ISSUE',
                applied=True,
            ).exists()
        )

    def test_create_allocation_auto_splits_consumable_quantity_across_internal_batches(self):
        user = self._make_user('stock_entry_consumable_batchless_allocation')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._consumable_payload(
            quantity=8,
            issued_to=self.person.id,
            purpose='Consumable allocation without explicit batch',
        )

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'COMPLETED')

        entry = StockEntry.objects.get(id=resp.data['id'])
        entry_items = list(entry.items.order_by('batch_id'))
        self.assertEqual(
            [(item.batch.batch_number if item.batch else None, item.quantity) for item in entry_items],
            [('STAPLER-B1', 4), ('STAPLER-B2', 4)],
        )

        allocations = list(StockAllocation.objects.filter(stock_entry=entry).order_by('batch_id'))
        self.assertEqual(
            [(allocation.batch.batch_number if allocation.batch else None, allocation.quantity) for allocation in allocations],
            [('STAPLER-B1', 4), ('STAPLER-B2', 4)],
        )

        self.consumable_stock_a.refresh_from_db()
        self.consumable_stock_b.refresh_from_db()
        self.assertEqual(self.consumable_stock_a.allocated_quantity, 4)
        self.assertEqual(self.consumable_stock_b.allocated_quantity, 4)

    def test_create_return_receipt_auto_splits_quantity_across_active_allocation_batches(self):
        user = self._make_user('stock_entry_batchless_return_receipt')
        user.user_permissions.add(self._perm('create_stock_entries'))
        StockAllocation.objects.create(
            item=self.consumable_item,
            batch=self.consumable_batch_a,
            source_location=self.store,
            quantity=4,
            allocated_to_person=self.person,
            status=AllocationStatus.ALLOCATED,
        )
        StockAllocation.objects.create(
            item=self.consumable_item,
            batch=self.consumable_batch_b,
            source_location=self.store,
            quantity=3,
            allocated_to_person=self.person,
            status=AllocationStatus.ALLOCATED,
        )
        payload = {
            'entry_type': 'RECEIPT',
            'from_location': None,
            'to_location': self.store.id,
            'issued_to': self.person.id,
            'status': 'DRAFT',
            'purpose': 'Batchless allocation return',
            'remarks': '',
            'items': [
                {
                    'item': self.consumable_item.id,
                    'batch': None,
                    'quantity': 6,
                    'instances': [],
                    'stock_register': None,
                    'page_number': None,
                    'ack_stock_register': None,
                    'ack_page_number': None,
                }
            ],
        }

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['status'], 'COMPLETED')
        entry = StockEntry.objects.get(id=resp.data['id'])
        entry_items = list(entry.items.order_by('batch_id'))
        self.assertEqual(
            [(item.batch.batch_number if item.batch else None, item.quantity) for item in entry_items],
            [('STAPLER-B1', 4), ('STAPLER-B2', 2)],
        )

    def test_create_forces_store_transfer_issue_to_pending_ack_and_creates_pending_receipt(self):
        user = self._make_user('stock_entry_force_pending_ack')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Force status to pending ack')
        payload['status'] = 'COMPLETED'

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'PENDING_ACK')
        linked_receipt = StockEntry.objects.get(reference_entry_id=resp.data['id'], entry_type='RECEIPT')
        self.assertEqual(linked_receipt.status, 'PENDING_ACK')

    def test_acknowledge_receipt_completes_receipt_and_parent_issue(self):
        user = self._make_user('stock_entry_acknowledger')
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('acknowledge_stockentry'))
        ack_register = self._register(self.child_store, 'ACK-FULL-1')

        self.client.force_authenticate(user=user)
        create_resp = self.client.post('/api/inventory/stock-entries/', self._payload('Acknowledge transfer'), format='json')
        self.assertEqual(create_resp.status_code, 201)
        linked_receipt = StockEntry.objects.get(reference_entry_id=create_resp.data['id'], entry_type='RECEIPT')
        receipt_item = linked_receipt.items.get()

        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{linked_receipt.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': receipt_item.id,
                        'quantity': receipt_item.quantity,
                        'instances': [],
                        'ack_stock_register': ack_register.id,
                        'ack_page_number': 1,
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(ack_resp.status_code, 200)
        linked_receipt.refresh_from_db()
        parent_issue = StockEntry.objects.get(id=create_resp.data['id'])
        self.assertEqual(linked_receipt.status, 'COMPLETED')
        self.assertEqual(parent_issue.status, 'COMPLETED')

    def test_issue_create_syncs_individual_instances_to_linked_receipt_and_acknowledge_self_heals_missing_receipt_instances(self):
        user = self._make_user('stock_entry_individual_sync')
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('acknowledge_stockentry'))
        ack_register = self._register(self.child_store, 'ACK-IND-1')

        individual_parent = Category.objects.create(
            name='Stock Entry Individual Hardware',
            category_type=CategoryType.FIXED_ASSET,
        )
        individual_category = Category.objects.create(
            name='Stock Entry Individual Device',
            parent_category=individual_parent,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        individual_item = Item.objects.create(
            name='Portable Device',
            category=individual_category,
            acct_unit='unit',
        )
        instance = ItemInstance.objects.create(
            item=individual_item,
            current_location=self.store,
            authority_store=self.store,
            status='AVAILABLE',
            created_by=user,
        )
        StockRecord.objects.create(
            item=individual_item,
            batch=None,
            location=self.store,
            quantity=1,
        )

        payload = {
            'entry_type': 'ISSUE',
            'from_location': self.store.id,
            'to_location': self.child_store.id,
            'status': 'DRAFT',
            'purpose': 'Individual transfer sync',
            'remarks': '',
            'items': [
                {
                    'item': individual_item.id,
                    'batch': None,
                    'quantity': 1,
                    'instances': [instance.id],
                    'stock_register': None,
                    'page_number': None,
                    'ack_stock_register': None,
                    'ack_page_number': None,
                }
            ],
        }

        self.client.force_authenticate(user=user)
        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(create_resp.status_code, 201)
        linked_receipt = StockEntry.objects.get(reference_entry_id=create_resp.data['id'], entry_type='RECEIPT')
        receipt_item = linked_receipt.items.get(item=individual_item)
        self.assertEqual(list(receipt_item.instances.values_list('id', flat=True)), [instance.id])

        receipt_item.instances.clear()
        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{linked_receipt.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': receipt_item.id,
                        'quantity': 1,
                        'instances': [instance.id],
                        'ack_stock_register': ack_register.id,
                        'ack_page_number': 1,
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(ack_resp.status_code, 200)
        receipt_item.refresh_from_db()
        self.assertEqual(list(receipt_item.instances.values_list('id', flat=True)), [instance.id])
        self.assertEqual(list(receipt_item.accepted_instances.values_list('id', flat=True)), [instance.id])
        instance.refresh_from_db()
        self.assertEqual(instance.current_location, self.child_store)
        self.assertEqual(instance.authority_store, self.child_store)

    def test_individual_allocation_to_non_store_keeps_authority_store_and_moves_current_location(self):
        user = self._make_user('stock_entry_individual_non_store_allocation')
        user.user_permissions.add(self._perm('create_stock_entries'))

        individual_parent = Category.objects.create(
            name='Stock Entry Allocation Individual Hardware',
            category_type=CategoryType.FIXED_ASSET,
        )
        individual_category = Category.objects.create(
            name='Stock Entry Allocation Individual Device',
            parent_category=individual_parent,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        individual_item = Item.objects.create(
            name='Allocated Portable Device',
            category=individual_category,
            acct_unit='unit',
        )
        instance = ItemInstance.objects.create(
            item=individual_item,
            current_location=self.store,
            authority_store=self.store,
            status='AVAILABLE',
            created_by=user,
        )
        StockRecord.objects.create(
            item=individual_item,
            batch=None,
            location=self.store,
            quantity=1,
        )

        payload = {
            'entry_type': 'ISSUE',
            'from_location': self.store.id,
            'to_location': self.non_store_location.id,
            'status': 'DRAFT',
            'purpose': 'Individual allocation to lab',
            'remarks': '',
            'items': [
                {
                    'item': individual_item.id,
                    'batch': None,
                    'quantity': 1,
                    'instances': [instance.id],
                    'stock_register': None,
                    'page_number': None,
                    'ack_stock_register': None,
                    'ack_page_number': None,
                }
            ],
        }

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201, resp.data)
        instance.refresh_from_db()
        self.assertEqual(instance.current_location, self.non_store_location)
        self.assertEqual(instance.authority_store, self.store)
        self.assertEqual(instance.status, 'ALLOCATED')

    def test_individual_allocation_to_person_displays_person_as_current_location(self):
        user = self._make_user('stock_entry_individual_person_allocation')
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('view_items'))

        individual_parent = Category.objects.create(
            name='Stock Entry Person Allocation Hardware',
            category_type=CategoryType.FIXED_ASSET,
        )
        individual_category = Category.objects.create(
            name='Stock Entry Person Allocation Device',
            parent_category=individual_parent,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        individual_item = Item.objects.create(
            name='Person Allocated Portable Device',
            category=individual_category,
            acct_unit='unit',
        )
        instance = ItemInstance.objects.create(
            item=individual_item,
            current_location=self.store,
            authority_store=self.store,
            status='AVAILABLE',
            created_by=user,
        )
        StockRecord.objects.create(
            item=individual_item,
            batch=None,
            location=self.store,
            quantity=1,
        )

        payload = {
            'entry_type': 'ISSUE',
            'from_location': self.store.id,
            'to_location': None,
            'issued_to': self.person.id,
            'status': 'DRAFT',
            'purpose': 'Individual allocation to person',
            'remarks': '',
            'items': [
                {
                    'item': individual_item.id,
                    'batch': None,
                    'quantity': 1,
                    'instances': [instance.id],
                    'stock_register': None,
                    'page_number': None,
                    'ack_stock_register': None,
                    'ack_page_number': None,
                }
            ],
        }

        self.client.force_authenticate(user=user)
        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')
        self.assertEqual(create_resp.status_code, 201, create_resp.data)

        instance.refresh_from_db()
        self.assertEqual(instance.current_location, self.store)
        self.assertEqual(instance.authority_store, self.store)
        self.assertEqual(instance.status, 'ALLOCATED')

        list_resp = self.client.get(f'/api/inventory/item-instances/?item={individual_item.id}')
        self.assertEqual(list_resp.status_code, 200)
        rows = list_resp.data['results'] if isinstance(list_resp.data, dict) and 'results' in list_resp.data else list_resp.data
        self.assertEqual(rows[0]['allocated_to'], self.person.name)
        self.assertEqual(rows[0]['allocated_to_type'], 'PERSON')
        self.assertEqual(rows[0]['location_name'], f'Allocated to {self.person.name}')
        self.assertEqual(rows[0]['authority_store_name'], self.store.name)

    def test_detail_includes_acknowledgement_audit_fields(self):
        user = self._make_user('stock_entry_detail_audit')
        user.user_permissions.add(self._perm('view_stock_entries'))
        user.user_permissions.add(self._perm('acknowledge_stockentry'))
        certificate = InspectionCertificate.objects.create(
            date=timezone.now().date(),
            contract_no='IC-STOCK-DETAIL-001',
            contract_date=timezone.now().date(),
            contractor_name='Detail Supplier',
            contractor_address='Block D',
            indenter='Detail Indenter',
            indent_no='IND-DETAIL-1',
            department=self.csit,
            date_of_delivery=timezone.now().date(),
            delivery_type='FULL',
            remarks='Detail link check',
            inspected_by='Inspector',
            date_of_inspection=timezone.now().date(),
            consignee_name='Consignee',
            consignee_designation='Manager',
            stage=InspectionStage.FINANCE_REVIEW,
            status='IN_PROGRESS',
            initiated_by=user,
            stock_filled_by=user,
            central_store_filled_by=user,
        )
        receipt = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=self.store,
            to_location=self.child_store,
            status='COMPLETED',
            reference_entry=self.entry,
            inspection_certificate=certificate,
            acknowledged_by=user,
        )

        self.client.force_authenticate(user=user)
        resp = self.client.get(f'/api/inventory/stock-entries/{receipt.id}/')

        self.assertEqual(resp.status_code, 200)
        self.assertIn('reference_entry', resp.data)
        self.assertIn('acknowledged_at', resp.data)
        self.assertIn('acknowledged_by_name', resp.data)
        self.assertEqual(resp.data['inspection_certificate'], certificate.id)
        self.assertEqual(resp.data['inspection_certificate_number'], 'IC-STOCK-DETAIL-001')

    def test_partial_receipt_acknowledgement_records_accepted_quantity_and_creates_pending_return(self):
        user = self._make_user('stock_entry_partial_acknowledger')
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('acknowledge_stockentry'))
        ack_register = self._register(self.child_store, 'ACK-PARTIAL-1')
        payload = self._payload('Partial acknowledgement transfer')
        payload['items'][0]['quantity'] = 5

        self.client.force_authenticate(user=user)
        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')
        self.assertEqual(create_resp.status_code, 201)
        source_record = StockRecord.objects.get(item=self.item, batch=self.batch, location=self.store)
        self.assertEqual(source_record.quantity, 10)
        self.assertEqual(source_record.in_transit_quantity, 5)
        self.assertEqual(source_record.available_quantity, 5)
        linked_receipt = StockEntry.objects.get(reference_entry_id=create_resp.data['id'], entry_type='RECEIPT')
        certificate = self._inspection_certificate('IC-PARTIAL-RETURN-001')
        linked_receipt.inspection_certificate = certificate
        linked_receipt.save(update_fields=['inspection_certificate'])
        receipt_item = linked_receipt.items.get()

        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{linked_receipt.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': receipt_item.id,
                        'quantity': 2,
                        'instances': [],
                        'ack_stock_register': ack_register.id,
                        'ack_page_number': 9,
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(ack_resp.status_code, 200)
        receipt_item.refresh_from_db()
        self.assertEqual(receipt_item.quantity, 5)
        self.assertEqual(receipt_item.accepted_quantity, 2)
        self.assertEqual(receipt_item.ack_stock_register, ack_register)
        self.assertEqual(receipt_item.ack_page_number, 9)
        return_entry = StockEntry.objects.get(reference_entry=linked_receipt, entry_type='RETURN')
        self.assertEqual(return_entry.from_location, self.child_store)
        self.assertEqual(return_entry.to_location, self.store)
        self.assertEqual(return_entry.status, 'PENDING_ACK')
        self.assertEqual(return_entry.inspection_certificate, certificate)
        self.assertEqual(return_entry.items.get().quantity, 3)
        return_detail_resp = self.client.get(f'/api/inventory/stock-entries/{return_entry.id}/')
        self.assertEqual(return_detail_resp.status_code, 200)
        self.assertEqual(return_detail_resp.data['inspection_certificate'], certificate.id)
        self.assertEqual(return_detail_resp.data['inspection_certificate_number'], 'IC-PARTIAL-RETURN-001')
        source_record.refresh_from_db()
        child_record = StockRecord.objects.get(item=self.item, batch=self.batch, location=self.child_store)
        self.assertEqual(source_record.quantity, 8)
        self.assertEqual(source_record.in_transit_quantity, 3)
        self.assertEqual(source_record.available_quantity, 5)
        self.assertEqual(child_record.quantity, 2)
        self.assertEqual(child_record.in_transit_quantity, 0)
        self.assertEqual(child_record.available_quantity, 2)

    def test_partial_transfer_return_acknowledgement_restores_source_available_from_in_transit(self):
        user = self._make_user('stock_entry_partial_return_recovery')
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('acknowledge_stockentry'))
        dest_ack_register = self._register(self.child_store, 'ACK-PARTIAL-RETURN-DEST')
        source_ack_register = self._register(self.store, 'ACK-PARTIAL-RETURN-SOURCE')
        payload = self._payload('Partial acknowledgement with return completion')
        payload['items'][0]['quantity'] = 5

        self.client.force_authenticate(user=user)
        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')
        self.assertEqual(create_resp.status_code, 201)

        linked_receipt = StockEntry.objects.get(reference_entry_id=create_resp.data['id'], entry_type='RECEIPT')
        receipt_item = linked_receipt.items.get()
        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{linked_receipt.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': receipt_item.id,
                        'quantity': 2,
                        'instances': [],
                        'ack_stock_register': dest_ack_register.id,
                        'ack_page_number': 4,
                    }
                ]
            },
            format='json',
        )
        self.assertEqual(ack_resp.status_code, 200)

        return_entry = StockEntry.objects.get(reference_entry=linked_receipt, entry_type='RETURN')
        return_item = return_entry.items.get()
        return_ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{return_entry.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': return_item.id,
                        'quantity': return_item.quantity,
                        'instances': [],
                        'ack_stock_register': source_ack_register.id,
                        'ack_page_number': 12,
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(return_ack_resp.status_code, 200)
        source_record = StockRecord.objects.get(item=self.item, batch=self.batch, location=self.store)
        child_record = StockRecord.objects.get(item=self.item, batch=self.batch, location=self.child_store)
        self.assertEqual(source_record.quantity, 8)
        self.assertEqual(source_record.in_transit_quantity, 0)
        self.assertEqual(source_record.available_quantity, 8)
        self.assertEqual(child_record.quantity, 2)
        self.assertEqual(child_record.available_quantity, 2)

    def test_return_acknowledgement_accepts_all_and_does_not_create_recursive_return(self):
        user = self._make_user('stock_entry_return_acknowledger')
        user.user_permissions.add(self._perm('acknowledge_stockentry'))
        ack_register = self._register(self.store, 'ACK-RETURN-1')
        receipt = StockEntry.objects.create(
            entry_type='RECEIPT',
            from_location=self.store,
            to_location=self.child_store,
            status='COMPLETED',
        )
        return_entry = StockEntry.objects.create(
            entry_type='RETURN',
            from_location=self.child_store,
            to_location=self.store,
            status='PENDING_ACK',
            reference_entry=receipt,
        )
        return_item = StockEntryItem.objects.create(
            stock_entry=return_entry,
            item=self.item,
            batch=self.batch,
            quantity=3,
        )

        self.client.force_authenticate(user=user)
        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{return_entry.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': return_item.id,
                        'quantity': 1,
                        'instances': [],
                        'ack_stock_register': ack_register.id,
                        'ack_page_number': 12,
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(ack_resp.status_code, 200)
        return_item.refresh_from_db()
        return_entry.refresh_from_db()
        self.assertEqual(return_entry.status, 'COMPLETED')
        self.assertEqual(return_item.accepted_quantity, 3)
        self.assertFalse(StockEntry.objects.filter(reference_entry=return_entry, entry_type='RETURN').exists())

    def test_detail_exposes_contextual_correction_capabilities(self):
        user = self._make_user('stock_entry_correction_detail')
        user.user_permissions.add(self._perm('view_stock_entries'))
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)

        issue = self._completed_transfer(user, quantity=4, purpose='Correction detail')
        resp = self.client.get(f'/api/inventory/stock-entries/{issue.id}/')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['can_cancel'], False)
        self.assertEqual(resp.data['can_correct'], True)
        self.assertEqual(resp.data['can_request_reversal'], True)
        self.assertIsNone(resp.data['active_correction'])
        self.assertEqual(resp.data['generated_correction_entries'], [])

    def test_replacement_entry_can_be_created_as_normal_linked_entry(self):
        user = self._make_user('stock_entry_replacement')
        user.user_permissions.add(self._perm('create_stock_entries'))
        self.client.force_authenticate(user=user)
        source = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.store,
            to_location=self.child_store,
            status='CANCELLED',
            cancellation_reason='Wrong destination.',
            inspection_certificate=self._inspection_certificate('IC-REPLACEMENT-001'),
        )
        payload = self._payload('Replacement entry')
        payload['reference_entry'] = source.id
        payload['reference_purpose'] = 'REPLACEMENT'

        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201)
        replacement = StockEntry.objects.get(id=resp.data['id'])
        self.assertEqual(replacement.reference_entry, source)
        self.assertEqual(replacement.reference_purpose, 'REPLACEMENT')
        self.assertEqual(replacement.inspection_certificate, source.inspection_certificate)

    def test_replacement_entry_rejects_active_source_entry(self):
        user = self._make_user('stock_entry_bad_replacement')
        user.user_permissions.add(self._perm('create_stock_entries'))
        self.client.force_authenticate(user=user)
        source = self._completed_transfer(user, quantity=2, purpose='Invalid replacement source')
        payload = self._payload('Invalid replacement entry')
        payload['reference_entry'] = source.id
        payload['reference_purpose'] = 'REPLACEMENT'

        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('reference_entry', resp.data)

    def test_completed_transfer_correction_upward_creates_additional_linked_issue(self):
        user = self._make_user('stock_entry_correction_upward')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        issue = self._completed_transfer(user, quantity=4, purpose='Correction upward')
        issue.inspection_certificate = self._inspection_certificate('IC-CORRECTION-UP-001')
        issue.save(update_fields=['inspection_certificate'])
        issue_item = issue.items.get()

        resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'Two more units were physically sent and need to be recorded.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 6, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'APPLIED')
        self.assertEqual(resp.data['resolution_type'], 'ADDITIONAL_MOVEMENT')
        generated = StockEntry.objects.get(reference_entry=issue, reference_purpose='ADDITIONAL_MOVEMENT')
        self.assertEqual(generated.entry_type, 'ISSUE')
        self.assertEqual(generated.from_location, self.store)
        self.assertEqual(generated.to_location, self.child_store)
        self.assertEqual(generated.status, 'COMPLETED')
        self.assertEqual(generated.inspection_certificate, issue.inspection_certificate)
        self.assertEqual(generated.items.get().quantity, 2)
        linked_receipt = StockEntry.objects.get(reference_entry=generated, reference_purpose='AUTO_RECEIPT')
        self.assertEqual(linked_receipt.inspection_certificate, issue.inspection_certificate)
        self.assertEqual(linked_receipt.status, 'COMPLETED')

    def test_request_correction_rejects_no_changed_lines(self):
        user = self._make_user('stock_entry_correction_no_change')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        issue = self._completed_transfer(user, quantity=4, purpose='Correction no change')
        issue_item = issue.items.get()

        resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'No line was actually changed.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 4, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn('Change at least one corrected quantity', resp.data['detail'])
        self.assertFalse(issue.correction_requests.exists())

    def test_request_correction_rejects_duplicate_active_correction(self):
        user = self._make_user('stock_entry_duplicate_correction')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        issue = self._completed_transfer(user, quantity=4, purpose='Duplicate correction')
        issue_item = issue.items.get()

        first_resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'Only two units should have been sent.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )
        second_resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'Now trying a competing correction.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 3, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(first_resp.status_code, 201)
        self.assertEqual(second_resp.status_code, 400)
        self.assertIn('active correction', second_resp.data['detail'])
        self.assertEqual(issue.correction_requests.count(), 1)

    def test_generated_correction_entry_is_not_correctable_again(self):
        user = self._make_user('stock_entry_generated_correction_blocked')
        user.user_permissions.add(self._perm('view_stock_entries'))
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        issue = self._completed_transfer(user, quantity=4, purpose='Generated correction source')
        issue_item = issue.items.get()

        correction_resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'Two more units were physically sent.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 6, 'instances': []}
                ],
            },
            format='json',
        )
        self.assertEqual(correction_resp.status_code, 201)
        generated = StockEntry.objects.get(reference_entry=issue, reference_purpose='ADDITIONAL_MOVEMENT')
        generated.status = 'COMPLETED'
        generated.save(update_fields=['status'])
        generated_item = generated.items.get()

        detail_resp = self.client.get(f'/api/inventory/stock-entries/{generated.id}/')
        request_resp = self.client.post(
            f'/api/inventory/stock-entries/{generated.id}/request-correction/',
            {
                'reason': 'Trying to correct a generated correction entry.',
                'lines': [
                    {'id': generated_item.id, 'corrected_quantity': generated_item.quantity + 1, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.data['can_correct'], False)
        self.assertEqual(detail_resp.data['can_request_reversal'], False)
        self.assertEqual(request_resp.status_code, 400)
        self.assertIn('cannot be corrected', request_resp.data['detail'])

    def test_request_correction_rejects_mixed_resolution_until_supported(self):
        user = self._make_user('stock_entry_mixed_correction_blocked')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        issue = self._completed_transfer(user, quantity=4, purpose='Mixed correction')
        issue_item = issue.items.get()
        extra_item = StockEntryItem.objects.create(
            stock_entry=issue,
            item=self.consumable_item,
            batch=self.consumable_batch_a,
            quantity=2,
        )

        resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'One line was over-recorded and another was under-recorded.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 2, 'instances': []},
                    {'id': extra_item.id, 'corrected_quantity': 3, 'instances': []},
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn('one correction action', resp.data['detail'])
        self.assertFalse(issue.correction_requests.exists())

    def test_linked_receipt_exposes_pending_correction_from_source_issue(self):
        sender = self._make_user('stock_entry_correction_sender')
        sender.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=sender)
        issue = self._completed_transfer(sender, quantity=4, purpose='Correction receiver visibility')
        issue_item = issue.items.get()
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')

        request_resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'Only two units should have been sent.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )
        self.assertEqual(request_resp.status_code, 201)

        receiver = self._make_user('stock_entry_correction_receiver')
        receiver.profile.assigned_locations.clear()
        receiver.profile.assigned_locations.add(self.child_store)
        receiver.user_permissions.add(self._perm('view_stock_entries'))
        receiver.user_permissions.add(self._perm('approve_stock_corrections'))
        self.client.force_authenticate(user=receiver)

        detail_resp = self.client.get(f'/api/inventory/stock-entries/{receipt.id}/')

        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.data['active_correction']['id'], request_resp.data['id'])
        self.assertEqual(detail_resp.data['active_correction']['original_entry'], issue.id)
        self.assertEqual(detail_resp.data['active_correction']['status'], 'REQUESTED')
        self.assertEqual(detail_resp.data['correction_status'], 'REQUESTED')

        list_resp = self.client.get('/api/inventory/stock-entries/')

        self.assertEqual(list_resp.status_code, 200)
        rows = list_resp.data['results'] if isinstance(list_resp.data, dict) and 'results' in list_resp.data else list_resp.data
        receipt_row = next(row for row in rows if row['id'] == receipt.id)
        self.assertEqual(receipt_row['active_correction']['id'], request_resp.data['id'])
        self.assertEqual(receipt_row['active_correction']['original_entry'], issue.id)
        self.assertEqual(receipt_row['correction_status'], 'REQUESTED')

    def test_auto_receipt_upward_correction_targets_source_issue_and_waits_for_source_approval(self):
        sender = self._make_user('stock_entry_partial_sender')
        sender.user_permissions.add(self._perm('create_stock_entries'))
        sender.user_permissions.add(self._perm('acknowledge_stockentry'))
        self.client.force_authenticate(user=sender)
        dest_ack_register = self._register(self.child_store, 'ACK-RECEIPT-UPWARD')
        source_ack_register = self._register(self.store, 'ACK-RETURN-UPWARD')
        payload = self._payload('Partial receipt correction upward')
        payload['items'][0]['quantity'] = 2

        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')
        self.assertEqual(create_resp.status_code, 201)
        issue = StockEntry.objects.get(id=create_resp.data['id'])
        issue_item = issue.items.get()
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')
        receipt_item = receipt.items.get()

        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{receipt.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': receipt_item.id,
                        'quantity': 1,
                        'instances': [],
                        'ack_stock_register': dest_ack_register.id,
                        'ack_page_number': 8,
                    }
                ]
            },
            format='json',
        )
        self.assertEqual(ack_resp.status_code, 200)
        receipt_item.refresh_from_db()
        self.assertEqual(receipt_item.accepted_quantity, 1)

        return_entry = StockEntry.objects.get(reference_entry=receipt, entry_type='RETURN')
        return_item = return_entry.items.get()
        return_ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{return_entry.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': return_item.id,
                        'quantity': return_item.quantity,
                        'instances': [],
                        'ack_stock_register': source_ack_register.id,
                        'ack_page_number': 12,
                    }
                ]
            },
            format='json',
        )
        self.assertEqual(return_ack_resp.status_code, 200)

        receiver = self._make_user('stock_entry_partial_receiver')
        receiver.profile.assigned_locations.clear()
        receiver.profile.assigned_locations.add(self.child_store)
        receiver.user_permissions.add(self._perm('view_stock_entries'))
        receiver.user_permissions.add(self._perm('edit_stock_entries'))
        receiver.user_permissions.add(self._perm('approve_stock_corrections'))
        self.client.force_authenticate(user=receiver)

        request_resp = self.client.post(
            f'/api/inventory/stock-entries/{receipt.id}/request-correction/',
            {
                'reason': 'Receiver accepted one but now confirms two were required.',
                'lines': [
                    {'id': receipt_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(request_resp.status_code, 201)
        self.assertEqual(request_resp.data['original_entry'], issue.id)
        self.assertEqual(request_resp.data['status'], 'REQUESTED')
        self.assertEqual(request_resp.data['resolution_type'], 'ADDITIONAL_MOVEMENT')
        self.assertEqual(request_resp.data['generated_entries'], [])
        self.assertFalse(receipt.correction_requests.exists())
        correction = issue.correction_requests.get()
        correction_line = correction.lines.get()
        self.assertEqual(correction_line.original_item_id, issue_item.id)
        self.assertEqual(correction_line.original_quantity, 1)
        self.assertEqual(correction_line.corrected_quantity, 2)
        self.assertEqual(correction_line.delta, 1)

        detail_resp = self.client.get(f'/api/inventory/stock-entries/{receipt.id}/')
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.data['active_correction']['id'], correction.id)
        self.assertEqual(detail_resp.data['active_correction']['original_entry'], issue.id)

        blocked_resp = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/approve/', {}, format='json')
        self.assertEqual(blocked_resp.status_code, 403)

        source_approver = self._make_user('stock_entry_partial_source_approver')
        source_approver.profile.assigned_locations.clear()
        source_approver.profile.assigned_locations.add(self.store)
        source_approver.user_permissions.add(self._perm('approve_stock_corrections'))
        self.client.force_authenticate(user=source_approver)

        approve_resp = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/approve/', {}, format='json')
        self.assertEqual(approve_resp.status_code, 200)
        self.assertEqual(approve_resp.data['status'], 'APPROVED')

        apply_resp = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/apply/', {}, format='json')
        self.assertEqual(apply_resp.status_code, 200)
        self.assertEqual(apply_resp.data['status'], 'APPLIED')
        generated = StockEntry.objects.get(reference_entry=issue, reference_purpose='ADDITIONAL_MOVEMENT')
        self.assertEqual(generated.entry_type, 'ISSUE')
        self.assertEqual(generated.from_location, self.store)
        self.assertEqual(generated.to_location, self.child_store)
        self.assertEqual(generated.status, 'PENDING_ACK')
        self.assertEqual(generated.items.get().quantity, 1)

    def test_store_transfer_reversal_approval_requires_destination_access(self):
        destination_store = Location.objects.create(
            name='Stock Peer Receiving Store',
            location_type=LocationType.STORE,
            parent_location=self.csit,
            is_store=True,
        )
        requester = self._make_user('stock_entry_correction_requester')
        requester.user_permissions.add(self._perm('create_stock_entries'))
        requester.user_permissions.add(self._perm('acknowledge_stockentry'))
        requester.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=requester)
        ack_register = self._register(destination_store, 'ACK-CORR-SCOPE')
        payload = self._payload('Correction approval scope')
        payload['to_location'] = destination_store.id
        payload['items'][0]['quantity'] = 4
        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')
        self.assertEqual(create_resp.status_code, 201)
        issue = StockEntry.objects.get(id=create_resp.data['id'])
        receipt = StockEntry.objects.get(reference_entry=issue, entry_type='RECEIPT')
        receipt_item = receipt.items.get()
        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{receipt.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': receipt_item.id,
                        'quantity': receipt_item.quantity,
                        'instances': [],
                        'ack_stock_register': ack_register.id,
                        'ack_page_number': 1,
                    }
                ]
            },
            format='json',
        )
        self.assertEqual(ack_resp.status_code, 200)
        issue.refresh_from_db()
        issue_item = issue.items.get()

        request_resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'Only two units should have been sent.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )
        self.assertEqual(request_resp.status_code, 201)
        correction = issue.correction_requests.get()

        source_approver = self._make_user('stock_entry_source_approver')
        source_approver.profile.assigned_locations.clear()
        source_approver.profile.assigned_locations.add(self.store)
        source_approver.user_permissions.add(self._perm('approve_stock_corrections'))
        self.client.force_authenticate(user=source_approver)

        blocked_resp = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/approve/', {}, format='json')

        self.assertEqual(blocked_resp.status_code, 403)

        destination_approver = self._make_user('stock_entry_destination_approver')
        destination_approver.profile.assigned_locations.clear()
        destination_approver.profile.assigned_locations.add(destination_store)
        destination_approver.user_permissions.add(self._perm('approve_stock_corrections'))
        self.client.force_authenticate(user=destination_approver)

        approved_resp = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/approve/', {}, format='json')

        self.assertEqual(approved_resp.status_code, 200)
        self.assertEqual(approved_resp.data['status'], 'APPROVED')

    def test_completed_transfer_correction_downward_waits_for_approval_then_creates_reversal(self):
        user = self._make_user('stock_entry_correction_downward')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        user.user_permissions.add(self._perm('approve_stock_corrections'))
        self.client.force_authenticate(user=user)
        issue = self._completed_transfer(user, quantity=4, purpose='Correction downward')
        issue_item = issue.items.get()

        request_resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/request-correction/',
            {
                'reason': 'Only two units should have been sent.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(request_resp.status_code, 201)
        self.assertEqual(request_resp.data['status'], 'REQUESTED')
        self.assertEqual(request_resp.data['resolution_type'], 'REVERSAL')
        self.assertEqual(request_resp.data['generated_entries'], [])
        self.assertFalse(StockEntry.objects.filter(reference_entry=issue, reference_purpose='REVERSAL').exists())

        correction = issue.correction_requests.get()
        # The requester may not approve their own correction (audit M-4), so a
        # second approver with the same scope takes it from here.
        self_approve = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/approve/', {}, format='json')
        self.assertEqual(self_approve.status_code, 403)
        approver = self._make_user('stock_entry_correction_downward_approver')
        approver.user_permissions.add(self._perm('edit_stock_entries'))
        approver.user_permissions.add(self._perm('approve_stock_corrections'))
        self.client.force_authenticate(user=approver)
        approve_resp = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/approve/', {}, format='json')

        self.assertEqual(approve_resp.status_code, 200)
        self.assertEqual(approve_resp.data['status'], 'APPROVED')
        self.assertEqual(approve_resp.data['generated_entries'], [])
        self.assertFalse(StockEntry.objects.filter(reference_entry=issue, reference_purpose='REVERSAL').exists())

        apply_resp = self.client.post(f'/api/inventory/stock-corrections/{correction.id}/apply/', {}, format='json')

        self.assertEqual(apply_resp.status_code, 200)
        self.assertEqual(apply_resp.data['status'], 'APPLIED')
        generated = StockEntry.objects.get(reference_entry=issue, reference_purpose='REVERSAL')
        self.assertEqual(generated.entry_type, 'ISSUE')
        self.assertEqual(generated.from_location, self.child_store)
        self.assertEqual(generated.to_location, self.store)
        self.assertEqual(generated.status, 'PENDING_ACK')
        self.assertEqual(generated.items.get().quantity, 2)
        self.assertEqual(apply_resp.data['generated_entries'][0]['id'], generated.id)

    def test_completed_transfer_correction_downward_blocks_when_destination_stock_unavailable(self):
        user = self._make_user('stock_entry_correction_blocked')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        issue = self._completed_transfer(user, quantity=4, purpose='Correction blocked')
        issue_item = issue.items.get()
        StockRecord.objects.filter(item=self.item, batch=self.batch, location=self.child_store).update(quantity=1)

        resp = self.client.post(
            f'/api/inventory/stock-entries/{issue.id}/correction-preview/',
            {
                'reason': 'Only two units should have been sent.',
                'lines': [
                    {'id': issue_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['resolution_type'], 'BLOCKED')
        self.assertIn('moved onward', resp.data['message'])

    def test_allocation_correction_downward_reduces_active_allocation(self):
        user = self._make_user('stock_entry_correction_allocation')
        user.user_permissions.add(self._perm('create_stock_entries'))
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)

        payload = self._payload('Allocation correction')
        payload['to_location'] = None
        payload['issued_to'] = self.person.id
        payload['items'][0]['quantity'] = 4
        create_resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')
        self.assertEqual(create_resp.status_code, 201)
        allocation_issue = StockEntry.objects.get(id=create_resp.data['id'])
        allocation_item = allocation_issue.items.get()

        resp = self.client.post(
            f'/api/inventory/stock-entries/{allocation_issue.id}/request-correction/',
            {
                'reason': 'Only two units should remain allocated.',
                'lines': [
                    {'id': allocation_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'APPLIED')
        self.assertEqual(resp.data['resolution_type'], 'ALLOCATION_REDUCTION')
        self.source_stock.refresh_from_db()
        self.assertEqual(self.source_stock.allocated_quantity, 2)
        allocation = StockAllocation.objects.get(stock_entry=allocation_issue)
        self.assertEqual(allocation.quantity, 2)

    def test_return_correction_under_recorded_creates_additional_return_receipt(self):
        user = self._make_user('stock_entry_correction_return_more')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        return_entry = self._completed_person_return(
            user,
            allocated_quantity=4,
            returned_quantity=2,
            purpose='Return correction more',
        )
        return_item = return_entry.items.get()

        resp = self.client.post(
            f'/api/inventory/stock-entries/{return_entry.id}/request-correction/',
            {
                'reason': 'Three units were actually returned.',
                'lines': [
                    {'id': return_item.id, 'corrected_quantity': 3, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'APPLIED')
        self.assertEqual(resp.data['resolution_type'], 'RETURN_INCREASE')
        generated = StockEntry.objects.get(reference_entry=return_entry, reference_purpose='ADDITIONAL_MOVEMENT')
        self.assertEqual(generated.entry_type, 'RECEIPT')
        self.assertEqual(generated.status, 'PENDING_ACK')
        self.assertEqual(generated.to_location, self.store)
        self.assertEqual(generated.issued_to, self.person)
        self.assertEqual(generated.items.get().quantity, 1)

        generated_item = generated.items.get()
        ack_register = self._register(self.store, f'ACK-GEN-{generated.id}')
        ack_resp = self.client.post(
            f'/api/inventory/stock-entries/{generated.id}/acknowledge/',
            {
                'items': [
                    {
                        'id': generated_item.id,
                        'quantity': generated_item.quantity,
                        'instances': [],
                        'ack_stock_register': ack_register.id,
                        'ack_page_number': 2,
                    }
                ]
            },
            format='json',
        )

        self.assertEqual(ack_resp.status_code, 200)
        self.source_stock.refresh_from_db()
        self.assertEqual(self.source_stock.allocated_quantity, 1)

    def test_return_correction_over_recorded_reallocates_when_store_stock_available(self):
        user = self._make_user('stock_entry_correction_return_less')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        return_entry = self._completed_person_return(
            user,
            allocated_quantity=4,
            returned_quantity=3,
            purpose='Return correction less',
        )
        return_item = return_entry.items.get()

        resp = self.client.post(
            f'/api/inventory/stock-entries/{return_entry.id}/request-correction/',
            {
                'reason': 'Only two units were actually returned.',
                'lines': [
                    {'id': return_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'APPLIED')
        self.assertEqual(resp.data['resolution_type'], 'RETURN_REDUCTION')
        generated = StockEntry.objects.get(reference_entry=return_entry, reference_purpose='REVERSAL')
        self.assertEqual(generated.entry_type, 'ISSUE')
        self.assertEqual(generated.status, 'COMPLETED')
        self.assertEqual(generated.from_location, self.store)
        self.assertEqual(generated.issued_to, self.person)
        self.assertEqual(generated.items.get().quantity, 1)
        self.source_stock.refresh_from_db()
        self.assertEqual(self.source_stock.allocated_quantity, 2)

    def test_return_correction_over_recorded_blocks_when_stock_moved_onward(self):
        user = self._make_user('stock_entry_correction_return_blocked')
        user.user_permissions.add(self._perm('edit_stock_entries'))
        self.client.force_authenticate(user=user)
        return_entry = self._completed_person_return(
            user,
            allocated_quantity=4,
            returned_quantity=3,
            purpose='Return correction blocked',
        )
        return_item = return_entry.items.get()
        StockRecord.objects.filter(item=self.item, batch=self.batch, location=self.store).update(
            quantity=1,
            allocated_quantity=1,
        )

        resp = self.client.post(
            f'/api/inventory/stock-entries/{return_entry.id}/correction-preview/',
            {
                'reason': 'Only two units were actually returned.',
                'lines': [
                    {'id': return_item.id, 'corrected_quantity': 2, 'instances': []}
                ],
            },
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['resolution_type'], 'BLOCKED')
        self.assertIn('stock is no longer available', resp.data['message'])

    def test_create_rejects_person_allocation_outside_source_standalone(self):
        other_department = Location.objects.create(
            name='Stock Mechanical',
            location_type=LocationType.DEPARTMENT,
            parent_location=self.root,
            is_standalone=True,
        )
        outsider = Person.objects.create(
            name='Out of Scope Person',
            department=other_department.name,
        )
        outsider.standalone_locations.add(other_department)
        user = self._make_user('stock_entry_outside_person_blocked')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Outside person allocation')
        payload['to_location'] = None
        payload['issued_to'] = outsider.id

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertFalse(
            StockEntry.objects.filter(purpose='Outside person allocation').exists()
        )

    def _individual_item(self, suffix):
        category = Category.objects.create(
            name=f'Individual Instance Category {suffix}',
            parent_category=self.parent_category,
            category_type=CategoryType.FIXED_ASSET,
            tracking_type=TrackingType.INDIVIDUAL,
        )
        return Item.objects.create(
            name=f'Individual Instance Item {suffix}',
            category=category,
            acct_unit='unit',
        )

    def test_create_rejects_out_of_scope_instance_id(self):
        other_department = Location.objects.create(
            name='Stock Instance Mechanical',
            location_type=LocationType.DEPARTMENT,
            parent_location=self.root,
            is_standalone=True,
        )
        other_store = other_department.auto_created_store
        item = self._individual_item('blocked')
        StockRecord.objects.create(item=item, location=self.store, quantity=1)
        outside_instance = ItemInstance.objects.create(
            item=item,
            current_location=other_store,
            status='AVAILABLE',
            serial_number='OOS-INSTANCE-001',
        )
        user = self._make_user('stock_entry_oos_instance_blocked')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Outside instance allocation')
        payload['to_location'] = None
        payload['issued_to'] = self.person.id
        payload['items'][0].update({
            'item': item.id,
            'batch': None,
            'instances': [outside_instance.id],
        })

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        outside_instance.refresh_from_db()
        self.assertEqual(outside_instance.status, 'AVAILABLE')
        self.assertEqual(outside_instance.current_location_id, other_store.id)

    def test_create_allows_source_location_instance_id(self):
        item = self._individual_item('allowed')
        StockRecord.objects.create(item=item, location=self.store, quantity=1)
        instance = ItemInstance.objects.create(
            item=item,
            current_location=self.store,
            status='AVAILABLE',
            serial_number='SOURCE-INSTANCE-001',
        )
        user = self._make_user('stock_entry_source_instance_allowed')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Source instance allocation')
        payload['to_location'] = None
        payload['issued_to'] = self.person.id
        payload['items'][0].update({
            'item': item.id,
            'batch': None,
            'instances': [instance.id],
        })

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201, resp.data)
        instance.refresh_from_db()
        self.assertEqual(instance.status, 'ALLOCATED')

    def _manual_correction(self):
        entry = StockEntry.objects.create(
            entry_type='ISSUE',
            from_location=self.store,
            status='COMPLETED',
        )
        StockEntryItem.objects.create(
            stock_entry=entry,
            item=self.item,
            batch=self.batch,
            quantity=1,
        )
        return StockCorrectionRequest.objects.create(
            original_entry=entry,
            reason='Manual correction scope',
        )

    def test_correction_retrieve_rejects_unrelated_authenticated_user(self):
        correction = self._manual_correction()
        other_department = Location.objects.create(
            name='Stock Correction Mechanical',
            location_type=LocationType.DEPARTMENT,
            parent_location=self.root,
            is_standalone=True,
        )
        other_user = self._make_user('stock_correction_unrelated_reader')
        other_user.profile.assigned_locations.clear()
        other_user.profile.assigned_locations.add(other_department.auto_created_store)

        self.client.force_authenticate(user=other_user)
        resp = self.client.get(f'/api/inventory/stock-corrections/{correction.id}/')

        self.assertEqual(resp.status_code, 404)

    def test_correction_approve_rejects_unrelated_approver(self):
        correction = self._manual_correction()
        other_department = Location.objects.create(
            name='Stock Correction Approver Mechanical',
            location_type=LocationType.DEPARTMENT,
            parent_location=self.root,
            is_standalone=True,
        )
        approver = self._make_user('stock_correction_unrelated_approver')
        approver.profile.assigned_locations.clear()
        approver.profile.assigned_locations.add(other_department.auto_created_store)
        approver.user_permissions.add(self._perm('approve_stock_corrections'))

        self.client.force_authenticate(user=approver)
        resp = self.client.post(
            f'/api/inventory/stock-corrections/{correction.id}/approve/',
            {},
            format='json',
        )

        self.assertEqual(resp.status_code, 404)
        correction.refresh_from_db()
        self.assertEqual(correction.status, 'REQUESTED')

    def test_correction_approve_allows_source_scope_approver(self):
        correction = self._manual_correction()
        approver = self._make_user('stock_correction_source_approver')
        approver.user_permissions.add(self._perm('approve_stock_corrections'))

        self.client.force_authenticate(user=approver)
        resp = self.client.post(
            f'/api/inventory/stock-corrections/{correction.id}/approve/',
            {},
            format='json',
        )

        self.assertEqual(resp.status_code, 200, resp.data)
        correction.refresh_from_db()
        self.assertEqual(correction.status, 'APPROVED')

    def test_patch_requires_domain_edit_stock_entries_perm(self):
        user = self._make_user('stock_entry_legacy_change')
        user.user_permissions.add(self._perm('change_stockentry'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/stock-entries/{self.entry.id}/',
            self._payload('Legacy edit should be blocked'),
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_patch_allows_domain_edit_stock_entries_perm(self):
        user = self._make_user('stock_entry_domain_edit')
        user.user_permissions.add(self._perm('edit_stock_entries'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/stock-entries/{self.entry.id}/',
            self._payload('Domain edit should pass'),
            format='json',
        )

        self.assertEqual(resp.status_code, 200)

    def test_delete_requires_domain_delete_stock_entries_perm(self):
        user = self._make_user('stock_entry_legacy_delete')
        user.user_permissions.add(self._perm('delete_stockentry'))

        self.client.force_authenticate(user=user)
        resp = self.client.delete(f'/api/inventory/stock-entries/{self.entry.id}/')

        self.assertEqual(resp.status_code, 403)

    def test_create_rejects_return_entry_type_for_user_created_entries(self):
        user = self._make_user('stock_entry_return_blocked')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload()
        payload['entry_type'] = 'RETURN'

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('entry_type', resp.data)

    def test_create_requires_source_store(self):
        user = self._make_user('stock_entry_source_required')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload()
        payload['from_location'] = None

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('from_location', resp.data)

    def test_create_rejects_same_source_and_destination_store(self):
        user = self._make_user('stock_entry_same_store_blocked')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload()
        payload['from_location'] = self.store.id
        payload['to_location'] = self.store.id

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('to_location', resp.data)

    def test_create_allows_receipt_return_from_person_to_store(self):
        user = self._make_user('stock_entry_receipt_person')
        user.user_permissions.add(self._perm('create_stock_entries'))
        self._allocation(person=self.person)
        payload = self._payload('Person return receipt')
        payload['entry_type'] = 'RECEIPT'
        payload['from_location'] = None
        payload['to_location'] = self.store.id
        payload['issued_to'] = self.person.id

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'COMPLETED')

    def test_create_allows_receipt_return_from_non_store_to_store(self):
        user = self._make_user('stock_entry_receipt_non_store')
        user.user_permissions.add(self._perm('create_stock_entries'))
        self._allocation(location=self.non_store_location)
        payload = self._payload('Non-store return receipt')
        payload['entry_type'] = 'RECEIPT'
        payload['from_location'] = self.non_store_location.id
        payload['to_location'] = self.store.id
        payload['issued_to'] = None

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['status'], 'COMPLETED')

    def test_create_rejects_receipt_return_from_person_without_active_allocation(self):
        user = self._make_user('stock_entry_receipt_person_unallocated')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Unallocated person return receipt')
        payload['entry_type'] = 'RECEIPT'
        payload['from_location'] = None
        payload['to_location'] = self.store.id
        payload['issued_to'] = self.person.id

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('items', resp.data)

    def test_create_rejects_receipt_return_from_non_store_without_active_allocation(self):
        user = self._make_user('stock_entry_receipt_location_unallocated')
        user.user_permissions.add(self._perm('create_stock_entries'))
        payload = self._payload('Unallocated non-store return receipt')
        payload['entry_type'] = 'RECEIPT'
        payload['from_location'] = self.non_store_location.id
        payload['to_location'] = self.store.id
        payload['issued_to'] = None

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-entries/', payload, format='json')

        self.assertEqual(resp.status_code, 400)
        self.assertIn('items', resp.data)


class StockRegisterApiPermissionAndScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.root = Location.objects.create(
            name='Stock Register Root',
            location_type=LocationType.DEPARTMENT,
            is_standalone=True,
        )
        cls.csit = Location.objects.create(
            name='Stock Register CSIT',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.ee = Location.objects.create(
            name='Stock Register EE',
            location_type=LocationType.DEPARTMENT,
            parent_location=cls.root,
            is_standalone=True,
        )
        cls.central_store = cls.root.auto_created_store
        cls.csit_store = cls.csit.auto_created_store
        cls.ee_store = cls.ee.auto_created_store
        cls.root_lab = Location.objects.create(
            name='Stock Register Root Lab',
            location_type=LocationType.LAB,
            parent_location=cls.root,
            is_standalone=False,
        )
        cls.root_lab_store = Location.objects.create(
            name='Stock Register Root Lab Store',
            location_type=LocationType.STORE,
            parent_location=cls.root_lab,
            is_store=True,
        )
        cls.csit_lab_store = Location.objects.create(
            name='Stock Register CSIT Lab Store',
            location_type=LocationType.STORE,
            parent_location=cls.csit_store,
            is_store=True,
        )
        cls.central_register = StockRegister.objects.create(register_number='CSR-CENTRAL-1', register_type='CSR', store=cls.central_store)
        cls.root_lab_register = StockRegister.objects.create(register_number='CSR-ROOT-LAB-1', register_type='CSR', store=cls.root_lab_store)
        cls.csit_register = StockRegister.objects.create(register_number='CSR-CSIT-1', register_type='CSR', store=cls.csit_store)
        cls.csit_lab_register = StockRegister.objects.create(register_number='CSR-CSIT-LAB-1', register_type='CSR', store=cls.csit_lab_store)
        cls.ee_register = StockRegister.objects.create(register_number='DSR-EE-1', register_type='DSR', store=cls.ee_store)

    def setUp(self):
        self.client = APIClient()

    def _perm(self, codename):
        return Permission.objects.get(content_type__app_label='inventory', codename=codename)

    def _make_user(self, username, assigned_location):
        user = User.objects.create_user(username=username, password='pw')
        user.profile.assigned_locations.add(assigned_location)
        return user

    def _promote_to_system_admin(self, user):
        """Register create/delete is admin-only now; promote via group so the
        serializer's store-scope validation still fires on top of the admin
        bypass. is_superuser would short-circuit scope validation and break
        the scope-rejection assertions in this class."""
        from django.contrib.auth.models import Group
        group, _ = Group.objects.get_or_create(name='System Admin')
        user.groups.add(group)
        return user

    def _rows(self, response):
        data = response.data
        if isinstance(data, dict) and 'results' in data:
            return data['results']
        return data

    def _payload(self, *, register_number='CSR-NEW-1', register_type='CSR', store=None, is_active=True):
        return {
            'register_number': register_number,
            'register_type': register_type,
            'store': store or self.csit_store.id,
            'is_active': is_active,
        }

    def test_list_requires_domain_view_stock_registers_perm(self):
        user = self._make_user('stock_register_legacy_view', self.csit)
        user.user_permissions.add(self._perm('view_stockregister'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-registers/')

        self.assertEqual(resp.status_code, 403)

    def test_scoped_list_only_returns_registers_within_accessible_locations(self):
        user = self._make_user('stock_register_scoped_view', self.csit)
        user.user_permissions.add(self._perm('view_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-registers/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.csit_register.id, returned_ids)
        self.assertIn(self.csit_lab_register.id, returned_ids)
        self.assertNotIn(self.central_register.id, returned_ids)
        self.assertNotIn(self.root_lab_register.id, returned_ids)
        self.assertNotIn(self.ee_register.id, returned_ids)

    def test_main_store_assigned_user_sees_registers_within_same_standalone_unit(self):
        user = self._make_user('stock_register_central_store_view', self.central_store)
        user.user_permissions.add(self._perm('view_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-registers/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.central_register.id, returned_ids)
        self.assertIn(self.root_lab_register.id, returned_ids)
        self.assertNotIn(self.csit_register.id, returned_ids)
        self.assertNotIn(self.csit_lab_register.id, returned_ids)
        self.assertNotIn(self.ee_register.id, returned_ids)

    def test_main_store_assigned_user_stays_same_standalone_scoped_even_with_global_distribution_permissions(self):
        user = self._make_user('stock_register_central_perm_scope', self.central_store)
        user.user_permissions.add(self._perm('view_stock_registers'))
        user.user_permissions.add(self._perm('view_global_distribution'))
        user.user_permissions.add(self._perm('manage_all_locations'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-registers/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.central_register.id, returned_ids)
        self.assertIn(self.root_lab_register.id, returned_ids)
        self.assertNotIn(self.csit_register.id, returned_ids)
        self.assertNotIn(self.csit_lab_register.id, returned_ids)
        self.assertNotIn(self.ee_register.id, returned_ids)

    def test_department_main_store_sees_its_unit_registers_only(self):
        user = self._make_user('stock_register_csit_main_store_view', self.csit_store)
        user.user_permissions.add(self._perm('view_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-registers/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.csit_register.id, returned_ids)
        self.assertIn(self.csit_lab_register.id, returned_ids)
        self.assertNotIn(self.central_register.id, returned_ids)
        self.assertNotIn(self.root_lab_register.id, returned_ids)
        self.assertNotIn(self.ee_register.id, returned_ids)

    def test_non_main_store_user_only_sees_own_registers(self):
        user = self._make_user('stock_register_csit_lab_store_view', self.csit_lab_store)
        user.user_permissions.add(self._perm('view_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.get('/api/inventory/stock-registers/')

        self.assertEqual(resp.status_code, 200)
        returned_ids = {row['id'] for row in self._rows(resp)}
        self.assertIn(self.csit_lab_register.id, returned_ids)
        self.assertNotIn(self.csit_register.id, returned_ids)
        self.assertNotIn(self.central_register.id, returned_ids)
        self.assertNotIn(self.root_lab_register.id, returned_ids)
        self.assertNotIn(self.ee_register.id, returned_ids)

    def test_create_requires_domain_create_stock_registers_perm(self):
        user = self._make_user('stock_register_view_only', self.csit)
        user.user_permissions.add(self._perm('view_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-registers/', self._payload(register_number='CSR-CREATE-FAIL'), format='json')

        self.assertEqual(resp.status_code, 403)

    def test_create_allows_domain_create_stock_registers_perm_for_directly_assigned_store(self):
        user = self._make_user('stock_register_creator', self.csit_store)
        user.user_permissions.add(self._perm('create_stock_registers'))
        self._promote_to_system_admin(user)

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-registers/', self._payload(register_number='CSR-CREATE-OK'), format='json')

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['store'], self.csit_store.id)

    def test_create_rejects_non_admin_standalone_assignment(self):
        """Register create is admin-only now; the old fine-grained scope reject is subsumed by the permission check."""
        user = self._make_user('stock_register_creator_standalone_only', self.csit)
        user.user_permissions.add(self._perm('create_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post('/api/inventory/stock-registers/', self._payload(register_number='CSR-CSIT-NO-DIRECT-STORE'), format='json')

        self.assertEqual(resp.status_code, 403)

    def test_create_rejects_non_admin_sibling_store(self):
        user = self._make_user('stock_register_creator_direct_store_only', self.csit_store)
        user.user_permissions.add(self._perm('create_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/stock-registers/',
            self._payload(register_number='CSR-CSIT-SIBLING-BLOCKED', store=self.csit_lab_store.id),
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_create_rejects_non_admin_out_of_scope_store(self):
        user = self._make_user('stock_register_creator_scoped', self.csit)
        user.user_permissions.add(self._perm('create_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/stock-registers/',
            self._payload(register_number='CSR-CREATE-OOS', store=self.ee_store.id),
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_create_rejects_non_admin_root_standalone_user(self):
        user = self._make_user('stock_register_root_scope_only', self.root)
        user.user_permissions.add(self._perm('create_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            '/api/inventory/stock-registers/',
            self._payload(register_number='CSR-ROOT-NO-STORE', store=self.central_store.id),
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_create_as_system_admin_bypasses_store_scope(self):
        """A System Admin can create registers for any store — scope checks are
        intentionally bypassed for admins, matching the group-level bypass in
        the viewset queryset and the user_management profile helpers."""
        user = User.objects.create_user(username='stock_register_root_direct_store', password='pw')
        user.profile.assigned_locations.add(self.root, self.central_store)
        user.user_permissions.add(self._perm('create_stock_registers'))
        self._promote_to_system_admin(user)

        self.client.force_authenticate(user=user)
        central_resp = self.client.post(
            '/api/inventory/stock-registers/',
            self._payload(register_number='CSR-ROOT-DIRECT-OK', store=self.central_store.id),
            format='json',
        )
        sibling_resp = self.client.post(
            '/api/inventory/stock-registers/',
            self._payload(register_number='CSR-ROOT-DIRECT-OK-SIBLING', store=self.root_lab_store.id),
            format='json',
        )

        self.assertEqual(central_resp.status_code, 201, central_resp.data)
        self.assertEqual(central_resp.data['store'], self.central_store.id)
        self.assertEqual(sibling_resp.status_code, 201, sibling_resp.data)

    def test_update_requires_domain_edit_stock_registers_perm(self):
        user = self._make_user('stock_register_view_patch', self.csit)
        user.user_permissions.add(self._perm('view_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/stock-registers/{self.csit_register.id}/',
            {'register_number': 'CSR-PATCH-NOPE'},
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_update_allows_domain_edit_stock_registers_perm(self):
        user = self._make_user('stock_register_editor', self.csit)
        user.user_permissions.add(self._perm('edit_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.patch(
            f'/api/inventory/stock-registers/{self.csit_register.id}/',
            {'register_number': 'CSR-PATCH-OK'},
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.csit_register.refresh_from_db()
        self.assertEqual(self.csit_register.register_number, 'CSR-PATCH-OK')

    def test_close_requires_domain_edit_stock_registers_perm(self):
        user = self._make_user('stock_register_close_view_only', self.csit_store)
        user.user_permissions.add(self._perm('view_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            f'/api/inventory/stock-registers/{self.csit_register.id}/close/',
            {'reason': 'Closing for audit'},
            format='json',
        )

        self.assertEqual(resp.status_code, 403)

    def test_close_sets_closed_metadata_and_deactivates_register(self):
        user = self._make_user('stock_register_closer', self.csit_store)
        user.user_permissions.add(self._perm('edit_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            f'/api/inventory/stock-registers/{self.csit_register.id}/close/',
            {'reason': 'Ledger complete'},
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.csit_register.refresh_from_db()
        self.assertFalse(self.csit_register.is_active)
        self.assertEqual(self.csit_register.closed_reason, 'Ledger complete')
        self.assertEqual(self.csit_register.closed_by, user)
        self.assertIsNotNone(self.csit_register.closed_at)

    def test_close_allows_blank_reason(self):
        user = self._make_user('stock_register_close_blank_reason', self.csit_store)
        user.user_permissions.add(self._perm('edit_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            f'/api/inventory/stock-registers/{self.csit_register.id}/close/',
            {'reason': ''},
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.csit_register.refresh_from_db()
        self.assertEqual(self.csit_register.closed_reason, '')

    def test_reopen_reactivates_register_and_clears_close_metadata(self):
        user = self._make_user('stock_register_reopener', self.csit_store)
        user.user_permissions.add(self._perm('edit_stock_registers'))
        self.csit_register.is_active = False
        self.csit_register.closed_reason = 'End of year close'
        self.csit_register.closed_by = user
        self.csit_register.closed_at = timezone.now()
        self.csit_register.save(update_fields=['is_active', 'closed_reason', 'closed_by', 'closed_at'])

        self.client.force_authenticate(user=user)
        resp = self.client.post(
            f'/api/inventory/stock-registers/{self.csit_register.id}/reopen/',
            {'reason': 'Audit resumed'},
            format='json',
        )

        self.assertEqual(resp.status_code, 200)
        self.csit_register.refresh_from_db()
        self.assertTrue(self.csit_register.is_active)
        self.assertEqual(self.csit_register.closed_reason, 'End of year close')
        self.assertEqual(self.csit_register.closed_by, user)
        self.assertIsNotNone(self.csit_register.closed_at)
        self.assertEqual(self.csit_register.reopened_reason, 'Audit resumed')
        self.assertEqual(self.csit_register.reopened_by, user)
        self.assertIsNotNone(self.csit_register.reopened_at)

    def test_delete_requires_domain_delete_stock_registers_perm(self):
        user = self._make_user('stock_register_editor_no_delete', self.csit)
        user.user_permissions.add(self._perm('edit_stock_registers'))

        self.client.force_authenticate(user=user)
        resp = self.client.delete(f'/api/inventory/stock-registers/{self.csit_register.id}/')

        self.assertEqual(resp.status_code, 403)

    def test_delete_allows_domain_delete_stock_registers_perm(self):
        register = StockRegister.objects.create(register_number='CSR-DELETE-ME', register_type='CSR', store=self.csit_store)
        user = self._make_user('stock_register_deleter', self.csit)
        user.user_permissions.add(self._perm('delete_stock_registers'))
        self._promote_to_system_admin(user)

        self.client.force_authenticate(user=user)
        resp = self.client.delete(f'/api/inventory/stock-registers/{register.id}/')

        self.assertEqual(resp.status_code, 204)
        self.assertFalse(StockRegister.objects.filter(id=register.id).exists())


