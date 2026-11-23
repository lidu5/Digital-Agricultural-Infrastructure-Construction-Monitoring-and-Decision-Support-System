"""
BOQ item weights are computed, never typed: line amount / total of all lines,
4 decimals, adjusted (largest remainder) so they sum to exactly 100.
"""
from decimal import Decimal, ROUND_DOWN

UNIT = Decimal('0.0001')
HUNDRED = Decimal('100')


def allocate_weights(amounts):
    """Weights (in %) for a list of line amounts; the result sums to exactly 100."""
    amounts = [Decimal(a) for a in amounts]
    total = sum(amounts, Decimal('0'))
    if total <= 0:
        return [Decimal('0.0000')] * len(amounts)

    raw = [a / total * HUNDRED for a in amounts]
    weights = [r.quantize(UNIT, rounding=ROUND_DOWN) for r in raw]
    short = int((HUNDRED - sum(weights)) / UNIT)
    by_remainder = sorted(range(len(amounts)), key=lambda k: (raw[k] - weights[k], -k), reverse=True)
    for k in by_remainder[:short]:
        weights[k] += UNIT
    return weights


def recompute_weights(contract_id):
    """Recalculate and store the weight of every BOQ item of a contract."""
    from contracts.models import BOQItem

    items = list(BOQItem.objects.filter(contract_id=contract_id).order_by('sort_order', 'item_no', 'pk'))
    weights = allocate_weights([i.total_price_etb for i in items])
    changed = []
    for item, weight in zip(items, weights):
        if item.weight_pct != weight:
            item.weight_pct = weight
            changed.append(item)
    if changed:
        BOQItem.objects.bulk_update(changed, ['weight_pct'])
