"""Audit log tests.

TestCase wraps every test in a transaction, so on_commit callbacks (which is
how committed changes reach the log) would never run. Requests are therefore
made inside ``captureOnCommitCallbacks(execute=True)``, which runs them in
registration order when the block exits - the same order a real commit uses.
"""
import datetime
import json

from django.contrib.auth.models import Group, Permission, User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import include, path
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient

from inventory.models import Vendor

from .models import AuditAction, AuditChange, AuditEvent
from .recorder import redact


@api_view(['POST'])
@permission_classes([AllowAny])
def _write_then_crash(request):
    Vendor.objects.create(name='Rolled back vendor')
    raise RuntimeError('boom')


class _VendorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vendor
        fields = ['id', 'name']


class _VendorWorkflowViewSet(viewsets.ModelViewSet):
    """Stand-in for the app's workflow viewsets (custom @action POST routes)."""

    queryset = Vendor.objects.all()
    serializer_class = _VendorSerializer

    @action(detail=True, methods=['post'])
    def rename_upper(self, request, pk=None):
        vendor = self.get_object()
        vendor.name = vendor.name.upper()
        vendor.save(update_fields=['name'])
        return Response({'id': vendor.pk})

    @action(detail=True, methods=['post'], parser_classes=[MultiPartParser])
    def attach(self, request, pk=None):
        upload = request.FILES['document']
        return Response({'size': upload.size})


_router = SimpleRouter()
_router.register(r'api/test/vendors', _VendorWorkflowViewSet, basename='audit-test-vendor')

# URLconf for tests that need views the app does not have: the real routes
# plus a view that crashes and a viewset with custom actions.
urlpatterns = [
    path('api/test/crash/', _write_then_crash, name='audit-test-crash'),
    *_router.urls,
    path('', include('ams.urls')),
]

ROOT_PASSWORD = 'Root-Pass-9472!'


class AuditTestBase(TestCase):
    def setUp(self):
        cache.clear()  # login throttles are cache-backed
        self.root = User.objects.create_superuser('root', 'root@example.com', ROOT_PASSWORD)
        self.admin_group, _ = Group.objects.get_or_create(name='System Admin')
        self.sysadmin = User.objects.create_user('sysadmin', password='Sys-Admin-5531!')
        self.sysadmin.groups.add(self.admin_group)
        self.clerk = User.objects.create_user(
            'clerk', password='Clerk-Pass-8812!', first_name='Clerk', last_name='One',
        )
        AuditEvent.objects.all().delete()  # drop anything the setup itself produced
        self.client = APIClient()

    def call(self, method, url, user=None, data=None, **extra):
        """Make a request as ``user`` and run the commit callbacks it scheduled."""
        if user is not None:
            self.client.force_authenticate(user=user)
        with self.captureOnCommitCallbacks(execute=True):
            response = getattr(self.client, method)(url, data, format='json', **extra)
        return response

    def only_event(self):
        events = list(AuditEvent.objects.all())
        self.assertEqual(len(events), 1, [e.summary for e in events])
        return events[0]


class AuditAccessTests(AuditTestBase):
    def setUp(self):
        super().setUp()
        self.event = AuditEvent.objects.create(action=AuditAction.ACTION, summary='Seed')

    def urls(self):
        return ['/api/audit/events/', f'/api/audit/events/{self.event.pk}/', '/api/audit/facets/']

    def test_non_admin_is_forbidden_everywhere(self):
        self.client.force_authenticate(user=self.clerk)
        for url in self.urls():
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_anonymous_is_rejected(self):
        for url in self.urls():
            self.assertIn(self.client.get(url).status_code, (401, 403), url)

    def test_system_admin_member_and_superuser_can_read(self):
        for user in (self.sysadmin, self.root):
            self.client.force_authenticate(user=user)
            for url in self.urls():
                self.assertEqual(self.client.get(url).status_code, 200, (user.username, url))

    def test_reading_the_log_is_not_logged(self):
        for url in self.urls():
            self.call('get', url, user=self.root)
        self.assertEqual(AuditEvent.objects.count(), 1)

    def test_capabilities_expose_is_system_admin(self):
        for user, expected in ((self.root, True), (self.sysadmin, True), (self.clerk, False)):
            self.client.force_authenticate(user=user)
            response = self.client.get('/auth/capabilities/')
            self.assertEqual(response.status_code, 200)
            self.assertIs(response.data['is_system_admin'], expected, user.username)


