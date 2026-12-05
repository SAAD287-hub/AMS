from django.db import models
from django.db.models.functions import Lower
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator
from django.core.exceptions import ValidationError
from django.utils import timezone
from decimal import Decimal
import os
import uuid


def inspection_document_upload_to(instance, filename):
    """Store uploads under a random name (audit M-9).

    The original name (often the contract or supplier) stays in ``label``;
    the path on disk no longer reveals it or lets anyone guess it.
    """
    extension = os.path.splitext(filename)[1].lower()
    return f'inspection_docs/{uuid.uuid4().hex}{extension}'

class InspectionStage(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    STOCK_DETAILS = 'STOCK_DETAILS', 'Stock Details (Stage 2)'
    CENTRAL_REGISTER = 'CENTRAL_REGISTER', 'Central Register (Stage 3)'
    FINANCE_REVIEW = 'FINANCE_REVIEW', 'Finance Review (Stage 4)'
    SIGNED_CERTIFICATE = 'SIGNED_CERTIFICATE', 'Signed Certificate (Stage 5)'
    COMPLETED = 'COMPLETED', 'Completed'
    REJECTED = 'REJECTED', 'Rejected'

class InspectionCertificate(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('IN_PROGRESS', 'In Progress'),
        ('COMPLETED', 'Completed'),
        ('CANCELLED', 'Cancelled'),
        ('REJECTED', 'Rejected'),
    ]

    date = models.DateField(default=timezone.now)
    contract_no = models.CharField(max_length=100, unique=True)
    contract_date = models.DateField(null=True, blank=True)
    contractor_name = models.CharField(max_length=255)
    contractor_address = models.TextField(blank=True, null=True)
    indenter = models.CharField(max_length=150)
    indent_no = models.CharField(max_length=100)

    department = models.ForeignKey(
        'Location',
        on_delete=models.PROTECT,
        related_name='inspections',
        limit_choices_to={'is_standalone': True},
    )

    date_of_delivery = models.DateField(null=True, blank=True)
    delivery_type = models.CharField(
        max_length=20,
        choices=[('PART', 'Part'), ('FULL', 'Full')],
        default='FULL'
    )
    remarks = models.TextField(blank=True, null=True)

    inspected_by = models.CharField(max_length=150, blank=True, null=True)
    date_of_inspection = models.DateField(null=True, blank=True)
    consignee_name = models.CharField(max_length=150, blank=True, null=True)
    consignee_designation = models.CharField(max_length=150, blank=True, null=True)

    stage = models.CharField(
        max_length=20,
        choices=InspectionStage.choices,
        default=InspectionStage.DRAFT
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='DRAFT')

    # Audit tracking
    initiated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='initiated_inspections')
    initiated_at = models.DateTimeField(auto_now_add=True)

    stock_filled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='stock_filled_inspections')
    stock_filled_at = models.DateTimeField(null=True, blank=True)

    central_store_filled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='central_filled_inspections')
    central_store_filled_at = models.DateTimeField(null=True, blank=True)
    
    finance_reviewed_at = models.DateTimeField(null=True, blank=True)
    finance_reviewed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='finance_reviewed_inspections')
    finance_check_date = models.DateField(null=True, blank=True)

    revision_requested_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='revision_requested_inspections')
    revision_requested_at = models.DateTimeField(null=True, blank=True)
    revision_requested_reason = models.TextField(blank=True, null=True)
    revision_requested_from_stage = models.CharField(max_length=20, choices=InspectionStage.choices, null=True, blank=True)

    # Stage 5: who closed the inspection. Stage 5 belongs to the department
    # side (initiator / stock-details filler) or an admin; see
    # InspectionCertificate.can_act_signed_certificate.
    completed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='completed_inspections')
    completed_at = models.DateTimeField(null=True, blank=True)

    rejected_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='rejected_inspections')
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, null=True)
    rejection_stage = models.CharField(max_length=20, choices=InspectionStage.choices, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"IC-{self.contract_no} ({self.stage})"

    def signed_certificate_actor_ids(self):
        """The department-side people who own stage 5.

        Whoever initiated the inspection or entered its stock details is the
        one holding the paper certificate that comes back signed. Either
        counts: root-level inspections skip stock details, so requiring both
        would leave them with nobody able to upload.
        """
        return {uid for uid in (self.initiated_by_id, self.stock_filled_by_id) if uid}

    def can_act_signed_certificate(self, user):
        """May `user` upload the signed certificate, complete, or return stage 5?"""
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser or user.groups.filter(name='System Admin').exists():
            return True
        return user.pk in self.signed_certificate_actor_ids()

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['stage'], name='inspection_stage_idx'),
            models.Index(fields=['status'], name='inspection_status_idx'),
            models.Index(fields=['department', 'stage'], name='inspection_dept_stage_idx'),
        ]
        constraints = [
            # Case-insensitive, matching the iexact lookups that use it (audit L-9).
            models.UniqueConstraint(Lower('contract_no'), name='inspection_contract_no_ci_unique'),
        ]
        permissions = [
            ("initiate_inspection", "Can initiate inspection"),
            ("fill_stock_details", "Can fill stock details (Stage 2)"),
            ("fill_central_register", "Can fill central register (Stage 3)"),
            ("review_finance", "Can perform finance review (Stage 4)"),
            ("view_all_inspections", "Can view all inspection certificates university-wide"),
        ]

