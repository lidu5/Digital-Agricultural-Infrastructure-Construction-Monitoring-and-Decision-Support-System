"""
Phase 4 — IPC BOQ breakdown: GET payload, PUT save rules, cap check counting
later IPCs, edit rules (pending / unpaid / paid-admin+reason), status
recompute on certified_amount changes, and IPC deletion consistency.
"""
from decimal import Decimal as D

from django.test import TestCase
from rest_framework.test import APIClient

from contracts.factories import make_contract, make_ipc, make_user
from contracts.models import (
    BOQItem, BOQSection, IPCBreakdownRevision, IPCLineItem, PhysicalProgress,
)


def make_boq(contract, rows):
    """rows: (item_no, unit, quantity, unit_rate) -> {item_no: BOQItem}"""
    section = BOQSection.objects.create(contract=contract, code='1', title='General')
    items = {}
    for item_no, unit, qty, rate in rows:
        items[item_no] = BOQItem.objects.create(
            contract=contract, section=section, item_no=item_no,
            description=f'Item {item_no}', unit=unit,
            quantity=D(qty), unit_rate_etb=D(rate),
        )
    return items


class IPCBreakdownBase(TestCase):
    def setUp(self):
        self.user = make_user('admin')
        self.client = APIClient(HTTP_HOST='localhost')
        self.client.force_authenticate(self.user)
        self.contract = make_contract()
        self.items = make_boq(self.contract, [
            ('1.1', 'm3', '100', '1000'),   # total 100,000
            ('1.2', 'LS', '1', '5000'),     # total 5,000
        ])
        self.ipc1 = make_ipc(self.contract, 'IPC1', '45000')
        self.ipc2 = make_ipc(self.contract, 'IPC2', '20000')
        self.url = f'/api/contracts/ipcs/{self.ipc1.pk}/boq-breakdown/'

    def put_lines(self, ipc, lines, reason='', user=None):
        if user is not None:
            self.client.force_authenticate(user)
        response = self.client.put(
            f'/api/contracts/ipcs/{ipc.pk}/boq-breakdown/',
            {'lines': lines, 'reason': reason}, format='json')
        return response


class GetBreakdownTests(IPCBreakdownBase):
    def test_empty_breakdown_lists_every_line_pending(self):
        data = self.client.get(self.url).data
        self.assertEqual(data['boq_status'], 'pending')
        self.assertEqual(data['verdict'], 'pending')
        self.assertEqual(len(data['lines']), 2)
        line = data['lines'][0]
        for key in ('contract_quantity', 'previous_cumulative_qty', 'quantity_this_period',
                    'amount_this_period', 'new_cumulative_qty', 'remaining_qty',
                    'financial_progress_pct'):
            self.assertIn(key, line)

    def test_earlier_ipc_counts_by_sequence_not_creation(self):
        # IPC2 was created after IPC1 (sequences 2 > 1); its quantity must
        # appear as 'later', never as 'previous', on IPC1.
        IPCLineItem.objects.create(ipc=self.ipc2, boq_item=self.items['1.1'],
                                   quantity_this_period=D('10'))
        data = self.client.get(self.url).data
        line = next(l for l in data['lines'] if l['item_no'] == '1.1')
        self.assertEqual(D(line['previous_cumulative_qty']), D('0'))
        self.assertEqual(D(line['later_cumulative_qty']), D('10'))

    def test_filled_line_shows_all_columns(self):
        IPCLineItem.objects.create(ipc=self.ipc1, boq_item=self.items['1.1'],
                                   quantity_this_period=D('45'))
        self.ipc1.certified_amount = D('45000')
        self.ipc1.save()
        data = self.client.get(self.url).data
        line = next(l for l in data['lines'] if l['item_no'] == '1.1')
        self.assertEqual(D(line['quantity_this_period']), D('45'))
        self.assertEqual(D(line['amount_this_period']), D('45000.00'))
        self.assertEqual(D(line['new_cumulative_qty']), D('45'))
        self.assertEqual(D(line['remaining_qty']), D('55'))
        self.assertEqual(D(line['financial_progress_pct']), D('45'))
        self.assertEqual(D(data['totals']['difference']), D('0.00'))
        self.assertEqual(data['boq_status'], 'complete')
        self.assertEqual(data['verdict'], 'green')