class ModelChangeCaptureTests(AuditTestBase):
    def test_create_through_api_is_one_event_with_snapshot(self):
        response = self.call('post', '/api/inventory/vendors/', self.root, {'name': 'Dell', 'phone': '021-111'})
        self.assertEqual(response.status_code, 201, response.data)

        event = self.only_event()
        self.assertEqual(event.action, AuditAction.CREATE)
        self.assertEqual(event.actor, self.root)
        self.assertEqual(event.actor_role, 'Superuser')
        self.assertTrue(event.success)
        self.assertEqual(event.status_code, 201)
        self.assertEqual(event.target_model, 'inventory.vendor')
        self.assertEqual(event.target_id, str(response.data['id']))
        self.assertEqual(event.summary, 'Created Vendor "Dell"')
        self.assertEqual(event.request_payload, {'name': 'Dell', 'phone': '021-111'})
        self.assertIsNotNone(event.duration_ms)

        change = event.changes.get()
        self.assertEqual(change.operation, 'create')
        fields = {f['field']: f for f in change.fields}
        self.assertEqual(fields['name']['after'], 'Dell')
        self.assertIsNone(fields['name']['before'])
        self.assertEqual(fields['created_by']['after'], f'root (#{self.root.pk})')
        self.assertNotIn('created_at', fields)

    def test_update_records_only_the_changed_fields(self):
        vendor = Vendor.objects.create(name='Dell', phone='021-111')
        # Vendor writes need the items edit permission (audit H-8); the role
        # carries it, as a real System Admin role would.
        self.admin_group.permissions.add(
            Permission.objects.get(content_type__app_label='inventory', codename='edit_items'),
        )
        AuditEvent.objects.all().delete()

        response = self.call('patch', f'/api/inventory/vendors/{vendor.pk}/', self.sysadmin, {'name': 'Dell Pakistan'})
        self.assertEqual(response.status_code, 200, response.data)

        event = self.only_event()
        self.assertEqual(event.action, AuditAction.UPDATE)
        self.assertEqual(event.actor, self.sysadmin)
        self.assertEqual(event.actor_role, 'System Admin')
        self.assertEqual(event.target_id, str(vendor.pk))
        self.assertEqual(event.summary, 'Updated Vendor "Dell Pakistan"')
        change = event.changes.get()
        self.assertEqual(change.operation, 'update')
        self.assertEqual(
            change.fields,
            [{'field': 'name', 'label': 'Name', 'before': 'Dell', 'after': 'Dell Pakistan'}],
        )

    def test_update_that_changes_nothing_records_no_change(self):
        vendor = Vendor.objects.create(name='Dell')
        AuditEvent.objects.all().delete()
        self.call('patch', f'/api/inventory/vendors/{vendor.pk}/', self.root, {'name': 'Dell'})
        event = self.only_event()
        self.assertEqual(event.changes.count(), 0)

    def test_delete_records_the_deleted_row(self):
        vendor = Vendor.objects.create(name='HP', email='sales@hp.example')
        AuditEvent.objects.all().delete()

        response = self.call('delete', f'/api/inventory/vendors/{vendor.pk}/', self.root)
        self.assertEqual(response.status_code, 204)

        event = self.only_event()
        self.assertEqual(event.action, AuditAction.DELETE)
        self.assertEqual(event.summary, 'Deleted Vendor "HP"')
        self.assertEqual(event.target_id, str(vendor.pk))
        change = event.changes.get()
        self.assertEqual(change.operation, 'delete')
        before = {f['field']: f['before'] for f in change.fields}
        self.assertEqual(before['email'], 'sales@hp.example')

    def test_get_requests_are_not_logged(self):
        self.call('get', '/api/inventory/vendors/', self.root)
        self.assertFalse(AuditEvent.objects.exists())

    def test_change_outside_a_request_is_a_system_event(self):
        with self.captureOnCommitCallbacks(execute=True):
            Vendor.objects.create(name='Imported vendor')
        event = self.only_event()
        self.assertIsNone(event.actor)
        self.assertEqual(event.action, AuditAction.CREATE)
        self.assertEqual(event.method, '')
        self.client.force_authenticate(user=self.root)
        row = self.client.get('/api/audit/events/').data['results'][0]
        self.assertEqual(row['actor_label'], 'System')
        self.assertIsNone(row['actor'])
        self.assertEqual(row['change_count'], 1)

    def test_m2m_role_assignment_is_captured(self):
        response = self.call(
            'patch', f'/api/users/management/{self.clerk.pk}/', self.root,
            {'groups': [self.admin_group.pk]},
        )
        self.assertEqual(response.status_code, 200, response.data)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.UPDATE)
        self.assertEqual(event.target_model, 'auth.user')
        self.assertEqual(event.target_id, str(self.clerk.pk))
        added = [c for c in event.changes.all() if c.operation == 'm2m_add' and c.model == 'auth.user']
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0].fields[0]['field'], 'groups')
        self.assertEqual(added[0].fields[0]['after'], [f'System Admin (#{self.admin_group.pk})'])

    def test_password_change_never_stores_the_password(self):
        new_password = 'Brand-New-Secret-7781!'
        response = self.call(
            'patch', f'/api/users/management/{self.clerk.pk}/', self.root,
            {'password': new_password, 'current_password': ROOT_PASSWORD},
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.clerk.refresh_from_db()
        self.assertTrue(self.clerk.check_password(new_password))

        event = self.only_event()
        self.assertEqual(event.request_payload, {'password': '[redacted]', 'current_password': '[redacted]'})
        password_fields = [
            f for c in event.changes.all() for f in c.fields if f['field'] == 'password'
        ]
        self.assertEqual(password_fields, [
            {'field': 'password', 'label': 'Password', 'before': '[redacted]', 'after': '[redacted]'},
        ])
        stored = json.dumps([event.request_payload] + [c.fields for c in event.changes.all()])
        for secret in (new_password, ROOT_PASSWORD, self.clerk.password):
            self.assertNotIn(secret, stored)

    def test_sensitive_payload_keys_are_redacted(self):
        self.call('post', '/api/inventory/vendors/', self.root, {
            'name': 'Lenovo',
            'api_key': 'k-123',
            'nested': {'Token': 't-1', 'items': [{'client_secret': 's'}, {'note': 'ok'}]},
        })
        payload = self.only_event().request_payload
        self.assertEqual(payload['api_key'], '[redacted]')
        self.assertEqual(payload['nested']['Token'], '[redacted]')
        self.assertEqual(payload['nested']['items'], [{'client_secret': '[redacted]'}, {'note': 'ok'}])
        self.assertEqual(payload['name'], 'Lenovo')

    def test_redact_matches_every_listed_key(self):
        keys = ['password', 'passwd', 'secret', 'token', 'key', 'otp', 'csrf', 'authorization',
                'signature', 'current_password', 'new_password', 're_new_password', 'X-CSRFToken']
        self.assertEqual(redact({k: 'v' for k in keys}), {k: '[redacted]' for k in keys})

    def test_validation_failure_is_logged_without_changes(self):
        response = self.call('post', '/api/inventory/vendors/', self.root, {'phone': '021'})
        self.assertEqual(response.status_code, 400)
        event = self.only_event()
        self.assertFalse(event.success)
        self.assertEqual(event.status_code, 400)
        self.assertEqual(event.action, AuditAction.CREATE)
        self.assertEqual(event.summary, 'Failed to create Vendor')
        self.assertEqual(event.changes.count(), 0)

    def test_refused_request_by_a_signed_in_user_is_logged_with_its_target(self):
        role = Group.objects.create(name='Temp role')
        AuditEvent.objects.all().delete()
        response = self.call('delete', f'/api/users/groups/{role.pk}/', self.clerk)
        self.assertEqual(response.status_code, 403)
        event = self.only_event()
        self.assertFalse(event.success)
        self.assertEqual(event.actor, self.clerk)
        self.assertEqual(event.action, AuditAction.DELETE)
        self.assertEqual(event.target_repr, 'Temp role')
        self.assertEqual(event.changes.count(), 0)
        self.assertTrue(Group.objects.filter(pk=role.pk).exists())

    def test_anonymous_clients_cannot_write_audit_rows(self):
        """Refused anonymous requests and unknown routes change nothing and are
        dropped, so an unauthenticated client cannot flood the log (DRF refuses
        them before its throttles run)."""
        vendor = Vendor.objects.create(name='Canon')
        AuditEvent.objects.all().delete()
        big = {'note': 'x' * 30000}
        self.assertIn(self.call('delete', f'/api/inventory/vendors/{vendor.pk}/', None).status_code, (401, 403))
        self.assertIn(self.call('post', '/api/inventory/vendors/', None, big).status_code, (401, 403))
        self.assertEqual(self.call('post', '/api/does-not-exist/', None, big).status_code, 404)
        self.assertEqual(AuditEvent.objects.count(), 0)

    def test_nul_character_in_payload_cannot_hide_the_change(self):
        """Postgres rejects NUL in text/jsonb; it used to sink the whole event."""
        vendor = Vendor.objects.create(name='Canon')
        AuditEvent.objects.all().delete()
        response = self.call('patch', f'/api/inventory/vendors/{vendor.pk}/', self.root,
                             {'name': 'Canon PK', 'note' + chr(0): 'x' + chr(0) + 'y'})
        self.assertEqual(response.status_code, 200)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.UPDATE)
        self.assertEqual(event.changes.count(), 1)
        self.assertNotIn(chr(0), json.dumps(event.request_payload, ensure_ascii=False))
        self.assertEqual(event.request_payload['name'], 'Canon PK')

    def test_non_finite_numbers_in_payload_do_not_break_the_event(self):
        """jsonb cannot store NaN; the event must still be written."""
        vendor = Vendor.objects.create(name='Canon')
        AuditEvent.objects.all().delete()
        self.client.force_authenticate(user=self.root)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                f'/api/inventory/vendors/{vendor.pk}/', '{"name": "Canon 2", "x": NaN}',
                content_type='application/json',
            )
        self.assertEqual(response.status_code, 400, response.content)
        event = self.only_event()
        self.assertFalse(event.success)
        self.assertEqual(event.actor, self.root)
        self.assertIsNone(event.request_payload)

    @override_settings(ROOT_URLCONF='audit.tests')
    def test_crash_inside_atomic_request_leaves_no_changes(self):
        self.client.raise_request_exception = False
        # Signed in: anonymous requests that change nothing are not logged.
        response = self.call('post', '/api/test/crash/', self.root, {'x': 1})
        self.assertEqual(response.status_code, 500)
        self.assertFalse(Vendor.objects.filter(name='Rolled back vendor').exists())
        event = self.only_event()
        self.assertFalse(event.success)
        self.assertEqual(event.status_code, 500)
        self.assertEqual(event.actor, self.root)
        self.assertFalse(AuditChange.objects.exists())

    def test_client_ip_honours_proxy_setting(self):
        rf = {'REMOTE_ADDR': '10.0.0.5', 'HTTP_X_FORWARDED_FOR': '203.0.113.9, 198.51.100.1'}
        with self.settings(REST_FRAMEWORK={**_rest_framework_settings(), 'NUM_PROXIES': 0}):
            self.call('post', '/api/inventory/vendors/', self.root, {'name': 'A'}, **rf)
        self.assertEqual(AuditEvent.objects.latest('id').ip_address, '10.0.0.5')
        with self.settings(REST_FRAMEWORK={**_rest_framework_settings(), 'NUM_PROXIES': 1}):
            self.call('post', '/api/inventory/vendors/', self.root, {'name': 'B'}, **rf)
        self.assertEqual(AuditEvent.objects.latest('id').ip_address, '198.51.100.1')

    @override_settings(ROOT_URLCONF='audit.tests')
    def test_custom_action_is_an_action_event(self):
        vendor = Vendor.objects.create(name='Dell')
        AuditEvent.objects.all().delete()
        response = self.call('post', f'/api/test/vendors/{vendor.pk}/rename_upper/', self.root)
        self.assertEqual(response.status_code, 200)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.ACTION)
        self.assertEqual(event.endpoint, 'audit-test-vendor-rename-upper')
        self.assertEqual(event.target_model, 'inventory.vendor')
        self.assertEqual(event.target_id, str(vendor.pk))
        self.assertEqual(event.summary, 'Vendor: rename upper — "DELL"')
        self.assertEqual(event.changes.get().fields[0]['after'], 'DELL')

    @override_settings(ROOT_URLCONF='audit.tests')
    def test_multipart_records_file_metadata_only(self):
        vendor = Vendor.objects.create(name='Dell')
        AuditEvent.objects.all().delete()
        contents = b'%PDF-1.4 confidential contents'
        self.client.force_authenticate(user=self.root)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f'/api/test/vendors/{vendor.pk}/attach/',
                {'document': SimpleUploadedFile('spec.pdf', contents), 'note': 'hi', 'token': 't-9'},
                format='multipart',
            )
        self.assertEqual(response.status_code, 200)
        payload = self.only_event().request_payload
        self.assertEqual(payload, {
            '_multipart': True,
            'files': [{'field': 'document', 'name': 'spec.pdf', 'size': len(contents)}],
            'fields': {'note': 'hi', 'token': '[redacted]'},
        })

    def test_actor_snapshot_survives_user_deletion(self):
        self.call('post', '/api/inventory/vendors/', self.sysadmin, {'name': 'Asus'})
        event = self.only_event()
        self.sysadmin.delete()
        event.refresh_from_db()
        self.assertIsNone(event.actor)
        self.assertEqual(event.actor_username, 'sysadmin')
        self.client.force_authenticate(user=self.root)
        row = self.client.get(f'/api/audit/events/{event.pk}/').data
        self.assertIsNone(row['actor'])
        self.assertEqual(row['actor_label'], 'sysadmin')


