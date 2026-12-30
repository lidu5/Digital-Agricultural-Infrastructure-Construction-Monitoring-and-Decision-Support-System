"""
contracts/models.py

Contract and everything that belongs to a contract over its life
(variation orders, extensions of time, payment certificates, claims).
References projects (Contract.project) and accounts (contractor/
consultant orgs).
"""

import re
import uuid
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MinValueValidator
from django.db import models

from projects.models import Project
from accounts.models import Organization, OrganizationType, User
from contracts.services.boq_weights import recompute_weights
from contracts.services.money import money


# Allowed file types for uploaded claim letters
letter_validator = FileExtensionValidator(allowed_extensions=['pdf', 'jpg', 'jpeg', 'png'])


class ContractStatus(models.TextChoices):
    ACTIVE = 'active', 'Active'
    SUSPENDED = 'suspended', 'Suspended'
    COMPLETED = 'completed', 'Completed'
    TERMINATED = 'terminated', 'Terminated'


class Contract(models.Model):
    contract_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='contracts')
    contract_number = models.CharField(max_length=50, unique=True)

    contractor_org = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name='contracts_as_contractor',
        limit_choices_to={'org_type': OrganizationType.CONTRACTOR}
    )
    consultant_org = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name='contracts_as_consultant',
        null=True, blank=True,
        limit_choices_to={'org_type': OrganizationType.CONSULTANT}
    )

    contract_amount = models.DecimalField(max_digits=16, decimal_places=2)
    revised_contract_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)

    contract_quantity = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    quantity_unit = models.CharField(max_length=30, blank=True)

    contract_signing_date = models.DateField(null=True, blank=True)
    commencement_date = models.DateField(null=True, blank=True)
    original_completion_date = models.DateField(null=True, blank=True)
    revised_completion_date = models.DateField(null=True, blank=True)
    contract_duration_months = models.PositiveIntegerField(null=True, blank=True)

    performance_security_amount = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    performance_security_expiry = models.DateField(null=True, blank=True)

    retention_rate = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        help_text='Retention percentage (e.g., 5.00 means 5%).'
    )
    advance_payment_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    advance_payment_recovery_rate = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        help_text='Advance payment recovery percentage per IPC (e.g., 20.00 means 20%).'
    )

    current_status = models.CharField(max_length=20, choices=ContractStatus.choices, default=ContractStatus.ACTIVE)

    boq_locked_at = models.DateTimeField(
        null=True, blank=True,
        help_text='Set when the imported BOQ is confirmed; the BOQ is then locked.'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['current_status'])]

    def __str__(self):
        return self.contract_number

    @property
    def advance_payment_recovered(self):
        # only approved IPCs count as recovered — pending ones aren't committed yet
        if 'ipcs' in getattr(self, '_prefetched_objects_cache', {}):
            return sum(
                (ipc.advance_deduction or Decimal('0')) for ipc in self.ipcs.all()
                if ipc.approved_date is not None
            ) or Decimal('0')
        result = self.ipcs.filter(approved_date__isnull=False).aggregate(
            total=models.Sum('advance_deduction'))['total']
        return result or Decimal('0')

    def approved_vo_total(self, exclude_vo=None):
        cache = getattr(self, '_prefetched_objects_cache', {})
        if 'variation_orders' in cache:
            return sum(
                vo.value for vo in self.variation_orders.all()
                if vo.approved_date is not None and vo.pk != exclude_vo
            ) or Decimal('0')
        qs = self.variation_orders.filter(approved_date__isnull=False)
        if exclude_vo is not None:
            qs = qs.exclude(pk=exclude_vo)
        return qs.aggregate(total=models.Sum('value'))['total'] or Decimal('0')

    def current_value(self):
        return (self.contract_amount or Decimal('0')) + self.approved_vo_total()

    def certified_total(self, exclude_ipc=None):
        # approved IPCs only — a pending certificate hasn't been committed to
        cache = getattr(self, '_prefetched_objects_cache', {})
        if 'ipcs' in cache and exclude_ipc is None:
            return sum(
                (ipc.certified_amount or Decimal('0')) for ipc in self.ipcs.all()
                if ipc.approved_date is not None
            ) or Decimal('0')
        qs = self.ipcs.filter(approved_date__isnull=False)
        if exclude_ipc is not None:
            qs = qs.exclude(pk=exclude_ipc)
        return qs.aggregate(total=models.Sum('certified_amount'))['total'] or Decimal('0')

    def progress_snapshot(self, record_date=None):
        """
        Roll up measured contract data (BOQ quantities, certified IPCs,
        contract dates) into project-level progress figures.

        Used by the monitoring ProgressRecord roll-up so the reported
        record reflects measured contract detail rather than a loose
        manual estimate.
        """
        from .services.boq_progress import physical_progress
        physical_pct = physical_progress(self, as_of=record_date)['physical_pct']

        completion = self.revised_completion_date or self.original_completion_date
        total_days = None
        if self.commencement_date and completion:
            total_days = max((completion - self.commencement_date).days, 0)
        elif self.contract_duration_months:
            total_days = round(self.contract_duration_months * 30.44)

        elapsed = None
        if self.commencement_date and record_date:
            elapsed = max((record_date - self.commencement_date).days, 0)

        return {
            'physical_pct': physical_pct,
            'certified_amount': self.certified_total(),
            'contract_amount': self.current_value(),
            'elapsed_duration_days': elapsed,
            'total_duration_days': total_days,
        }


