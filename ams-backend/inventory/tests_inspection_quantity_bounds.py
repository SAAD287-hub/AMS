"""Regression tests for audit finding M-8: unbounded inspection quantities.

The inspection API never checked ``accepted + rejected <= tendered`` (that
rule sat in ``InspectionItem.clean()``, which DRF does not call) and set no
upper limit. Completing a certificate creates one ItemInstance per accepted
unit of an individually-tracked item, and each instance rendered its QR PNG
inside the completion transaction, so one huge line could tie up the
request, the database and the disk.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from inventory.models import ItemInstance, Location, LocationType
from inventory.models.inspection_model import InspectionCertificate, InspectionStage
from inventory.tests_depreciation import DepreciationTestDataMixin

INSPECTIONS = '/api/inventory/inspections/'


class InspectionQuantityBoundsTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.department = Location.objects.create(
            name='M8 Department', location_type=LocationType.DEPARTMENT, is_standalone=True,
        )
        user = User.objects.create_user(username='m8-initiator', password='pw')
        user.profile.assigned_locations.add(self.department)
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label='inventory', codename='initiate_inspection')
        )
        self.client.force_authenticate(user)

    def _payload(self, contract_no, tendered, accepted, rejected):
        today = timezone.now().date().isoformat()
        return {
            'date': today, 'contract_no': contract_no, 'contract_date': today,
            'contractor_name': 'M8 Supplier', 'contractor_address': 'Block M', 'indenter': 'M8 Indenter',
            'indent_no': f'IND-{contract_no}', 'department': self.department.id, 'date_of_delivery': today,
            'delivery_type': 'FULL', 'remarks': '', 'inspected_by': 'M8 Inspector', 'date_of_inspection': today,
            'consignee_name': 'M8 Consignee', 'consignee_designation': 'Manager',
            'items': [{
                'item': None, 'item_description': 'M8 line', 'item_specifications': '',
                'tendered_quantity': tendered, 'accepted_quantity': accepted, 'rejected_quantity': rejected,
                'unit_price': '10.00', 'remarks': '',
            }],
        }

    def test_accepted_plus_rejected_cannot_exceed_tendered(self):
        resp = self.client.post(INSPECTIONS, self._payload('M8-OVER', 3, 5, 0), format='json')

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertFalse(InspectionCertificate.objects.filter(contract_no='M8-OVER').exists())

    @override_settings(INSPECTION_MAX_LINE_QUANTITY=1000)
    def test_line_quantity_has_an_upper_limit(self):
        resp = self.client.post(INSPECTIONS, self._payload('M8-HUGE', 1001, 1001, 0), format='json')

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertFalse(InspectionCertificate.objects.filter(contract_no='M8-HUGE').exists())

    @override_settings(INSPECTION_MAX_LINE_QUANTITY=1000)
    def test_quantities_within_bounds_are_accepted(self):
        resp = self.client.post(INSPECTIONS, self._payload('M8-OK', 1000, 998, 2), format='json')

        self.assertEqual(resp.status_code, 201, resp.data)


class InspectionCompletionQrTests(DepreciationTestDataMixin, TestCase):
    def test_qr_images_are_rendered_after_the_completion_commits(self):
        certificate = self.make_certificate('M8-QR')
        self.add_inspection_item(certificate, self.laptop, 3, '1000')
        certificate.status = 'COMPLETED'
        certificate.stage = InspectionStage.COMPLETED
        certificate.finance_reviewed_by = self.user

        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            certificate.save()

        instances = ItemInstance.objects.filter(item=self.laptop)
        self.assertEqual(instances.count(), 3)
        self.assertTrue(all(instance.qr_code for instance in instances))
        self.assertFalse(any(instance.qr_code_image for instance in instances))

        for callback in callbacks:
            callback()

        self.assertTrue(all(instance.qr_code_image for instance in ItemInstance.objects.filter(item=self.laptop)))
