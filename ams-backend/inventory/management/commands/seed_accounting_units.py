"""Seed the canonical list of accounting / measurement units.

Idempotent: matched on `code`, which is unique on the model, so re-running
adds only what is missing and never renames a unit an admin has edited.

Codes are kept short and conventional because they are what shows in the
item dropdown; the name carries the full wording.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from inventory.models import AccountingUnit

# (code, name) grouped by what they measure.
STANDARD_UNITS = [
    # Discrete counts
    ("EA", "Each"),
    ("PC", "Piece"),
    ("NOS", "Numbers"),
    ("UNIT", "Unit"),
    ("SET", "Set"),
    ("PAIR", "Pair"),
    ("DOZ", "Dozen"),
    ("GROSS", "Gross (144)"),

    # Packaging
    ("BOX", "Box"),
    ("CTN", "Carton"),
    ("PKT", "Packet"),
    ("PACK", "Pack"),
    ("BDL", "Bundle"),
    ("BAG", "Bag"),
    ("ROLL", "Roll"),
    ("REEL", "Reel"),
    ("COIL", "Coil"),
    ("TUBE", "Tube"),
    ("BTL", "Bottle"),
    ("CAN", "Can"),
    ("JAR", "Jar"),
    ("DRUM", "Drum"),
    ("CYL", "Cylinder"),
    ("RM", "Ream"),
    ("PAD", "Pad"),
    ("CARD", "Card"),

    # Weight
    ("MG", "Milligram"),
    ("G", "Gram"),
    ("KG", "Kilogram"),
    ("QTL", "Quintal"),
    ("TON", "Metric Ton"),

    # Volume
    ("ML", "Millilitre"),
    ("L", "Litre"),
    ("GAL", "Gallon"),

    # Length
    ("MM", "Millimetre"),
    ("CM", "Centimetre"),
    ("M", "Metre"),
    ("KM", "Kilometre"),
    ("IN", "Inch"),
    ("FT", "Foot"),
    ("YD", "Yard"),

    # Area and cubic
    ("SQM", "Square Metre"),
    ("SQFT", "Square Foot"),
    ("CUM", "Cubic Metre"),
    ("CUFT", "Cubic Foot"),

    # Time and effort — services, AMCs, rentals
    ("HR", "Hour"),
    ("DAY", "Day"),
    ("MONTH", "Month"),
    ("YEAR", "Year"),

    # Contract and licensing
    ("LS", "Lump Sum"),
    ("JOB", "Job"),
    ("LOT", "Lot"),
    ("LIC", "Licence"),
    ("USER", "User Licence"),
    ("SUB", "Subscription"),

    # Utilities
    ("KWH", "Kilowatt Hour"),
]


class Command(BaseCommand):
    help = "Create the standard accounting / measurement units if they do not already exist."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be created without writing anything.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        existing = set(
            AccountingUnit.objects.filter(
                code__in=[code for code, _ in STANDARD_UNITS]
            ).values_list("code", flat=True)
        )

        to_create = [
            AccountingUnit(code=code, name=name)
            for code, name in STANDARD_UNITS
            if code not in existing
        ]

        for unit in to_create:
            self.stdout.write(f"  + {unit.code:<6} {unit.name}")
        for code, name in STANDARD_UNITS:
            if code in existing:
                self.stdout.write(f"  = {code:<6} {name} (exists)")

        if dry_run:
            self.stdout.write("")
            self.stdout.write(f"would create {len(to_create)}; {len(existing)} already present.")
            return

        with transaction.atomic():
            AccountingUnit.objects.bulk_create(to_create)

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"created {len(to_create)} accounting units; {len(existing)} already present."
        ))