class VariationOrder(models.Model):
    vo_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name='variation_orders')
    vo_number = models.CharField(max_length=20)  # VO1, VO2, ...
    value = models.DecimalField(max_digits=16, decimal_places=2)
    requested_date = models.DateField(null=True, blank=True)
    approved_date = models.DateField(null=True, blank=True)
    description = models.TextField(blank=True)
    letter = models.FileField(
        upload_to='variation_orders/letters/', null=True, blank=True, validators=[letter_validator]
    )

    class Meta:
        unique_together = ('contract', 'vo_number')

    def __str__(self):
        return f"{self.contract.contract_number} — {self.vo_number}"


class ExtensionOfTime(models.Model):
    eot_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name='extensions_of_time')
    eot_number = models.CharField(max_length=20)  # EoT1, EoT2, ...
    approved_days = models.PositiveIntegerField()
    requested_date = models.DateField(null=True, blank=True)
    approved_date = models.DateField(null=True, blank=True)
    reason = models.TextField(blank=True)
    letter = models.FileField(
        upload_to='extensions_of_time/letters/', null=True, blank=True, validators=[letter_validator]
    )

    class Meta:
        unique_together = ('contract', 'eot_number')

    def __str__(self):
        return f"{self.contract.contract_number} — {self.eot_number}"


class BOQStatus(models.TextChoices):
    PENDING = 'pending', 'BOQ pending'
    COMPLETE = 'complete', 'BOQ complete'
    MISMATCH = 'mismatch', 'BOQ does not match'


def ipc_number_to_sequence(ipc_number):
    """First number in an IPC number ('IPC10' -> 10), or None if it has none."""
    match = re.search(r'\d+', ipc_number or '')
    return int(match.group()) if match else None


class IPC(models.Model):
    """
    Interim Payment Certificate — one row per certificate/event, not a running total.
    certified_amount is this IPC's own gross value of work (no VAT, before advance
    recovery and retention); the cumulative amount is always calculated.
    """
    ipc_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name='ipcs')
    ipc_number = models.CharField(max_length=20)
    sequence = models.PositiveIntegerField(
        default=0,
        help_text='Numeric order of the IPC within the contract (text order puts IPC10 before IPC2).'
    )
    ipc_date = models.DateField(null=True, blank=True)
    certified_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    paid_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    retention_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    advance_deduction = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    boq_status = models.CharField(
        max_length=10, choices=BOQStatus.choices, default=BOQStatus.PENDING,
        help_text='Whether the per-line BOQ breakdown has been filled and matches certified_amount.'
    )
    boq_difference = models.DecimalField(
        max_digits=16, decimal_places=2, null=True, blank=True,
        help_text='BOQ lines total minus certified_amount (positive = BOQ is higher).'
    )
    approved_date = models.DateField(
        null=True, blank=True,
        help_text='Set when a manager approves the certificate. Until then the IPC is pending and does not count toward financial progress.'
    )
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='approved_ipcs'
    )
    rejection_reason = models.TextField(
        blank=True,
        help_text='Set when a manager sends a pending IPC back; cleared on resubmission or approval.'
    )
    rejected_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='rejected_ipcs'
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('contract', 'ipc_number')
        ordering = ['contract', 'sequence', 'created_at']

    def __str__(self):
        return f"{self.contract.contract_number} — {self.ipc_number}"

    def save(self, *args, **kwargs):
        if not self.sequence:
            number = ipc_number_to_sequence(self.ipc_number)
            if number is None:
                last = IPC.objects.filter(contract_id=self.contract_id).aggregate(m=models.Max('sequence'))['m']
                number = (last or 0) + 1
            self.sequence = number
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = list(update_fields) + ['sequence']
        super().save(*args, **kwargs)
        # certified_amount (or a create with lines already present) changes the verdict
        from .services.ipc_breakdown import refresh_boq_status
        refresh_boq_status(self)


