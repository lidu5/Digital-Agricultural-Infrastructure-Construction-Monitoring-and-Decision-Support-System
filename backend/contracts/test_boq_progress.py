from datetime import date
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from contracts.factories import make_contract, make_ipc, make_project, make_user
from contracts.models import BOQItem, BOQSection, IPC, PhysicalProgress, VariationOrder
from contracts.services.boq_progress import contract_boq_progress, financial_progress, physical_progress
from contracts.test_phase1_models import make_test_a_boq

D = Decimal


def record(item, day, qty, month=3, approved=True):
    return PhysicalProgress.objects.create(
        boq_item=item, record_date=date(2026, month, day), actual_qty_completed=D(qty),
        approved_date=date(2026, month, day) if approved else None)


class PhysicalProgressRollupTests(TestCase):
    """Test A weights: mobilization 11.5385, excavation 13.0769, masonry 50, plastering 25.3846."""

    def setUp(self):
        self.contract = make_contract('2600000.00')
        self.items = make_test_a_boq(self.contract)
        for item in self.items.values():
            item.refresh_from_db()

    def physical(self, **kwargs):
        return physical_progress(self.contract, **kwargs)

    def test_contract_without_boq_has_no_measured_progress(self):
        result = physical_progress(make_contract(), None)
        self.assertFalse(result['has_boq'])
        self.assertIsNone(result['physical_pct'])

    def test_boq_without_readings_is_zero(self):
        result = self.physical()
        self.assertEqual(result['physical_pct'], D('0.0000'))
        self.assertEqual(result['items_total'], 4)
        self.assertEqual(result['items_measured'], 0)

    def test_progress_is_weighted_by_line_amount(self):
        record(self.items['1.1.1'], 1, '1')
        record(self.items['1.1.2'], 1, '500')
        record(self.items['1.1.3'], 1, '100')
        result = self.physical()
        # 11.5385 + 13.0769 x 50% + 50 x 50% = 43.07695, rounded once at the end
        self.assertEqual(result['physical_pct'], D('43.0770'))
        self.assertEqual(result['items_measured'], 3)

    def test_everything_complete_is_exactly_100(self):
        for item, qty in zip(self.items.values(), ('1', '1000', '200', '1500')):
            record(item, 1, qty)
        self.assertEqual(self.physical()['physical_pct'], D('100.0000'))

    def test_latest_cumulative_reading_counts_not_the_sum_of_readings(self):
        record(self.items['1.1.3'], 1, '50')
        record(self.items['1.1.3'], 5, '100')
        self.assertEqual(self.physical()['physical_pct'], D('25.0000'))

    def test_as_of_ignores_later_readings(self):
        record(self.items['1.1.3'], 1, '50')
        record(self.items['1.1.3'], 5, '100')
        self.assertEqual(self.physical(as_of=date(2026, 3, 3))['physical_pct'], D('12.5000'))
        self.assertEqual(self.physical(as_of=date(2026, 3, 5))['physical_pct'], D('25.0000'))
        self.assertEqual(self.physical(as_of=date(2026, 2, 28))['physical_pct'], D('0.0000'))

    def test_over_quantity_is_listed_and_capped_at_100_percent_of_the_line(self):
        record(self.items['1.1.3'], 1, '210')
        result = self.physical()
        self.assertEqual(result['physical_pct'], D('50.0000'))
        self.assertEqual(len(result['over_quantity']), 1)
        flagged = result['over_quantity'][0]
        self.assertEqual(flagged['item_no'], '1.1.3')
        self.assertEqual(flagged['contract_qty'], D('200'))
        self.assertEqual(flagged['measured_qty'], D('210'))
        self.assertEqual(flagged['excess_qty'], D('10'))

    def test_progress_never_exceeds_100_even_with_over_quantity_everywhere(self):
        for item, qty in zip(self.items.values(), ('5', '5000', '500', '5000')):
            record(item, 1, qty)
        result = self.physical()
        self.assertEqual(result['physical_pct'], D('100.0000'))
        self.assertEqual(len(result['over_quantity']), 4)

    def test_bills_roll_up_sub_sections_into_their_bill(self):
        bill_two = BOQSection.objects.create(contract=self.contract, code='2', title='Bill 2', sort_order=2)
        sub = BOQSection.objects.create(
            contract=self.contract, code='2.1', title='Sub 2.1', parent_section=bill_two, sort_order=3)
        extra = BOQItem.objects.create(
            contract=self.contract, section=sub, item_no='2.1.1', description='Extra', unit='m',
            quantity=D('10'), unit_rate_etb=D('260000'), sort_order=5)
        record(extra, 1, '5')
        record(self.items['1.1.3'], 1, '200')

        result = self.physical()
        bills = {b['code']: b for b in result['bills']}
        self.assertEqual(list(bills), ['1', '2'])
        self.assertEqual(bills['1']['items'], 4)
        self.assertEqual(bills['2']['items'], 1)
        self.assertEqual(bills['2']['physical_pct'], D('50.0000'))
        self.assertEqual(sum(b['weight_pct'] for b in result['bills']), D('100.0000'))
        within = sum(b['contribution_pct'] for b in result['bills'])
        self.assertEqual(within, result['physical_pct'])

    def test_number_of_queries_does_not_depend_on_the_number_of_items(self):
        with self.assertNumQueries(2):
            self.physical()
        for n in range(20):
            BOQItem.objects.create(
                contract=self.contract, section=self.items['1.1.1'].section, item_no=f'9.{n}',
                description='x', unit='m', quantity=D('1'), unit_rate_etb=D('10'))
        with self.assertNumQueries(2):
            self.physical()

    def test_model_properties_agree_with_the_service(self):
        record(self.items['1.1.2'], 1, '250')
        record(self.items['1.1.3'], 1, '50')
        self.contract.refresh_from_db()
        from_snapshot = self.contract.progress_snapshot()['physical_pct']
        self.assertEqual(from_snapshot, self.physical()['physical_pct'])
        per_item = sum(i.physical_progress_pct for i in self.contract.boq_items.all())
        self.assertAlmostEqual(per_item, from_snapshot, places=3)

    def test_snapshot_uses_the_record_date(self):
        record(self.items['1.1.3'], 1, '50')
        record(self.items['1.1.3'], 20, '200')
        self.assertEqual(self.contract.progress_snapshot(date(2026, 3, 10))['physical_pct'], D('12.5000'))
        self.assertEqual(self.contract.progress_snapshot(date(2026, 3, 25))['physical_pct'], D('50.0000'))