def _rest_framework_settings():
    from django.conf import settings
    return dict(settings.REST_FRAMEWORK)


class AuthEventTests(AuditTestBase):
    def login(self, username, password, **extra):
        client = APIClient()
        with self.captureOnCommitCallbacks(execute=True):
            response = client.post(
                '/auth/cookie/login/', {'username': username, 'password': password},
                format='json', HTTP_USER_AGENT='AuditTest/1.0', **extra,
            )
        return client, response

    def test_successful_login(self):
        _, response = self.login('clerk', 'Clerk-Pass-8812!')
        self.assertEqual(response.status_code, 200)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.LOGIN)
        self.assertEqual(event.actor, self.clerk)
        self.assertEqual(event.actor_full_name, 'Clerk One')
        self.assertEqual(event.summary, 'Signed in')
        self.assertTrue(event.success)
        self.assertEqual(event.user_agent, 'AuditTest/1.0')
        self.assertEqual(event.ip_address, '127.0.0.1')
        self.assertEqual(event.request_payload, {'username': 'clerk', 'password': '[redacted]'})

    def test_failed_login(self):
        _, response = self.login('ali', 'wrong-password-123')
        self.assertEqual(response.status_code, 401)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.LOGIN_FAILED)
        self.assertIsNone(event.actor)
        self.assertEqual(event.actor_username, 'ali')
        self.assertFalse(event.success)
        self.assertEqual(event.summary, 'Failed sign-in for "ali"')
        self.assertEqual(event.user_agent, 'AuditTest/1.0')
        self.assertNotIn('wrong-password-123', json.dumps(event.request_payload))
        self.client.force_authenticate(user=self.root)
        row = self.client.get('/api/audit/events/').data['results'][0]
        self.assertEqual(row['actor_label'], 'ali')

    def test_logout(self):
        client, _ = self.login('clerk', 'Clerk-Pass-8812!')
        AuditEvent.objects.all().delete()
        with self.captureOnCommitCallbacks(execute=True):
            response = client.post('/auth/cookie/logout/', format='json')
        self.assertEqual(response.status_code, 200)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.LOGOUT)
        self.assertEqual(event.actor, self.clerk)
        self.assertEqual(event.summary, 'Signed out')

    def test_token_refresh_is_not_logged(self):
        client, _ = self.login('clerk', 'Clerk-Pass-8812!')
        AuditEvent.objects.all().delete()
        with self.captureOnCommitCallbacks(execute=True):
            response = client.post('/auth/cookie/refresh/', format='json')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AuditEvent.objects.exists())


