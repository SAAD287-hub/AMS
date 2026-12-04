from django.core.management.base import BaseCommand, CommandError

from ams.database_backups import create_postgres_backup, create_sqlite_backup, is_postgres_database


class Command(BaseCommand):
    help = (
        "Back up the database with a SHA-256 metadata file. PostgreSQL: pg_dump "
        "(custom format) plus a zip of MEDIA_ROOT. SQLite: a file copy."
    )

    def add_arguments(self, parser):
        parser.add_argument("--label", default="", help="Optional human-readable backup label.")
        parser.add_argument(
            "--skip-media",
            action="store_true",
            help="PostgreSQL only: do not archive MEDIA_ROOT alongside the dump.",
        )

    def handle(self, *args, **options):
        try:
            if is_postgres_database():
                metadata = create_postgres_backup(
                    label=options["label"], include_media=not options["skip_media"],
                )
            else:
                self.stdout.write(
                    self.style.WARNING(
                        "Creating a development SQLite backup. Stop the Django dev server before restore operations."
                    )
                )
                metadata = create_sqlite_backup(label=options["label"])
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(f"Database backup failed: {exc}") from exc

        self.stdout.write(self.style.SUCCESS(f"Created backup {metadata['backup_id']}"))
        self.stdout.write(f"Database file: {metadata['backup_file']}")
        self.stdout.write(f"Metadata file: {metadata['metadata_file']}")
        self.stdout.write(f"SHA-256: {metadata['sha256']}")
        media = metadata.get("media")
        if media:
            self.stdout.write(f"Media archive: {media['archive_file']} ({media['file_count']} files)")
