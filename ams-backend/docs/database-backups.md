# Database Backups

AMS uses PostgreSQL for all installations. `backup_database` and
`verify_database_backup` detect the engine: on PostgreSQL they use `pg_dump` /
`pg_restore`, on SQLite the legacy file copy below.

## PostgreSQL

Requires the PostgreSQL client tools. If `pg_dump` is not on `PATH`, set
`PG_BIN_DIR`, for example `C:\Program Files\PostgreSQL\17\bin`.

Create a backup (read-only for the database):

```powershell
python manage.py backup_database --label "nightly"
```

Each backup writes, under `backups/` (ignored by Git):

- `database/ams-pg-YYYYMMDD-HHMMSS.dump`: `pg_dump --format=custom` of the
  configured database. The tool must be able to read it back
  (`pg_restore --list`) or the backup fails.
- `media/ams-pg-YYYYMMDD-HHMMSS-media.zip`: everything under `MEDIA_ROOT`
  (signed inspection certificates, QR codes, uploads). Skip with `--skip-media`.
- `database/ams-pg-YYYYMMDD-HHMMSS.metadata.json`: SHA-256 of both files, entry
  count, migration state.

The database password is handed to `pg_dump` through `PGPASSWORD` in its
environment, never on the command line.

Verify a backup (checksums, media zip integrity, `pg_restore --list`):

```powershell
python manage.py verify_database_backup ams-pg-YYYYMMDD-HHMMSS
```

### Restoring

Restore is deliberately manual and always goes into a **new, empty** database
first; never restore over the live one.

```powershell
createdb ams_restore_check
pg_restore --list backup.dump | Select-String -NotMatch "COMMENT - EXTENSION" | Set-Content restore.list
pg_restore --no-owner --exit-on-error --use-list restore.list --dbname ams_restore_check backup.dump
```

The `COMMENT ON EXTENSION vector` entry is filtered out because only a
superuser may set it; it carries no data. Compare row counts of key tables
(`auth_user`, `inventory_stockentry`, `inventory_stockrecord`,
`inventory_movementhistory`, `audit_auditevent`) with the source, point a copy
of the app at the restored database, run `python manage.py check` and log in.
Unzip the media archive into the restored instance's `MEDIA_ROOT`.

### What still has to be set up on the server

The command makes one consistent backup; these are operations decisions:

- schedule it (Windows Task Scheduler, nightly) and alert when it fails,
- copy `backups/` off the host, encrypted, with retention (for example 14
  daily, 8 weekly, 12 monthly),
- run the restore steps above monthly into a scratch database,
- take a backup before every `migrate` in the deploy workflow,
- for point-in-time recovery, add WAL archiving (pgBackRest or Barman).

## Legacy SQLite Commands

Create a backup:

```powershell
python manage.py backup_database --label "before stock workflow test"
```

List backups:

```powershell
python manage.py list_database_backups
```

Verify a backup:

```powershell
python manage.py verify_database_backup ams-sqlite-YYYYMMDD-HHMMSS
```

Restore a backup:

```powershell
python manage.py restore_database_backup ams-sqlite-YYYYMMDD-HHMMSS --confirm
```

Stop the Django development server before restoring. Restore replaces
`db.sqlite3`, creates a `pre-restore-YYYYMMDD-HHMMSS.sqlite3` rollback file, and
runs Django system checks afterward.

Backups are stored in `backups/database/` under the backend directory. This path
is ignored by Git and should stay out of source control.

## What Each SQLite Backup Contains

Each SQLite backup creates:

- `ams-sqlite-YYYYMMDD-HHMMSS.sqlite3`
- `ams-sqlite-YYYYMMDD-HHMMSS.metadata.json`

The metadata records the source database path, database engine,
file size, SHA-256 checksum, creation timestamp, and migration
state summary.

Verification checks:

- backup file exists,
- SHA-256 checksum matches metadata,
- SQLite `PRAGMA integrity_check` returns `ok`,
- whether the `django_migrations` table is present.

## Beyond nightly dumps

For stronger guarantees on your own server or container, add PostgreSQL-specific tooling:

- pgBackRest or Barman for base backups and retention,
- continuous WAL archiving for point-in-time recovery,
- encrypted offsite backup storage,
- immutable or offline backup copies,
- scheduled restore drills,
- alerts for failed backups, failed WAL archiving, and stale restore points.

The intended production pattern is full/base backups plus WAL archiving. That
allows restoring to a specific time before accidental deletion, corruption, or an
attack. The legacy SQLite utilities do not provide PostgreSQL-style WAL/PITR recovery.
