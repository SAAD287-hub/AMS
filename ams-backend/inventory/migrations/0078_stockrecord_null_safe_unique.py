"""Make StockRecord uniqueness cover a NULL batch, and forbid negative balances.

Audit H-9 / D-1 / D-2. The old ``unique_together`` let PostgreSQL store
several balance rows for the same non-batched item at the same location
(NULLs are distinct), after which every ``StockRecord.objects.get(...)`` for
that item and store raised ``MultipleObjectsReturned``.

The pre-check only reads. If existing rows would violate the new constraints
the migration stops and lists them; it never deletes or merges stock records.
Repair them by hand (merge the duplicate balances into one row) and re-run.
"""
from django.db import migrations, models


DUPLICATES_SQL = """
    SELECT item_id, location_id, count(*)
    FROM inventory_stockrecord
    WHERE batch_id IS NULL
    GROUP BY item_id, location_id
    HAVING count(*) > 1
    ORDER BY item_id, location_id
"""

NEGATIVE_SQL = """
    SELECT id, item_id, batch_id, location_id, quantity, in_transit_quantity, allocated_quantity
    FROM inventory_stockrecord
    WHERE quantity < 0 OR in_transit_quantity < 0 OR allocated_quantity < 0
    ORDER BY id
"""


def check_existing_stock_records(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(DUPLICATES_SQL)
        duplicates = cursor.fetchall()
        cursor.execute(NEGATIVE_SQL)
        negatives = cursor.fetchall()

    problems = []
    if duplicates:
        problems.append(
            'Duplicate NULL-batch stock records (item_id, location_id, rows): '
            + ', '.join(str(row) for row in duplicates)
        )
    if negatives:
        problems.append(
            'Negative stock records (id, item_id, batch_id, location_id, quantity, in_transit, allocated): '
            + ', '.join(str(row) for row in negatives)
        )
    if problems:
        raise RuntimeError(
            'inventory.0078 cannot add the StockRecord constraints until these rows are repaired by hand. '
            'No data was changed. ' + ' | '.join(problems)
        )


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0077_backfill_inspection_completed_by'),
    ]

    operations = [
        migrations.RunPython(check_existing_stock_records, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='stockrecord',
            constraint=models.UniqueConstraint(
                fields=('item', 'batch', 'location'),
                name='stockrecord_item_batch_location_uniq',
                nulls_distinct=False,
            ),
        ),
        migrations.AlterUniqueTogether(
            name='stockrecord',
            unique_together=set(),
        ),
        migrations.AddConstraint(
            model_name='stockrecord',
            constraint=models.CheckConstraint(
                condition=models.Q(('quantity__gte', 0), ('in_transit_quantity__gte', 0), ('allocated_quantity__gte', 0)),
                name='stockrecord_quantities_non_negative',
            ),
        ),
    ]
