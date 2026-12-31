from unittest import mock

import requests
from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from apps.accounts.models import CustomUser
from apps.audits.models import Audit
from apps.complaints.models import Complaint
from apps.integrations.clients.exceptions import ExternalSystemError
from apps.integrations.clients.mock_system_client import ExternalComplaintService
from apps.integrations.models import SyncJob, SyncJobStatus
from apps.integrations.services.complaint_import_service import ComplaintImportService
from apps.integrations.services.complaint_mapping_service import (
    ComplaintMappingService,
    InvalidComplaintPayload,
)
from apps.integrations.services.sync_job_service import SyncJobService
from apps.notifications.models import Notification

API = {'BASE_URL': 'http://external.test/api/v1', 'TIMEOUT': 5, 'API_KEY': 'secret-key'}


def payload(n=1, **overrides):
    data = {
        'id': f'EXT-{n}',
        'reference': f'REF-{n}',
        'source_system': 'SI-PLAINTE',
        'category': 'violence',
        'declared_urgency': 3,
        'received_at': '2026-01-15T10:30:00Z',
        'incident_date': '2026-01-10T20:00:00Z',
        'location': {'city': 'Paris', 'country': 'France'},
        'complainant': {'is_vulnerable': True},
        'facts': {'title': 'Titre', 'description': 'Description'},
    }
    data.update(overrides)
    return data


class FakeClient:
    def __init__(self, complaints=None, error=None):
        self.complaints = complaints or []
        self.error = error

    def fetch_complaints(self):
        if self.error:
            raise self.error
        return self.complaints


def fake_response(json_data=None, status=200):
    response = requests.Response()
    response.status_code = status
    response.json = lambda: json_data
    return response


@override_settings(EXTERNAL_COMPLAINTS_SYSTEM_API=API)
class ExternalComplaintServiceTests(TestCase):
    @mock.patch('apps.integrations.clients.mock_system_client.requests.get')
    def test_fetch_complaints_success_sends_bearer_header(self, get):
        get.return_value = fake_response([payload()])
        self.assertEqual(ExternalComplaintService().fetch_complaints(), [payload()])
        args, kwargs = get.call_args
        self.assertEqual(args[0], 'http://external.test/api/v1/complaints')
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer secret-key')
        self.assertEqual(kwargs['timeout'], 5)

    @mock.patch('apps.integrations.clients.mock_system_client.requests.get')
    def test_fetch_complaint_detail_success(self, get):
        get.return_value = fake_response(payload())
        self.assertEqual(ExternalComplaintService().fetch_complaint_detail('EXT-1')['id'], 'EXT-1')
        args, kwargs = get.call_args
        self.assertEqual(args[0], 'http://external.test/api/v1/complaints/EXT-1')
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer secret-key')

    @mock.patch('apps.integrations.clients.mock_system_client.requests.get')
    def test_request_exception_becomes_external_system_error(self, get):
        get.side_effect = requests.ConnectionError('boom')
        with self.assertRaises(ExternalSystemError):
            ExternalComplaintService().fetch_complaints()
        with self.assertRaises(ExternalSystemError):
            ExternalComplaintService().fetch_complaint_detail('EXT-1')

    @mock.patch('apps.integrations.clients.mock_system_client.requests.get')
    def test_http_error_statuses_become_external_system_error(self, get):
        for code in (404, 500):
            get.return_value = fake_response(status=code)
            with self.assertRaises(ExternalSystemError):
                ExternalComplaintService().fetch_complaints()
            with self.assertRaises(ExternalSystemError):
                ExternalComplaintService().fetch_complaint_detail('EXT-1')


class ComplaintMappingServiceTests(TestCase):
    def test_maps_expected_fields(self):
        data = ComplaintMappingService().map_external_to_internal(payload())
        self.assertEqual(data['original_external_id'], 'EXT-1')
        self.assertEqual(data['title'], 'Titre')
        self.assertEqual(data['location'], 'Paris, France')
        self.assertEqual(data['declared_urgency'], 3)
        self.assertTrue(data['vulnerability_victim'])
        self.assertEqual(data['incident_date'].year, 2026)

    def test_missing_is_vulnerable_defaults_to_false(self):
        for p in (payload(complainant={}), payload(complainant=None)):
            data = ComplaintMappingService().map_external_to_internal(p)
            self.assertIs(data['vulnerability_victim'], False)

    def test_invalid_payloads_raise(self):
        missing = payload()
        del missing['reference']
        bad = [
            missing,
            payload(incident_date='pas-une-date'),
            payload(received_at=None),
            payload(declared_urgency='3'),
            'not-a-dict',
        ]
        for p in bad:
            with self.subTest(p=p), self.assertRaises(InvalidComplaintPayload):
                ComplaintMappingService().map_external_to_internal(p)


