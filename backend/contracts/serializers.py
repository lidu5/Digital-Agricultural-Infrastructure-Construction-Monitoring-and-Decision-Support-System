from datetime import date
from decimal import Decimal

from rest_framework import serializers
from rest_framework.validators import UniqueTogetherValidator

from django.db.models import Sum

from .models import (
    Contract,
    VariationOrder,
    ExtensionOfTime,
    IPC,
    Claim,
    BOQSection,
    BOQItem,
    PhysicalProgress,
    IPCLineItem,
)
from .services.boq_progress import financial_progress, physical_progress
from .signals import recalculate_revised_amount


def _add_months(d, months):
    """Return d + months calendar months (same day-of-month logic as JS Date.setMonth)."""
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    import calendar
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


def _value(serializer, attrs, name):
    if name in attrs:
        return attrs[name]
    return getattr(serializer.instance, name, None)


def _money(amount):
    return f"{amount:,.2f}"


def _auto_approve_for(serializer, validated_data):
    """
    Records entered by a manager/admin are trusted and count immediately;
    engineer submissions stay pending (approved_date stays null) until a
    manager approves them. The create-only gate in ContractScopedPermission
    already blocks engineers from sending approved_date themselves.
    """
    request = serializer.context.get('request')
    if request and request.user.role != 'engineer':
        validated_data.setdefault('approved_date', date.today())
    return _stamp_approver(serializer, validated_data)


def _stamp_approver(serializer, validated_data):
    """
    approved_by is never client-supplied: it is the logged-in user whenever a
    record becomes approved, and cleared if the approval is withdrawn.
    """
    request = serializer.context.get('request')
    instance = serializer.instance
    if 'approved_date' in validated_data:
        if validated_data['approved_date'] is None:
            validated_data['approved_by'] = None
        else:
            if instance is None or instance.approved_date is None:
                validated_data['approved_by'] = request.user if request else None
            _clear_rejection(validated_data)
    elif (
        instance is not None and instance.rejection_reason
        and request and request.user.role == 'engineer'
    ):
        # the engineer corrected a rejected record: it goes back to the manager's queue
        _clear_rejection(validated_data)
    return validated_data


def _clear_rejection(validated_data):
    validated_data['rejection_reason'] = ''
    validated_data['rejected_by'] = None
    validated_data['rejected_at'] = None


MAX_LETTER_SIZE_MB = 10


def check_dates(requested, approved):
    """Approved date cannot be earlier than the requested date."""
    if requested and approved and approved < requested:
        raise serializers.ValidationError(
            {"approved_date": "Approved date cannot be earlier than the requested date."}
        )


def check_file_size(file):
    if file and file.size > MAX_LETTER_SIZE_MB * 1024 * 1024:
        raise serializers.ValidationError(
            f"File too large. Maximum size is {MAX_LETTER_SIZE_MB} MB."
        )
    return file


class VariationOrderSerializer(serializers.ModelSerializer):

    class Meta:
        model = VariationOrder

        fields = [
            "vo_id",
            "contract",
            "vo_number",
            "value",
            "requested_date",
            "approved_date",
            "description",
            "letter",
        ]

        read_only_fields = [
            "vo_id",
        ]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        contract = _value(self, attrs, 'contract')
        value = _value(self, attrs, 'value')
        approved = _value(self, attrs, 'approved_date') is not None

        if value is not None and value == 0:
            raise serializers.ValidationError({'value': 'Variation order value cannot be 0.'})

        if contract and value is not None:
            exclude = self.instance.pk if self.instance else None
            new_value = (
                contract.contract_amount
                + contract.approved_vo_total(exclude_vo=exclude)
                + (value if approved else Decimal('0'))
            )
            if new_value <= 0:
                raise serializers.ValidationError({
                    'value': f'This would make the revised contract amount {_money(new_value)}; it must stay above 0.'
                })
            certified = contract.certified_total()
            if new_value < certified:
                raise serializers.ValidationError({
                    'value': (
                        f'This would reduce the revised contract amount to {_money(new_value)}, '
                        f'below the {_money(certified)} already certified in IPCs.'
                    )
                })
        return attrs

    def validate_letter(self, file):
        return check_file_size(file)

    def validate(self, attrs):
        requested = attrs.get("requested_date", getattr(self.instance, "requested_date", None))
        approved = attrs.get("approved_date", getattr(self.instance, "approved_date", None))
        check_dates(requested, approved)
        return attrs


