import importlib
from datetime import date
from decimal import Decimal

from django.apps import apps
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from contracts.factories import make_contract, make_ipc, make_user
from contracts.models import (
    BOQItem, BOQSection, IPC, IPCLineItem, PhysicalProgress, ipc_number_to_sequence,
)
from contracts.services.boq_weights import allocate_weights
from contracts.services.money import money

D = Decimal


class MoneyAndWeightTests(SimpleTestCase):
    def test_money_rounds_half_up(self):
        self.assertEqual(money(D('2.005')), D('2.01'))
        self.assertEqual(money(D('2.004')), D('2.00'))
        self.assertEqual(money(D('-2.005')), D('-2.01'))

    def test_weights_of_test_a_boq(self):
        weights = allocate_weights([D('300000'), D('340000'), D('1300000'), D('660000')])
        self.assertEqual(weights, [D('11.5385'), D('13.0769'), D('50.0000'), D('25.3846')])
        self.assertEqual(sum(weights), D('100'))

    def test_weights_always_sum_to_exactly_100(self):
        for amounts in ([1, 1, 1], [1, 2, 4, 8, 16, 32, 64], [333, 333, 334], [7] * 13):
            weights = allocate_weights([D(a) for a in amounts])
            self.assertEqual(sum(weights), D('100'), amounts)

    def test_weights_of_empty_or_zero_boq(self):
        self.assertEqual(allocate_weights([]), [])
        self.assertEqual(allocate_weights([D('0'), D('0')]), [D('0'), D('0')])

    def test_ipc_number_to_sequence(self):
        self.assertEqual(ipc_number_to_sequence('IPC10'), 10)
        self.assertEqual(ipc_number_to_sequence('ipc2'), 2)
        self.assertIsNone(ipc_number_to_sequence('final'))


class BackfillHelpersTests(SimpleTestCase):
    def test_natural_key_orders_1_1_2_before_1_1_10(self):
        migration = importlib.import_module('contracts.migrations.0011_backfill_sequence_and_sort_order')
        codes = ['1.1.10', '1.1.2', '1.10.1', '1.2.1', '1.1.1']
        self.assertEqual(
            sorted(codes, key=migration.natural_key),
            ['1.1.1', '1.1.2', '1.1.10', '1.2.1', '1.10.1'],
        )


def make_test_a_boq(contract):
    """Test A: Mobilization LS, Excavation m3, Masonry m3, Plastering m2 = 2,600,000."""
    bill = BOQSection.objects.create(contract=contract, code='1', title='Bill 1', sort_order=1)
    items = {}
    for order, (no, desc, unit, qty, rate) in enumerate([
        ('1.1.1', 'Mobilization', 'LS', '1', '300000'),
        ('1.1.2', 'Soil excavation', 'm3', '1000', '340'),
        ('1.1.3', 'Stone masonry', 'm3', '200', '6500'),
        ('1.1.4', 'Plastering', 'm2', '1500', '440'),
    ], start=1):
        items[no] = BOQItem.objects.create(
            contract=contract, section=bill, item_no=no, description=desc,
            unit=unit, quantity=D(qty), unit_rate_etb=D(rate), sort_order=order,
        )
    return items


class BOQItemTests(TestCase):
    def test_total_is_quantity_times_rate_and_weights_are_computed(self):
        contract = make_contract('2600000.00')
        items = make_test_a_boq(contract)
        for item in items.values():
            item.refresh_from_db()
        self.assertEqual(items['1.1.3'].total_price_etb, D('1300000.00'))
        self.assertEqual(
            [items[k].weight_pct for k in ('1.1.1', '1.1.2', '1.1.3', '1.1.4')],
            [D('11.5385'), D('13.0769'), D('50.0000'), D('25.3846')],
        )

    def test_typed_total_is_overwritten(self):
        contract = make_contract()
        items = make_test_a_boq(contract)
        item = items['1.1.2']
        item.total_price_etb = D('1.00')
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.total_price_etb, D('340000.00'))

    def test_weights_recomputed_when_quantity_changes_and_on_delete(self):
        contract = make_contract()
        items = make_test_a_boq(contract)
        masonry = items['1.1.3']
        masonry.quantity = D('100')
        masonry.save()
        total = sum(BOQItem.objects.filter(contract=contract).values_list('weight_pct', flat=True))
        self.assertEqual(total, D('100'))
        masonry.refresh_from_db()
        self.assertEqual(masonry.total_price_etb, D('650000.00'))

        items['1.1.4'].delete()
        total = sum(BOQItem.objects.filter(contract=contract).values_list('weight_pct', flat=True))
        self.assertEqual(total, D('100'))

    def test_items_follow_sort_order_not_text_order(self):
        contract = make_contract()
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill', sort_order=1)
        for order, no in enumerate(['1.1.2', '1.1.10'], start=1):
            BOQItem.objects.create(
                contract=contract, section=bill, item_no=no, description=no,
                unit='m', quantity=D('1'), unit_rate_etb=D('10'), sort_order=order,
            )
        self.assertEqual(
            list(BOQItem.objects.filter(contract=contract).values_list('item_no', flat=True)),
            ['1.1.2', '1.1.10'],
        )


