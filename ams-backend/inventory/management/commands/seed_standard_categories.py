"""Seed a starter set of asset categories for a university.

Idempotent: matches on name within a parent, so re-running adds only what is
missing and never duplicates or overwrites an edited row.

Deliberately leaves default_depreciation_rate unset. Rates drive the fixed
asset register and depreciation runs, so they are a finance decision for the
institution, not something to guess here; set them per category once the
policy is known.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from inventory.models.category_model import Category, CategoryType

# (parent name, category_type, [subcategory names])
STANDARD_CATEGORIES = [
    ("IT Equipment", CategoryType.FIXED_ASSET, [
        "Desktop Computers",
        "Laptops & Notebooks",
        "Servers & Storage",
        "Printers & Scanners",
        "Networking Equipment",
        "Computer Peripherals",
    ]),
    ("Laboratory Equipment", CategoryType.FIXED_ASSET, [
        "Test & Measurement Instruments",
        "Microscopes & Optical Equipment",
        "Analytical Instruments",
        "Workshop Machinery",
        "Power Supplies & Oscilloscopes",
    ]),
    ("Furniture & Fixtures", CategoryType.FIXED_ASSET, [
        "Desks & Tables",
        "Chairs & Seating",
        "Cabinets & Storage",
        "Laboratory Benches",
        "Shelving & Racks",
    ]),
    ("Electrical & Power", CategoryType.FIXED_ASSET, [
        "Generators",
        "UPS & Inverters",
        "Air Conditioning Units",
        "Lighting Fixtures",
        "Transformers & Switchgear",
    ]),
    ("Audio Visual", CategoryType.FIXED_ASSET, [
        "Projectors & Screens",
        "Sound Systems",
        "Display Panels",
        "Cameras & Recording",
    ]),
    ("Vehicles", CategoryType.FIXED_ASSET, [
        "Buses & Coasters",
        "Cars & Vans",
        "Utility Vehicles",
    ]),
    ("Books & Publications", CategoryType.FIXED_ASSET, [
        "Reference Books",
        "Journals & Periodicals",
        "Digital Subscriptions",
    ]),
    ("Stationery & Office Supplies", CategoryType.CONSUMABLE, [
        "Paper Products",
        "Writing Instruments",
        "Filing & Binding",
        "Toner & Cartridges",
        "Desk Accessories",
    ]),
    ("Laboratory Consumables", CategoryType.CONSUMABLE, [
        "Chemicals & Reagents",
        "Glassware & Plasticware",
        "Safety & Protective Wear",
        "Electronic Components",
    ]),
    ("Electrical Consumables", CategoryType.CONSUMABLE, [
        "Cables & Wiring",
        "Switches & Sockets",
        "Lamps & Tubes",
        "Batteries",
    ]),
    ("Maintenance & Hardware", CategoryType.CONSUMABLE, [
        "Fasteners & Fittings",
        "Paints & Adhesives",
        "Plumbing Supplies",
        "Cleaning Supplies",
    ]),
    ("Medical & First Aid", CategoryType.PERISHABLE, [
        "First Aid Supplies",
        "Medicines",
    ]),
]


class Command(BaseCommand):
    help = "Create a standard set of categories and subcategories if they do not already exist."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be created without writing anything.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        created_parents = created_children = 0
        skipped = 0

        with transaction.atomic():
            for parent_name, parent_type, children in STANDARD_CATEGORIES:
                parent = Category.objects.filter(
                    name__iexact=parent_name, parent_category__isnull=True
                ).first()
                if parent is None:
                    if dry_run:
                        self.stdout.write(f"  + {parent_name}  [{parent_type}]")
                        created_parents += 1
                        # Nothing to hang children off in a dry run; still
                        # report them so the output is a complete plan.
                        for child_name in children:
                            self.stdout.write(f"      + {child_name}")
                            created_children += 1
                        continue
                    parent = Category(name=parent_name, category_type=parent_type)
                    parent.full_clean()
                    parent.save()
                    created_parents += 1
                    self.stdout.write(self.style.SUCCESS(f"  + {parent_name} ({parent.code})"))
                else:
                    skipped += 1
                    self.stdout.write(f"  = {parent_name} (exists)")

                for child_name in children:
                    exists = Category.objects.filter(
                        name__iexact=child_name, parent_category=parent
                    ).exists()
                    if exists:
                        skipped += 1
                        continue
                    if dry_run:
                        self.stdout.write(f"      + {child_name}")
                        created_children += 1
                        continue
                    child = Category(name=child_name, parent_category=parent)
                    child.full_clean()
                    child.save()
                    created_children += 1
                    self.stdout.write(f"      + {child_name} ({child.code})")

            if dry_run:
                transaction.set_rollback(True)

        verb = "would create" if dry_run else "created"
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"{verb} {created_parents} categories and {created_children} subcategories; "
            f"{skipped} already present."
        ))
        if not dry_run:
            self.stdout.write(
                "Depreciation rates are intentionally unset — assign them per "
                "category to match your finance policy."
            )
