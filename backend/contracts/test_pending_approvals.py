from decimal import Decimal

from rest_framework.test import APIClient, APITestCase

from audit.models import AuditLog
from contracts.factories import make_contract, make_ipc, make_project, make_user
from contracts.models import IPC, PhysicalProgress
from contracts.test_phase1_models import make_test_a_boq
from contracts.services.boq_progress import financial_progress

URL = '/api/contracts/pending-approvals/'


class PendingApprovalsTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.project = make_project()
        cls.contract = make_contract('2600000.00', project=cls.project)
        cls.items = make_test_a_boq(cls.contract)
        cls.other_project = make_project()
        cls.other_contract = make_contract('1000000.00', project=cls.other_project)

        cls.manager = make_user('regional_manager', region=cls.project.region)
        cls.admin = make_user('admin')
        cls.engineer = make_user('engineer', region=cls.project.region)
        cls.viewer = make_user('national_viewer')

        cls.ipc = make_ipc(cls.contract, 'IPC1', '100000', approved=False)
        cls.other_ipc = make_ipc(cls.other_contract, 'IPC1', '50000', approved=False)
        cls.reading = PhysicalProgress.objects.create(
            boq_item=cls.items['1.1.3'], record_date='2026-03-05',
            actual_qty_completed=Decimal('10'), recorded_by=cls.engineer)

    def setUp(self):
        self.client = APIClient()

    def test_manager_lists_only_own_region_pending_items(self):
        self.client.force_authenticate(self.manager)
        data = self.client.get(URL).data
        self.assertEqual([i['id'] for i in data['ipcs']], [str(self.ipc.pk)])
        self.assertEqual(len(data['physical_progress']), 1)

    def test_admin_sees_every_region(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(len(self.client.get(URL).data['ipcs']), 2)

    def test_engineer_and_viewer_are_refused(self):
        for user in (self.engineer, self.viewer):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(URL).status_code, 403)
            self.assertEqual(self.client.post(URL, {'ipcs': [str(self.ipc.pk)]}, format='json').status_code, 403)
        self.ipc.refresh_from_db()
        self.assertIsNone(self.ipc.approved_date)

    def test_bulk_approve_counts_records_and_stamps_approver(self):
        self.client.force_authenticate(self.manager)
        response = self.client.post(URL, {
            'ipcs': [str(self.ipc.pk)],
            'physical_progress': [str(self.reading.pk)],
        }, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data['approved']), 2)
        self.assertEqual(response.data['failed'], [])
        self.ipc.refresh_from_db()
        self.reading.refresh_from_db()
        self.assertEqual(self.ipc.approved_by, self.manager)
        self.assertEqual(self.reading.approved_by, self.manager)
        self.assertGreater(financial_progress(self.contract)['financial_pct'], 0)
        self.assertTrue(AuditLog.objects.filter(actor=self.manager).exists())
        self.assertEqual(self.client.get(URL).data['ipcs'], [])

    def test_manager_cannot_approve_another_regions_record(self):
        self.client.force_authenticate(self.manager)
        response = self.client.post(URL, {'ipcs': [str(self.other_ipc.pk)]}, format='json')
        self.assertEqual(response.data['approved'], [])
        self.other_ipc.refresh_from_db()
        self.assertIsNone(self.other_ipc.approved_date)

    def test_reject_requires_a_reason_and_leaves_record_uncounted(self):
        self.client.force_authenticate(self.manager)
        body = {'ipcs': [str(self.ipc.pk)]}
        self.assertEqual(self.client.post(URL + 'reject/', body, format='json').status_code, 400)
        body['reason'] = 'Quantities do not match the measurement sheet'
        response = self.client.post(URL + 'reject/', body, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.ipc.refresh_from_db()
        self.assertEqual(self.ipc.rejected_by, self.manager)
        self.assertEqual(self.ipc.rejection_reason, body['reason'])
        self.assertIsNone(self.ipc.approved_date)
        self.assertEqual(financial_progress(self.contract)['financial_pct'], 0)
        # a rejected record leaves the manager's queue
        self.assertEqual(self.client.get(URL).data['ipcs'], [])

    def test_engineer_and_other_region_cannot_reject(self):
        self.client.force_authenticate(self.engineer)
        body = {'ipcs': [str(self.ipc.pk)], 'reason': 'no'}
        self.assertEqual(self.client.post(URL + 'reject/', body, format='json').status_code, 403)
        self.client.force_authenticate(self.manager)
        self.client.post(URL + 'reject/', {'ipcs': [str(self.other_ipc.pk)], 'reason': 'x'}, format='json')
        self.other_ipc.refresh_from_db()
        self.assertEqual(self.other_ipc.rejection_reason, '')

    def test_engineer_correction_resubmits_and_approval_clears_rejection(self):
        self.client.force_authenticate(self.manager)
        self.client.post(URL + 'reject/', {
            'physical_progress': [str(self.reading.pk)], 'reason': 'Wrong quantity'}, format='json')
        self.client.force_authenticate(self.engineer)
        response = self.client.patch(
            f'/api/contracts/physical-progress/{self.reading.pk}/',
            {'actual_qty_completed': '12', 'rejection_reason': 'tampered'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.reading.refresh_from_db()
        self.assertEqual(self.reading.rejection_reason, '')
        self.assertIsNone(self.reading.rejected_by)
        self.client.force_authenticate(self.manager)
        self.assertEqual(len(self.client.get(URL).data['physical_progress']), 1)

        # reject again, then a manager approval also wipes the rejection
        self.client.post(URL + 'reject/', {
            'physical_progress': [str(self.reading.pk)], 'reason': 'Still wrong'}, format='json')
        self.client.patch(f'/api/contracts/physical-progress/{self.reading.pk}/',
                          {'approved_date': '2026-03-06'}, format='json')
        self.reading.refresh_from_db()
        self.assertEqual(self.reading.rejection_reason, '')
        self.assertEqual(self.reading.approved_by, self.manager)

    def test_one_failure_does_not_block_the_rest(self):
        too_big = make_ipc(self.contract, 'IPC2', '99999999', approved=False)
        self.client.force_authenticate(self.manager)
        response = self.client.post(URL, {
            'ipcs': [str(too_big.pk), str(self.ipc.pk)],
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([a['id'] for a in response.data['approved']], [str(self.ipc.pk)])
        self.assertEqual([f['id'] for f in response.data['failed']], [str(too_big.pk)])
        too_big.refresh_from_db()
        self.assertIsNone(too_big.approved_date)
