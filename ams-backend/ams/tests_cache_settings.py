"""Regression test for audit finding L-12: no CACHES setting.

Throttle counters used Django's implicit per-process memory cache, so with
several workers every limit multiplied. CACHES is now explicit and can be
switched to the shared database cache from the environment.
"""
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

BASE_DIR = Path(__file__).resolve().parent.parent


def _cache_backend_with(value):
    env = {**os.environ, 'CACHE_BACKEND': value, 'DJANGO_SETTINGS_MODULE': 'ams.settings'}
    code = 'import django; django.setup(); from django.conf import settings; print(settings.CACHES["default"]["BACKEND"])'
    return subprocess.run([sys.executable, '-c', code], cwd=BASE_DIR, env=env, capture_output=True, text=True)


class CacheSettingsTests(SimpleTestCase):
    def test_default_is_per_process_memory(self):
        self.assertEqual(settings.CACHES['default']['BACKEND'], 'django.core.cache.backends.locmem.LocMemCache')

    def test_database_cache_can_be_selected(self):
        result = _cache_backend_with('database')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], 'django.core.cache.backends.db.DatabaseCache')

    def test_unknown_backend_is_refused(self):
        result = _cache_backend_with('memcached')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CACHE_BACKEND', result.stderr)