class ExtensionOfTimeSerializer(serializers.ModelSerializer):

    class Meta:
        model = ExtensionOfTime

        fields = [
            "eot_id",
            "contract",
            "eot_number",
            "approved_days",
            "requested_date",
            "approved_date",
            "reason",
            "letter",
        ]

        read_only_fields = [
            "eot_id",
        ]

    def validate_letter(self, file):
        return check_file_size(file)

    def validate(self, attrs):
        requested = attrs.get("requested_date", getattr(self.instance, "requested_date", None))
        approved = attrs.get("approved_date", getattr(self.instance, "approved_date", None))
        check_dates(requested, approved)
        return attrs

class IPCSerializer(serializers.ModelSerializer):
    contract_number = serializers.CharField(source='contract.contract_number', read_only=True)
    approved_by_name = serializers.CharField(source='approved_by.full_name', read_only=True)
    rejected_by_name = serializers.CharField(source='rejected_by.full_name', read_only=True)

    class Meta:
        model = IPC

        fields = [
            "ipc_id",
            "contract",
            "contract_number",
            "ipc_number",
            "sequence",
            "ipc_date",
            "certified_amount",
            "paid_amount",
            "retention_amount",
            "advance_deduction",
            "boq_status",
            "boq_difference",
            "approved_date",
            "approved_by",
            "approved_by_name",
            "rejection_reason",
            "rejected_by",
            "rejected_by_name",
            "rejected_at",
            "created_at",
        ]

        read_only_fields = [
            "ipc_id",
            "sequence",
            "boq_status",
            "boq_difference",
            "approved_by",
            "rejection_reason",
            "rejected_by",
            "rejected_at",
            "created_at",
        ]

    def create(self, validated_data):
        return super().create(_auto_approve_for(self, validated_data))

    def update(self, instance, validated_data):
        return super().update(instance, _stamp_approver(self, validated_data))

    def validate(self, attrs):
        attrs = super().validate(attrs)
        contract = _value(self, attrs, 'contract')
        certified = _value(self, attrs, 'certified_amount') or Decimal('0')
        paid = _value(self, attrs, 'paid_amount') or Decimal('0')
        retention = _value(self, attrs, 'retention_amount') or Decimal('0')
        deduction = _value(self, attrs, 'advance_deduction') or Decimal('0')

        errors = {}
        for name, amount in (
            ('certified_amount', certified),
            ('paid_amount', paid),
            ('retention_amount', retention),
            ('advance_deduction', deduction),
        ):
            if amount < 0:
                errors[name] = 'Amount cannot be negative.'
        if errors:
            raise serializers.ValidationError(errors)

        if paid + retention > certified:
            raise serializers.ValidationError({
                'paid_amount': (
                    f'Paid ({_money(paid)}) + retention ({_money(retention)}) '
                    f'cannot exceed the certified amount ({_money(certified)}).'
                )
            })

        if contract:
            exclude = self.instance.pk if self.instance else None
            total = contract.certified_total(exclude_ipc=exclude) + certified
            ceiling = contract.current_value()
            if total > ceiling:
                raise serializers.ValidationError({
                    'certified_amount': (
                        f'Total certified would be {_money(total)}, which exceeds the '
                        f'contract amount of {_money(ceiling)} (including approved variation orders).'
                    )
                })

            advance_total = contract.advance_payment_amount or Decimal('0')
            already_recovered = contract.advance_payment_recovered
            if self.instance is not None:
                already_recovered -= (self.instance.advance_deduction or Decimal('0'))
            remaining = advance_total - already_recovered
            if deduction > remaining:
                raise serializers.ValidationError({
                    'advance_deduction': (
                        f'Advance deduction ({_money(deduction)}) exceeds the remaining '
                        f'advance balance ({_money(remaining)}).'
                    )
                })
        return attrs




