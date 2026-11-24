"""
projects/models.py

The core project record and everything that belongs directly to a
project (crops planted, milestone progress). References geography for
location/classification, and accounts is referenced *from* other apps
(contracts, monitoring) back to Project — not the other way around, so
there's no circular import.
"""

import uuid
from decimal import Decimal
from django.contrib.gis.db import models as gis_models
from django.db import models
from django.utils import timezone

from .geo import (
    INPUT_MODE_CHOICES, DATUM_CHOICES, POSITION_METHOD_CHOICES,
    HEMISPHERE_CHOICES, DATUM_WGS84,
)
from geography.models import (
    Region, Zone, Woreda, Kebele,
    ProjectType, WaterSource, IrrigationTechnology, IrrigationSystem,
    ProjectCategory, FinancingSource, Crop,
)


class Program(models.Model):
    """
    A program groups one or more projects under a common funding umbrella
    or implementation initiative (e.g. "NRCP Phase II").
    """
    name = models.CharField(max_length=255, unique=True)
    code = models.CharField(max_length=30, unique=True, help_text='Short unique identifier, e.g. NRCP-02')
    description = models.TextField(blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class StatusFlag(models.TextChoices):
    ON_TRACK = 'on_track', 'On track'
    DELAYED = 'delayed', 'Delayed'
    CRITICAL = 'critical', 'Critical'
    COMPLETED = 'completed', 'Completed'


class PriorityLevel(models.TextChoices):
    NORMAL = 'normal', 'Normal'
    HIGH = 'high', 'High'
    CRITICAL = 'critical', 'Critical'


class Project(models.Model):
    project_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project_code = models.CharField(max_length=30, unique=True)
    project_name = models.CharField(max_length=255)

    # Location — denormalized FKs at every level (not just kebele) so
    # queries can filter by any level without joining all the way down.
    region = models.ForeignKey(Region, on_delete=models.PROTECT, related_name='projects')
    zone = models.ForeignKey(Zone, on_delete=models.PROTECT, related_name='projects')
    woreda = models.ForeignKey(Woreda, on_delete=models.PROTECT, related_name='projects')
    kebele = models.ForeignKey(Kebele, on_delete=models.SET_NULL, null=True, blank=True, related_name='projects')

    # Canonical location — always WGS84 (EPSG:4326).
    gps_location = gis_models.PointField(geography=True, null=True, blank=True)

    # Original location input, kept for audit. UTM values are converted
    # to gps_location on save; decimal/map input leaves the UTM fields
    # null unless the client sends the auto-detected values too.
    input_mode = models.CharField(max_length=10, choices=INPUT_MODE_CHOICES, blank=True)
    utm_zone = models.PositiveSmallIntegerField(null=True, blank=True)
    utm_hemisphere = models.CharField(max_length=1, choices=HEMISPHERE_CHOICES, blank=True)
    utm_easting = models.FloatField(null=True, blank=True)
    utm_northing = models.FloatField(null=True, blank=True)
    datum = models.CharField(max_length=10, choices=DATUM_CHOICES, default=DATUM_WGS84, blank=True)
    source_epsg = models.PositiveIntegerField(
        null=True, blank=True,
        help_text='EPSG of the CRS the coordinates were entered in',
    )
    elevation = models.FloatField(null=True, blank=True, help_text='metres')
    position_method = models.CharField(max_length=15, choices=POSITION_METHOD_CHOICES, blank=True)

    basin = models.CharField(max_length=100, blank=True)
    sub_basin = models.CharField(max_length=100, blank=True)

    project_type = models.ForeignKey(ProjectType, on_delete=models.PROTECT, related_name='projects')
    water_source = models.ForeignKey(WaterSource, on_delete=models.PROTECT, related_name='projects')
    irrigation_technology = models.ForeignKey(IrrigationTechnology, on_delete=models.PROTECT, related_name='projects')
    irrigation_system = models.ForeignKey(IrrigationSystem, on_delete=models.PROTECT, related_name='projects')
    category = models.ForeignKey(ProjectCategory, on_delete=models.PROTECT, related_name='projects')
    financing_source = models.ForeignKey(FinancingSource, on_delete=models.PROTECT, related_name='projects')
    program = models.ForeignKey(
        'Program', on_delete=models.SET_NULL, null=True, blank=True, related_name='projects'
    )

    crops = models.ManyToManyField(Crop, through='ProjectCrop', related_name='projects')

    designed_irrigable_area_ha = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    target_beneficiaries_thh = models.PositiveIntegerField(null=True, blank=True)
    target_beneficiaries_male = models.PositiveIntegerField(null=True, blank=True)
    target_beneficiaries_female = models.PositiveIntegerField(null=True, blank=True)

    # Denormalized rollups — refreshed from progress_records (monitoring
    # app); fast for list/map views instead of recomputing on every request.
    physical_status_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    financial_status_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    overall_status_flag = models.CharField(max_length=20, choices=StatusFlag.choices, default=StatusFlag.ON_TRACK)
    priority_level = models.CharField(max_length=20, choices=PriorityLevel.choices, default=PriorityLevel.NORMAL)

    # Technical support workflow — the structured "why" lives in
    # monitoring.Issue (responsible_org, cause, deadline, etc.); this
    # flag is just the trigger/visibility switch, kept in sync by
    # Issue.save() in the monitoring app.
    technical_support_required = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['region']),
            models.Index(fields=['overall_status_flag']),
        ]

    def __str__(self):
        return f"{self.project_code} — {self.project_name}"

    def measured_progress(self, as_of=None):
        """
        Live progress rolled up from this project's contracts — the
        measured truth (BOQ quantities + certified IPCs) rather than the
        denormalized status columns or manually reported records.

        Physical % is weighted by contract current value so a bigger
        contract counts more; financial % is total certified / total
        contract_amount (ex-VAT, variations excluded), capped at 100
        and flagged when exceeded. Returns Decimal-or-None per key so
        callers can fall back to reported ProgressRecord data.
        """
        from contracts.services.boq_progress import physical_progress

        total_value = Decimal('0')
        total_amount = Decimal('0')
        total_certified = Decimal('0')
        total_variations = Decimal('0')
        weighted_phys = Decimal('0')
        has_measured_phys = False
        starts, ends = [], []

        for c in self.contracts.all():
            end = c.revised_completion_date or c.original_completion_date
            if c.commencement_date and end:
                starts.append(c.commencement_date)
                ends.append(end)
            value = c.current_value() or Decimal('0')
            total_value += value
            total_amount += c.contract_amount or Decimal('0')
            total_certified += c.certified_total() or Decimal('0')
            total_variations += c.approved_vo_total()
            phys = physical_progress(c, as_of=as_of)['physical_pct']
            if phys is not None:
                has_measured_phys = True
                weighted_phys += phys * value

        time_pct = None
        if starts:
            today = as_of or timezone.now().date()
            total_days = (max(ends) - min(starts)).days
            if total_days > 0:
                elapsed = (today - min(starts)).days
                time_pct = Decimal(str(round(min(max(elapsed, 0) / total_days * 100, 100), 2)))

        financial = None
        financial_exceeded = False
        if total_amount:
            raw_financial = total_certified / total_amount * 100
            financial = round(min(raw_financial, Decimal('100')), 2)
            financial_exceeded = raw_financial > 100

        return {
            'time': time_pct,
            'physical': (
                round(weighted_phys / total_value, 2)
                if has_measured_phys and total_value else None
            ),
            'financial': financial,
            'financial_exceeded': financial_exceeded,
            'approved_variation_orders_total': total_variations,
        }


