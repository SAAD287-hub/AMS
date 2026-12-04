import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.core import checks, management
from django.core.management.base import CommandError
from django.db import connections
from django.utils import timezone


BACKUP_DIR = "backups/database"
BACKUP_PREFIX = "ams-sqlite"
POSTGRES_BACKUP_PREFIX = "ams-pg"
MEDIA_BACKUP_DIR = "backups/media"
POSTGRES_ENGINES = {"django.db.backends.postgresql", "django.db.backends.postgresql_psycopg2"}
METADATA_SUFFIX = ".metadata.json"


@dataclass(frozen=True)
class BackupVerification:
    backup_id: str
    database_path: Path
    metadata_path: Path
    checksum_matches: bool
    integrity_check: str
    has_migration_table: bool
    metadata: dict


def get_backup_root() -> Path:
    return Path(settings.BASE_DIR) / BACKUP_DIR


def get_default_database() -> dict:
    return settings.DATABASES["default"]


def get_database_engine() -> str:
    return get_default_database()["ENGINE"]


def is_sqlite_database() -> bool:
    return get_database_engine() == "django.db.backends.sqlite3"


def is_postgres_database() -> bool:
    return get_database_engine() in POSTGRES_ENGINES


def require_sqlite_database() -> Path:
    if not is_sqlite_database():
        raise CommandError(
            "This legacy backup utility only supports SQLite files. "
            "For PostgreSQL, use pg_dump/pg_restore or pgBackRest/Barman."
        )
    name = get_default_database()["NAME"]
    db_path = Path(name)
    if not db_path.exists():
        raise CommandError(f"SQLite database does not exist: {db_path}")
    return db_path


def calculate_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def get_migration_state() -> dict:
    default_connection = connections["default"]
    try:
        with default_connection.cursor() as cursor:
            cursor.execute("SELECT app, name FROM django_migrations ORDER BY app, name")
            migrations = [f"{app}.{name}" for app, name in cursor.fetchall()]
    except Exception as exc:
        return {"available": False, "error": str(exc), "count": 0, "migrations": []}

    return {
        "available": True,
        "count": len(migrations),
        "migrations": migrations,
    }


def create_sqlite_backup(label: str = "") -> dict:
    source_path = require_sqlite_database()
    backup_root = get_backup_root()
    backup_root.mkdir(parents=True, exist_ok=True)

    created_at = timezone.now()
    backup_id = f"{BACKUP_PREFIX}-{created_at.strftime('%Y%m%d-%H%M%S')}"
    backup_path = backup_root / f"{backup_id}.sqlite3"
    metadata_path = backup_root / f"{backup_id}{METADATA_SUFFIX}"

    source = sqlite3.connect(source_path)
    try:
        destination = sqlite3.connect(backup_path)
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()

    checksum = calculate_sha256(backup_path)
    metadata = {
        "backup_id": backup_id,
        "label": label,
        "created_at": created_at.isoformat(),
        "database_engine": get_database_engine(),
        "source_database_path": str(source_path),
        "backup_file": str(backup_path),
        "metadata_file": str(metadata_path),
        "sha256": checksum,
        "file_size_bytes": backup_path.stat().st_size,
        "migration_state": get_migration_state(),
    }
    metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    return metadata


def list_backups() -> list[dict]:
    backup_root = get_backup_root()
    if not backup_root.exists():
        return []

    backups = []
    for metadata_path in sorted(backup_root.glob(f"*{METADATA_SUFFIX}"), reverse=True):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            metadata = {
                "backup_id": metadata_path.name.removesuffix(METADATA_SUFFIX),
                "metadata_file": str(metadata_path),
                "metadata_error": "Invalid JSON metadata.",
            }
        backups.append(metadata)
    return backups


def resolve_backup_metadata(backup_id: str) -> tuple[Path, dict]:
    backup_root = get_backup_root()
    metadata_path = backup_root / f"{backup_id}{METADATA_SUFFIX}"
    if not metadata_path.exists():
        raise CommandError(f"Backup metadata not found for '{backup_id}'.")

    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CommandError(f"Backup metadata is not valid JSON: {metadata_path}") from exc

    return metadata_path, metadata


