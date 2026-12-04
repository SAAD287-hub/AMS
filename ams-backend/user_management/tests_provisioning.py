"""Regression tests for audit finding M-21 (provisioning part).

``provision_production_roles.py`` gave every new account the password
``ChangeMe123!`` unless one was configured, and printed it to the console
(and so to any captured deployment log).
"""
import importlib.util
import io
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase

SCRIPT = Path(settings.BASE_DIR) / 'provision_production_roles.py'


def _load_script():
    spec = importlib.util.spec_from_file_location('provision_production_roles', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProvisioningPasswordTests(SimpleTestCase):
    def _run(self, env):
        module = _load_script()
        out, err = io.StringIO(), io.StringIO()
        base_env = {'AMS_ADMIN_USERNAME': 'admin', 'AMS_ADMIN_PASSWORD': 'admin-secret'}
        with mock.patch.dict(os.environ, {**base_env, **env}, clear=False), \
                mock.patch.object(module, 'ApiClient') as client_class, \
                mock.patch.object(module, 'upsert_role', return_value={'id': 1}), \
                mock.patch.object(module, 'find_one_by_name', return_value={'id': 1}), \
                mock.patch.object(module, 'upsert_user') as upsert_user, \
                mock.patch('sys.argv', ['provision_production_roles.py']), \
                redirect_stdout(out), redirect_stderr(err):
            if 'AMS_DEFAULT_USER_PASSWORD' not in env:
                os.environ.pop('AMS_DEFAULT_USER_PASSWORD', None)
            client_class.return_value.get_all.return_value = []
            code = module.main()
        return code, out.getvalue() + err.getvalue(), client_class, upsert_user

    def test_refuses_to_run_without_an_explicit_password(self):
        code, output, client_class, upsert_user = self._run({})

        self.assertEqual(code, 2)
        self.assertIn('AMS_DEFAULT_USER_PASSWORD', output)
        client_class.assert_not_called()
        upsert_user.assert_not_called()

    def test_refuses_the_old_shared_default(self):
        code, _, client_class, _ = self._run({'AMS_DEFAULT_USER_PASSWORD': 'ChangeMe123!'})

        self.assertEqual(code, 2)
        client_class.assert_not_called()

    def test_uses_the_given_password_without_printing_it(self):
        secret = 'Tq7-unique-initial-Pass'

        code, output, _, upsert_user = self._run({'AMS_DEFAULT_USER_PASSWORD': secret})

        self.assertEqual(code, 0)
        self.assertNotIn(secret, output)
        self.assertNotIn('ChangeMe123!', SCRIPT.read_text(encoding='utf-8'))
        for call in upsert_user.call_args_list:
            self.assertEqual(call.args[-1], secret)