class IPCTests(TestCase):
    def test_sequence_is_assigned_from_number_and_orders_ipc10_after_ipc2(self):
        contract = make_contract()
        for number in ('IPC10', 'IPC2', 'IPC1'):
            make_ipc(contract, number, '1')
        self.assertEqual(
            list(IPC.objects.filter(contract=contract).values_list('ipc_number', flat=True)),
            ['IPC1', 'IPC2', 'IPC10'],
        )

    def test_unnumbered_ipc_gets_next_sequence(self):
        contract = make_contract()
        make_ipc(contract, 'IPC3', '1')
        final = make_ipc(contract, 'Final', '1')
        self.assertEqual(final.sequence, 4)

    def test_new_ipc_starts_pending(self):
        ipc = make_ipc(make_contract(), 'IPC1', '764000')
        self.assertEqual(ipc.boq_status, 'pending')
        self.assertIsNone(ipc.boq_difference)

    def test_backfill_numbers_existing_ipcs_and_resolves_clashes(self):
        migration = importlib.import_module('contracts.migrations.0011_backfill_sequence_and_sort_order')
        contract = make_contract()
        rows = [IPC(contract=contract, ipc_number=n, sequence=0) for n in ('IPC5', 'ipc5', 'IPC2', 'Final')]
        IPC.objects.bulk_create(rows)  # bypasses save(), like pre-migration rows
        migration.backfill(apps, None)
        by_number = dict(IPC.objects.filter(contract=contract).values_list('ipc_number', 'sequence'))
        self.assertEqual(by_number['IPC2'], 2)
        self.assertEqual({by_number['IPC5'], by_number['ipc5']}, {5, 6})
        self.assertEqual(by_number['Final'], 7)

    def test_backfill_sets_sort_order_in_natural_order(self):
        migration = importlib.import_module('contracts.migrations.0011_backfill_sequence_and_sort_order')
        contract = make_contract()
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        BOQItem.objects.bulk_create([
            BOQItem(contract=contract, section=bill, item_no=no, description=no, unit='m',
                    quantity=D('1'), unit_rate_etb=D('1'), total_price_etb=D('1'), weight_pct=D('0'))
            for no in ('1.1.10', '1.1.2', '1.1.1')
        ])
        migration.backfill(apps, None)
        ordered = BOQItem.objects.filter(contract=contract).order_by('sort_order').values_list('item_no', flat=True)
        self.assertEqual(list(ordered), ['1.1.1', '1.1.2', '1.1.10'])


class BackfillRerunTests(TestCase):
    """Migration 0011 must be safe to run again."""

    def migration(self):
        return importlib.import_module('contracts.migrations.0011_backfill_sequence_and_sort_order')

    def snapshot(self, contract):
        return (
            sorted(IPC.objects.filter(contract=contract).values_list('ipc_number', 'sequence')),
            sorted(BOQSection.objects.filter(contract=contract).values_list('code', 'sort_order')),
            sorted(BOQItem.objects.filter(contract=contract).values_list('item_no', 'sort_order')),
        )

    def make_legacy_rows(self, contract):
        IPC.objects.bulk_create([IPC(contract=contract, ipc_number=n, sequence=0)
                                 for n in ('IPC5', 'ipc5', 'IPC2', 'Final')])
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        BOQItem.objects.bulk_create([
            BOQItem(contract=contract, section=bill, item_no=no, description=no, unit='m',
                    quantity=D('1'), unit_rate_etb=D('1'), total_price_etb=D('1'), weight_pct=D('0'))
            for no in ('1.1.10', '1.1.2', '1.1.1')
        ])

    def test_running_twice_changes_nothing(self):
        contract = make_contract()
        self.make_legacy_rows(contract)
        self.migration().backfill(apps, None)
        first = self.snapshot(contract)
        self.migration().backfill(apps, None)
        self.assertEqual(self.snapshot(contract), first)

    def test_existing_positions_are_never_reordered(self):
        contract = make_contract()
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        # an imported BOQ keeps sheet order, which differs from natural order
        for position, no in ((1, '1.1.2'), (2, '1.1.1')):
            BOQItem.objects.create(contract=contract, section=bill, item_no=no, description=no,
                                   unit='m', quantity=D('1'), unit_rate_etb=D('1'), sort_order=position)
        make_ipc(contract, 'IPC3', '1')
        before = self.snapshot(contract)
        self.migration().backfill(apps, None)
        self.assertEqual(self.snapshot(contract), before)

    def test_unset_rows_are_appended_after_existing_ones(self):
        contract = make_contract()
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        BOQItem.objects.create(contract=contract, section=bill, item_no='1.1.1', description='a',
                               unit='m', quantity=D('1'), unit_rate_etb=D('1'), sort_order=7)
        BOQItem.objects.bulk_create([
            BOQItem(contract=contract, section=bill, item_no='1.1.2', description='b', unit='m',
                    quantity=D('1'), unit_rate_etb=D('1'), total_price_etb=D('1'), weight_pct=D('0')),
        ])
        self.migration().backfill(apps, None)
        orders = dict(BOQItem.objects.filter(contract=contract).values_list('item_no', 'sort_order'))
        self.assertEqual(orders, {'1.1.1': 7, '1.1.2': 8})


