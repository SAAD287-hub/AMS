"""Backfill `completed_by` / `completed_at` on inspections completed before
stage 5 (Signed Certificate) existed.

Under the old four-stage flow the finance reviewer's approval *was*
completion, so they are recorded as the person who completed it.
"""
from django.db import migrations


def backfill(apps, schema_editor):
    InspectionCertificate = apps.get_model("inventory", "InspectionCertificate")
    db = schema_editor.connection.alias
    for inspection in InspectionCertificate.objects.using(db).filter(
        stage="COMPLETED", completed_at__isnull=True,
    ):
        inspection.completed_by_id = inspection.finance_reviewed_by_id
        inspection.completed_at = inspection.finance_reviewed_at
        inspection.save(update_fields=["completed_by", "completed_at"])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0076_inspection_signed_certificate_stage"),
    ]

    operations = [
        migrations.RunPython(backfill, noop),
    ]
