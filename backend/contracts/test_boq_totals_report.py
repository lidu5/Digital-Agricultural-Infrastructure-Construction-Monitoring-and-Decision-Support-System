from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from contracts.factories import make_contract
from contracts.management.commands.report_boq_totals import calculated_total, find_mismatches
from contracts.models import BOQItem, BOQSection

D = Decimal


class FindMismatchesTests(SimpleTestCase):
    def row(self, qty, rate, total):
        return {'item_no': '1.1.1', 'quantity': D(qty), 'unit_rate_etb': D(rate), 'total_price_etb': D(total)}

    def test_matching_total_is_not_reported(self):
        self.assertEqual(find_mismatches([self.row('200', '6500', '1300000.00')]), [])

    def test_rounding_uses_half_up(self):
        self.assertEqual(calculated_total(D('0.5'), D('0.35')), D('0.18'))
        self.assertEqual(find_mismatches([self.row('0.5', '0.35', '0.18')]), [])

    def test_differing_total_is_reported_with_difference(self):
        rows = find_mismatches([self.row('10', '5', '55.00')])
        self.assertEqual(len(rows), 1)
        _, stored, calculated, diff = rows[0]
        self.assertEqual((stored, calculated, diff), (D('55.00'), D('50.00'), D('5.00')))


class ReportBoqTotalsCommandTests(TestCase):
    def run_report(self, *args):
        out = StringIO()
        call_command('report_boq_totals', *args, stdout=out)
        return out.getvalue()

    def test_lists_legacy_mismatch_and_changes_nothing(self):
        contract = make_contract(number='LEG-1')
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        # legacy rows were saved before totals were enforced, so bypass save()
        BOQItem.objects.bulk_create([
            BOQItem(contract=contract, section=bill, item_no='1.1.1', description='ok', unit='m',
                    quantity=D('10'), unit_rate_etb=D('5'), total_price_etb=D('50.00'), weight_pct=D('50')),
            BOQItem(contract=contract, section=bill, item_no='1.1.2', description='typed total', unit='LS',
                    quantity=D('1'), unit_rate_etb=D('40'), total_price_etb=D('55.00'), weight_pct=D('50')),
        ])
        before = sorted(BOQItem.objects.filter(contract=contract).values_list('item_no', 'total_price_etb'))

        report = self.run_report()

        after = sorted(BOQItem.objects.filter(contract=contract).values_list('item_no', 'total_price_etb'))
        self.assertEqual(before, after)
        self.assertIn('Contract LEG-1', report)
        self.assertIn('1.1.2', report)
        self.assertNotIn('1.1.1 ', report.split('where the stored total differs')[1])
        self.assertIn('15.00', report)  # 55.00 stored - 40.00 calculated
        self.assertIn('nothing was changed', report)

    def test_contract_without_mismatch_is_ok(self):
        contract = make_contract(number='FINE-1')
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        BOQItem.objects.create(contract=contract, section=bill, item_no='1.1.1', description='x',
                               unit='m', quantity=D('2'), unit_rate_etb=D('3'))
        report = self.run_report('--contract', 'FINE-1')
        self.assertIn('OK - every stored total equals quantity x rate.', report)
        self.assertIn('0 with mismatches', report)
