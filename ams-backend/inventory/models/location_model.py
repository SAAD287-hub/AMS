# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false
from django.db import models, transaction
from django.db.models.functions import Lower
from .code_generation import save_retrying_generated_code
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
import logging

logger = logging.getLogger(__name__)

TAG_COLOR_PALETTE = [
    '#E0F2FE',
    '#DCFCE7',
    '#FEF3C7',
    '#FCE7F3',
    '#EDE9FE',
    '#ECFCCB',
    '#FFE4E6',
    '#CCFBF1',
]

class LocationType(models.TextChoices):
    UNIVERSITY = 'UNIVERSITY', 'University'
    DEPARTMENT = 'DEPARTMENT', 'Department'
    BUILDING = 'BUILDING', 'Building'
    STORE = 'STORE', 'Store'
    ROOM = 'ROOM', 'Room'
    LAB = 'LAB', 'Lab'
    JUNKYARD = 'JUNKYARD', 'Junkyard'
    OFFICE = 'OFFICE', 'Office'
    AV_HALL = 'AV_HALL', 'AV Hall'
    AUDITORIUM = 'AUDITORIUM', 'Auditorium'
    OTHER = 'OTHER', 'Other'


class LocationTagCategory(models.TextChoices):
    BUILDING = 'BUILDING', 'Building'
    DEAN_FACULTY = 'DEAN_FACULTY', 'Dean Faculty'
    DEPARTMENT_NATURE = 'DEPARTMENT_NATURE', 'Department Nature'
    CAMPUS_ZONE = 'CAMPUS_ZONE', 'Campus Zone'
    USAGE_TYPE = 'USAGE_TYPE', 'Usage Type'
    OTHER = 'OTHER', 'Other'


