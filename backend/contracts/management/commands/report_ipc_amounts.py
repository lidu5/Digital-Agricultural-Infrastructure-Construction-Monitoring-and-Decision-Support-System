"""
Read-only report: list every contract's IPC certified_amount values and flag
sequences that look like cumulative-to-date figures instead of per-IPC amounts.

Nothing is written or converted. The report only helps decide, contract by
contract, which IPC amounts need to be corrected by hand.

    python manage.py report_ipc_amounts
    python manage.py report_ipc_amounts --contract C-001
    python manage.py report_ipc_amounts --only-flagged
"""
import re
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import Count

from contracts.models import Contract

ZERO = Decimal('0')

NO_IPCS = 'NO IPCS'
SINGLE_IPC = 'SINGLE IPC'
LIKELY_CUMULATIVE = 'LIKELY CUMULATIVE'
POSSIBLY_CUMULATIVE = 'POSSIBLY CUMULATIVE'
OVER_CONTRACT = 'OVER CONTRACT AMOUNT'
LOOKS_PER_IPC = 'LOOKS PER-IPC'

FLAGGED = {LIKELY_CUMULATIVE, POSSIBLY_CUMULATIVE, OVER_CONTRACT}

# A gross certified amount carries 5% retention and 20% advance recovery
# (contract rates are used when set). Ratios far from both suggest the amount
# was entered net of those deductions.
DEFAULT_RETENTION_RATE = Decimal('5')
DEFAULT_ADVANCE_RATE = Decimal('20')
RATIO_TOLERANCE = Decimal('0.5')  # percentage points

OK_RATIOS = ''
LOOKS_NET = 'LOOKS NET'
NO_DEDUCTIONS = 'NO DEDUCTIONS'


def ipc_sort_key(ipc):
    """Numeric order of IPC numbers (IPC10 after IPC2); unnumbered ones last."""
    match = re.search(r'\d+', ipc.ipc_number or '')
    number = int(match.group()) if match else float('inf')
    return (number, ipc.created_at)


def analyse_ipc_amounts(amounts, contract_amount):
    """
    amounts: IPC.certified_amount values in IPC order.
    Returns (verdict, [reasons]).

    Cumulative figures only ever grow, and adding them up overshoots the
    contract amount; per-IPC amounts do neither as a rule.
    """
    amounts = [Decimal(a) for a in amounts]
    contract_amount = Decimal(contract_amount or 0)

    if not amounts:
        return NO_IPCS, ['The contract has no IPCs.']
    if len(amounts) == 1:
        reasons = ['A single IPC cannot be compared with another one.']
        if contract_amount and amounts[0] > contract_amount:
            reasons.append('Its amount is higher than the contract amount.')
        return SINGLE_IPC, reasons

    total = sum(amounts, ZERO)
    increasing = all(b > a for a, b in zip(amounts, amounts[1:]))
    overshoots = bool(contract_amount) and total > contract_amount

    if increasing and overshoots:
        return LIKELY_CUMULATIVE, [
            'Amounts rise with every IPC.',
            f'Their sum ({total:,.2f}) is higher than the contract amount ({contract_amount:,.2f}).',
        ]
    if increasing:
        return POSSIBLY_CUMULATIVE, [
            'Amounts rise with every IPC (per-IPC amounts could also do this by chance).',
        ]
    if overshoots:
        return OVER_CONTRACT, [
            f'The sum of the IPC amounts ({total:,.2f}) is higher than the contract amount '
            f'({contract_amount:,.2f}) although the amounts do not rise steadily.',
        ]
    return LOOKS_PER_IPC, ['Amounts do not rise steadily and their sum is within the contract amount.']


def deduction_check(certified, retention, advance, retention_rate=None, advance_rate=None):
    """
    Returns (retention_pct, advance_pct, flag) for one IPC. Percentages are
    amount / certified_amount x 100 (None when certified_amount is 0).

    flag: LOOKS NET when neither ratio is near its expected rate, NO DEDUCTIONS
    when no retention and no advance recovery are recorded (cannot tell),
    otherwise ''.
    """
    certified = Decimal(certified or 0)
    retention = Decimal(retention or 0)
    advance = Decimal(advance or 0)
    if certified <= 0:
        return None, None, OK_RATIOS
    retention_rate = Decimal(retention_rate) if retention_rate is not None else DEFAULT_RETENTION_RATE
    advance_rate = Decimal(advance_rate) if advance_rate is not None else DEFAULT_ADVANCE_RATE

    retention_pct = retention / certified * 100
    advance_pct = advance / certified * 100
    if retention == 0 and advance == 0:
        return retention_pct, advance_pct, NO_DEDUCTIONS
    near_retention = abs(retention_pct - retention_rate) <= RATIO_TOLERANCE
    near_advance = abs(advance_pct - advance_rate) <= RATIO_TOLERANCE
    flag = OK_RATIOS if (near_retention or near_advance) else LOOKS_NET
    return retention_pct, advance_pct, flag