class ClaimSerializer(serializers.ModelSerializer):

    class Meta:
        model = Claim

        fields = [
            "claim_id",
            "contract",
            "requested_date",
            "approved_date",
            "requested_date",
            "approved_date",
            "claim_amount",
            "description",
            "status",
            "request_letter",
            "approval_letter",
            "request_letter",
            "approval_letter",
        ]

        read_only_fields = [
            "claim_id",
        ]

    def validate_claim_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Claim amount must be greater than 0.')
        return value

    def validate_request_letter(self, file):
        return check_file_size(file)

    def validate_approval_letter(self, file):
        return check_file_size(file)

    def validate(self, attrs):
        requested = attrs.get("requested_date", getattr(self.instance, "requested_date", None))
        approved = attrs.get("approved_date", getattr(self.instance, "approved_date", None))
        check_dates(requested, approved)
        return attrs




class ContractSerializer(serializers.ModelSerializer):

    project_code = serializers.CharField(source="project.project_code", read_only=True)
    contractor_org_name = serializers.CharField(source="contractor_org.name", read_only=True)
    financial_progress_pct = serializers.SerializerMethodField()
    financial_pct_exceeded = serializers.SerializerMethodField()
    approved_variation_orders_total = serializers.SerializerMethodField()
    ipcs_boq_pending_count = serializers.SerializerMethodField()
    ipcs_boq_mismatch_count = serializers.SerializerMethodField()
    physical_progress_pct = serializers.SerializerMethodField()
    has_boq_items = serializers.SerializerMethodField()

    def _financial(self, obj):
        # certified_total / contract_amount (ex-VAT), capped at 100 —
        # approved variation orders are NOT in the denominator.
        if not hasattr(self, '_fin_cache'):
            self._fin_cache = {}
        if obj.pk not in self._fin_cache:
            self._fin_cache[obj.pk] = financial_progress(obj)
        return self._fin_cache[obj.pk]

    def get_financial_progress_pct(self, obj):
        return self._financial(obj)['financial_pct'] or Decimal('0')

    def get_financial_pct_exceeded(self, obj):
        return self._financial(obj)['exceeds_contract_amount']

    def get_approved_variation_orders_total(self, obj):
        return self._financial(obj)['approved_variation_orders']

    def get_ipcs_boq_pending_count(self, obj):
        if 'ipcs' in getattr(obj, '_prefetched_objects_cache', {}):
            return sum(1 for ipc in obj.ipcs.all() if ipc.boq_status == 'pending')
        return obj.ipcs.filter(boq_status='pending').count()

    def get_ipcs_boq_mismatch_count(self, obj):
        if 'ipcs' in getattr(obj, '_prefetched_objects_cache', {}):
            return sum(1 for ipc in obj.ipcs.all() if ipc.boq_status == 'mismatch')
        return obj.ipcs.filter(boq_status='mismatch').count()

    def get_physical_progress_pct(self, obj):
        """Sum of each BOQ item's weighted physical contribution (items' weights total 100%)."""
        bulk = self.context.get('physical_pct_map') if self.context else None
        if bulk is not None:
            pct = bulk.get(obj.pk)
        else:
            pct = physical_progress(obj)['physical_pct']
        return round(pct, 2) if pct is not None else Decimal('0')

    def get_has_boq_items(self, obj):
        annotated = getattr(obj, '_has_boq', None)
        if annotated is not None:
            return annotated
        return obj.boq_items.exists()

    # Contract lifecycle information
    variation_orders = VariationOrderSerializer(
        many=True,
        read_only=True
    )

    extensions_of_time = ExtensionOfTimeSerializer(
        many=True,
        read_only=True
    )

    ipcs = IPCSerializer(
        many=True,
        read_only=True
    )

    claims = ClaimSerializer(
        many=True,
        read_only=True
    )

    class Meta:
        model = Contract

        fields = [
            # Contract identity
            "contract_id",

            # Relationships
            "project",
            "project_code",
            "contractor_org",
            "contractor_org_name",
            "consultant_org",

            # Contract information
            "contract_number",
            "contract_amount",
            "revised_contract_amount",
            "contract_quantity",
            "quantity_unit",

            # Dates
            "contract_signing_date",
            "commencement_date",
            "original_completion_date",
            "revised_completion_date",
            "contract_duration_months",

            # Security and payment
            "performance_security_amount",
            "performance_security_expiry",
            "retention_rate",
            "advance_payment_amount",
            "advance_payment_recovery_rate",
            "advance_payment_recovered",

            # Status
            "current_status",
            "boq_locked_at",

            # Computed progress
            "financial_progress_pct",
            "financial_pct_exceeded",
            "approved_variation_orders_total",
            "ipcs_boq_pending_count",
            "ipcs_boq_mismatch_count",
            "physical_progress_pct",
            "has_boq_items",

            # Audit fields
            "created_at",
            "updated_at",

            # Contract lifecycle
            "variation_orders",
            "extensions_of_time",
            "ipcs",
            "claims",
        ]

        read_only_fields = [
            "contract_id",
            "created_at",
            "updated_at",
            # Computed from approved VariationOrders / ExtensionsOfTime —
            # see contracts/signals.py. Not directly editable.
            "revised_contract_amount",
            "revised_completion_date",
            # Computed from sum of IPC advance_deduction fields — not directly editable.
            "advance_payment_recovered",
            "boq_locked_at",
        ]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        amount = _value(self, attrs, 'contract_amount')
        advance = _value(self, attrs, 'advance_payment_amount')
        security = _value(self, attrs, 'performance_security_amount')
        retention_rate = _value(self, attrs, 'retention_rate')

        errors = {}
        if amount is not None and amount <= 0:
            errors['contract_amount'] = 'Contract amount must be greater than 0.'
        if retention_rate is not None and not (Decimal('0') <= retention_rate <= Decimal('100')):
            errors['retention_rate'] = 'Retention rate must be between 0 and 100.'
        recovery_rate = _value(self, attrs, 'advance_payment_recovery_rate')
        if recovery_rate is not None and not (Decimal('0') <= recovery_rate <= Decimal('100')):
            errors['advance_payment_recovery_rate'] = 'Advance payment recovery rate must be between 0 and 100.'
        for name, value in (
            ('advance_payment_amount', advance),
            ('performance_security_amount', security),
        ):
            if value is not None and value < 0:
                errors[name] = 'Amount cannot be negative.'
        if errors:
            raise serializers.ValidationError(errors)

        advance = advance or Decimal('0')
        if amount:
            if advance > amount:
                errors['advance_payment_amount'] = 'Advance payment cannot exceed the contract amount.'
            if security is not None and security > amount:
                errors['performance_security_amount'] = 'Performance security cannot exceed the contract amount.'
            if self.instance is not None:
                new_value = amount + self.instance.approved_vo_total()
                certified = self.instance.certified_total()
                if new_value < certified:
                    errors['contract_amount'] = (
                        f'The contract value would be {_money(new_value)}, below the '
                        f'{_money(certified)} already certified in IPCs.'
                    )
        commencement = _value(self, attrs, 'commencement_date')
        duration = _value(self, attrs, 'contract_duration_months')
        completion = _value(self, attrs, 'original_completion_date')
        if commencement and duration and completion:
            expected = _add_months(commencement, duration)
            if completion != expected:
                errors['original_completion_date'] = (
                    f'Original Completion Date must equal Commencement Date + Contract Duration '
                    f'({duration} months = {expected.strftime("%Y-%m-%d")}).'
                )
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)
        if 'contract_amount' in validated_data and (
            instance.revised_contract_amount is not None or instance.variation_orders.exists()
        ):
            recalculate_revised_amount(instance)
        return instance