class AuditListFilterTests(AuditTestBase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        self.e_create = AuditEvent.objects.create(
            action=AuditAction.CREATE, summary='Created Item "LED"', actor=self.clerk,
            actor_username='clerk', actor_full_name='Clerk One',
            target_model='inventory.item', target_model_label='Item', target_id='7', target_repr='LED',
            method='POST', path='/api/inventory/items/', status_code=201,
        )
        AuditChange.objects.create(
            event=self.e_create, model='inventory.stockrecord', model_label='Stock record',
            object_id='3', object_repr='LED @ Store', operation='create', fields=[],
        )
        self.e_failed = AuditEvent.objects.create(
            action=AuditAction.UPDATE, summary='Failed to update Location "CSIT"', actor=self.sysadmin,
            actor_username='sysadmin', target_model='inventory.location', target_model_label='Location',
            target_repr='CSIT', method='PATCH', path='/api/inventory/locations/2/', status_code=400,
            success=False,
        )
        self.e_old = AuditEvent.objects.create(
            action=AuditAction.LOGIN, summary='Signed in', actor=self.clerk, actor_username='clerk',
            timestamp=now - datetime.timedelta(days=10), method='POST', path='/auth/cookie/login/',
        )
        self.client.force_authenticate(user=self.root)

    def ids(self, query=''):
        response = self.client.get(f'/api/audit/events/{query}')
        self.assertEqual(response.status_code, 200, response.data)
        return [row['id'] for row in response.data['results']]

    def test_newest_first(self):
        self.assertEqual(self.ids(), [self.e_failed.pk, self.e_create.pk, self.e_old.pk])

    def test_filters(self):
        today = timezone.localdate()
        self.assertEqual(set(self.ids(f'?actor={self.clerk.pk}')), {self.e_create.pk, self.e_old.pk})
        self.assertEqual(self.ids('?action=LOGIN'), [self.e_old.pk])
        self.assertEqual(self.ids('?model=inventory.location'), [self.e_failed.pk])
        # A model touched only by a change still matches.
        self.assertEqual(self.ids('?model=inventory.stockrecord'), [self.e_create.pk])
        self.assertEqual(self.ids('?status=failed'), [self.e_failed.pk])
        self.assertEqual(set(self.ids('?status=success')), {self.e_create.pk, self.e_old.pk})
        self.assertEqual(set(self.ids(f'?date_from={today}')), {self.e_create.pk, self.e_failed.pk})
        old_day = (timezone.localtime(self.e_old.timestamp)).date()
        self.assertEqual(self.ids(f'?date_from={old_day}&date_to={old_day}'), [self.e_old.pk])
        self.assertEqual(self.ids('?search=created item'), [self.e_create.pk])
        self.assertEqual(self.ids('?search=Clerk One'), [self.e_create.pk])
        self.assertEqual(self.ids('?search=locations/2'), [self.e_failed.pk])

    def test_invalid_filters_are_rejected(self):
        for query in ('?actor=abc', '?action=NOPE', '?status=maybe', '?date_from=2026-13-01',
                      '?date_from=2026-02-02&date_to=2026-02-01'):
            self.assertEqual(self.client.get(f'/api/audit/events/{query}').status_code, 400, query)

    def test_list_and_detail_shape(self):
        row = next(r for r in self.client.get('/api/audit/events/').data['results'] if r['id'] == self.e_create.pk)
        self.assertEqual(row['actor'], {'id': self.clerk.pk, 'username': 'clerk', 'full_name': 'Clerk One', 'role': None})
        self.assertEqual(row['actor_label'], 'Clerk One')
        self.assertEqual(row['change_count'], 1)
        self.assertIsNone(row['endpoint'])
        self.assertNotIn('changes', row)
        detail = self.client.get(f'/api/audit/events/{self.e_create.pk}/').data
        self.assertEqual(detail['change_count'], 1)
        self.assertEqual(detail['changes'][0]['model'], 'inventory.stockrecord')
        self.assertIn('request_payload', detail)

    def test_events_are_read_only(self):
        self.assertEqual(self.client.delete(f'/api/audit/events/{self.e_create.pk}/').status_code, 405)
        self.assertEqual(self.client.patch(f'/api/audit/events/{self.e_create.pk}/', {}).status_code, 405)
        self.assertEqual(self.client.post('/api/audit/events/', {}).status_code, 405)

    def test_facets(self):
        data = self.client.get('/api/audit/facets/').data
        self.assertEqual({a['id'] for a in data['actors']}, {self.clerk.pk, self.sysadmin.pk})
        self.assertEqual(
            {m['value'] for m in data['models']},
            {'inventory.item', 'inventory.location', 'inventory.stockrecord'},
        )
        self.assertEqual([a['value'] for a in data['actions']], ['CREATE', 'UPDATE', 'LOGIN'])

    def test_list_query_count_does_not_grow_with_events(self):
        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get('/api/audit/events/?page_size=500')
            self.assertEqual(response.status_code, 200)
            return len(queries), len(response.data['results'])

        small, rows_small = count_queries()
        for index in range(30):
            event = AuditEvent.objects.create(
                action=AuditAction.UPDATE, summary=f'Event {index}', actor=self.clerk,
                actor_username='clerk',
            )
            AuditChange.objects.create(
                event=event, model='inventory.item', model_label='Item', object_id=str(index),
                operation='update', fields=[],
            )
        large, rows_large = count_queries()
        self.assertEqual(rows_large, rows_small + 30)
        self.assertEqual(small, large)


class CustomCreateActionTargetTests(AuditTestBase):
    """Locations are created through custom @actions (standalone/, <id>/children/).
    The event must point at the new location, not its auto-created store or
    the parent named in the URL."""

    def test_standalone_creation_targets_the_new_location(self):
        response = self.call('post', '/api/inventory/locations/standalone/', self.root,
                             {'name': 'NED University', 'location_type': 'DEPARTMENT'})
        self.assertEqual(response.status_code, 201, response.data)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.CREATE)
        self.assertEqual(event.target_model, 'inventory.location')
        self.assertEqual(event.target_id, str(response.data['id']))
        self.assertTrue(event.target_repr.startswith('NED University'), event.target_repr)

    def test_child_creation_targets_the_child_not_the_parent(self):
        root = self.call('post', '/api/inventory/locations/standalone/', self.root,
                         {'name': 'NED University', 'location_type': 'DEPARTMENT'}).data
        AuditEvent.objects.all().delete()
        response = self.call('post', f"/api/inventory/locations/{root['id']}/children/", self.root,
                             {'name': 'Lab 1', 'location_type': 'LAB'})
        self.assertEqual(response.status_code, 201, response.data)
        event = self.only_event()
        self.assertEqual(event.action, AuditAction.CREATE)
        self.assertEqual(event.target_id, str(response.data['id']))
        self.assertNotEqual(event.target_id, str(root['id']))


