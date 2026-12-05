from django.db import migrations, models
from django.db.models import Count
from django.db.models.functions import Lower

# Audit L-9: these values were unique only case-sensitively, so "NED/001"
# and "ned/001" could both exist and an ``iexact`` lookup on them raised
# MultipleObjectsReturned. Top-level category names were not unique at all,
# because NULL parents never compare equal.
#
# Creating a unique index fails on existing duplicates. The first operation
# looks for them (read only) and, if it finds any, stops the migration with
# a list. Nothing is changed or deleted; rename the rows by hand and run
# migrate again.

CHECKS = (
    ('iteminstance', ('serial_number',), {'serial_number__isnull': False}),
    ('inspectioncertificate', ('contract_no',), {}),
    ('location', ('name',), {}),
    ('locationtag', ('name',), {}),
    ('vendor', ('name',), {}),
    ('category', ('name', 'parent_category'), {}),
)


def check_existing_rows(apps, schema_editor):
    problems = []
    for model_name, (field, *scope), filters in CHECKS:
        model = apps.get_model('inventory', model_name)
        dupes = (
            model.objects.filter(**filters)
            .annotate(folded=Lower(field))
            .values('folded', *scope)
            .annotate(rows=Count('pk'))
            .filter(rows__gt=1)
            .order_by('folded')[:20]
        )
        for dupe in dupes:
            match = {f'{field}__iexact': dupe['folded'], **{name: dupe[name] for name in scope}}
            ids = list(model.objects.filter(**match).order_by('pk').values_list('pk', flat=True))
            problems.append(f'  inventory.{model_name}.{field} = {dupe["folded"]!r} (case-insensitive); ids {ids}')
    if problems:
        raise RuntimeError(
            'Existing rows differ only by letter case and would break the new unique constraints. '
            'Nothing was changed. Rename these rows, then run migrate again:\n' + '\n'.join(problems)
        )


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0080_history_protect_and_checks'),
    ]

    operations = [
        migrations.RunPython(check_existing_rows, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='category',
            constraint=models.UniqueConstraint(
                Lower('name'), models.F('parent_category'),
                name='category_name_ci_unique_per_parent', nulls_distinct=False,
            ),
        ),
        migrations.AddConstraint(
            model_name='inspectioncertificate',
            constraint=models.UniqueConstraint(Lower('contract_no'), name='inspection_contract_no_ci_unique'),
        ),
        migrations.AddConstraint(
            model_name='iteminstance',
            constraint=models.UniqueConstraint(Lower('serial_number'), name='iteminstance_serial_ci_unique'),
        ),
        migrations.AddConstraint(
            model_name='location',
            constraint=models.UniqueConstraint(Lower('name'), name='location_name_ci_unique'),
        ),
        migrations.AddConstraint(
            model_name='locationtag',
            constraint=models.UniqueConstraint(Lower('name'), name='locationtag_name_ci_unique'),
        ),
        migrations.AddConstraint(
            model_name='vendor',
            constraint=models.UniqueConstraint(Lower('name'), name='vendor_name_ci_unique'),
        ),
    ]