class PutBreakdownTests(IPCBreakdownBase):
    def test_first_fill_saves_and_marks_complete(self):
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['verdict'], 'green')
        self.assertEqual(D(response.data['difference']), D('0.00'))
        self.ipc1.refresh_from_db()
        self.assertEqual(self.ipc1.boq_status, 'complete')
        self.assertEqual(self.ipc1.boq_difference, D('0.00'))

    def test_one_etb_tolerance_is_complete(self):
        self.ipc1.certified_amount = D('45000.60')
        self.ipc1.save()
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])
        self.assertEqual(response.data['verdict'], 'green')
        self.ipc1.refresh_from_db()
        self.assertEqual(self.ipc1.boq_status, 'complete')
        self.assertEqual(self.ipc1.boq_difference, D('-0.60'))

    def test_mismatch_saves_with_warning_verdict(self):
        self.ipc1.certified_amount = D('50000')
        self.ipc1.save()
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['verdict'], 'warning')
        self.ipc1.refresh_from_db()
        self.assertEqual(self.ipc1.boq_status, 'mismatch')
        self.assertEqual(self.ipc1.boq_difference, D('-5000.00'))

    def test_ls_fraction_between_zero_and_one_allowed(self):
        self.ipc1.certified_amount = D('2500')
        self.ipc1.save()
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.2'].pk), 'quantity_this_period': '0.5'},
        ])
        self.assertEqual(response.status_code, 200, response.data)
        row = IPCLineItem.objects.get(ipc=self.ipc1, boq_item=self.items['1.2'])
        self.assertEqual(row.quantity_this_period, D('0.5'))
        self.assertEqual(row.certified_amount_etb, D('2500.00'))

    def test_negative_quantity_rejected(self):
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '-1'},
        ])
        self.assertEqual(response.status_code, 400)

    def test_cap_violation_counts_later_ipcs(self):
        # IPC2 already claims 70 of the 100 m3. IPC1 asking for 40 would
        # push the total to 110 -> rejected with the offending line listed.
        IPCLineItem.objects.create(ipc=self.ipc2, boq_item=self.items['1.1'],
                                   quantity_this_period=D('70'))
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '40'},
        ])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['lines'][0]['item_no'], '1.1')
        self.assertEqual(D(response.data['lines'][0]['allowed_qty']), D('30'))
        self.assertFalse(IPCLineItem.objects.filter(ipc=self.ipc1).exists())

    def test_atomic_save_rolls_back_when_one_line_is_bad(self):
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '10'},
            {'boq_item': str(self.items['1.2'].pk), 'quantity_this_period': '5'},  # over cap (1)
        ])
        self.assertEqual(response.status_code, 400)
        self.assertFalse(IPCLineItem.objects.filter(ipc=self.ipc1).exists())

    def test_boq_rows_are_locked_during_save(self):
        # select_for_update() is invoked inside the save transaction so two
        # simultaneous saves cannot together exceed a BOQ quantity.
        from unittest.mock import patch
        from django.db.models import QuerySet
        calls = []
        original = QuerySet.select_for_update

        def spy(self, *args, **kwargs):
            calls.append(True)
            return original(self, *args, **kwargs)

        with patch.object(QuerySet, 'select_for_update', spy):
            response = self.put_lines(self.ipc1, [
                {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
            ])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(calls)


class EditRuleTests(IPCBreakdownBase):
    def fill(self, ipc=None):
        ipc = ipc or self.ipc1
        return self.put_lines(ipc, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])

    def test_edit_filled_unpaid_allowed_without_reason(self):
        self.fill()
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '40'},
        ])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(IPCBreakdownRevision.objects.filter(ipc=self.ipc1).exists())

    def test_edit_paid_requires_admin_and_reason(self):
        self.fill()
        IPCLineItem.objects.get(ipc=self.ipc1)  # sanity
        self.ipc1.paid_amount = D('45000')
        self.ipc1.save()

        # non-admin -> denied
        viewer = make_user('national_viewer')
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '40'},
        ], reason='fix', user=viewer)
        self.assertEqual(response.status_code, 403)

        # admin without reason -> clear 400, nothing saved
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '40'},
        ], user=self.user)
        self.assertEqual(response.status_code, 400)
        self.assertIn('reason', response.data)
        self.assertIn('required when editing a paid IPC', str(response.data['reason']))
        row = IPCLineItem.objects.get(ipc=self.ipc1, boq_item=self.items['1.1'])
        self.assertEqual(row.quantity_this_period, D('45'))
        self.assertFalse(IPCBreakdownRevision.objects.filter(ipc=self.ipc1).exists())

        # admin with reason -> 200, revision stored
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '40'},
        ], reason='correction after payment', user=self.user)
        self.assertEqual(response.status_code, 200, response.data)
        revision = IPCBreakdownRevision.objects.get(ipc=self.ipc1)
        self.assertEqual(revision.reason, 'correction after payment')
        self.assertEqual(revision.total_after, D('40000.00'))


class StatusRecomputeTests(IPCBreakdownBase):
    def test_certified_amount_change_flips_status(self):
        self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])
        self.ipc1.refresh_from_db()
        self.assertEqual(self.ipc1.boq_status, 'complete')
        # certified_amount edited afterwards -> mismatch, no re-save of lines
        self.ipc1.certified_amount = D('60000')
        self.ipc1.save()
        self.ipc1.refresh_from_db()
        self.assertEqual(self.ipc1.boq_status, 'mismatch')
        self.assertEqual(self.ipc1.boq_difference, D('-15000.00'))

    def test_deleting_earlier_ipc_keeps_later_consistent(self):
        self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])
        IPCLineItem.objects.create(ipc=self.ipc2, boq_item=self.items['1.1'],
                                   quantity_this_period=D('10'))
        self.ipc1.delete()
        data = self.client.get(f'/api/contracts/ipcs/{self.ipc2.pk}/boq-breakdown/').data
        line = next(l for l in data['lines'] if l['item_no'] == '1.1')
        # IPC2's 'previous' is now 0 (IPC1 gone) — its own 10 still stands.
        self.assertEqual(D(line['previous_cumulative_qty']), D('0'))
        self.assertEqual(D(line['new_cumulative_qty']), D('10'))


class LinkCheckTests(IPCBreakdownBase):
    def test_ipc_qty_above_measured_qty_warns_not_blocks(self):
        PhysicalProgress.objects.create(
            boq_item=self.items['1.1'], record_date='2026-06-10',
            actual_qty_completed=D('30'), approved_date='2026-06-10',
        )
        response = self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])
        self.assertEqual(response.status_code, 200)
        data = self.client.get(self.url).data
        self.assertTrue(any('exceeds the latest measured' in w for w in data['warnings']))
        # warning downgrades the verdict
        self.assertEqual(data['verdict'], 'warning')

    def test_mismatched_lines_flag_unreconciled(self):
        self.ipc1.certified_amount = D('9999')
        self.ipc1.save()
        self.put_lines(self.ipc1, [
            {'boq_item': str(self.items['1.1'].pk), 'quantity_this_period': '45'},
        ])
        data = self.client.get(self.url).data
        self.assertTrue(all(l['unreconciled'] for l in data['lines']))