def implied_per_ipc_amounts(amounts):
    """If the amounts were cumulative: each IPC's own amount = this - previous."""
    amounts = [Decimal(a) for a in amounts]
    return [a - (amounts[i - 1] if i else ZERO) for i, a in enumerate(amounts)]


class Command(BaseCommand):
    help = "Read-only report of IPC certified amounts per contract, flagging sequences that look cumulative."

    def add_arguments(self, parser):
        parser.add_argument('--contract', help='Only this contract number.')
        parser.add_argument('--only-flagged', action='store_true',
                            help='Hide contracts that look fine.')

    def handle(self, *args, **options):
        contracts = Contract.objects.select_related('project').order_by('contract_number')
        if options['contract']:
            contracts = contracts.filter(contract_number=options['contract'])

        counts = {}
        net_counts = {'ipcs': 0, 'looks_net': 0}
        write = self.stdout.write
        for contract in contracts:
            ipcs = sorted(
                contract.ipcs.annotate(n_lines=Count('line_items')),
                key=ipc_sort_key,
            )
            amounts = [i.certified_amount for i in ipcs]
            verdict, reasons = analyse_ipc_amounts(amounts, contract.contract_amount)
            counts[verdict] = counts.get(verdict, 0) + 1
            if options['only_flagged'] and verdict not in FLAGGED:
                continue

            write('')
            write(f'Contract {contract.contract_number}  |  {contract.project.project_name}')
            write(f'  contract amount: {contract.contract_amount:,.2f}   '
                  f'IPCs: {len(ipcs)}   sum of IPC amounts: {sum(amounts, ZERO):,.2f}')
            write(f'  VERDICT: {verdict}')
            for reason in reasons:
                write(f'    - {reason}')
            if not ipcs:
                continue

            show_implied = verdict in (LIKELY_CUMULATIVE, POSSIBLY_CUMULATIVE)
            implied = implied_per_ipc_amounts(amounts) if show_implied else None
            checks = [
                deduction_check(i.certified_amount, i.retention_amount, i.advance_deduction,
                                contract.retention_rate, contract.advance_payment_recovery_rate)
                for i in ipcs
            ]
            flagged_net = sum(1 for _, _, flag in checks if flag == LOOKS_NET)
            net_counts['ipcs'] += len(ipcs)
            net_counts['looks_net'] += flagged_net
            if flagged_net:
                write(f'  {flagged_net} IPC(s) where certified_amount may be net of retention/advance '
                      f'(expected about {contract.retention_rate or DEFAULT_RETENTION_RATE}% retention and '
                      f'{contract.advance_payment_recovery_rate or DEFAULT_ADVANCE_RATE}% advance recovery).')

            header = (f'  {"IPC":<10}{"Seq":>4} {"Date":<12}{"Certified":>18}{"Paid":>18}'
                      f'{"Retention":>14}{"Ret %":>8}{"Advance":>14}{"Adv %":>8}{"BOQ lines":>11}  Check')
            if show_implied:
                header += f'{"If cumulative: own amount":>28}'
            write(header)
            for idx, ipc in enumerate(ipcs):
                ret_pct, adv_pct, flag = checks[idx]
                ret_text = '-' if ret_pct is None else f'{ret_pct:.2f}'
                adv_text = '-' if adv_pct is None else f'{adv_pct:.2f}'
                row = (f'  {ipc.ipc_number:<10}{ipc.sequence:>4} {str(ipc.ipc_date or "-"):<12}'
                       f'{ipc.certified_amount:>18,.2f}{ipc.paid_amount:>18,.2f}'
                       f'{ipc.retention_amount:>14,.2f}{ret_text:>8}{ipc.advance_deduction:>14,.2f}{adv_text:>8}'
                       f'{ipc.n_lines:>11}  {flag}')
                if show_implied:
                    row += f'{implied[idx]:>28,.2f}'
                write(row)

        write('')
        write('Summary: ' + (', '.join(f'{verdict}: {count}' for verdict, count in sorted(counts.items())) or 'no contracts found'))
        write(f'IPCs that may be net of retention/advance: {net_counts["looks_net"]} of {net_counts["ipcs"]}')
        write('Read-only report: nothing was changed.')
