from django.db import models
from django.db.models.functions import Lower
from .code_generation import save_retrying_generated_code
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from decimal import Decimal
import logging

logger = logging.getLogger(__name__)

class TrackingType(models.TextChoices):
    INDIVIDUAL = 'INDIVIDUAL', 'Individual Tracking (Serial/QR)'
    QUANTITY = 'QUANTITY', 'Quantity Based Tracking'

class CategoryType(models.TextChoices):
    FIXED_ASSET = 'FIXED_ASSET', 'Fixed Asset'
    CONSUMABLE = 'CONSUMABLE', 'Consumable'
    PERISHABLE = 'PERISHABLE', 'Perishable'

class Category(models.Model):
    """
    Refined Category model with inheritance:
    - category_type: Set at parent, can be overridden.
    - tracking_type: Set at subcategory level.
    - default_depreciation_rate: Set at parent, inherited by Fixed Asset subcategories.
    """
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=20, unique=True, blank=True)
    
    parent_category = models.ForeignKey(
        'self', on_delete=models.CASCADE, null=True, blank=True, 
        related_name='subcategories'
    )

    category_type = models.CharField(
        max_length=20, choices=CategoryType.choices, null=True, blank=True,
        help_text="Financial nature. Set at parent level, can be overridden."
    )
    
    tracking_type = models.CharField(
        max_length=20, choices=TrackingType.choices, null=True, blank=True,
        help_text="Operational nature. Assigned at subcategory level."
    )

    default_depreciation_rate = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        help_text="Assigned at parent level for Fixed Assets. Inherited by subcategories."
    )

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'Categories'
        unique_together = [['parent_category', 'name']]
        constraints = [
            # Case-insensitive, and NULL parents compare equal, so two
            # top-level categories cannot share a name either (audit L-9).
            models.UniqueConstraint(
                Lower('name'), models.F('parent_category'),
                nulls_distinct=False, name='category_name_ci_unique_per_parent',
            ),
        ]
        permissions = [
            ('view_categories', 'Can view categories'),
            ('create_categories', 'Can create categories'),
            ('edit_categories', 'Can edit categories'),
            ('delete_categories', 'Can delete categories'),
        ]

    def __str__(self):
        return f"{self.name} ({self.code})"

    def _lineage(self):
        """Yield this category, then each parent, stopping at any repeat.

        The getters below used to recurse through parent_category, so a
        parent cycle meant infinite recursion and a 500 on every category,
        item and depreciation endpoint (audit M-7). The API now refuses
        cycles; this keeps any row written before that readable.
        """
        seen = set()
        current = self
        while current is not None and current.pk not in seen:
            if current.pk is not None:
                seen.add(current.pk)
            yield current
            current = current.parent_category

    def get_category_type(self):
        for category in self._lineage():
            if category.category_type:
                return category.category_type
        return None

    def get_tracking_type(self):
        # User specified tracking is assigned at subcategory level
        return self.tracking_type

    def get_depreciation_rate(self):
        # Only fixed assets have depreciation
        if self.get_category_type() != CategoryType.FIXED_ASSET:
            return Decimal('0.00')
        
        # Use the nearest rate set on this category or an ancestor.
        for category in self._lineage():
            if category.default_depreciation_rate is not None:
                return category.default_depreciation_rate
        return Decimal('0.00')

    def get_rate_at_date(self, target_date):
        """
        Resolves the depreciation rate active at a specific point in time.
        1. Checks local history records.
        2. If none, recurses to parent history.
        """
        # 1. Own history, then each ancestor's.
        lineage = list(self._lineage())
        for category in lineage:
            history = category.rate_history.filter(changed_at__lte=target_date).order_by('-changed_at').first()
            if history:
                return history.rate

        # 2. Fallback to the top ancestor's current rate (or 0), as before.
        return lineage[-1].get_depreciation_rate()

    def is_fixed_asset(self):
        return self.get_category_type() == CategoryType.FIXED_ASSET

    def clean(self):
        super().clean()
        if self.parent_category and self.parent_category.parent_category:
            raise ValidationError("Only 2-level category hierarchy is allowed")

        # Case 1: Top-level Parent
        if not self.parent_category:
            if not self.category_type:
                raise ValidationError("Top-level categories must define a Category Type (Fixed Asset or Consumable)")

        # Case 2: Subcategory
        else:
            # tracking_type is now chosen per-item (Item.tracking_type) at item create time;
            # it is no longer required on the subcategory. A category-level value, if set,
            # still serves as a fallback via Item.get_tracking_type().

            # Compatibility Check: No Fixed Asset under Consumable parent
            if self.category_type == CategoryType.FIXED_ASSET and self.parent_category.get_category_type() == CategoryType.CONSUMABLE:
                raise ValidationError("A Fixed Asset subcategory cannot be created under a Consumable parent category.")

        # Generic depreciation rule
        if self.default_depreciation_rate and not self.is_fixed_asset():
            raise ValidationError("Depreciation rate can only be assigned to Fixed Assets")

    def _next_code(self):
        prefix = "CAT" if not self.parent_category else "SUB"
        last = Category.objects.order_by('-id').first()
        seq = (last.id + 1) if last else 1
        while True:
            candidate = f"{prefix}-{seq:04d}"
            if not Category.objects.filter(code=candidate).exists():
                return candidate
            seq += 1

    def save(self, *args, **kwargs):
        request_user = kwargs.pop('request_user', None)
        audit_notes = kwargs.pop('audit_notes', None)
        
        is_new = self.pk is None
        old_rate = None
        old_name = None
        old_code = None
        
        if not is_new:
            try:
                # Use a fresh query to avoid cached instance issues
                old_instance = Category.objects.get(pk=self.pk)
                old_rate = old_instance.default_depreciation_rate
                old_name = old_instance.name
                old_code = old_instance.code
            except Category.DoesNotExist:
                pass

        if not self.code:
            self.code = self._next_code()

            def regenerate():
                self.code = self._next_code()

            save_retrying_generated_code(lambda: super(Category, self).save(*args, **kwargs), regenerate)
        else:
            super().save(*args, **kwargs)

        # Logic: If rate changed, log it.
        # If new item and rate is set, log it as initial rate.
        rate_changed = is_new or (old_rate != self.default_depreciation_rate)
        
        if rate_changed and self.default_depreciation_rate is not None:
            final_notes = audit_notes
            if not final_notes:
                final_notes = "Initial rate set" if is_new else f"Rate updated from {old_rate} to {self.default_depreciation_rate}"
                
            CategoryRateHistory.objects.create(
                category=self,
                rate=self.default_depreciation_rate,
                changed_by=request_user,
                notes=final_notes
            )

        if not is_new and (old_name != self.name or old_code != self.code):
            self._sync_generated_depreciation_asset_classes(old_name, old_code)

    def _sync_generated_depreciation_asset_classes(self, old_name, old_code):
        from .depreciation_model import DepreciationAssetClass

        old_default_code = f"DEP-{old_code or f'CAT-{self.pk}'}"[:50]
        new_default_code = f"DEP-{self.code or f'CAT-{self.pk}'}"[:50]
        for asset_class in DepreciationAssetClass.objects.filter(category=self):
            update_fields = []
            if old_name is not None and asset_class.name == old_name:
                asset_class.name = self.name
                update_fields.append("name")
            if old_code is not None and asset_class.code == old_default_code:
                asset_class.code = new_default_code
                update_fields.append("code")
            if update_fields:
                update_fields.append("updated_at")
                asset_class.save(update_fields=update_fields)

class CategoryRateHistory(models.Model):
    """
    Audit table to track how depreciation rates changed over time.
    Ensures that if anyone asks 'What was the rate in 2023?', we have the answer.
    """
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='rate_history')
    rate = models.DecimalField(max_digits=5, decimal_places=2)
    changed_at = models.DateTimeField(auto_now_add=True)
    changed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    notes = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['-changed_at']