class FinancialProgressTests(TestCase):
    def setUp(self):
        self.contract = make_contract('2600000.00')
        make_ipc(self.contract, 'IPC1', '764000', ipc_date=date(2026, 2, 1))
        make_ipc(self.contract, 'IPC2', '723000', ipc_date=date(2026, 4, 1))

    def test_certified_over_contract_amount_excluding_vat(self):
        financial = contract_boq_progress(self.contract)['financial']
        self.assertEqual(financial['certified_total'], D('1487000.00'))
        self.assertEqual(financial['contract_amount'], D('2600000.00'))
        self.assertEqual(financial['financial_pct'], D('57.19'))
        self.assertFalse(financial['exceeds_contract_amount'])

    def test_retention_and_advance_do_not_change_progress(self):
        before = contract_boq_progress(self.contract)['financial']['financial_pct']
        self.contract.ipcs.update(retention_amount=D('50000'), advance_deduction=D('100000'))
        self.assertEqual(contract_boq_progress(self.contract)['financial']['financial_pct'], before)

    def test_approved_variation_orders_widen_the_denominator(self):
        VariationOrder.objects.create(
            contract=self.contract, vo_number='VO1', value=D('400000'), approved_date=date(2026, 3, 1))
        VariationOrder.objects.create(contract=self.contract, vo_number='VO2', value=D('99'))
        self.contract.refresh_from_db()
        financial = contract_boq_progress(self.contract)['financial']
        # only the approved VO counts: 1,487,000 / (2,600,000 + 400,000) = 49.57
        self.assertEqual(financial['financial_pct'], D('49.57'))
        self.assertEqual(financial['approved_variation_orders'], D('400000'))
        self.assertEqual(financial['current_value'], D('3000000.00'))
        self.assertEqual(financial['contract_amount'], D('2600000.00'))
        self.assertEqual(self.contract.contract_amount, D('2600000.00'))

    def test_as_of_counts_only_ipcs_dated_on_or_before(self):
        self.assertEqual(contract_boq_progress(self.contract, date(2026, 3, 1))['financial']['certified_total'],
                         D('764000.00'))
        self.assertEqual(contract_boq_progress(self.contract, date(2026, 4, 1))['financial']['certified_total'],
                         D('1487000.00'))

    def test_over_contract_is_capped_at_100_and_flagged(self):
        make_ipc(self.contract, 'IPC3', '2000000', ipc_date=date(2026, 5, 1))
        financial = contract_boq_progress(self.contract)['financial']
        self.assertEqual(financial['financial_pct'], D('100.00'))
        self.assertTrue(financial['exceeds_contract_amount'])

    def test_contract_without_amount_has_no_percentage(self):
        contract = make_contract('0')
        self.assertIsNone(contract_boq_progress(contract)['financial']['financial_pct'])

    def test_no_ipcs_is_zero_percent(self):
        financial = contract_boq_progress(make_contract())['financial']
        self.assertEqual(financial['certified_total'], D('0'))
        self.assertEqual(financial['financial_pct'], D('0.00'))


class BOQProgressApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = make_project()
        cls.contract = make_contract('2600000.00', project=cls.project)
        cls.items = make_test_a_boq(cls.contract)
        record(cls.items['1.1.3'], 1, '100')
        make_ipc(cls.contract, 'IPC1', '764000')
        cls.admin = make_user('admin')
        cls.viewer = make_user('national_viewer')
        cls.own_manager = make_user('regional_manager', region=cls.project.region)
        cls.other_manager = make_user('regional_manager', region=make_project().region)

    def setUp(self):
        self.client = APIClient()
        self.url = f'/api/contracts/contracts/{self.contract.pk}/boq-progress/'

    def test_returns_physical_and_financial_progress(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['physical_pct'], '25.0000')
        self.assertEqual(response.data['financial']['financial_pct'], '29.38')
        self.assertEqual(response.data['bills'][0]['code'], '1')
        self.assertEqual(response.data['over_quantity'], [])

    def test_as_of_parameter(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(self.url, {'as_of': '2025-12-31'})
        self.assertEqual(response.data['physical_pct'], '0.0000')
        self.assertEqual(response.data['financial']['certified_total'], '0')

    def test_bad_as_of_is_a_400(self):
        self.client.force_authenticate(self.admin)
        for value in ('yesterday', '2026-13-45', '31/12/2026'):
            with self.subTest(value=value):
                response = self.client.get(self.url, {'as_of': value})
                self.assertEqual(response.status_code, 400)
                self.assertIn('YYYY-MM-DD', response.data['detail'])

    def test_readable_by_viewer_and_own_region_manager(self):
        for user in (self.viewer, self.own_manager):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_manager_of_another_region_and_anonymous_are_refused(self):
        self.client.force_authenticate(self.other_manager)
        self.assertIn(self.client.get(self.url).status_code, (403, 404))
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(self.url).status_code, (401, 403))

    def test_endpoint_is_read_only(self):
        self.client.force_authenticate(self.admin)
        for method in ('post', 'put', 'patch', 'delete'):
            with self.subTest(method=method):
                self.assertEqual(getattr(self.client, method)(self.url).status_code, 405)
        self.assertEqual(PhysicalProgress.objects.count(), 1)