# ============================================================================
# BOQ SERIALIZERS
# ============================================================================

class BOQItemSerializer(serializers.ModelSerializer):
    qty_completion_pct = serializers.ReadOnlyField()
    physical_progress_pct = serializers.ReadOnlyField()
    cumulative_certified_etb = serializers.ReadOnlyField()
    unreconciled_certified_etb = serializers.ReadOnlyField()
    financial_progress_pct = serializers.ReadOnlyField()
    cumulative_qty_completed = serializers.ReadOnlyField()
    section_code = serializers.CharField(source='section.code', read_only=True)
    section_title = serializers.CharField(source='section.title', read_only=True)

    class Meta:
        model = BOQItem
        fields = [
            'item_id', 'section', 'section_code', 'section_title', 'contract',
            'item_no', 'description', 'unit', 'quantity', 'unit_rate_etb',
            'total_price_etb', 'weight_pct', 'sort_order',
            'cumulative_qty_completed', 'qty_completion_pct',
            'physical_progress_pct', 'cumulative_certified_etb',
            'unreconciled_certified_etb', 'financial_progress_pct',
        ]
        # total price and weight are calculated by the system, never typed
        read_only_fields = ['item_id', 'total_price_etb', 'weight_pct', 'sort_order']

    def validate(self, attrs):
        attrs = super().validate(attrs)

        quantity = attrs.get('quantity')
        if quantity is not None and quantity <= Decimal('0'):
            raise serializers.ValidationError({'quantity': 'Quantity must be greater than 0.'})

        unit_rate = attrs.get('unit_rate_etb')
        if unit_rate is not None and unit_rate < Decimal('0'):
            raise serializers.ValidationError({'unit_rate_etb': 'Unit rate cannot be negative.'})

        return attrs