def verify_backup(backup_id: str) -> BackupVerification:
    metadata_path, metadata = resolve_backup_metadata(backup_id)
    if metadata.get("database_engine") in POSTGRES_ENGINES:
        return verify_postgres_backup(metadata_path, metadata)
    backup_path = Path(metadata.get("backup_file", ""))
    if not backup_path.exists():
        raise CommandError(f"Backup database file not found: {backup_path}")

    actual_checksum = calculate_sha256(backup_path)
    expected_checksum = metadata.get("sha256")
    if actual_checksum != expected_checksum:
        raise CommandError(
            f"Backup checksum mismatch for '{backup_id}'. "
            f"Expected {expected_checksum}, got {actual_checksum}."
        )

    connection = sqlite3.connect(backup_path)
    try:
        integrity_check = connection.execute("PRAGMA integrity_check").fetchone()[0]
        has_migration_table = (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'django_migrations'"
            ).fetchone()
            is not None
        )
    finally:
        connection.close()

    if integrity_check != "ok":
        raise CommandError(f"SQLite integrity check failed for '{backup_id}': {integrity_check}")

    return BackupVerification(
        backup_id=backup_id,
        database_path=backup_path,
        metadata_path=metadata_path,
        checksum_matches=True,
        integrity_check=integrity_check,
        has_migration_table=has_migration_table,
        metadata=metadata,
    )


def restore_backup(backup_id: str, confirm: bool = False) -> dict:
    target_path = require_sqlite_database()
    if not confirm:
        raise CommandError("Restore requires --confirm because it replaces the active SQLite database.")

    verification = verify_backup(backup_id)

    created_at = timezone.now()
    rollback_path = get_backup_root() / f"pre-restore-{created_at.strftime('%Y%m%d-%H%M%S')}.sqlite3"
    rollback_path.parent.mkdir(parents=True, exist_ok=True)
    connections.close_all()
    shutil.copy2(target_path, rollback_path)
    shutil.copy2(verification.database_path, target_path)
    connections.close_all()

    check_errors = checks.run_checks()
    if check_errors:
        messages = "; ".join(str(error) for error in check_errors)
        raise CommandError(f"Django system checks failed after restore: {messages}")
    management.call_command("check", verbosity=0)

    return {
        "backup_id": backup_id,
        "restored_to": str(target_path),
        "rollback_backup": str(rollback_path),
    }


# ---------------------------------------------------------------------------
# PostgreSQL (audit H-11)
#
# A custom-format pg_dump of the live database plus a zip of MEDIA_ROOT (signed
# certificates, QR codes, uploads), each with a SHA-256 in the metadata file.
# Creating and verifying a backup only read from the database. Restoring is
# deliberately not automated: restore into a scratch database with pg_restore
# and compare it before touching a live one (see docs/database-backups.md).
# ---------------------------------------------------------------------------


def _pg_tool(name: str) -> str:
    """Locate pg_dump/pg_restore: PG_BIN_DIR first, then PATH."""
    bin_dir = os.environ.get("PG_BIN_DIR") or getattr(settings, "PG_BIN_DIR", "")
    if bin_dir:
        for candidate in (Path(bin_dir) / name, Path(bin_dir) / f"{name}.exe"):
            if candidate.exists():
                return str(candidate)
    found = shutil.which(name)
    if not found:
        raise CommandError(
            f"{name} was not found. Install the PostgreSQL client tools or set PG_BIN_DIR "
            f"to the folder that contains {name}."
        )
    return found


def _pg_connection_args() -> tuple[list[str], dict]:
    """Connection arguments for pg_dump/pg_restore.

    The password goes in the child's environment (PGPASSWORD), never on the
    command line, where other local users could read it from the process list.
    """
    database = get_default_database()
    args = []
    if database.get("HOST"):
        args += ["--host", str(database["HOST"])]
    if database.get("PORT"):
        args += ["--port", str(database["PORT"])]
    if database.get("USER"):
        args += ["--username", str(database["USER"])]
    env = os.environ.copy()
    if database.get("PASSWORD"):
        env["PGPASSWORD"] = str(database["PASSWORD"])
    return args, env