class ClaimStatus(models.TextChoices):
    OPEN = 'open', 'Open'
    UNDER_REVIEW = 'under_review', 'Under review'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Rejected'


class Claim(models.Model):
    claim_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name='claims')
    requested_date = models.DateField(null=True, blank=True)  # renamed from claim_date
    approved_date = models.DateField(null=True, blank=True)
    claim_amount = models.DecimalField(max_digits=16, decimal_places=2)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=ClaimStatus.choices, default=ClaimStatus.OPEN)

    request_letter = models.FileField(
        upload_to='claims/request_letters/', null=True, blank=True, validators=[letter_validator]
    )
    approval_letter = models.FileField(
        upload_to='claims/approval_letters/', null=True, blank=True, validators=[letter_validator]
    )

    def __str__(self):
        return f"{self.contract.contract_number} — claim {self.claim_id}"


# ============================================================================
# BILL OF QUANTITIES
# ============================================================================

class BOQSection(models.Model):
    """
    A grouping of BOQ items within a contract.  Sections may be nested by
    pointing parent_section at another section on the same contract.
    """
    section_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name='boq_sections')
    parent_section = models.ForeignKey(
        'self', on_delete=models.CASCADE, null=True, blank=True,
        related_name='child_sections'
    )
    code = models.CharField(max_length=30)
    title = models.CharField(max_length=255)
    sort_order = models.PositiveIntegerField(
        default=0, help_text='Position in the BOQ (text order puts 1.1.10 before 1.1.2).'
    )

    class Meta:
        unique_together = ('contract', 'code')
        ordering = ['sort_order', 'code']

    def __str__(self):
        return f"{self.contract.contract_number} — {self.code}: {self.title}"

    def save(self, *args, **kwargs):
        if not self.sort_order:
            last = BOQSection.objects.filter(contract_id=self.contract_id).aggregate(m=models.Max('sort_order'))['m']
            self.sort_order = (last or 0) + 1
        super().save(*args, **kwargs)


