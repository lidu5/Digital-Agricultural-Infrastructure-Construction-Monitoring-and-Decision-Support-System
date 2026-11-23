from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from contracts.factories import make_contract, make_ipc
from contracts.management.commands.report_ipc_amounts import (
    LIKELY_CUMULATIVE, LOOKS_NET, LOOKS_PER_IPC, NO_DEDUCTIONS, NO_IPCS, OVER_CONTRACT,
    POSSIBLY_CUMULATIVE, SINGLE_IPC, analyse_ipc_amounts, deduction_check,
    implied_per_ipc_amounts,
)
from contracts.models import IPC


class AnalyseIpcAmountsTests(SimpleTestCase):
    CONTRACT = Decimal('2600000')

    def verdict(self, amounts):
        return analyse_ipc_amounts([Decimal(a) for a in amounts], self.CONTRACT)[0]

    def test_no_and_single_ipc(self):
        self.assertEqual(self.verdict([]), NO_IPCS)
        self.assertEqual(self.verdict(['764000']), SINGLE_IPC)

    def test_per_ipc_amounts_look_fine(self):
        # Test A figures: 764,000 then 723,000
        self.assertEqual(self.verdict(['764000', '723000']), LOOKS_PER_IPC)

    def test_cumulative_whose_sum_overshoots_is_likely(self):
        # cumulative 1.0M, 1.8M, 2.5M add up to 5.3M > 2.6M
        self.assertEqual(self.verdict(['1000000', '1800000', '2500000']), LIKELY_CUMULATIVE)

    def test_rising_amounts_within_contract_are_only_possible(self):
        self.assertEqual(self.verdict(['300000', '500000']), POSSIBLY_CUMULATIVE)

    def test_sum_over_contract_without_rising_amounts(self):
        self.assertEqual(self.verdict(['2000000', '1500000']), OVER_CONTRACT)

    def test_equal_amounts_are_not_rising(self):
        self.assertEqual(self.verdict(['500000', '500000']), LOOKS_PER_IPC)

    def test_implied_per_ipc_amounts(self):
        self.assertEqual(
            implied_per_ipc_amounts(['100', '250', '400']),
            [Decimal('100'), Decimal('150'), Decimal('150')],
        )


class DeductionCheckTests(SimpleTestCase):
    def test_gross_amount_has_5_and_20_percent_ratios(self):
        ret, adv, flag = deduction_check('100000', '5000', '20000')
        self.assertEqual((ret, adv, flag), (Decimal('5'), Decimal('20'), ''))

    def test_bidimo_certificate_3_ratios_are_gross(self):
        # executed to date 103,413,422.06: retention 5,170,671.10, advance repaid 20,682,684.41
        ret, adv, flag = deduction_check('103413422.06', '5170671.10', '20682684.41')
        self.assertEqual(flag, '')
        self.assertAlmostEqual(float(ret), 5.0, places=3)
        self.assertAlmostEqual(float(adv), 20.0, places=3)

    def test_net_looking_amount_is_flagged(self):
        # gross 100,000 -> net 75,000 after 5,000 retention and 20,000 advance recovery
        ret, adv, flag = deduction_check('75000', '5000', '20000')
        self.assertEqual(flag, LOOKS_NET)
        self.assertAlmostEqual(float(ret), 6.667, places=3)
        self.assertAlmostEqual(float(adv), 26.667, places=3)

    def test_one_ratio_near_its_rate_is_not_flagged(self):
        self.assertEqual(deduction_check('100000', '5000', '0')[2], '')
        self.assertEqual(deduction_check('100000', '0', '20000')[2], '')

    def test_tolerance_is_half_a_percentage_point(self):
        self.assertEqual(deduction_check('100000', '5400', '1000')[2], '')   # 5.4%
        self.assertEqual(deduction_check('100000', '5600', '1000')[2], LOOKS_NET)  # 5.6%

    def test_no_deductions_recorded_cannot_be_judged(self):
        self.assertEqual(deduction_check('100000', '0', '0')[2], NO_DEDUCTIONS)

    def test_zero_certified_amount_has_no_ratios(self):
        self.assertEqual(deduction_check('0', '0', '0'), (None, None, ''))

    def test_contract_rates_override_the_defaults(self):
        self.assertEqual(deduction_check('100000', '10000', '30000', '10', '30')[2], '')
        self.assertEqual(deduction_check('100000', '5000', '20000', '10', '30')[2], LOOKS_NET)


class ReportCommandTests(TestCase):
    def test_report_shows_ratios_and_flags_net_looking_ipcs(self):
        contract = make_contract('50000000.00', number='NET-1')
        gross = make_ipc(contract, 'IPC1', '100000')
        gross.retention_amount, gross.advance_deduction = Decimal('5000'), Decimal('20000')
        gross.save()
        net = make_ipc(contract, 'IPC2', '75000')
        net.retention_amount, net.advance_deduction = Decimal('5000'), Decimal('20000')
        net.save()

        report = self.run_report('--contract', 'NET-1')

        self.assertIn('Ret %', report)
        self.assertIn('Adv %', report)
        self.assertIn('5.00', report)
        self.assertIn('26.67', report)
        self.assertEqual(report.count(LOOKS_NET), 1)
        self.assertIn('1 IPC(s) where certified_amount may be net', report)
        self.assertIn('IPCs that may be net of retention/advance: 1 of 2', report)

    def run_report(self, *args):
        out = StringIO()
        call_command('report_ipc_amounts', *args, stdout=out)
        return out.getvalue()

    def test_flags_cumulative_contract_and_is_read_only(self):
        cumulative = make_contract('2600000.00', number='CUM-1')
        for n, amt in (('IPC1', '1000000'), ('IPC2', '1800000'), ('IPC3', '2500000')):
            make_ipc(cumulative, n, amt)
        fine = make_contract('2600000.00', number='OK-1')
        make_ipc(fine, 'IPC1', '764000')
        make_ipc(fine, 'IPC2', '723000')

        before = list(IPC.objects.order_by('pk').values_list('pk', 'certified_amount'))
        report = self.run_report()
        after = list(IPC.objects.order_by('pk').values_list('pk', 'certified_amount'))

        self.assertEqual(before, after)
        self.assertIn('Contract CUM-1', report)
        self.assertIn(LIKELY_CUMULATIVE, report)
        self.assertIn('If cumulative: own amount', report)
        self.assertIn('Contract OK-1', report)
        self.assertIn(LOOKS_PER_IPC, report)
        self.assertIn('nothing was changed', report)

    def test_numeric_order_puts_ipc10_after_ipc2(self):
        contract = make_contract('50000000.00', number='ORD-1')
        make_ipc(contract, 'IPC10', '10')
        make_ipc(contract, 'IPC2', '2')
        make_ipc(contract, 'IPC1', '1')
        report = self.run_report('--contract', 'ORD-1')
        self.assertLess(report.index('IPC1 '), report.index('IPC2 '))
        self.assertLess(report.index('IPC2 '), report.index('IPC10'))

    def test_only_flagged_hides_fine_contracts(self):
        fine = make_contract('2600000.00', number='OK-2')
        make_ipc(fine, 'IPC1', '764000')
        make_ipc(fine, 'IPC2', '723000')
        report = self.run_report('--only-flagged')
        self.assertNotIn('Contract OK-2', report)
        self.assertIn(f'{LOOKS_PER_IPC}: 1', report)