def _run(command: list[str], env: dict) -> subprocess.CompletedProcess:
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        tool = Path(command[0]).name
        raise CommandError(f"{tool} failed (exit {result.returncode}): {result.stderr.strip()}")
    return result


def create_media_archive(backup_id: str) -> dict | None:
    media_root = Path(settings.MEDIA_ROOT)
    if not media_root.exists():
        return None
    archive_dir = Path(settings.BASE_DIR) / MEDIA_BACKUP_DIR
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / f"{backup_id}-media.zip"
    file_count = 0
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(media_root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(media_root).as_posix())
                file_count += 1
    return {
        "media_root": str(media_root),
        "archive_file": str(archive_path),
        "file_count": file_count,
        "sha256": calculate_sha256(archive_path),
        "file_size_bytes": archive_path.stat().st_size,
    }


def create_postgres_backup(label: str = "", include_media: bool = True) -> dict:
    if not is_postgres_database():
        raise CommandError("The default database is not PostgreSQL.")

    backup_root = get_backup_root()
    backup_root.mkdir(parents=True, exist_ok=True)
    created_at = timezone.now()
    backup_id = f"{POSTGRES_BACKUP_PREFIX}-{created_at.strftime('%Y%m%d-%H%M%S')}"
    backup_path = backup_root / f"{backup_id}.dump"
    metadata_path = backup_root / f"{backup_id}{METADATA_SUFFIX}"

    connection_args, env = _pg_connection_args()
    database_name = str(get_default_database()["NAME"])
    _run(
        [_pg_tool("pg_dump"), *connection_args, "--format=custom", "--no-password",
         "--file", str(backup_path), database_name],
        env,
    )
    # A dump that pg_restore cannot read is not a backup.
    listing = _run([_pg_tool("pg_restore"), "--list", str(backup_path)], env).stdout

    metadata = {
        "backup_id": backup_id,
        "label": label,
        "created_at": created_at.isoformat(),
        "database_engine": get_database_engine(),
        "database_name": database_name,
        "backup_file": str(backup_path),
        "metadata_file": str(metadata_path),
        "format": "pg_dump custom",
        "sha256": calculate_sha256(backup_path),
        "file_size_bytes": backup_path.stat().st_size,
        "archive_entries": sum(1 for line in listing.splitlines() if line and not line.startswith(";")),
        "migration_state": get_migration_state(),
        "media": create_media_archive(backup_id) if include_media else None,
    }
    metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    return metadata


def verify_postgres_backup(metadata_path: Path, metadata: dict) -> BackupVerification:
    backup_id = metadata.get("backup_id", "")
    backup_path = Path(metadata.get("backup_file", ""))
    if not backup_path.exists():
        raise CommandError(f"Backup dump file not found: {backup_path}")
    if calculate_sha256(backup_path) != metadata.get("sha256"):
        raise CommandError(f"Backup checksum mismatch for '{backup_id}'.")

    media = metadata.get("media")
    if media:
        archive_path = Path(media.get("archive_file", ""))
        if not archive_path.exists():
            raise CommandError(f"Media archive not found: {archive_path}")
        if calculate_sha256(archive_path) != media.get("sha256"):
            raise CommandError(f"Media archive checksum mismatch for '{backup_id}'.")
        with zipfile.ZipFile(archive_path) as archive:
            bad_member = archive.testzip()
        if bad_member:
            raise CommandError(f"Media archive is corrupt at '{bad_member}'.")

    _, env = _pg_connection_args()
    listing = _run([_pg_tool("pg_restore"), "--list", str(backup_path)], env).stdout
    has_migration_table = "TABLE DATA public django_migrations" in listing

    return BackupVerification(
        backup_id=backup_id,
        database_path=backup_path,
        metadata_path=metadata_path,
        checksum_matches=True,
        integrity_check="pg_restore --list ok",
        has_migration_table=has_migration_table,
        metadata=metadata,
    )