class SignalWiringTests(AuditTestBase):
    def test_delete_listener_only_on_audited_models(self):
        """A post_delete listener disables Django's fast-delete for its model."""
        from django.contrib.sessions.models import Session
        from django.db.models.signals import post_delete
        from inventory.models import MovementHistory

        self.assertTrue(post_delete.has_listeners(Vendor))
        self.assertFalse(post_delete.has_listeners(Session))
        self.assertFalse(post_delete.has_listeners(MovementHistory))


class AdminSiteSignInTests(AuditTestBase):
    """Session logins on /admin/ bypass the API's cookie login view."""

    def admin_login(self, username, password):
        from django.test import Client
        with self.captureOnCommitCallbacks(execute=True):
            return Client(HTTP_USER_AGENT='AdminBrowser/1.0').post(
                '/admin/login/?next=/admin/', {'username': username, 'password': password},
            )

    def test_admin_site_login_is_recorded(self):
        response = self.admin_login('root', ROOT_PASSWORD)
        self.assertEqual(response.status_code, 302)
        event = AuditEvent.objects.get(action=AuditAction.LOGIN)
        self.assertEqual(event.actor, self.root)
        self.assertEqual(event.user_agent, 'AdminBrowser/1.0')

    def test_admin_site_failed_login_is_recorded_without_the_password(self):
        self.admin_login('root', 'guess-123456')
        event = AuditEvent.objects.get(action=AuditAction.LOGIN_FAILED)
        self.assertIsNone(event.actor)
        self.assertEqual(event.actor_username, 'root')
        self.assertFalse(event.success)
        self.assertNotIn('guess-123456', json.dumps(event.request_payload))


class AuditTimeZoneFilterTests(AuditTestBase):
    def test_day_bounds_follow_the_viewers_time_zone(self):
        # 22:00 UTC on 30 Nov is 03:00 on 1 Dec in Karachi (UTC+5).
        event = AuditEvent.objects.create(
            action=AuditAction.LOGIN, summary='Signed in', actor=self.clerk, actor_username='clerk',
            timestamp=datetime.datetime(2026, 11, 30, 22, 0, tzinfo=datetime.timezone.utc),
        )
        self.client.force_authenticate(user=self.root)

        def ids(query):
            response = self.client.get(f'/api/audit/events/{query}')
            self.assertEqual(response.status_code, 200, response.data)
            return [row['id'] for row in response.data['results']]

        self.assertEqual(ids('?date_from=2026-12-01&date_to=2026-12-01&tz=Asia/Karachi'), [event.pk])
        self.assertEqual(ids('?date_from=2026-11-30&date_to=2026-11-30&tz=Asia/Karachi'), [])

    def test_unknown_time_zone_is_rejected(self):
        self.client.force_authenticate(user=self.root)
        response = self.client.get('/api/audit/events/?date_from=2026-11-30&tz=Mars/Olympus')
        self.assertEqual(response.status_code, 400)