class BOQItem(models.Model):
    """
    One line in the Bill of Quantities.  total_price_etb is always
    quantity × unit_rate (calculated on save, rounded half-up to 2 decimals).
    weight_pct is computed by the system (line amount / total of all lines on
    the contract, 4 decimals, adjusted so all items sum to exactly 100) and is
    recomputed whenever a line is saved or deleted.
    """
    item_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    section = models.ForeignKey(BOQSection, on_delete=models.CASCADE, related_name='items')
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name='boq_items')
    item_no = models.CharField(max_length=30)
    description = models.TextField()
    unit = models.CharField(max_length=30)
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    unit_rate_etb = models.DecimalField(max_digits=16, decimal_places=2)
    total_price_etb = models.DecimalField(
        max_digits=18, decimal_places=2,
        help_text='Calculated: quantity × unit_rate, rounded half-up to 2 decimals.'
    )
    weight_pct = models.DecimalField(
        max_digits=7, decimal_places=4, default=Decimal('0'),
        help_text='Calculated: this item\'s weight as a percentage of the whole contract (all items sum to 100).'
    )
    sort_order = models.PositiveIntegerField(
        default=0, help_text='Position in the BOQ (text order puts 1.1.10 before 1.1.2).'
    )

    class Meta:
        unique_together = ('contract', 'item_no')
        ordering = ['sort_order', 'item_no']

    def __str__(self):
        return f"{self.contract.contract_number} — {self.item_no}"

    def save(self, *args, **kwargs):
        if not self.sort_order:
            last = BOQItem.objects.filter(contract_id=self.contract_id).aggregate(m=models.Max('sort_order'))['m']
            self.sort_order = (last or 0) + 1
        self.total_price_etb = money(Decimal(str(self.quantity)) * Decimal(str(self.unit_rate_etb)))
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and {'quantity', 'unit_rate_etb'} & set(update_fields):
            kwargs['update_fields'] = list(set(update_fields) | {'total_price_etb'})
        super().save(*args, **kwargs)
        if update_fields is None or 'total_price_etb' in kwargs.get('update_fields', ()):
            recompute_weights(self.contract_id)
            self.weight_pct = type(self).objects.filter(pk=self.pk).values_list('weight_pct', flat=True).get()

    def delete(self, *args, **kwargs):
        contract_id = self.contract_id
        result = super().delete(*args, **kwargs)
        recompute_weights(contract_id)
        return result

    @property
    def cumulative_qty_completed(self):
        latest = self.physical_progress.order_by('-record_date').first()
        return latest.actual_qty_completed if latest else Decimal('0')

    @property
    def qty_completion_pct(self):
        if not self.quantity:
            return Decimal('0')
        return round(self.cumulative_qty_completed / self.quantity * 100, 4)

    @property
    def physical_progress_pct(self):
        completion = min(self.qty_completion_pct, Decimal('100'))
        return round(completion * self.weight_pct / 100, 4)

    @property
    def cumulative_certified_etb(self):
        """Certified IPC-line amounts on RECONCILED IPCs only (boq_status = complete)."""
        result = self.ipc_line_items.filter(
            ipc__boq_status=BOQStatus.COMPLETE
        ).aggregate(total=models.Sum('certified_amount_etb'))['total']
        return result or Decimal('0')

    @property
    def unreconciled_certified_etb(self):
        """Certified IPC-line amounts on IPCs that are pending or mismatched."""
        result = self.ipc_line_items.exclude(
            ipc__boq_status=BOQStatus.COMPLETE
        ).aggregate(total=models.Sum('certified_amount_etb'))['total']
        return result or Decimal('0')

    @property
    def financial_progress_pct(self):
        if not self.total_price_etb:
            return Decimal('0')
        return round(self.cumulative_certified_etb / self.total_price_etb * 100, 4)


class PhysicalProgress(models.Model):
    """
    One reading per BOQ item per calendar date.  The latest record for each
    item is treated as the current progress value; earlier records form the
    history.
    """
    progress_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    boq_item = models.ForeignKey(BOQItem, on_delete=models.CASCADE, related_name='physical_progress')
    record_date = models.DateField()
    actual_qty_completed = models.DecimalField(
        max_digits=14, decimal_places=4, validators=[MinValueValidator(Decimal('0'))],
        help_text='Cumulative quantity completed to this date (never lower than an earlier record).'
    )
    exceeds_contract_qty = models.BooleanField(
        default=False,
        help_text='Set when the cumulative quantity is above the BOQ quantity; progress is capped at 100% and the line needs review.'
    )
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='physical_progress_records'
    )
    approved_date = models.DateField(
        null=True, blank=True,
        help_text='Set when a manager approves the reading. Until then it is pending and does not count toward physical progress.'
    )
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='approved_physical_progress'
    )
    rejection_reason = models.TextField(
        blank=True,
        help_text='Set when a manager sends a pending reading back; cleared on resubmission or approval.'
    )
    rejected_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='rejected_physical_progress'
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('boq_item', 'record_date')
        ordering = ['-record_date']

    def __str__(self):
        return f"{self.boq_item} — {self.record_date}"

    def cumulative_error(self):
        """Message if this cumulative quantity is lower than an earlier record or higher than a later one."""
        qty = self.actual_qty_completed
        if qty is None or self.record_date is None:
            return None
        others = PhysicalProgress.objects.filter(boq_item_id=self.boq_item_id).exclude(pk=self.pk)
        previous = others.filter(record_date__lt=self.record_date).order_by('-record_date').first()
        following = others.filter(record_date__gt=self.record_date).order_by('record_date').first()
        if previous and qty < previous.actual_qty_completed:
            return (
                f'Cumulative quantity ({qty}) cannot be lower than the {previous.actual_qty_completed} '
                f'already recorded on {previous.record_date}.'
            )
        if following and qty > following.actual_qty_completed:
            return (
                f'Cumulative quantity ({qty}) cannot be higher than the {following.actual_qty_completed} '
                f'recorded later on {following.record_date}.'
            )
        return None

    def clean(self):
        error = self.cumulative_error()
        if error:
            raise ValidationError({'actual_qty_completed': error})

    def save(self, *args, **kwargs):
        self.clean()
        self.exceeds_contract_qty = bool(
            self.boq_item.quantity and self.actual_qty_completed > self.boq_item.quantity
        )
        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            kwargs['update_fields'] = list(set(update_fields) | {'exceeds_contract_qty'})
        super().save(*args, **kwargs)

    @property
    def qty_completion_pct(self):
        qty = self.boq_item.quantity
        if not qty:
            return Decimal('0')
        return round(self.actual_qty_completed / qty * 100, 4)

    @property
    def physical_progress_pct(self):
        completion = min(self.qty_completion_pct, Decimal('100'))
        return round(completion * self.boq_item.weight_pct / 100, 4)