class ComplaintImportServiceTests(TestCase):
    def test_import_is_idempotent(self):
        client = FakeClient([payload(i) for i in range(1, 4)])
        service = ComplaintImportService(client=client)
        first = service.import_complaint()
        self.assertEqual(first, {'imported_count': 3, 'updated_count': 0, 'skipped_count': 0})
        second = service.import_complaint()
        self.assertEqual(second, {'imported_count': 0, 'updated_count': 3, 'skipped_count': 0})
        self.assertEqual(Complaint.objects.count(), 3)
        self.assertEqual(Complaint.objects.values('original_external_id').distinct().count(), 3)

    def test_invalid_payloads_are_skipped_audited_and_do_not_cancel_batch(self):
        no_ref = payload(2)
        del no_ref['reference']
        client = FakeClient([payload(1), no_ref, payload(3, incident_date='nope'), payload(4, complainant={})])
        result = ComplaintImportService(client=client).import_complaint()
        self.assertEqual(result, {'imported_count': 2, 'updated_count': 0, 'skipped_count': 2})
        self.assertEqual(Complaint.objects.count(), 2)
        self.assertFalse(Complaint.objects.get(original_external_id='EXT-4').vulnerability_victim)
        self.assertEqual(Audit.objects.filter(action='SYNC_COMPLAINT_SKIPPED').count(), 2)

    def test_duplicate_reference_is_skipped(self):
        client = FakeClient([payload(1), payload(2, reference='REF-1')])
        result = ComplaintImportService(client=client).import_complaint()
        self.assertEqual(result['imported_count'], 1)
        self.assertEqual(result['skipped_count'], 1)

    def test_client_failure_imports_nothing(self):
        client = FakeClient(error=ExternalSystemError('down'))
        with self.assertRaises(ExternalSystemError):
            ComplaintImportService(client=client).import_complaint()
        self.assertEqual(Complaint.objects.count(), 0)


class SyncJobServiceTests(TestCase):
    CLIENT = 'apps.integrations.services.sync_job_service.ExternalComplaintService'

    def test_success_completes_job_and_notifies(self):
        client = FakeClient([payload(1), payload(2)])
        with mock.patch(self.CLIENT, return_value=client):
            job = SyncJobService().run_sync_jobs()
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJobStatus.COMPLETED)
        self.assertEqual((job.imported_count, job.updated_count, job.skipped_count), (2, 0, 0))
        self.assertIsNotNone(job.completed_at)
        self.assertTrue(Audit.objects.filter(action='SYNC_STARTED').exists())
        self.assertEqual(Notification.objects.filter(type='SYNC_COMPLETED', related_object_id=str(job.id)).count(), 1)

        with mock.patch(self.CLIENT, return_value=client):
            second = SyncJobService().run_sync_jobs()
        self.assertEqual((second.imported_count, second.updated_count), (0, 2))

    def test_client_failure_marks_job_failed(self):
        client = FakeClient(error=ExternalSystemError('down'))
        with mock.patch(self.CLIENT, return_value=client):
            job = SyncJobService().run_sync_jobs()
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJobStatus.FAILED)
        self.assertIn('down', job.error_message)
        self.assertTrue(Audit.objects.filter(action='SYNC_FAILED').exists())
        self.assertTrue(Notification.objects.filter(type='SYNC_FAILED').exists())
        self.assertEqual(Complaint.objects.count(), 0)


class SyncViewsTests(APITestCase):
    CLIENT = SyncJobServiceTests.CLIENT

    def setUp(self):
        self.user = CustomUser.objects.create_user(
            username='admin', email='admin@orion.local', password='x', role='administrateur'
        )

    def test_requires_authentication(self):
        self.assertEqual(self.client.post('/api/v1/integrations/sync-complains/').status_code, 401)

    def test_post_runs_sync(self):
        self.client.force_authenticate(self.user)
        with mock.patch(self.CLIENT, return_value=FakeClient([payload(1)])):
            response = self.client.post('/api/v1/integrations/sync-complains/')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['status'], 'COMPLETED')
        self.assertEqual(response.data['data']['imported_count'], 1)

    def test_any_authenticated_role_can_trigger_sync(self):
        # Aucun RBAC spécifique : seule IsAuthenticated (défaut DRF) s'applique.
        agent = CustomUser.objects.create_user(username='a', email='a@orion.local', password='x', role='agent')
        self.client.force_authenticate(agent)
        with mock.patch(self.CLIENT, return_value=FakeClient([])):
            response = self.client.post('/api/v1/integrations/sync-complains/')
        self.assertEqual(response.status_code, 201)

    def test_latest_sync_job(self):
        self.client.force_authenticate(self.user)
        self.assertEqual(self.client.get('/api/v1/integrations/latest-sync-job/').status_code, 404)
        SyncJob.objects.create(status=SyncJobStatus.COMPLETED)
        response = self.client.get('/api/v1/integrations/latest-sync-job/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['status'], 'COMPLETED')