class PhysicalProgressDuplicateDateApiTests(TestCase):
    """A second record for the same item and date is a clean 400, not a 500."""

    @classmethod
    def setUpTestData(cls):
        cls.contract = make_contract('2600000.00', project=make_project())
        cls.items = make_test_a_boq(cls.contract)
        cls.existing = record(cls.items['1.1.3'], 5, '100')
        cls.admin = make_user('admin')

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_duplicate_item_and_date_is_a_400_record_date_error(self):
        response = self.client.post('/api/contracts/physical-progress/', {
            'boq_item': str(self.items['1.1.3'].pk),
            'record_date': '2026-03-05',
            'actual_qty_completed': '120',
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn('record_date', response.data)
        self.assertIn('already exists', str(response.data['record_date']))
        self.assertEqual(PhysicalProgress.objects.count(), 1)

    def test_editing_the_existing_record_on_that_date_is_still_allowed(self):
        response = self.client.put(
            f'/api/contracts/physical-progress/{self.existing.pk}/',
            {
                'boq_item': str(self.items['1.1.3'].pk),
                'record_date': '2026-03-05',
                'actual_qty_completed': '150',
            },
        )
        self.assertEqual(response.status_code, 200)
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.actual_qty_completed, D('150'))


class EngineerApprovalTests(TestCase):
    """
    Engineers enter records; they only count once a manager approves them.
    An approved record is read-only for engineers.
    """

    @classmethod
    def setUpTestData(cls):
        cls.project = make_project()
        cls.contract = make_contract('2600000.00', project=cls.project)
        cls.items = make_test_a_boq(cls.contract)
        cls.engineer = make_user('engineer', region=cls.project.region)
        cls.other_engineer = make_user('engineer', region=make_project().region)
        cls.manager = make_user('regional_manager', region=cls.project.region)

    def setUp(self):
        self.client = APIClient()

    def _progress_url(self, record):
        return f'/api/contracts/physical-progress/{record.pk}/'

    def _post_record(self, **extra):
        payload = {
            'boq_item': str(self.items['1.1.3'].pk),
            'record_date': '2026-03-05',
            'actual_qty_completed': '100',
        }
        payload.update(extra)
        return self.client.post('/api/contracts/physical-progress/', payload)

    def test_engineer_entry_is_pending_and_does_not_count(self):
        self.client.force_authenticate(self.engineer)
        self.assertEqual(self._post_record().status_code, 201)
        rec = PhysicalProgress.objects.get()
        self.assertIsNone(rec.approved_date)
        self.assertEqual(physical_progress(self.contract)['physical_pct'], D('0.0000'))

    def test_manager_approval_makes_it_count(self):
        self.client.force_authenticate(self.engineer)
        self.assertEqual(self._post_record().status_code, 201)
        rec = PhysicalProgress.objects.get()
        self.client.force_authenticate(self.manager)
        self.assertEqual(
            self.client.patch(self._progress_url(rec), {'approved_date': '2026-03-06'}).status_code,
            200,
        )
        self.assertGreater(physical_progress(self.contract)['physical_pct'], D('0'))

    def test_engineer_cannot_self_approve_on_create_or_patch(self):
        self.client.force_authenticate(self.engineer)
        self.assertEqual(self._post_record(approved_date='2026-03-05').status_code, 403)
        self.assertEqual(self._post_record().status_code, 201)
        rec = PhysicalProgress.objects.get()
        self.assertEqual(
            self.client.patch(self._progress_url(rec), {'approved_date': '2026-03-06'}).status_code,
            403,
        )

    def test_engineer_can_edit_pending_but_not_approved_records(self):
        self.client.force_authenticate(self.engineer)
        self.assertEqual(self._post_record().status_code, 201)
        rec = PhysicalProgress.objects.get()
        self.assertEqual(
            self.client.put(self._progress_url(rec), {
                'boq_item': str(self.items['1.1.3'].pk),
                'record_date': '2026-03-05',
                'actual_qty_completed': '120',
            }).status_code,
            200,
        )
        rec.approved_date = date(2026, 3, 6)
        rec.save()
        self.assertEqual(
            self.client.patch(self._progress_url(rec), {'actual_qty_completed': '130'}).status_code,
            403,
        )
        self.assertEqual(self.client.delete(self._progress_url(rec)).status_code, 403)

    def test_manager_entry_counts_immediately(self):
        self.client.force_authenticate(self.manager)
        self.assertEqual(self._post_record().status_code, 201)
        self.assertGreater(physical_progress(self.contract)['physical_pct'], D('0'))

    def test_pending_ipc_does_not_count_until_approved(self):
        self.client.force_authenticate(self.engineer)
        response = self.client.post('/api/contracts/ipcs/', {
            'contract': str(self.contract.pk),
            'ipc_number': 'IPC1',
            'certified_amount': '100000',
        })
        self.assertEqual(response.status_code, 201, response.data)
        ipc = IPC.objects.get()
        self.assertIsNone(ipc.approved_date)
        self.assertEqual(financial_progress(self.contract)['certified_total'], D('0'))
        self.client.force_authenticate(self.manager)
        self.assertEqual(
            self.client.patch(f'/api/contracts/ipcs/{ipc.pk}/', {'approved_date': '2026-03-06'}).status_code,
            200,
        )
        self.assertEqual(financial_progress(self.contract)['certified_total'], D('100000'))

    def test_engineer_cannot_send_approved_date_on_ipc(self):
        self.client.force_authenticate(self.engineer)
        response = self.client.post('/api/contracts/ipcs/', {
            'contract': str(self.contract.pk),
            'ipc_number': 'IPC1',
            'certified_amount': '100000',
            'approved_date': '2026-03-01',
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(IPC.objects.count(), 0)

    def test_engineer_variation_order_is_pending_until_approved(self):
        self.client.force_authenticate(self.engineer)
        response = self.client.post('/api/contracts/variation-orders/', {
            'contract': str(self.contract.pk),
            'vo_number': 'VO1',
            'value': '50000',
            'requested_date': '2026-03-01',
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.revised_contract_amount, D('2600000.00'))

    def test_other_regions_engineer_is_refused(self):
        self.client.force_authenticate(self.other_engineer)
        self.assertEqual(self._post_record().status_code, 403)
        self.assertEqual(PhysicalProgress.objects.count(), 0)

    def test_approver_is_recorded_from_the_logged_in_manager(self):
        self.client.force_authenticate(self.engineer)
        self.assertEqual(self._post_record().status_code, 201)
        rec = PhysicalProgress.objects.get()
        self.assertIsNone(rec.approved_by)
        self.client.force_authenticate(self.manager)
        response = self.client.patch(self._progress_url(rec), {'approved_date': '2026-03-06'})
        self.assertEqual(response.status_code, 200, response.data)
        rec.refresh_from_db()
        self.assertEqual(rec.approved_by, self.manager)
        self.assertEqual(response.data['approved_by_name'], self.manager.full_name)

    def test_approved_by_cannot_be_supplied_by_the_client(self):
        self.client.force_authenticate(self.engineer)
        self.assertEqual(self._post_record().status_code, 201)
        rec = PhysicalProgress.objects.get()
        self.client.force_authenticate(self.manager)
        self.client.patch(self._progress_url(rec), {
            'approved_date': '2026-03-06', 'approved_by': self.engineer.pk})
        rec.refresh_from_db()
        self.assertEqual(rec.approved_by, self.manager)

    def test_manager_created_record_is_stamped_and_withdrawn_approval_is_cleared(self):
        self.client.force_authenticate(self.manager)
        self.assertEqual(self._post_record().status_code, 201)
        rec = PhysicalProgress.objects.get()
        self.assertEqual(rec.approved_by, self.manager)
        response = self.client.patch(self._progress_url(rec), {'approved_date': None}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        rec.refresh_from_db()
        self.assertIsNone(rec.approved_date)
        self.assertIsNone(rec.approved_by)
