"""Grant `view_all_inspections` to roles that hold a central inspection stage.

A role holding `fill_central_register` or `review_finance` acts on behalf of a
central office -- one Central Store, one Finance office -- for every
department. Scoped to its own department it sees only the inspections that
office itself raised, so its actual work queue renders empty: a Finance Head
could not see, let alone review, the inspection waiting on them.

`resolve_selections_to_codenames` now adds this permission whenever an admin
picks one of those stages. This backfills the roles created before that.
"""
from django.db import migrations


CENTRAL_STAGE_CODENAMES = ("fill_central_register", "review_finance")
TARGET_CODENAME = "view_all_inspections"


def grant_university_wide_visibility(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    db = schema_editor.connection.alias

    try:
        target = Permission.objects.using(db).get(
            codename=TARGET_CODENAME,
            content_type__app_label="inventory",
        )
    except Permission.DoesNotExist:
        # Inventory's custom permissions have not been created yet (fresh
        # database, migrations running ahead of the post_migrate hook). The
        # service grants it for every role created from here on, so there is
        # nothing to backfill.
        return

    groups = (
        Group.objects.using(db)
        .filter(
            permissions__codename__in=CENTRAL_STAGE_CODENAMES,
            permissions__content_type__app_label="inventory",
        )
        .distinct()
    )

    for group in groups:
        group.permissions.add(target)


def revoke(apps, schema_editor):
    # No-op: the permission may also have been granted deliberately by an
    # admin, and this migration cannot tell the two apart.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("user_management", "0011_backfill_employee_ids"),
        ("inventory", "0074_backfill_central_store_registers"),
    ]

    operations = [
        migrations.RunPython(grant_university_wide_visibility, revoke),
    ]