class InspectionItem(models.Model):
    inspection_certificate = models.ForeignKey(
        InspectionCertificate,
        on_delete=models.CASCADE,
        related_name='items'
    )
    
    # Selected system item (nullable until Stage 3)
    item = models.ForeignKey(
        'Item',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='inspection_items'
    )

    item_description = models.TextField()
    item_specifications = models.TextField(blank=True, null=True)
    
    tendered_quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    accepted_quantity = models.PositiveIntegerField(default=0)
    rejected_quantity = models.PositiveIntegerField(default=0)
    
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    remarks = models.TextField(blank=True, null=True)

    # Stage 2: Stock Register Details
    stock_register = models.ForeignKey(
        'StockRegister',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='inspection_items_source'
    )
    stock_register_no = models.CharField(max_length=100, blank=True, null=True)
    stock_register_page_no = models.CharField(max_length=50, blank=True, null=True)
    stock_entry_date = models.DateField(null=True, blank=True)

    # Stage 3: Central Register Details
    central_register = models.ForeignKey(
        'StockRegister',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='inspection_items_central'
    )
    central_register_no = models.CharField(max_length=100, blank=True, null=True)
    central_register_page_no = models.CharField(max_length=50, blank=True, null=True)

    # Tracking info (set at Stage 3 if item is linked)
    batch_number = models.CharField(max_length=100, blank=True, null=True)
    manufactured_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)

    # Stage 4: Finance capitalization details for fixed assets
    depreciation_asset_class = models.ForeignKey(
        'DepreciationAssetClass',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='inspection_items',
    )
    capitalization_cost = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    capitalization_date = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            # The rules in clean() below, enforced by the database (audit M-22 / D-2).
            models.CheckConstraint(
                condition=models.Q(tendered_quantity__gte=1),
                name='inspectionitem_tendered_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(tendered_quantity__gte=models.F('accepted_quantity') + models.F('rejected_quantity')),
                name='inspectionitem_outcome_within_tendered',
            ),
        ]

    def clean(self):
        if (self.accepted_quantity + self.rejected_quantity) > self.tendered_quantity:
            raise ValidationError("Accepted + Rejected quantity cannot exceed Tendered quantity.")

    def __str__(self):
        return f"{self.item_description[:50]} ({self.inspection_certificate.contract_no})"

class InspectionDocumentType(models.TextChoices):
    SUPPORTING = 'SUPPORTING', 'Supporting document'
    SIGNED_CERTIFICATE = 'SIGNED_CERTIFICATE', 'Signed Inspection Certificate'


class InspectionDocument(models.Model):
    inspection_certificate = models.ForeignKey(
        'InspectionCertificate',
        on_delete=models.CASCADE,
        related_name='documents'
    )
    file = models.FileField(upload_to=inspection_document_upload_to)
    label = models.CharField(max_length=255, blank=True, null=True)
    doc_type = models.CharField(
        max_length=32,
        choices=InspectionDocumentType.choices,
        default=InspectionDocumentType.SUPPORTING,
        help_text=(
            "SIGNED_CERTIFICATE is the certificate that comes back signed after "
            "finance review; an inspection cannot be completed without one."
        ),
    )
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='uploaded_inspection_documents',
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Document for {self.inspection_certificate.contract_no}"
