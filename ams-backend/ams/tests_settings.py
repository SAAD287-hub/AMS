import os
import runpy
from pathlib import Path
from unittest.mock import patch

from decouple import Config, RepositoryEmpty
from django.test import SimpleTestCase


class ExplicitSettingsTests(SimpleTestCase):
    def load_settings(self, **overrides):
        values = {
            'SECRET_KEY': 'settings-test-secret',
            'DB_NAME': 'ams',
            'DB_USER': 'ams',
            'DB_PASSWORD': 'settings-test-password',
            'FRONTEND_URL': 'https://ams.example.com',
            'CORS_ALLOWED_ORIGINS': 'https://ams.example.com',
            **overrides,
        }
        # Isolate settings from both the developer's .env and process settings.
        with patch.dict(os.environ, values, clear=True):
            with patch('decouple.config', Config(RepositoryEmpty())):
                return runpy.run_path(str(Path(__file__).with_name('settings.py')))

    def test_defaults_use_postgresql_and_secure_cookies_without_debug(self):
        configured = self.load_settings()
        self.assertEqual(configured['DATABASES']['default']['ENGINE'], 'django.db.backends.postgresql')
        self.assertFalse(configured['DEBUG'])
        for name in ['COOKIE_SECURE', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE']:
            self.assertTrue(configured[name])
        self.assertEqual(configured['CSRF_TRUSTED_ORIGINS'], ['https://ams.example.com'])

    def test_debug_does_not_change_cookie_security_or_database(self):
        configured = self.load_settings(DEBUG='True')
        self.assertTrue(configured['DEBUG'])
        self.assertTrue(configured['COOKIE_SECURE'])
        self.assertEqual(configured['DATABASES']['default']['ENGINE'], 'django.db.backends.postgresql')

    def test_http_cookies_and_multiple_origins_can_be_configured_explicitly(self):
        configured = self.load_settings(
            COOKIE_SECURE='False',
            CORS_ALLOWED_ORIGINS='http://localhost:3000,http://127.0.0.1:3000',
            CSRF_TRUSTED_ORIGINS='http://localhost:3000,http://127.0.0.1:3000',
        )
        self.assertFalse(configured['DEBUG'])
        for name in ['COOKIE_SECURE', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE']:
            self.assertFalse(configured[name])
        expected = ['http://localhost:3000', 'http://127.0.0.1:3000']
        self.assertEqual(configured['CORS_ALLOWED_ORIGINS'], expected)
        self.assertEqual(configured['CSRF_TRUSTED_ORIGINS'], expected)

    def test_num_proxies_follows_the_trusted_proxy_flag(self):
        # NUM_PROXIES decides whether DRF trusts X-Forwarded-For when keying
        # rate limits. Deriving it from TRUST_PROXY_HTTPS_HEADER keeps the two
        # from drifting into either harmful state: a proxy deployment left at
        # 0 throttles every user on the proxy's shared IP, and a direct
        # deployment above 0 lets clients forge the header to dodge the limit.
        direct = self.load_settings(TRUST_PROXY_HTTPS_HEADER='False')
        self.assertEqual(direct['REST_FRAMEWORK']['NUM_PROXIES'], 0)
        self.assertNotIn('SECURE_PROXY_SSL_HEADER', direct)

        proxied = self.load_settings(TRUST_PROXY_HTTPS_HEADER='True')
        self.assertEqual(proxied['REST_FRAMEWORK']['NUM_PROXIES'], 1)
        self.assertEqual(
            proxied['SECURE_PROXY_SSL_HEADER'], ('HTTP_X_FORWARDED_PROTO', 'https')
        )

    def test_num_proxies_can_be_overridden_for_longer_proxy_chains(self):
        configured = self.load_settings(
            TRUST_PROXY_HTTPS_HEADER='True',
            REST_FRAMEWORK_NUM_PROXIES='2',
        )
        self.assertEqual(configured['REST_FRAMEWORK']['NUM_PROXIES'], 2)
