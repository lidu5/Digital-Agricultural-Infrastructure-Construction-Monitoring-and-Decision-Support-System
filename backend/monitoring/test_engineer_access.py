from rest_framework.test import APITestCase

from contracts.factories import make_project, make_user
from monitoring.models import Issue
from monitoring.models import ProblemCategory


class EngineerMonitoringAccessTests(APITestCase):
    def setUp(self):
        self.project = make_project()
        self.other_project = make_project()
        self.engineer = make_user('engineer', region=self.project.region)
        self.category = ProblemCategory.objects.create(name='Technical')
        self.client.force_authenticate(self.engineer)

    def issue_payload(self, project):
        return {
            'project': project.pk,
            'problem_category': self.category.pk,
            'problem_description': 'Canal lining cracked',
        }

    def test_engineer_can_report_issue_in_own_region(self):
        response = self.client.post(
            '/api/monitoring/issues/', self.issue_payload(self.project), format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(Issue.objects.filter(project=self.project).exists())

    def test_engineer_cannot_report_issue_in_other_region(self):
        response = self.client.post(
            '/api/monitoring/issues/', self.issue_payload(self.other_project), format='json')
        self.assertEqual(response.status_code, 403)

    def test_engineer_cannot_write_progress_records_or_alerts(self):
        for url in ('/api/monitoring/progress-records/', '/api/monitoring/alerts/'):
            response = self.client.post(url, {'project': self.project.pk}, format='json')
            self.assertEqual(response.status_code, 403, url)

    def test_engineer_cannot_edit_issue(self):
        issue = Issue.objects.create(
            project=self.project, problem_category=self.category, problem_description='x')
        response = self.client.patch(
            f'/api/monitoring/issues/{issue.pk}/', {'problem_description': 'y'}, format='json')
        self.assertEqual(response.status_code, 403)
