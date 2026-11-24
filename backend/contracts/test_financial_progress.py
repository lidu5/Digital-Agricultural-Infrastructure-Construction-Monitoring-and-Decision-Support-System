"""
Phase 5 — financial progress reconciliation.

financial % = sum(IPC.certified_amount) / Contract.contract_amount
(original amount, approved variation orders NOT included), capped at 100
and flagged when exceeded. Per-line financial progress counts only
reconciled (complete) IPCs; the rest is reported as unreconciled.
"""
from datetime import date
from decimal import Decimal as D

from django.test import TestCase

from contracts.factories import make_contract, make_ipc, make_project, make_user
from contracts.models import (
    BOQItem, BOQSection, IPC, IPCLineItem, VariationOrder,
)
from contracts.serializers import ContractSerializer


def make_boq(contract):
    section = BOQSection.objects.create(contract=contract, code='1', title='General')
    return BOQItem.objects.create(
        contract=contract, section=section, item_no='1.1',
        description='Item', unit='m3', quantity=D('100'), unit_rate_etb=D('1000'),
    )


def set_status(ipc, status):
    IPC.objects.filter(pk=ipc.pk).update(boq_status=status)
    ipc.refresh_from_db()


class ContractSerializerFinancialTests(TestCase):
    def setUp(self):
        self.contract = make_contract('2600000.00')
        make_ipc(self.contract, 'IPC1', '764000', ipc_date=date(2026, 2, 1))
        make_ipc(self.contract, 'IPC2', '723000', ipc_date=date(2026, 4, 1))
        VariationOrder.objects.create(
            contract=self.contract, vo_number='VO1',
            value=D('400000'), approved_date=date(2026, 3, 1))

    def test_financial_pct_uses_contract_amount_not_current_value(self):
        data = ContractSerializer(self.contract).data
        # 1,487,000 / 2,600,000 = 57.19 — the approved VO (400,000) must NOT
        # widen the denominator (that would give 49.57).
        self.assertEqual(D(data['financial_progress_pct']), D('57.19'))
        self.assertEqual(D(data['approved_variation_orders_total']), D('400000'))
        self.assertFalse(data['financial_pct_exceeded'])

    def test_over_contract_amount_is_capped_and_flagged(self):
        make_ipc(self.contract, 'IPC3', '2000000', ipc_date=date(2026, 5, 1))
        data = ContractSerializer(self.contract).data
        self.assertEqual(D(data['financial_progress_pct']), D('100.00'))
        self.assertTrue(data['financial_pct_exceeded'])

    def test_ipc_boq_status_counts(self):
        pending, mismatch = self.contract.ipcs.order_by('sequence')
        set_status(pending, 'complete')
        set_status(mismatch, 'mismatch')
        extra = make_ipc(self.contract, 'IPC3', '1000')
        data = ContractSerializer(self.contract).data
        self.assertEqual(data['ipcs_boq_pending_count'], 1)   # IPC3 still pending
        self.assertEqual(data['ipcs_boq_mismatch_count'], 1)

    def test_progress_snapshot_uses_contract_amount(self):
        snap = self.contract.progress_snapshot()
        self.assertEqual(snap['contract_amount'], D('2600000.00'))
        self.assertEqual(snap['certified_amount'], D('1487000.00'))


class PerLineReconciliationTests(TestCase):
    def setUp(self):
        self.contract = make_contract()
        self.item = make_boq(self.contract)

    def test_only_reconciled_ipcs_count_in_line_progress(self):
        complete_ipc = make_ipc(self.contract, 'IPC1', '45000')
        IPCLineItem.objects.create(
            ipc=complete_ipc, boq_item=self.item, quantity_this_period=D('45'))
        set_status(complete_ipc, 'complete')

        mismatch_ipc = make_ipc(self.contract, 'IPC2', '10000')
        IPCLineItem.objects.create(
            ipc=mismatch_ipc, boq_item=self.item, quantity_this_period=D('10'))
        set_status(mismatch_ipc, 'mismatch')

        self.item.refresh_from_db()
        self.assertEqual(self.item.cumulative_certified_etb, D('45000.00'))
        self.assertEqual(self.item.unreconciled_certified_etb, D('10000.00'))
        self.assertEqual(self.item.financial_progress_pct, D('45'))  # 45k of 100k

    def test_pending_ipc_lines_are_unreconciled(self):
        pending_ipc = make_ipc(self.contract, 'IPC1', '5000')
        IPCLineItem.objects.create(
            ipc=pending_ipc, boq_item=self.item, certified_amount_etb=D('5000'))
        self.item.refresh_from_db()
        self.assertEqual(self.item.cumulative_certified_etb, D('0'))
        self.assertEqual(self.item.unreconciled_certified_etb, D('5000.00'))


class ProjectRollupTests(TestCase):
    def test_measured_progress_uses_contract_amount_and_flags(self):
        project = make_project()
        contract = make_contract('2600000.00', project=project)
        make_ipc(contract, 'IPC1', '1487000')
        VariationOrder.objects.create(
            contract=contract, vo_number='VO1',
            value=D('400000'), approved_date=date(2026, 3, 1))

        measured = project.measured_progress()
        self.assertEqual(measured['financial'], D('57.19'))  # not /3,000,000
        self.assertFalse(measured['financial_exceeded'])
        self.assertEqual(measured['approved_variation_orders_total'], D('400000'))

    def test_measured_progress_caps_and_flags_over_100(self):
        project = make_project()
        contract = make_contract('100000.00', project=project)
        make_ipc(contract, 'IPC1', '150000')
        measured = project.measured_progress()
        self.assertEqual(measured['financial'], D('100.00'))
        self.assertTrue(measured['financial_exceeded'])
