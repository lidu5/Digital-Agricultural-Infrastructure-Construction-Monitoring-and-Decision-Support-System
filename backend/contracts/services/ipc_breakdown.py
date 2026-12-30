"""
IPC BOQ breakdown — the per-line quantity statement behind one IPC.

For each BOQ line the breakdown shows the contract quantity, the quantity
certified in EARLIER IPCs (ordered by IPC sequence, not creation time), this
period's quantity and calculated amount, the new cumulative quantity, the
quantity claimed in LATER IPCs, the remaining quantity and the line's
financial progress.  The whole set is compared with the IPC's certified
amount (1 ETB tolerance) to give a green/warning verdict.

Edit rules enforced by save_breakdown():
* first fill of a pending breakdown is always allowed;
* editing a filled breakdown is allowed while paid_amount == 0;
* after payment only an admin may edit, and a reason is stored on an
  IPCBreakdownRevision row.
"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied
from django.db import transaction
from rest_framework.exceptions import ValidationError

from contracts.models import (
    BOQItem, BOQStatus, IPC, IPCBreakdownRevision, IPCLineItem, PhysicalProgress,
)
from .money import money

TOLERANCE = Decimal('1.00')


def _quantities_by_item(ipc):
    """
    {boq_item_id: {'prev','later','this_qty','this_amount','this_line',
                   'certified_through'}}
    IPCs are ordered by sequence.  Legacy rows have quantity_this_period=None
    but a typed certified_amount_etb which still counts.
    """
    data = defaultdict(lambda: {
        'prev': Decimal('0'), 'later': Decimal('0'),
        'this_qty': None, 'this_amount': Decimal('0'), 'this_line': None,
        'certified_through': Decimal('0'), 'unreconciled_through': Decimal('0'),
    })
    rows = (
        IPCLineItem.objects.filter(ipc__contract=ipc.contract)
        .select_related('ipc')
        .order_by('ipc__sequence')
    )
    for row in rows:
        entry = data[row.boq_item_id]
        if row.ipc.sequence <= ipc.sequence:
            # Reconciled = IPCs whose breakdown is complete; the rest is
            # unreconciled certified money.
            if row.ipc.boq_status == BOQStatus.COMPLETE:
                entry['certified_through'] += row.certified_amount_etb
            else:
                entry['unreconciled_through'] += row.certified_amount_etb
        qty = row.quantity_this_period or Decimal('0')
        if row.ipc_id == ipc.pk:
            entry['this_qty'] = row.quantity_this_period
            entry['this_amount'] = row.certified_amount_etb
            entry['this_line'] = row
        elif row.ipc.sequence < ipc.sequence:
            entry['prev'] += qty
        else:
            entry['later'] += qty
    return data


def _latest_physical_qty(contract):
    """Latest cumulative physical-progress quantity per BOQ item."""
    latest = {}
    for row in PhysicalProgress.objects.filter(boq_item__contract=contract).order_by('-record_date', '-created_at'):
        latest.setdefault(row.boq_item_id, row.actual_qty_completed)
    return latest


def breakdown_payload(ipc):
    """GET response: every BOQ line plus totals, verdict and warnings."""
    quantities = _quantities_by_item(ipc)
    physical = _latest_physical_qty(ipc.contract)
    items = (
        BOQItem.objects.filter(contract=ipc.contract)
        .select_related('section')
        .order_by('sort_order', 'item_no')
    )

    lines = []
    warnings = []
    line_total = Decimal('0')
    for item in items:
        q = quantities.get(item.pk, {})
        prev = q.get('prev', Decimal('0'))
        later = q.get('later', Decimal('0'))
        this_qty = q.get('this_qty')
        certified_through = q.get('certified_through', Decimal('0'))

        if 'this_amount' in q:
            amount = q['this_amount']
        elif this_qty is not None:
            amount = money(this_qty * item.unit_rate_etb)
        else:
            amount = None
        if amount is not None:
            line_total += amount

        new_cum = prev + (this_qty or Decimal('0'))
        remaining = item.quantity - new_cum
        measured = physical.get(item.pk)

        line_warnings = []
        if this_qty is not None and measured is not None and new_cum > measured:
            message = (
                f'{item.item_no}: IPC cumulative quantity {new_cum} exceeds the latest '
                f'measured physical progress {measured}.'
            )
            line_warnings.append(message)
            warnings.append(message)

        if item.total_price_etb:
            progress = round(certified_through / item.total_price_etb * 100, 4)
        else:
            progress = Decimal('0')

        lines.append({
            'line_item_id': q['this_line'].pk if q.get('this_line') else None,
            'boq_item': str(item.pk),
            'item_no': item.item_no,
            'description': item.description,
            'section_code': item.section.code if item.section_id else None,
            'unit': item.unit,
            'unit_rate_etb': item.unit_rate_etb,
            'total_price_etb': item.total_price_etb,
            'contract_quantity': item.quantity,
            'previous_cumulative_qty': prev,
            'quantity_this_period': this_qty,
            'amount_this_period': amount,
            'new_cumulative_qty': new_cum,
            'later_cumulative_qty': later,
            'remaining_qty': remaining,
            'cumulative_certified_etb': certified_through,
            'unreconciled_certified_etb': q.get('unreconciled_through', Decimal('0')),
            'financial_progress_pct': progress,
            'unreconciled': ipc.boq_status == BOQStatus.MISMATCH,
            'warnings': line_warnings,
        })

    difference = line_total - ipc.certified_amount
    status = ipc.boq_status
    if status == BOQStatus.PENDING:
        verdict = 'pending'
    elif status == BOQStatus.COMPLETE and not warnings:
        verdict = 'green'
    else:
        verdict = 'warning'

    return {
        'ipc_id': str(ipc.pk),
        'ipc_number': ipc.ipc_number,
        'sequence': ipc.sequence,
        'certified_amount': ipc.certified_amount,
        'paid_amount': ipc.paid_amount,
        'boq_status': status,
        'verdict': verdict,
        'lines': lines,
        'totals': {
            'line_total': line_total,
            'certified_amount': ipc.certified_amount,
            'difference': difference if status != BOQStatus.PENDING else ipc.boq_difference,
            'tolerance': TOLERANCE,
        },
        'warnings': warnings,
        'editable': editability(ipc),
    }


def editability(ipc):
    """Can this breakdown be written right now, and is a reason needed?"""
    if ipc.boq_status == BOQStatus.PENDING:
        return {'allowed': True, 'reason_required': False,
                'detail': 'First fill of the BOQ breakdown.'}
    if not ipc.paid_amount or ipc.paid_amount == 0:
        return {'allowed': True, 'reason_required': False,
                'detail': 'Breakdown may be edited until the IPC is paid.'}
    return {'allowed': 'admin', 'reason_required': True,
            'detail': 'The IPC is already paid; only an admin may edit, with a recorded reason.'}


def save_breakdown(ipc, lines_payload, user, reason=''):
    """
    PUT body: {'lines': [{'boq_item': uuid, 'quantity_this_period': '1.5',
                          'remarks': ''}, ...], 'reason': '...'}
    Lines not listed keep their current row.  Everything saves atomically.
    """
    editable = editability(ipc)
    if editable['allowed'] is False or (editable['allowed'] == 'admin' and user.role != 'admin'):
        raise PermissionDenied(editable['detail'])
    if editable['reason_required'] and not (reason or '').strip():
        raise ValidationError({'reason': 'A reason is required when editing a paid IPC breakdown.'})

    was_filled = ipc.boq_status != BOQStatus.PENDING
    total_before = sum(
        row.certified_amount_etb for row in ipc.line_items.all()
    ) if was_filled else None

    items_by_id = {str(i.pk): i for i in BOQItem.objects.filter(contract=ipc.contract)}

    # ---- validate + collect the incoming lines --------------------------
    cleaned = {}
    for index, raw in enumerate(lines_payload or []):
        item_id = str(raw.get('boq_item') or '')
        item = items_by_id.get(item_id)
        if item is None:
            raise ValidationError({
                'lines': f'Line {index + 1}: {item_id} is not a BOQ item of this contract.'
            })
        try:
            qty = Decimal(str(raw.get('quantity_this_period')))
        except (InvalidOperation, TypeError):
            raise ValidationError({
                'lines': f'{item.item_no}: quantity_this_period must be a number.'
            })
        if qty < 0:
            raise ValidationError({'lines': f'{item.item_no}: quantity cannot be negative.'})
        cleaned[item.pk] = (item, qty, raw.get('remarks'))

    # ---- save atomically, locking the BOQ rows ---------------------------
    with transaction.atomic():
        # Lock every BOQ item of this contract (fixed order -> no deadlock)
        # so a concurrent save can't change prev/later quantities mid-check.
        items_by_id = {
            str(item.pk): item
            for item in (BOQItem.objects.filter(contract=ipc.contract)
                         .select_for_update().order_by('pk'))
        }

        # cap check under the lock, counting ALL other IPCs (earlier + later)
        quantities = _quantities_by_item(ipc)
        violations = []
        for item_pk, (_item, qty, _remarks) in cleaned.items():
            item = items_by_id[str(item_pk)]
            q = quantities.get(item_pk, {})
            headroom = item.quantity - q.get('prev', Decimal('0')) - q.get('later', Decimal('0'))
            if qty > headroom:
                violations.append({
                    'item_no': item.item_no,
                    'requested_qty': qty,
                    'allowed_qty': headroom if headroom > 0 else Decimal('0'),
                    'contract_quantity': item.quantity,
                    'previous_cumulative_qty': q.get('prev', Decimal('0')),
                    'later_cumulative_qty': q.get('later', Decimal('0')),
                })
        if violations:
            raise ValidationError({
                'detail': 'These quantities would take the cumulative total above the BOQ quantity.',
                'lines': violations,
            })

        for item_pk, (_item, qty, remarks) in cleaned.items():
            item = items_by_id[str(item_pk)]
            row, created = IPCLineItem.objects.get_or_create(
                ipc=ipc, boq_item=item,
                defaults={'quantity_this_period': qty, 'recorded_by': user,
                          'remarks': remarks or ''},
            )
            if not created:
                row.quantity_this_period = qty
                if remarks is not None:
                    row.remarks = remarks
                row.save()

        refresh_boq_status(ipc)

        if was_filled:
            total_after = sum(r.certified_amount_etb for r in ipc.line_items.all())
            IPCBreakdownRevision.objects.create(
                ipc=ipc, edited_by=user, reason=reason or '',
                total_before=total_before, total_after=total_after,
            )

    # ---- verdict ---------------------------------------------------------
    ipc.refresh_from_db()
    total = sum(r.certified_amount_etb for r in ipc.line_items.all())
    difference = total - ipc.certified_amount
    if ipc.boq_status == BOQStatus.COMPLETE:
        verdict, colour = 'BOQ lines match the certified amount.', 'green'
    else:
        verdict = 'BOQ lines do not match the certified amount — saved as mismatch.'
        colour = 'warning'
    return {
        'verdict': colour,
        'message': verdict,
        'line_total': total,
        'certified_amount': ipc.certified_amount,
        'difference': difference,
        'boq_status': ipc.boq_status,
    }


def refresh_boq_status(ipc):
    """
    Recompute boq_status/boq_difference from the line items.
    Pending stays pending until the first line exists.  Called on every save
    of the breakdown and whenever IPC.certified_amount changes.
    """
    if not ipc.line_items.exists():
        if ipc.boq_status != BOQStatus.PENDING or ipc.boq_difference is not None:
            IPC.objects.filter(pk=ipc.pk).update(
                boq_status=BOQStatus.PENDING, boq_difference=None)
            ipc.boq_status, ipc.boq_difference = BOQStatus.PENDING, None
        return
    total = sum(r.certified_amount_etb for r in ipc.line_items.all())
    difference = total - ipc.certified_amount
    status = BOQStatus.COMPLETE if abs(difference) <= TOLERANCE else BOQStatus.MISMATCH
    if ipc.boq_status != status or ipc.boq_difference != difference:
        IPC.objects.filter(pk=ipc.pk).update(boq_status=status, boq_difference=difference)
        ipc.boq_status, ipc.boq_difference = status, difference