class ProjectCrop(models.Model):
    """Junction table resolving the multivalued 'main crops' attribute."""
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    crop = models.ForeignKey(Crop, on_delete=models.PROTECT)

    class Meta:
        unique_together = ('project', 'crop')


class MilestoneType(models.Model):
    """The 14 fixed construction stages, in a fixed order."""
    name = models.CharField(max_length=100, unique=True)
    sequence_order = models.PositiveSmallIntegerField(unique=True)

    class Meta:
        ordering = ['sequence_order']

    def __str__(self):
        return f"{self.sequence_order}. {self.name}"


class MilestoneStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    IN_PROGRESS = 'in_progress', 'In progress'
    COMPLETED = 'completed', 'Completed'
    DELAYED = 'delayed', 'Delayed'


class ProjectMilestone(models.Model):
    """Junction table: one row per project per milestone stage."""
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='milestones')
    milestone_type = models.ForeignKey(MilestoneType, on_delete=models.PROTECT)
    planned_date = models.DateField(null=True, blank=True)
    actual_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=MilestoneStatus.choices, default=MilestoneStatus.PENDING)
    notes = models.TextField(blank=True)

    class Meta:
        unique_together = ('project', 'milestone_type')
        ordering = ['project', 'milestone_type__sequence_order']

    def __str__(self):
        return f"{self.project.project_code} — {self.milestone_type.name}"
