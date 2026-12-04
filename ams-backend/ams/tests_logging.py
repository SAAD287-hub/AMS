"""Regression tests for audit finding M-11: no LOGGING configuration.

With DEBUG=False and no LOGGING, the app's own logger calls were dropped and
500 tracebacks went only to mail_admins (with no ADMINS set), so production
errors were invisible.
"""
import logging

from django.conf import settings
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import path


def _boom(request):
    raise RuntimeError('logging regression probe')


def _ok(request):
    return HttpResponse('ok')


urlpatterns = [
    path('boom/', _boom),
    path('ok/', _ok),
]


class LoggingConfigurationTests(TestCase):
    def test_app_loggers_have_a_handler_at_the_configured_level(self):
        for name in ('ams', 'audit', 'inventory', 'user_management', 'notifications'):
            logger = logging.getLogger(name)
            self.assertTrue(logger.handlers, f'{name} has no handler')
            self.assertFalse(logger.disabled)
            self.assertEqual(logger.level, logging.getLevelName(settings.LOG_LEVEL))

    def test_module_loggers_reach_the_app_handler(self):
        logger = logging.getLogger('inventory.models.stock_record_model')
        self.assertTrue(logger.isEnabledFor(logging.getLevelName(settings.LOG_LEVEL)))
        self.assertTrue(logger.isEnabledFor(logging.WARNING))

    @override_settings(ROOT_URLCONF=__name__, DEBUG=False)
    def test_unhandled_exception_is_logged_with_its_traceback(self):
        self.client.raise_request_exception = False

        with self.assertLogs('django.request', level='ERROR') as captured:
            response = self.client.get('/boom/')

        self.assertEqual(response.status_code, 500)
        record = captured.records[0]
        self.assertIn('/boom/', record.getMessage())
        self.assertIsNotNone(record.exc_info)
        self.assertIn('logging regression probe', str(record.exc_info[1]))