class LocationTag(models.Model):
    name = models.CharField(max_length=255, unique=True)
    code = models.CharField(max_length=64, unique=True, blank=True)
    category = models.CharField(
        max_length=40,
        choices=LocationTagCategory.choices,
        default=LocationTagCategory.OTHER,
    )
    color = models.CharField(max_length=20, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        constraints = [
            # Case-insensitive, matching the iexact lookups that use it (audit L-9).
            models.UniqueConstraint(Lower('name'), name='locationtag_name_ci_unique'),
        ]
        indexes = [
            models.Index(fields=['code']),
            models.Index(fields=['category']),
            models.Index(fields=['is_active']),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.color:
            self.color = TAG_COLOR_PALETTE[(LocationTag.objects.count()) % len(TAG_COLOR_PALETTE)]
        if not self.code:
            self.code = self.generate_tag_code()

            def regenerate():
                self.code = self.generate_tag_code()

            return save_retrying_generated_code(lambda: super(LocationTag, self).save(*args, **kwargs), regenerate)
        super().save(*args, **kwargs)

    def generate_tag_code(self):
        last_tag = LocationTag.objects.order_by('-id').first()
        next_seq = (last_tag.id + 1) if last_tag else 1
        while True:
            code = f"TAG-{next_seq:04d}"
            if not LocationTag.objects.filter(code=code).exists():
                return code
            next_seq += 1


class Location(models.Model):
    name = models.CharField(max_length=255, unique=True, help_text="Location name must be unique")
    code = models.CharField(max_length=255, unique=True, blank=True, help_text="Auto-generated if not provided")
    parent_location = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='child_locations'
    )
    location_type = models.CharField(
        max_length=20,
        choices=LocationType.choices
    )
    tags = models.ManyToManyField(
        LocationTag,
        blank=True,
        related_name='locations',
        help_text="Reporting/grouping tags. Does not affect hierarchy or permissions.",
    )
    is_store = models.BooleanField(default=False)
    description = models.TextField(null=True, blank=True)
    address = models.TextField(null=True, blank=True)
    in_charge = models.CharField(max_length=150, null=True, blank=True)
    contact_number = models.CharField(max_length=20, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    is_standalone = models.BooleanField(
        default=False,
        help_text="If true, this location can have sub-locations and will get a main store"
    )

    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_locations'
    )

    auto_created_store = models.OneToOneField(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='parent_location_ref'
    )
    is_auto_created = models.BooleanField(default=False)
    is_main_store = models.BooleanField(
        default=False,
        help_text="Indicates if this is the main store for its parent standalone location"
    )

    hierarchy_level = models.PositiveIntegerField(default=0, editable=False)
    hierarchy_path = models.CharField(max_length=765, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        constraints = [
            # Case-insensitive, matching the iexact lookups that use it (audit L-9).
            models.UniqueConstraint(Lower('name'), name='location_name_ci_unique'),
        ]
        permissions = [
            ("view_locations", "Can view locations module"),
            ("create_locations", "Can create locations module records"),
            ("edit_locations", "Can edit locations module records"),
            ("delete_locations", "Can delete locations module records"),
            ("view_reports", "Can view reports module"),
            ("manage_all_locations", "Can access all locations regardless of hierarchy"),
            ("create_standalone_location", "Can create standalone locations"),
            ("create_store_location", "Can create store locations"),
            ("view_global_distribution", "Can view item distribution university-wide"),
            ("view_scoped_distribution", "Can view item distribution within assigned scope"),
        ]
        indexes = [
            models.Index(fields=['code']),
            models.Index(fields=['location_type']),
            models.Index(fields=['is_store']),
            models.Index(fields=['is_active']),
            models.Index(fields=['is_standalone']),
            models.Index(fields=['is_main_store']),
            models.Index(fields=['hierarchy_level']),
            models.Index(fields=['hierarchy_path']),
        ]

    def __str__(self):
        return f'{self.name} ({self.code})'

    @property
    def is_root_location(self):
        return self.parent_location is None

    def clean(self):
        super().clean()
        if self.code:
            existing = Location.objects.filter(code=self.code)
            if self.pk:
                existing = existing.exclude(pk=self.pk)
            if existing.exists():
                raise ValidationError({'code': f"Location code '{self.code}' is already in use"})

        if not self.parent_location:
            # Check if any location exists (to allow the very first root)
            if Location.objects.exists():
                # If we are creating/editing and there is no parent, it's only allowed
                # if the current object IS the root (ID 1)
                root = Location.objects.order_by('id').first()
                if self.pk != root.pk:
                    raise ValidationError({'parent_location': f"All standalone units must have '{root.name}' as their parent."})
            
            if not self.is_standalone:
                raise ValidationError("Only standalone root locations can have no parent.")
        else:
            # If a parent is provided and this is a NEW standalone unit, 
            # it MUST be a child of the root (ID 1)
            if self.is_standalone and not self.pk:
                root = Location.objects.order_by('id').first()
                if self.parent_location.pk != root.pk:
                    raise ValidationError({'parent_location': f"New standalone units must be directly parented by '{root.name}' (ID: {root.pk})."})

        if self.is_store and self.is_standalone:
            raise ValidationError("Store locations cannot be marked as standalone")

        if self.is_main_store and not self.is_store:
            raise ValidationError("Only store locations can be marked as main stores")

        # Strict 3-Level Store Hierarchy Enforcement
        if self.is_store and self.parent_location and self.parent_location.is_store:
            # If our parent is a store, and that parent ALSO has a parent that is a store,
            # then we would be the 4th level in a store-to-store chain.
            # Central(1) -> None
            # Main(2) -> None (parent is unit)
            # Sub(3) -> Main(2) (parent is store, but parent's parent is unit)
            # Sub-Sub(4) -> Sub(3) (parent is store AND parent's parent is store)
            if self.parent_location.parent_location and self.parent_location.parent_location.is_store:
                raise ValidationError("Store hierarchy depth cannot exceed 3 levels (Institutional -> Departmental -> Internal).")

    def save(self, *args, **kwargs):
        # Enforce single-root invariant: at most one location may have no parent
        # (the university root, level 0). Runs on every save path since DRF does
        # not call full_clean().
        if self.parent_location is None:
            root_qs = Location.objects.filter(parent_location__isnull=True)
            if self.pk:
                root_qs = root_qs.exclude(pk=self.pk)
            if root_qs.exists():
                existing_root = root_qs.first()
                raise ValidationError({
                    'parent_location': (
                        f"A root location already exists ('{existing_root.name}'). "
                        "Only one level-0 location is permitted; every other location must have a parent."
                    ),
                })

        code_generated = not self.code
        if code_generated:
            self.code = self.generate_location_code()

        old_path = None
        if self.pk:
            old_path = Location.objects.filter(pk=self.pk).values_list('hierarchy_path', flat=True).first()

        if self.parent_location:
            self.hierarchy_level = self.parent_location.hierarchy_level + 1
            self.hierarchy_path = f"{self.parent_location.hierarchy_path}/{self.code}"
        else:
            self.hierarchy_level = 0
            self.hierarchy_path = self.code

        update_fields = kwargs.get('update_fields')
        path_saved = update_fields is None or 'hierarchy_path' in update_fields
        if code_generated and self.pk is None:
            def regenerate():
                self.code = self.generate_location_code()
                self.hierarchy_path = (
                    f"{self.parent_location.hierarchy_path}/{self.code}" if self.parent_location else self.code
                )

            return save_retrying_generated_code(lambda: super(Location, self).save(*args, **kwargs), regenerate)
        with transaction.atomic():
            super().save(*args, **kwargs)
            if path_saved and old_path is not None and old_path != self.hierarchy_path:
                self._rebuild_descendant_paths()

    def _rebuild_descendant_paths(self):
        """Carry a moved/renamed location's path down to its sub-locations.

        Scope checks match on hierarchy_path, so without this a moved subtree
        kept its old department's path and stayed in that department's scope
        (audit M-1). Walks parent links, not the old path prefix, and writes
        with update() so no save() side effects run per row.
        """
        frontier = [(self.pk, self.hierarchy_path, self.hierarchy_level)]
        seen = {self.pk}
        while frontier:
            parent_id, parent_path, parent_level = frontier.pop()
            for child_id, code in Location.objects.filter(parent_location_id=parent_id).values_list('pk', 'code'):
                if child_id in seen:
                    continue
                seen.add(child_id)
                path = f"{parent_path}/{code}"
                Location.objects.filter(pk=child_id).update(hierarchy_path=path, hierarchy_level=parent_level + 1)
                frontier.append((child_id, path, parent_level + 1))

    def generate_location_code(self):
        type_prefix = {
            'UNIVERSITY': 'UNI', 'DEPARTMENT': 'DEPT', 'BUILDING': 'BLDG',
            'STORE': 'STR', 'ROOM': 'ROOM', 'LAB': 'LAB', 'JUNKYARD': 'JUNK',
            'OFFICE': 'OFFC', 'AV_HALL': 'AVHL', 'AUDITORIUM': 'AUDI',
            'OTHER': 'OTHR',
        }.get(self.location_type, 'LOC')

        # Per-type sequence: find the highest existing suffix for this prefix
        # and start just above it. Falls back to 1 for a fresh prefix.
        import re
        existing_codes = Location.objects.filter(code__startswith=f"{type_prefix}-").values_list('code', flat=True)
        max_seq = 0
        for code in existing_codes:
            match = re.match(rf"^{re.escape(type_prefix)}-(\d+)$", code)
            if match:
                max_seq = max(max_seq, int(match.group(1)))
        next_seq = max_seq + 1

        while True:
            code = f"{type_prefix}-{next_seq:04d}"
            if not Location.objects.filter(code=code).exists():
                return code
            next_seq += 1

    def get_parent_standalone(self):
        if self.is_standalone: return self
        if not self.parent_location: return None
        current = self.parent_location
        while current:
            if current.is_standalone: return current
            current = current.parent_location
        return None

    def get_main_store(self):
        if self.is_store and self.is_main_store: return self
        if self.is_standalone:
            if self.auto_created_store:
                return self.auto_created_store
            return self.child_locations.filter(
                is_store=True,
                is_main_store=True,
                is_active=True,
            ).first()
        parent_standalone = self.get_parent_standalone()
        return parent_standalone.get_main_store() if parent_standalone else None

    def get_containing_main_store(self):
        if self.is_store and self.is_main_store:
            return self

        current = self.parent_location
        while current:
            if current.is_store and current.is_main_store:
                return current
            if current.is_standalone:
                return current.get_main_store()
            current = current.parent_location

        parent_standalone = self.get_parent_standalone()
        return parent_standalone.get_main_store() if parent_standalone else None

    def is_descendant_of(self, location):
        return self.hierarchy_path.startswith(f"{location.hierarchy_path}/")

    def get_descendants(self, include_self=False):
        if include_self:
            return Location.objects.filter(hierarchy_path__startswith=self.hierarchy_path, is_active=True)
        return Location.objects.filter(hierarchy_path__startswith=f"{self.hierarchy_path}/", is_active=True)

