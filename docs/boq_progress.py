"""
contracts/services/boq_progress.py

Progress roll-up for a contract using two subqueries (no per-item queries).
Replaces the per-item @property loops when you need totals or a dashboard.

Rules
  physical % of an item  = min(latest cumulative qty / contract qty, 100%) x weight
  physical % of contract = sum of the above           (weights add up to 100)
  financial % of contract = sum of certified IPC line amounts / sum of BOQ amounts
Items measured above their contract quantity are listed in 'over_quantity'
(they should be covered by a variation order, not silently counted as >100%).
"""
from decimal import Decimal
from django.db.models import DecimalField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce

ZERO = Decimal('0')


def contract_boq_progress(contract):
    from contracts.models import BOQItem, PhysicalProgress, IPCLineItem

    latest_qty = (PhysicalProgress.objects.filter(boq_item=OuterRef('pk'))
                  .order_by('-record_date').values('actual_qty_completed')[:1])
    cert = (IPCLineItem.objects.filter(boq_item=OuterRef('pk'))
            .values('boq_item').annotate(t=Sum('certified_amount_etb')).values('t'))
    d4 = DecimalField(max_digits=18, decimal_places=4)
    d2 = DecimalField(max_digits=18, decimal_places=2)
    items = (BOQItem.objects.filter(contract=contract)
             .select_related('section__parent_section')
             .annotate(cum_qty=Coalesce(Subquery(latest_qty, output_field=d4), Value(ZERO), output_field=d4),
                       cum_cert=Coalesce(Subquery(cert, output_field=d2), Value(ZERO), output_field=d2)))

    bills, over = {}, []
    tot_amount = tot_cert = tot_phys = ZERO
    for it in items:
        completion = min(it.cum_qty / it.quantity, Decimal('1')) if it.quantity else ZERO
        phys = completion * it.weight_pct                 # points of whole-contract progress
        if it.quantity and it.cum_qty > it.quantity:
            over.append({'item_no': it.item_no, 'contract_qty': it.quantity, 'measured_qty': it.cum_qty})
        bill = it.section.parent_section or it.section
        b = bills.setdefault(bill.code, dict(code=bill.code, title=bill.title, amount=ZERO,
                                             weight=ZERO, contribution=ZERO, certified=ZERO))
        b['amount'] += it.total_price_etb
        b['weight'] += it.weight_pct
        b['contribution'] += phys
        b['certified'] += it.cum_cert
        tot_amount += it.total_price_etb
        tot_cert += it.cum_cert
        tot_phys += phys

    out_bills = []
    for code in sorted(bills, key=lambda c: [int(x) for x in c.split('.')]):
        b = bills[code]
        b['physical_pct'] = (b['contribution'] / b['weight'] * 100) if b['weight'] else ZERO
        b['financial_pct'] = (b['certified'] / b['amount'] * 100) if b['amount'] else ZERO
        out_bills.append(b)
    return {
        'boq_total': tot_amount,
        'certified_total': tot_cert,
        'physical_pct': tot_phys,
        'financial_pct': (tot_cert / tot_amount * 100) if tot_amount else ZERO,
        'bills': out_bills,
        'over_quantity': over,
    }
