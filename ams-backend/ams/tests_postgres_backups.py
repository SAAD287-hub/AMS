"""Regression tests for audit finding H-11: no PostgreSQL backup.

The backup commands raised for any non-SQLite database, so production (on
PostgreSQL) had no backup tooling at all, and media/ (signed certificates,
QR codes) was not covered. pg_dump/pg_restore are mocked here; the real tools
were exercised by hand against the development database (backup, verify and a
restore drill into a scratch database).
"""
import json
from io import StringIO
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from ams.database_backups import calculate_sha256, create_postgres_backup, verify_backup

PG_DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'ams_prod',
        'USER': 'ams',
        'PASSWORD': 's3cret-pw',
        'HOST': 'db.internal',
        'PORT': '5432',
    }
}

LISTING = (
    ';\n; Archive created at 2026-12-04\n;\n'
    '2; 3079 16390 EXTENSION - vector\n'
    '6209; 0 190329 TABLE DATA public django_migrations ams\n'
    '6210; 0 190330 TABLE DATA public inventory_stockrecord ams\n'
)


class FakePg:
    """Stands in for subprocess.run: pg_dump writes a file, pg_restore lists it."""

    def __init__(self, dump_returncode=0):
        self.calls = []
        self.dump_returncode = dump_returncode

    def __call__(self, command, env=None, capture_output=True, text=True):
        self.calls.append((command, env))
        tool = Path(command[0]).name
        if tool.startswith('pg_dump'):
            if self.dump_returncode:
                return subprocess.CompletedProcess(command, self.dump_returncode, '', 'connection refused')
            Path(command[command.index('--file') + 1]).write_bytes(b'PGDMP fake custom archive')
            return subprocess.CompletedProcess(command, 0, '', '')
        return subprocess.CompletedProcess(command, 0, LISTING, '')


class PostgresBackupTests(SimpleTestCase):
    def _run_backup(self, base_dir, fake, include_media=True):
        media = base_dir / 'media'
        (media / 'inspection_documents').mkdir(parents=True)
        (media / 'inspection_documents' / 'signed.pdf').write_bytes(b'%PDF signed certificate')
        (media / 'qr.png').write_bytes(b'png')
        with override_settings(BASE_DIR=base_dir, MEDIA_ROOT=media, DATABASES=PG_DATABASES), \
                patch('ams.database_backups.subprocess.run', fake), \
                patch('ams.database_backups._pg_tool', side_effect=lambda name: name), \
                patch('ams.database_backups.get_migration_state', return_value={'available': True, 'count': 1}):
            return create_postgres_backup(label='nightly', include_media=include_media)

    def test_backup_dumps_database_and_archives_media_with_checksums(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fake = FakePg()
            metadata = self._run_backup(Path(temp_dir), fake)

            dump_path = Path(metadata['backup_file'])
            self.assertTrue(dump_path.exists())
            self.assertEqual(metadata['sha256'], calculate_sha256(dump_path))
            self.assertEqual(metadata['database_name'], 'ams_prod')
            self.assertEqual(metadata['archive_entries'], 3)
            self.assertEqual(metadata['media']['file_count'], 2)
            self.assertEqual(metadata['media']['sha256'], calculate_sha256(Path(metadata['media']['archive_file'])))
            self.assertEqual(json.loads(Path(metadata['metadata_file']).read_text())['backup_id'], metadata['backup_id'])

            dump_command, dump_env = fake.calls[0]
            self.assertEqual(dump_command[0], 'pg_dump')
            self.assertIn('--format=custom', dump_command)
            self.assertEqual(dump_command[-1], 'ams_prod')
            self.assertEqual(fake.calls[1][0][:2], ['pg_restore', '--list'])

    def test_password_is_passed_in_the_environment_not_the_command_line(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fake = FakePg()
            self._run_backup(Path(temp_dir), fake)

            for command, env in fake.calls:
                self.assertNotIn('s3cret-pw', ' '.join(command))
            self.assertEqual(fake.calls[0][1]['PGPASSWORD'], 's3cret-pw')

    def test_failed_dump_raises_and_writes_no_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesMessage(CommandError, 'connection refused'):
                self._run_backup(Path(temp_dir), FakePg(dump_returncode=1))

            self.assertEqual(list((Path(temp_dir) / 'backups' / 'database').glob('*.metadata.json')), [])

    def test_verify_checks_dump_and_media_checksums(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir)
            fake = FakePg()
            metadata = self._run_backup(base_dir, fake)

            with override_settings(BASE_DIR=base_dir, DATABASES=PG_DATABASES), \
                    patch('ams.database_backups.subprocess.run', fake), \
                    patch('ams.database_backups._pg_tool', side_effect=lambda name: name):
                verification = verify_backup(metadata['backup_id'])
                self.assertTrue(verification.has_migration_table)
                self.assertEqual(verification.integrity_check, 'pg_restore --list ok')

                Path(metadata['media']['archive_file']).write_bytes(b'tampered')
                with self.assertRaisesMessage(CommandError, 'Media archive checksum mismatch'):
                    verify_backup(metadata['backup_id'])

                Path(metadata['backup_file']).write_bytes(b'tampered')
                with self.assertRaisesMessage(CommandError, 'checksum mismatch'):
                    verify_backup(metadata['backup_id'])

    def test_backup_command_uses_pg_dump_for_postgresql(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir)
            (base_dir / 'media').mkdir()
            fake = FakePg()
            with override_settings(BASE_DIR=base_dir, MEDIA_ROOT=base_dir / 'media', DATABASES=PG_DATABASES), \
                    patch('ams.database_backups.subprocess.run', fake), \
                    patch('ams.database_backups._pg_tool', side_effect=lambda name: name), \
                    patch('ams.database_backups.get_migration_state', return_value={'available': True, 'count': 1}):
                call_command('backup_database', '--skip-media', stdout=StringIO())

            self.assertEqual(fake.calls[0][0][0], 'pg_dump')
            metadata_files = list((base_dir / 'backups' / 'database').glob('ams-pg-*.metadata.json'))
            self.assertEqual(len(metadata_files), 1)
            self.assertIsNone(json.loads(metadata_files[0].read_text())['media'])
