from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.accounts.models import CustomUser
from apps.audits.models import Audit
from apps.complaints.models import Complaint
from apps.prioritization.models import PriorityAssessment, ReviewDecision


def seed(*args, **kwargs):
    out = StringIO()
    call_command('seed_demo_data', *args, stdout=out, **kwargs)
    return out.getvalue()


def demo():
    return Complaint.objects.filter(source_system='SEED-DEMO')


@override_settings(DEBUG=True, PRIORITIZATION_PROVIDER='mock')
class SeedDemoDataTests(TestCase):
    def setUp(self):
        for role in ('magistrat', 'procureur'):
            CustomUser.objects.create_user(username=role, email=f'{role}@orion.local', password='x', role=role)

    def test_creates_50_then_is_idempotent(self):
        seed()
        self.assertEqual(demo().count(), 50)
        self.assertTrue(demo().filter(reference='SEED-PLAINTE-000001').exists())
        seed()
        self.assertEqual(demo().count(), 50)

    @override_settings(DEBUG=False)
    def test_guard_when_not_debug(self):
        with mock.patch.dict('os.environ', {}, clear=False) as env:
            env.pop('SEED_DEMO_DATA', None)
            seed()
        self.assertEqual(Complaint.objects.count(), 0)

    @override_settings(DEBUG=False)
    def test_env_flag_enables_seeding(self):
        with mock.patch.dict('os.environ', {'SEED_DEMO_DATA': '1'}):
            seed('--complaints', '5')
        self.assertEqual(demo().count(), 5)

    def test_deterministic_with_seed(self):
        def snapshot():
            return list(demo().order_by('reference').values_list(
                'reference', 'category', 'declared_urgency', 'status'))
        seed('--seed', '7')
        first = snapshot()
        Complaint.objects.all().delete()
        seed('--seed', '7')
        self.assertEqual(first, snapshot())

    def test_coverage(self):
        seed('--seed', '1')
        self.assertEqual(set(demo().values_list('status', flat=True)),
                         {'imported', 'analyzed', 'reviewed', 'closed'})
        self.assertEqual(set(demo().values_list('declared_urgency', flat=True)), {1, 2, 3, 4, 5})
        self.assertTrue(demo().filter(vulnerability_victim=True).exists())

    def test_assessments_use_mock_provider_without_network(self):
        with mock.patch('socket.socket.connect', side_effect=AssertionError('network call')):
            seed('--seed', '1')
        for c in demo().filter(status__in=['analyzed', 'reviewed']):
            self.assertEqual(c.priority_assessment.provider, 'mock')
        self.assertFalse(PriorityAssessment.objects.filter(complaint__status='imported').exists())

    def test_reviews_by_magistrat_or_procureur_with_audit(self):
        seed('--seed', '1')
        reviewed = demo().filter(status='reviewed')
        self.assertTrue(reviewed.exists())
        decisions = ReviewDecision.objects.filter(assessment__complaint__in=reviewed)
        self.assertEqual(decisions.count(), reviewed.count())
        for d in decisions:
            self.assertIn(d.reviewer.role, ('magistrat', 'procureur'))
            self.assertTrue(Audit.objects.filter(
                target_type='ReviewDecision', target_id=str(d.id), user=d.reviewer).exists())

    def test_no_reviewer_means_no_reviewed_complaint(self):
        CustomUser.objects.filter(role__in=['magistrat', 'procureur']).delete()
        seed()
        self.assertFalse(demo().filter(status='reviewed').exists())

    def test_reset_only_removes_seed_data(self):
        Complaint.objects.create(
            source_system='SI-PLAINTE', reference='SI-PLAINTE-000001', original_external_id='EXT-1',
            title='t', description='d', category='fraude', location='Paris, France',
            incident_date='2026-01-01T00:00:00Z', declared_urgency=3, received_at='2026-01-02T00:00:00Z')
        seed('--complaints', '10')
        seed('--complaints', '3', '--reset')
        self.assertEqual(demo().count(), 3)
        self.assertEqual(Complaint.objects.filter(source_system='SI-PLAINTE').count(), 1)
        self.assertFalse(Audit.objects.filter(metadata__seed_demo=True, target_type='ReviewDecision').exclude(
            target_id__in=[str(d.id) for d in ReviewDecision.objects.all()]).exists())