class BOQSectionSerializer(serializers.ModelSerializer):
    items = serializers.SerializerMethodField()
    child_sections = serializers.SerializerMethodField()
    physical_progress_pct = serializers.SerializerMethodField()
    financial_progress_pct = serializers.SerializerMethodField()
    parent_section_code = serializers.CharField(source='parent_section.code', read_only=True)

    class Meta:
        model = BOQSection
        fields = [
            'section_id', 'contract', 'parent_section', 'parent_section_code',
            'code', 'title', 'sort_order',
            'items', 'child_sections',
            'physical_progress_pct', 'financial_progress_pct',
        ]
        read_only_fields = ['section_id']

    def get_items(self, obj):
        return BOQItemSerializer(obj.items.all(), many=True, context=self.context).data

    def get_child_sections(self, obj):
        return BOQSectionSerializer(obj.child_sections.all(), many=True, context=self.context).data

    def _collect_all_items(self, section):
        items = list(section.items.all())
        for child in section.child_sections.all():
            items.extend(self._collect_all_items(child))
        return items

    def get_physical_progress_pct(self, obj):
        return round(sum(float(i.physical_progress_pct) for i in self._collect_all_items(obj)), 4)

    def get_financial_progress_pct(self, obj):
        items = self._collect_all_items(obj)
        total_price = sum(float(i.total_price_etb or 0) for i in items)
        total_certified = sum(float(i.cumulative_certified_etb) for i in items)
        if not total_price:
            return 0.0
        return round(total_certified / total_price * 100, 4)


