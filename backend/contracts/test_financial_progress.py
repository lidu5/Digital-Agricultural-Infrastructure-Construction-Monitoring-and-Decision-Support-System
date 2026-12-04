"""
Phase 5 — financial progress reconciliation.

financial % = sum(approved IPC.certified_amount) / Contract.current_value()
(original amount + approved variation orders), capped at 100
and flagged when exceeded. Per-line financial progress counts only
reconciled (complete) IPCs; the rest is reported as unreconciled.
"""
from datetime import date
from decimal import Decimal as D

from django.test import TestCase
from rest_framework.test import APIClient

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

    def test_financial_pct_uses_current_value_including_approved_variations(self):
        data = ContractSerializer(self.contract).data
        # 1,487,000 / (2,600,000 + 400,000 approved VO) = 49.57
        self.assertEqual(D(data['financial_progress_pct']), D('49.57'))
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

    def test_progress_snapshot_uses_current_value(self):
        snap = self.contract.progress_snapshot()
        self.assertEqual(snap['contract_amount'], D('3000000.00'))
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


class ContractLevelCountsAllIPCsTests(TestCase):
    """
    Contract-level financial % counts EVERY IPC's certified_amount (the
    certificate is real money whether or not its BOQ breakdown reconciles).
    Only the per-line figure excludes pending/mismatch IPCs.
    """
    def setUp(self):
        self.contract = make_contract('200000.00')
        self.item = make_boq(self.contract)

    def test_mismatch_and_pending_ipcs_still_count_contract_level(self):
        mismatch_ipc = make_ipc(self.contract, 'IPC1', '60000')
        IPCLineItem.objects.create(
            ipc=mismatch_ipc, boq_item=self.item, quantity_this_period=D('60'))
        set_status(mismatch_ipc, 'mismatch')

        pending_ipc = make_ipc(self.contract, 'IPC2', '40000')
        IPCLineItem.objects.create(
            ipc=pending_ipc, boq_item=self.item, certified_amount_etb=D('40000'))

        data = ContractSerializer(self.contract).data
        # (60,000 + 40,000) / 200,000 = 50% — nothing excluded
        self.assertEqual(D(data['financial_progress_pct']), D('50.00'))

        # ...while the BOQ line counts none of it as reconciled
        self.item.refresh_from_db()
        self.assertEqual(self.item.cumulative_certified_etb, D('0'))
        self.assertEqual(self.item.unreconciled_certified_etb, D('100000.00'))
        self.assertEqual(self.item.financial_progress_pct, D('0'))


class OverContractAmountTests(TestCase):
    """
    Certified totals above the original contract amount (made legal by an
    approved variation order) are measured against the current value, the
    IPC save is NOT blocked, and existing ProgressRecord snapshots are frozen.
    """
    def setUp(self):
        from monitoring.models import ProgressRecord
        self.ProgressRecord = ProgressRecord
        self.user = make_user('admin')
        self.client = APIClient(HTTP_HOST='localhost')
        self.client.force_authenticate(self.user)
        self.project = make_project()
        self.contract = make_contract('100000.00', project=self.project)
        VariationOrder.objects.create(
            contract=self.contract, vo_number='VO1',
            value=D('50000'), approved_date=date(2026, 3, 1))
        self.record = ProgressRecord.objects.create(
            project=self.project, contract=self.contract, record_date=date(2026, 2, 1),
            certified_amount=D('50000'), contract_amount_snapshot=D('100000'),
            total_contract_quantity=D('100'), actual_quantity_completed=D('10'))

    def test_over_original_amount_saves_and_keeps_snapshots(self):
        # IPC taking certified to 120,000 — above contract_amount (100,000)
        # but below the revised value (150,000), so the save must pass.
        # 120,000 / 150,000 = 80% — not over the current value.
        response = self.client.post('/api/contracts/ipcs/', {
            'contract': str(self.contract.pk), 'ipc_number': 'IPC1',
            'certified_amount': '120000',
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)

        data = ContractSerializer(self.contract).data
        self.assertEqual(D(data['financial_progress_pct']), D('80.00'))
        self.assertFalse(data['financial_pct_exceeded'])

        # existing snapshot is a point-in-time record — unchanged
        self.record.refresh_from_db()
        self.assertEqual(self.record.certified_amount, D('50000'))
        self.assertEqual(self.record.contract_amount_snapshot, D('100000'))
        self.assertEqual(self.record.financial_progress_pct, D('50.0'))


class ContractListQueryCountTests(TestCase):
    """The list endpoint must stay O(1): serializer fields must not add
    per-contract queries as the table grows."""
    def setUp(self):
        self.user = make_user('admin')
        self.client = APIClient(HTTP_HOST='localhost')
        self.client.force_authenticate(self.user)

    def _make_contracts(self, count, project):
        for _ in range(count):
            contract = make_contract('100000.00', project=project)
            make_boq(contract)
            pending = make_ipc(contract, 'IPC1', '20000')
            mismatch = make_ipc(contract, 'IPC2', '30000')
            set_status(mismatch, 'mismatch')
            VariationOrder.objects.create(
                contract=contract, vo_number='VO1',
                value=D('5000'), approved_date=date(2026, 3, 1))

    def _count_list_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get('/api/contracts/contracts/')
        self.assertEqual(response.status_code, 200)
        return len(captured), response

    def test_query_count_does_not_grow_with_contracts(self):
        project = make_project()
        self._make_contracts(10, project)
        count_10, response = self._count_list_queries()
        self.assertEqual(len(response.data), 10)

        self._make_contracts(10, project)
        count_20, response = self._count_list_queries()
        self.assertEqual(len(response.data), 20)

        # Fixed-cost endpoint: main query + 4 prefetches + 1 bulk physical
        # query. If any serializer field goes back to per-contract queries
        # this equality fails.
        self.assertEqual(count_20, count_10)
        self.assertLessEqual(count_20, 10)

        # and the new fields actually arrive
        row = response.data[0]
        self.assertEqual(row['ipcs_boq_pending_count'], 1)
        self.assertEqual(row['ipcs_boq_mismatch_count'], 1)
        self.assertEqual(D(row['approved_variation_orders_total']), D('5000'))
        # 50,000 certified / (100,000 + 5,000 approved VO)
        self.assertEqual(D(row['financial_progress_pct']), D('47.62'))


class ProjectRollupTests(TestCase):
    def test_measured_progress_uses_current_value_and_flags(self):
        project = make_project()
        contract = make_contract('2600000.00', project=project)
        make_ipc(contract, 'IPC1', '1487000')
        VariationOrder.objects.create(
            contract=contract, vo_number='VO1',
            value=D('400000'), approved_date=date(2026, 3, 1))

        measured = project.measured_progress()
        self.assertEqual(measured['financial'], D('49.57'))  # / 3,000,000 current value
        self.assertFalse(measured['financial_exceeded'])
        self.assertEqual(measured['approved_variation_orders_total'], D('400000'))

    def test_measured_progress_caps_and_flags_over_100(self):
        project = make_project()
        contract = make_contract('100000.00', project=project)
        make_ipc(contract, 'IPC1', '150000')
        measured = project.measured_progress()
        self.assertEqual(measured['financial'], D('100.00'))
        self.assertTrue(measured['financial_exceeded'])
