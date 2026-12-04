"""Regression tests for audit finding M-9: inspection documents served as raw media.

Contracts and signed certificates were stored under their original file names
and returned as raw ``/media/inspection_docs/...`` URLs, which the deployment
serves from the web server with no login and no department check. Uploads
checked the extension and the client's content type, never the bytes.
"""
import shutil
import tempfile

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from inventory.models import InspectionCertificate, InspectionDocument, Location, LocationType
from inventory.models.inspection_model import InspectionStage

INSPECTIONS = '/api/inventory/inspections/'
PDF_BYTES = b'%PDF-1.4 contract body'


class InspectionDocumentAccessTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp(prefix='m9-media-')
        cls._override = override_settings(MEDIA_ROOT=cls._media)
        cls._override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.client = APIClient()
        root = Location.objects.create(name='M9 Root', location_type=LocationType.DEPARTMENT, is_standalone=True)
        self.dept = Location.objects.create(
            name='M9 Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        self.other_dept = Location.objects.create(
            name='M9 Other Dept', location_type=LocationType.DEPARTMENT, parent_location=root, is_standalone=True,
        )
        self.certificate = self._certificate(self.dept, 'M9-DOC')
        self.document = InspectionDocument.objects.create(
            inspection_certificate=self.certificate,
            file=SimpleUploadedFile('Contract ACME 2026.pdf', PDF_BYTES, content_type='application/pdf'),
            label='Contract ACME 2026.pdf',
        )
        self.viewer = self._user('m9-viewer', self.dept)
        self.outsider = self._user('m9-outsider', self.other_dept)

    def _certificate(self, department, contract_no, stage=InspectionStage.STOCK_DETAILS):
        today = timezone.now().date()
        return InspectionCertificate.objects.create(
            date=today, contract_no=contract_no, contract_date=today, contractor_name='ACME',
            contractor_address='Addr', indenter='Indenter', indent_no=f'IND-{contract_no}', department=department,
            date_of_delivery=today, delivery_type='FULL', remarks='', inspected_by='Inspector',
            date_of_inspection=today, consignee_name='Consignee', consignee_designation='Manager',
            stage=stage, status='IN_PROGRESS',
        )

    def _user(self, username, department):
        user = User.objects.create_user(username=username, password='pw')
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label='inventory', codename='view_inspectioncertificate')
        )
        user.profile.assigned_locations.add(department)
        return user

    def _download_path(self):
        return f'{INSPECTIONS}{self.certificate.id}/documents/{self.document.id}/download/'

    def _read(self, response):
        return b''.join(response.streaming_content)

    # ---- the original exposure -------------------------------------------------

    def test_api_returns_a_protected_url_not_the_media_path(self):
        self.client.force_authenticate(self.viewer)

        resp = self.client.get(f'{INSPECTIONS}{self.certificate.id}/')

        self.assertEqual(resp.status_code, 200)
        url = resp.data['documents'][0]['file']
        self.assertNotIn('/media/', url)
        self.assertTrue(url.endswith(self._download_path()), url)

    def test_stored_file_name_is_random(self):
        self.assertNotIn('Contract', self.document.file.name)
        self.assertNotIn('ACME', self.document.file.name)
        self.assertTrue(self.document.file.name.endswith('.pdf'))

    def test_download_needs_a_login(self):
        resp = self.client.get(self._download_path())

        self.assertIn(resp.status_code, {401, 403})

    def test_download_is_limited_to_the_certificates_department(self):
        self.client.force_authenticate(self.outsider)

        resp = self.client.get(self._download_path())

        self.assertEqual(resp.status_code, 404)

    def test_document_of_another_certificate_is_not_reachable_through_this_one(self):
        other = self._certificate(self.dept, 'M9-OTHER')
        self.client.force_authenticate(self.viewer)

        resp = self.client.get(f'{INSPECTIONS}{other.id}/documents/{self.document.id}/download/')

        self.assertEqual(resp.status_code, 404)

    # ---- what still works --------------------------------------------------------

    def test_viewer_in_scope_gets_the_file_with_safe_headers(self):
        self.client.force_authenticate(self.viewer)

        resp = self.client.get(self._download_path())

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self._read(resp), PDF_BYTES)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')
        self.assertIn('sandbox', resp['Content-Security-Policy'])
        self.assertIn('Contract ACME 2026.pdf', resp['Content-Disposition'])
        self.assertIn('no-store', resp['Cache-Control'])

    # ---- uploads check the bytes ------------------------------------------------------

    def _upload_signed(self, upload):
        certificate = self._certificate(self.dept, f'M9-SIGN-{upload.name}', stage=InspectionStage.SIGNED_CERTIFICATE)
        admin = User.objects.create_superuser(username=f'm9-admin-{User.objects.count()}', password='pw', email='')
        self.client.force_authenticate(admin)
        return certificate, self.client.post(
            f'{INSPECTIONS}{certificate.id}/signed-certificate/', {'file': upload}, format='multipart',
        )

    def test_upload_whose_bytes_do_not_match_its_extension_is_rejected(self):
        disguised = SimpleUploadedFile('signed.pdf', b'<html><script>alert(1)</script></html>', content_type='application/pdf')

        certificate, resp = self._upload_signed(disguised)

        self.assertEqual(resp.status_code, 400, resp.data)
        self.assertFalse(certificate.documents.exists())

    def test_real_pdf_upload_still_works(self):
        certificate, resp = self._upload_signed(SimpleUploadedFile('signed.pdf', PDF_BYTES, content_type='application/pdf'))

        self.assertEqual(resp.status_code, 201, resp.data)
        stored = certificate.documents.get()
        self.assertEqual(stored.label, 'signed.pdf')
        self.assertNotIn('signed', stored.file.name)
