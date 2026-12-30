"""
Contract progress roll-up from the BOQ and the IPCs, using a fixed number of
queries (no per-item queries).

Physical progress
  item completion  = min(cumulative quantity / BOQ quantity, 100%)
  item contribution = completion x item weight          (points of whole-contract progress)
  contract physical % = sum of contributions            (weights add up to 100)
  Cumulative quantity is the latest PhysicalProgress record on or before `as_of`
  (all records when `as_of` is not given). Items measured above their BOQ quantity
  are listed in 'over_quantity'; they count as 100%, never more.
  Nothing is rounded until the end, so rounding never accumulates.

Financial progress
  certified total = sum of each approved IPC's own certified_amount
  financial % = certified total / current value (contract_amount + approved
  variation orders, ex-VAT), capped at 100
  Retention, advance recovery and VAT never enter the calculation. The approved
  variation total is reported in 'approved_variation_orders'. With `as_of`, only
  IPCs dated on or before it count.
"""
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import (
    Case, DecimalField, ExpressionWrapper, F, OuterRef, Subquery, Sum, Value, When,
)
from django.db.models.functions import Coalesce, Least

ZERO = Decimal('0')
ONE = Decimal('1')
HUNDRED = Decimal('100')
PCT4 = Decimal('0.0001')
PCT2 = Decimal('0.01')


def _round(value, quantum):
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def _measured_items(contract, as_of):
    from contracts.models import BOQItem, PhysicalProgress

    # approved readings only — a pending reading is not yet trusted data
    readings = PhysicalProgress.objects.filter(
        boq_item=OuterRef('pk'), approved_date__isnull=False)
    if as_of is not None:
        readings = readings.filter(record_date__lte=as_of)
    latest_qty = readings.order_by('-record_date').values('actual_qty_completed')[:1]
    quantity_field = DecimalField(max_digits=14, decimal_places=4)
    return (
        BOQItem.objects.filter(contract=contract)
        .annotate(cum_qty=Coalesce(Subquery(latest_qty, output_field=quantity_field),
                                   Value(ZERO), output_field=quantity_field))
        .order_by('sort_order', 'item_no')
    )


def physical_progress(contract, as_of=None):
    """Physical progress by bill and for the whole contract. 'physical_pct' is None without a BOQ."""
    from contracts.models import BOQSection

    sections = {s.pk: s for s in BOQSection.objects.filter(contract=contract)}
    parents = {pk: s.parent_section_id for pk, s in sections.items()}

    def bill_of(section_id):
        seen = set()
        while parents.get(section_id) is not None and section_id not in seen:
            seen.add(section_id)
            section_id = parents[section_id]
        return sections[section_id]

    bills, over = {}, []
    boq_total = contribution_total = ZERO
    measured = 0
    items = list(_measured_items(contract, as_of))
    for item in items:
        completion = min(item.cum_qty / item.quantity, ONE) if item.quantity else ZERO
        contribution = completion * item.weight_pct
        if item.cum_qty > 0:
            measured += 1
        if item.quantity and item.cum_qty > item.quantity:
            over.append({
                'item_no': item.item_no, 'description': item.description, 'unit': item.unit,
                'contract_qty': item.quantity, 'measured_qty': item.cum_qty,
                'excess_qty': item.cum_qty - item.quantity,
            })
        bill = bill_of(item.section_id)
        row = bills.setdefault(bill.pk, {
            'code': bill.code, 'title': bill.title, 'sort_order': bill.sort_order,
            'amount': ZERO, 'weight_pct': ZERO, 'contribution': ZERO, 'items': 0,
        })
        row['amount'] += item.total_price_etb
        row['weight_pct'] += item.weight_pct
        row['contribution'] += contribution
        row['items'] += 1
        boq_total += item.total_price_etb
        contribution_total += contribution

    out_bills = []
    for row in sorted(bills.values(), key=lambda r: (r['sort_order'], r['code'])):
        within = row['contribution'] / row['weight_pct'] * HUNDRED if row['weight_pct'] else ZERO
        out_bills.append({
            'code': row['code'], 'title': row['title'], 'items': row['items'],
            'amount': row['amount'],
            'weight_pct': _round(row['weight_pct'], PCT4),
            'physical_pct': _round(within, PCT4),
            'contribution_pct': _round(row['contribution'], PCT4),
        })
    return {
        'has_boq': bool(items),
        'boq_total': boq_total,
        'physical_pct': _round(min(contribution_total, HUNDRED), PCT4) if items else None,
        'items_total': len(items),
        'items_measured': measured,
        'bills': out_bills,
        'over_quantity': over,
    }


