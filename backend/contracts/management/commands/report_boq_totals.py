"""
Read-only report: BOQ rows whose stored total_price_etb differs from
quantity x unit rate (rounded half-up to 2 decimals).

BOQItem.save() now always recalculates the total, so saving one of these rows
would silently change its stored total. Run this report first and decide, per
contract, whether the quantity, the rate or the total is the wrong figure.
Nothing is written.

    python manage.py report_boq_totals
    python manage.py report_boq_totals --contract C-001
"""
from decimal import Decimal

from django.core.management.base import BaseCommand

from contracts.models import BOQItem, Contract
from contracts.services.money import money

ZERO = Decimal('0')


def calculated_total(quantity, unit_rate):
    return money(Decimal(quantity) * Decimal(unit_rate))


def find_mismatches(items):
    """
    items: dicts with item_no, quantity, unit_rate_etb, total_price_etb.
    Returns (item, stored, calculated, difference) for every item whose total differs.
    """
    rows = []
    for item in items:
        calculated = calculated_total(item['quantity'], item['unit_rate_etb'])
        if item['total_price_etb'] != calculated:
            rows.append((item, item['total_price_etb'], calculated, item['total_price_etb'] - calculated))
    return rows


class Command(BaseCommand):
    help = "Read-only report of BOQ rows where total_price_etb differs from quantity x unit rate."

    def add_arguments(self, parser):
        parser.add_argument('--contract', help='Only this contract number.')

    def handle(self, *args, **options):
        write = self.stdout.write
        # Only the original columns are read, so the report also works before
        # the new migrations have been applied.
        contracts = Contract.objects.order_by('contract_number').values('pk', 'contract_number')
        if options['contract']:
            contracts = contracts.filter(contract_number=options['contract'])

        contracts_with_boq = contracts_flagged = rows_flagged = 0
        for contract in contracts:
            items = list(
                BOQItem.objects.filter(contract_id=contract['pk']).order_by('item_no').values(
                    'item_no', 'quantity', 'unit_rate_etb', 'total_price_etb', 'weight_pct')
            )
            if not items:
                continue
            contracts_with_boq += 1
            mismatches = find_mismatches(items)
            stored_total = sum((i['total_price_etb'] for i in items), ZERO)
            calculated_sum = sum((calculated_total(i['quantity'], i['unit_rate_etb']) for i in items), ZERO)
            weight_sum = sum((i['weight_pct'] for i in items), ZERO)

            write('')
            write(f'Contract {contract["contract_number"]}: {len(items)} BOQ items, '
                  f'stored total {stored_total:,.2f}, quantity x rate total {calculated_sum:,.2f}, '
                  f'weights add up to {weight_sum:.4f}')
            if not mismatches:
                write('  OK - every stored total equals quantity x rate.')
                continue

            contracts_flagged += 1
            rows_flagged += len(mismatches)
            write(f'  {len(mismatches)} item(s) where the stored total differs from quantity x rate:')
            write(f'  {"Item":<12}{"Quantity":>16}{"Rate":>16}{"Stored total":>20}{"Qty x rate":>20}{"Difference":>18}')
            for item, stored, calculated, diff in mismatches:
                write(f'  {item["item_no"]:<12}{item["quantity"]:>16,.4f}{item["unit_rate_etb"]:>16,.2f}'
                      f'{stored:>20,.2f}{calculated:>20,.2f}{diff:>18,.2f}')

        write('')
        write(f'Summary: {contracts_with_boq} contract(s) with a BOQ, {contracts_flagged} with mismatches '
              f'({rows_flagged} row(s)).')
        if rows_flagged:
            write('Saving a flagged row through the API or admin will replace its stored total with quantity x rate.')
        write('Read-only report: nothing was changed.')