class SortOrderAssignmentTests(TestCase):
    def test_new_rows_without_sort_order_go_to_the_end(self):
        contract = make_contract()
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        other = BOQSection.objects.create(contract=contract, code='2', title='Bill 2')
        self.assertEqual((bill.sort_order, other.sort_order), (1, 2))
        first = BOQItem.objects.create(contract=contract, section=bill, item_no='1.1.1', description='a',
                                       unit='m', quantity=D('1'), unit_rate_etb=D('1'))
        second = BOQItem.objects.create(contract=contract, section=bill, item_no='1.1.2', description='b',
                                        unit='m', quantity=D('1'), unit_rate_etb=D('1'))
        self.assertEqual((first.sort_order, second.sort_order), (1, 2))


class IPCLineItemTests(TestCase):
    def test_amount_is_quantity_times_rate_and_legacy_rows_keep_typed_amount(self):
        contract = make_contract()
        items = make_test_a_boq(contract)
        ipc = make_ipc(contract, 'IPC1', '764000')

        line = IPCLineItem.objects.create(
            ipc=ipc, boq_item=items['1.1.3'], quantity_this_period=D('40'),
            certified_amount_etb=D('1'),  # typed value is ignored
        )
        self.assertEqual(line.certified_amount_etb, D('260000.00'))

        legacy = IPCLineItem.objects.create(
            ipc=ipc, boq_item=items['1.1.1'], certified_amount_etb=D('123456.78'),
        )
        legacy.refresh_from_db()
        self.assertIsNone(legacy.quantity_this_period)
        self.assertEqual(legacy.certified_amount_etb, D('123456.78'))
        self.assertEqual(ipc.boq_status, 'pending')

    def test_line_amount_rounds_half_up(self):
        contract = make_contract()
        bill = BOQSection.objects.create(contract=contract, code='1', title='Bill')
        item = BOQItem.objects.create(
            contract=contract, section=bill, item_no='1.1.1', description='x', unit='m',
            quantity=D('10'), unit_rate_etb=D('0.35'))
        ipc = make_ipc(contract, 'IPC1', '1')
        line = IPCLineItem.objects.create(ipc=ipc, boq_item=item, quantity_this_period=D('0.5'))
        self.assertEqual(line.certified_amount_etb, D('0.18'))  # 0.175 -> 0.18


class PhysicalProgressTests(TestCase):
    def setUp(self):
        self.contract = make_contract()
        self.masonry = make_test_a_boq(self.contract)['1.1.3']
        self.masonry.refresh_from_db()
        self.user = make_user()

    def record(self, day, qty):
        return PhysicalProgress.objects.create(
            boq_item=self.masonry, record_date=date(2026, 3, day),
            actual_qty_completed=D(qty), recorded_by=self.user,
            approved_date=date(2026, 3, day),
        )

    def test_cumulative_quantity_cannot_decrease(self):
        self.record(1, '30')
        with self.assertRaises(ValidationError):
            self.record(5, '25')

    def test_cumulative_quantity_cannot_exceed_a_later_record(self):
        self.record(10, '50')
        with self.assertRaises(ValidationError):
            self.record(5, '60')

    def test_same_quantity_again_is_allowed(self):
        self.record(1, '30')
        self.record(5, '30')

    def test_over_quantity_is_flagged_and_progress_capped_at_100(self):
        entry = self.record(1, '210')
        self.assertTrue(entry.exceeds_contract_qty)
        self.assertEqual(entry.qty_completion_pct, D('105.0000'))
        self.assertEqual(entry.physical_progress_pct, D('50.0000'))  # capped: 100% x weight 50
        self.masonry.refresh_from_db()
        self.assertEqual(self.masonry.physical_progress_pct, D('50.0000'))

    def test_normal_quantity_is_not_flagged(self):
        self.assertFalse(self.record(1, '30').exceeds_contract_qty)