class PhysicalProgressSerializer(serializers.ModelSerializer):
    qty_completion_pct = serializers.ReadOnlyField()
    physical_progress_pct = serializers.ReadOnlyField()
    boq_item_no = serializers.CharField(source='boq_item.item_no', read_only=True)
    boq_item_description = serializers.CharField(source='boq_item.description', read_only=True)
    boq_item_unit = serializers.CharField(source='boq_item.unit', read_only=True)
    boq_item_quantity = serializers.DecimalField(
        source='boq_item.quantity', max_digits=14, decimal_places=4, read_only=True
    )
    recorded_by_name = serializers.CharField(source='recorded_by.full_name', read_only=True)
    approved_by_name = serializers.CharField(source='approved_by.full_name', read_only=True)
    rejected_by_name = serializers.CharField(source='rejected_by.full_name', read_only=True)

    class Meta:
        model = PhysicalProgress
        fields = [
            'progress_id', 'boq_item', 'boq_item_no', 'boq_item_description',
            'boq_item_unit', 'boq_item_quantity',
            'record_date', 'actual_qty_completed', 'exceeds_contract_qty',
            'recorded_by', 'recorded_by_name',
            'qty_completion_pct', 'physical_progress_pct',
            'approved_date', 'approved_by', 'approved_by_name',
            'rejection_reason', 'rejected_by', 'rejected_by_name', 'rejected_at',
            'created_at',
        ]
        read_only_fields = [
            'progress_id', 'exceeds_contract_qty', 'recorded_by', 'approved_by',
            'rejection_reason', 'rejected_by', 'rejected_at', 'created_at',
        ]

    def create(self, validated_data):
        return super().create(_auto_approve_for(self, validated_data))

    def update(self, instance, validated_data):
        return super().update(instance, _stamp_approver(self, validated_data))

    def get_validators(self):
        # skip the default unique-together check — validate() below returns a
        # clearer record_date-keyed message; the DB constraint still enforces it
        return [
            v for v in super().get_validators()
            if not isinstance(v, UniqueTogetherValidator)
        ]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        boq_item = attrs.get('boq_item') or (self.instance.boq_item if self.instance else None)
        actual_qty = attrs.get('actual_qty_completed')
        record_date = attrs.get('record_date') or (self.instance.record_date if self.instance else None)

        # one reading per item per date (unique_together) — fail clean, not 500
        if boq_item is not None and record_date is not None:
            clash = PhysicalProgress.objects.filter(
                boq_item=boq_item, record_date=record_date,
            )
            if self.instance:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError(
                    {'record_date': (
                        f'A reading for this item on {record_date} already exists — '
                        'edit or delete it in the history table.'
                    )}
                )

        if actual_qty is not None:
            if actual_qty < Decimal('0'):
                raise serializers.ValidationError(
                    {'actual_qty_completed': 'Quantity cannot be negative.'}
                )
            # Quantity above the BOQ quantity is allowed: it is flagged
            # (exceeds_contract_qty) and the line's progress stays capped at 100%.
            if boq_item is not None and record_date is not None:
                candidate = PhysicalProgress(
                    pk=self.instance.pk if self.instance else None,
                    boq_item=boq_item, record_date=record_date,
                    actual_qty_completed=actual_qty,
                )
                error = candidate.cumulative_error()
                if error:
                    raise serializers.ValidationError({'actual_qty_completed': error})
        return attrs


class IPCLineItemSerializer(serializers.ModelSerializer):
    financial_progress_pct = serializers.ReadOnlyField()
    boq_item_no = serializers.CharField(source='boq_item.item_no', read_only=True)
    boq_item_description = serializers.CharField(source='boq_item.description', read_only=True)
    boq_item_total_price = serializers.DecimalField(
        source='boq_item.total_price_etb', max_digits=18, decimal_places=2, read_only=True
    )
    ipc_number = serializers.CharField(source='ipc.ipc_number', read_only=True)
    ipc_date = serializers.DateField(source='ipc.ipc_date', read_only=True)

    class Meta:
        model = IPCLineItem
        fields = [
            'line_item_id',
            'boq_item', 'boq_item_no', 'boq_item_description', 'boq_item_total_price',
            'ipc', 'ipc_number', 'ipc_date',
            'quantity_this_period', 'certified_amount_etb', 'remarks',
            'financial_progress_pct',
            'recorded_by',
            'created_at',
        ]
        # the certified amount is calculated (quantity x unit rate), never typed
        read_only_fields = ['line_item_id', 'certified_amount_etb', 'recorded_by', 'created_at']

    def validate(self, attrs):
        attrs = super().validate(attrs)
        boq_item = attrs.get('boq_item') or (self.instance.boq_item if self.instance else None)
        ipc = attrs.get('ipc') or (self.instance.ipc if self.instance else None)
        quantity = attrs.get('quantity_this_period')

        if quantity is not None and quantity < Decimal('0'):
            raise serializers.ValidationError(
                {'quantity_this_period': 'Quantity cannot be negative.'}
            )

        if boq_item and ipc:
            if ipc.contract_id != boq_item.contract_id:
                raise serializers.ValidationError({
                    'ipc': 'This IPC does not belong to the same contract as the BOQ item.'
                })

        if boq_item and quantity:
            existing = (
                boq_item.ipc_line_items
                .exclude(pk=self.instance.pk if self.instance else None)
                .aggregate(total=Sum('quantity_this_period'))['total'] or Decimal('0')
            )
            total = existing + quantity
            if total > boq_item.quantity:
                raise serializers.ValidationError({
                    'quantity_this_period': (
                        f'Cumulative quantity ({total}) would exceed '
                        f'the BOQ quantity ({boq_item.quantity}).'
                    )
                })
        return attrs