class IPCLineItem(models.Model):
    """
    One entry per BOQ item per IPC: the quantity done in that IPC period.
    certified_amount_etb is calculated (quantity_this_period × unit rate).
    Rows created before this change have no quantity and keep their old typed
    amount; their IPC stays 'BOQ pending' until the breakdown is filled in.
    Cumulative financial progress = Σ certified_amount_etb / total_price_etb × 100.
    """
    line_item_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    boq_item = models.ForeignKey(BOQItem, on_delete=models.CASCADE, related_name='ipc_line_items')
    ipc = models.ForeignKey(IPC, on_delete=models.CASCADE, related_name='line_items')
    quantity_this_period = models.DecimalField(
        max_digits=14, decimal_places=4, null=True, blank=True,
        validators=[MinValueValidator(Decimal('0'))],
        help_text='Quantity done in this IPC period. Empty on legacy rows.'
    )
    certified_amount_etb = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='ipc_line_items_recorded'
    )
    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('boq_item', 'ipc')
        ordering = ['ipc__sequence']

    def __str__(self):
        return f"{self.boq_item} — IPC {self.ipc.ipc_number}"

    def save(self, *args, **kwargs):
        if self.quantity_this_period is not None:
            self.certified_amount_etb = money(
                Decimal(str(self.quantity_this_period)) * Decimal(str(self.boq_item.unit_rate_etb))
            )
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = list(set(update_fields) | {'certified_amount_etb'})
        super().save(*args, **kwargs)

    @property
    def financial_progress_pct(self):
        price = self.boq_item.total_price_etb
        if not price:
            return Decimal('0')
        return round(self.certified_amount_etb / price * 100, 4)


class BOQImportLog(models.Model):
    """One row per confirmed BOQ import (file name, user, date, total)."""
    log_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name='boq_import_logs')
    file_name = models.CharField(max_length=255)
    imported_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='boq_imports'
    )
    imported_at = models.DateTimeField(auto_now_add=True)
    boq_total = models.DecimalField(max_digits=18, decimal_places=2)
    section_count = models.PositiveIntegerField(default=0)
    item_count = models.PositiveIntegerField(default=0)
    replaced_existing = models.BooleanField(default=False)

    class Meta:
        ordering = ['-imported_at']

    def __str__(self):
        return f"{self.contract.contract_number} — {self.file_name} ({self.imported_at:%Y-%m-%d})"


class IPCBreakdownRevision(models.Model):
    """
    History of changes to a filled IPC BOQ breakdown. A reason is required
    when an admin edits the breakdown of an IPC that already has a payment.
    """
    revision_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ipc = models.ForeignKey(IPC, on_delete=models.CASCADE, related_name='breakdown_revisions')
    edited_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name='ipc_breakdown_revisions'
    )
    edited_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField(blank=True)
    total_before = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    total_after = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        ordering = ['-edited_at']

    def __str__(self):
        return f"{self.ipc} — edited {self.edited_at:%Y-%m-%d}"
