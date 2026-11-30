"""Backfill the three default stock registers (CSR / DSR / FFR) on the root
standalone's Central Store.

Migration 0072 deliberately skipped the root, and ``auto_create_store_for_standalone``
did the same, on the assumption that an admin would hand-create central
registers. In practice that left the Central Store stage of the inspection
workflow with an empty, required "Central register" dropdown — a Central Store
Head whose scope is the Central Store alone could not advance any inspection.

Keyed on ``(store, register_type)`` so a hand-created central register with a
custom ``register_number`` is left untouched.
"""
from django.db import migrations


DEFAULT_CODES = ("CSR", "DSR", "FFR")


def seed_central_registers(apps, schema_editor):
    Location = apps.get_model("inventory", "Location")
    StockRegister = apps.get_model("inventory", "StockRegister")
    db = schema_editor.connection.alias

    roots = Location.objects.using(db).filter(
        is_standalone=True,
        parent_location__isnull=True,
    )

    for root in roots:
        store_id = getattr(root, "auto_created_store_id", None)
        if not store_id:
            continue
        try:
            store = Location.objects.using(db).get(pk=store_id)
        except Location.DoesNotExist:
            continue

        for code in DEFAULT_CODES:
            if StockRegister.objects.using(db).filter(store=store, register_type=code).exists():
                continue
            StockRegister.objects.using(db).create(
                store=store,
                register_type=code,
                register_number=f"{code}-{root.code}-0001",
                is_active=True,
                created_by=None,
            )


def unseed(apps, schema_editor):
    # No-op, as in 0072: these registers may already carry StockEntry /
    # MovementHistory rows, so reversing would orphan data.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0073_alter_item_is_active_alter_item_is_provisional"),
    ]

    operations = [
        migrations.RunPython(seed_central_registers, unseed),
    ]