def physical_progress_bulk(contracts, as_of=None):
    """
    {contract_id: physical_pct} for a whole list of contracts in ONE grouped
    query — used by the contract list endpoint so 20 contracts don't cost 40
    queries. Contracts without BOQ items map to None.
    """
    from contracts.models import BOQItem, PhysicalProgress

    contracts = list(contracts)
    ids = [c.pk for c in contracts]
    if not ids:
        return {}

    quantity_field = DecimalField(max_digits=14, decimal_places=4)
    readings = PhysicalProgress.objects.filter(
        boq_item=OuterRef('pk'), approved_date__isnull=False)
    if as_of is not None:
        readings = readings.filter(record_date__lte=as_of)
    latest_qty = readings.order_by('-record_date', '-created_at').values('actual_qty_completed')[:1]

    rows = (
        BOQItem.objects.filter(contract_id__in=ids)
        .annotate(cum_qty=Coalesce(Subquery(latest_qty, output_field=quantity_field),
                                   Value(ZERO), output_field=quantity_field))
        .annotate(contribution=ExpressionWrapper(
            Case(
                When(quantity__gt=0,
                     then=Least(F('cum_qty') / F('quantity'), Value(ONE)) * F('weight_pct')),
                default=Value(ZERO),
            ),
            output_field=DecimalField(max_digits=12, decimal_places=6),
        ))
        .values('contract_id')
        .annotate(points=Sum('contribution'))
    )
    points = {row['contract_id']: Decimal(str(row['points'])) for row in rows}
    return {
        c.pk: _round(min(points[c.pk], HUNDRED), PCT4) if c.pk in points else None
        for c in contracts
    }


def financial_progress(contract, as_of=None):
    certificates = contract.ipcs.all()
    # approved IPCs only — pending certificates are not committed to the totals
    if as_of is not None:
        certified = sum(
            (c.certified_amount or ZERO) for c in certificates
            if c.approved_date is not None and c.ipc_date and c.ipc_date <= as_of
        ) or ZERO
    elif 'ipcs' in getattr(contract, '_prefetched_objects_cache', {}):
        certified = sum(
            (c.certified_amount or ZERO) for c in certificates
            if c.approved_date is not None
        ) or ZERO
    else:
        certified = certificates.filter(approved_date__isnull=False).aggregate(
            total=Sum('certified_amount'))['total'] or ZERO
    # measured against the current value (original + approved variations);
    # approved_vo_total is prefetch-aware — free on the contract list
    approved_variations = contract.approved_vo_total()
    amount = (contract.contract_amount or ZERO) + approved_variations
    raw = certified / amount * HUNDRED if amount else None
    return {
        'certified_total': certified,
        'contract_amount': contract.contract_amount or ZERO,
        'current_value': amount,
        'financial_pct': _round(min(raw, HUNDRED), PCT2) if raw is not None else None,
        'exceeds_contract_amount': raw is not None and raw > HUNDRED,
        'approved_variation_orders': approved_variations,
    }


def contract_boq_progress(contract, as_of=None):
    result = physical_progress(contract, as_of)
    result['as_of'] = as_of
    result['financial'] = financial_progress(contract, as_of)
    return result
