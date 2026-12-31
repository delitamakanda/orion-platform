import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.audits.models import Audit
from apps.audits.services.audit_log_service import AuditLogService
from apps.complaints.models import Complaint
from apps.integrations.services.complaint_mapping_service import ComplaintMappingService
from apps.prioritization.models import PriorityAssessment, PriorityRecommendation
from apps.prioritization.providers.mock_providers import MockPrioritizationProvider
from apps.prioritization.services.review_decision_service import ReviewDecisionService

SOURCE_SYSTEM = 'SEED-DEMO'
REFERENCE_PREFIX = 'SEED-PLAINTE-'
SEED_MARKER = {'seed_demo': True}

# Entièrement inventé : aucun nom réel, aucun texte de vraie plainte.
SCENARIOS = (
    ('violence', 'Violences au sein du foyer', 'Le déclarant signale des violences répétées dans le cadre familial.'),
    ('fraude', 'Escroquerie en ligne', 'Le déclarant a versé une somme à un vendeur fictif sur un site de petites annonces.'),
    ('cybercriminalite', 'Piratage de compte', "Le déclarant constate l'accès frauduleux à sa messagerie et à ses comptes."),
    ('atteintes_aux_biens', 'Cambriolage', "Le déclarant rentre chez lui et constate l'effraction de sa porte d'entrée."),
    ('securite_routiere', 'Délit de fuite', "Un véhicule a percuté la voiture du déclarant avant de quitter les lieux."),
    ('discriminations', 'Refus de location discriminatoire', "Le déclarant estime que sa candidature a été écartée pour un motif discriminatoire."),
    ('atteintes_aux_mineurs', 'Harcèlement scolaire', "Les parents signalent des brimades répétées visant leur enfant dans son établissement."),
    ('trafic', 'Trafic signalé dans un quartier', "Un riverain décrit des échanges suspects et fréquents au pied de son immeuble."),
    ('atteintes_a_l_environnement', 'Dépôt sauvage de déchets', "Le déclarant signale un dépôt de déchets dans un espace naturel."),
    ('atteintes_aux_personnes_vulnerables', 'Abus de faiblesse', "Un proche signale qu'une personne âgée est démarchée de façon insistante."),
)
CITIES = (
    ('Paris', '75'), ('Lyon', '69'), ('Marseille', '13'), ('Lille', '59'), ('Nantes', '44'),
    ('Bordeaux', '33'), ('Toulouse', '31'), ('Rennes', '35'), ('Strasbourg', '67'), ('Dijon', '21'),
)
STATUSES = (
    Complaint.Status.IMPORTED,
    Complaint.Status.ANALYZED,
    Complaint.Status.REVIEWED,
    Complaint.Status.CLOSED,
)
STATUS_WEIGHTS = (3, 3, 3, 1)
LEVELS = ('low', 'medium', 'high', 'critical')


class DemoDataService:
    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self.mapper = ComplaintMappingService()

    def reviewers(self):
        return list(CustomUser.objects.filter(role__in=['magistrat', 'procureur']).order_by('email'))

    @transaction.atomic
    def generate(self, count):
        """Crée les plaintes manquantes ; renvoie (créées, existantes, sans_relecteur)."""
        reviewers = self.reviewers()
        created = existing = downgraded = 0
        now = timezone.now()
        for index in range(1, count + 1):
            payload, status = self._build_payload(index, now)
            # Tout est tiré avant le test d'existence pour que la suite reste déterministe.
            if Complaint.objects.filter(reference=payload['reference']).exists():
                existing += 1
                continue
            if status == Complaint.Status.REVIEWED and not reviewers:
                status = Complaint.Status.ANALYZED
                downgraded += 1
            complaint = Complaint.objects.create(**self.mapper.map_external_to_internal(payload))
            if status != Complaint.Status.IMPORTED:
                self._advance(complaint, status, reviewers)
            created += 1
        return created, existing, downgraded

    @transaction.atomic
    def reset(self):
        deleted, _ = Complaint.objects.filter(source_system=SOURCE_SYSTEM).delete()
        Audit.objects.filter(metadata__seed_demo=True).delete()
        return deleted

    def _build_payload(self, index, now):
        rng = self.rng
        category, title, description = rng.choice(SCENARIOS)
        city, department = rng.choice(CITIES)
        # Les premières plaintes garantissent la couverture des statuts et urgences.
        status = STATUSES[index - 1] if index <= len(STATUSES) else rng.choices(STATUSES, STATUS_WEIGHTS)[0]
        urgency = index if index <= 5 else rng.randint(1, 5)
        vulnerable = index == 1 or rng.random() < 0.25
        received = now - timedelta(days=rng.randint(0, 180), hours=rng.randint(0, 23))
        incident = received - timedelta(days=rng.randint(0, 10))
        number = f'{index:06d}'
        payload = {
            'id': f'SEED-EXT-{number}',
            'reference': f'{REFERENCE_PREFIX}{number}',
            'source_system': SOURCE_SYSTEM,
            'category': category,
            'declared_urgency': urgency,
            'received_at': received.isoformat(),
            'incident_date': incident.isoformat(),
            'location': {'city': city, 'department': department, 'country': 'France'},
            'complainant': {'type': 'individual', 'is_vulnerable': vulnerable},
            'facts': {'title': title, 'description': description},
        }
        return payload, status

    def _advance(self, complaint, status, reviewers):
        assessment = self._assess(complaint)
        complaint.status = Complaint.Status.ANALYZED
        if status == Complaint.Status.REVIEWED:
            self._review(assessment, reviewers)
            complaint.status = Complaint.Status.REVIEWED
        elif status == Complaint.Status.CLOSED:
            complaint.status = Complaint.Status.CLOSED
        complaint.save()

    def _assess(self, complaint):
        # Provider mock imposé : jamais de Mistral ni d'appel réseau.
        response = MockPrioritizationProvider().analyze(complaint)
        assessment = PriorityAssessment.objects.create(
            complaint=complaint,
            score=response['score'],
            level=str(response['level']).lower(),
            confidence_score=round(response['confidence_score'], 2),
            summary=response['summary'],
            explanation={'seed_demo': True},
            model_name='mock',
            provider='mock',
        )
        for item in response['recommendations']:
            PriorityRecommendation.objects.create(
                assessment=assessment,
                label=item['label'],
                weight=item['weight'],
                description=item['description'],
            )
        AuditLogService.record(
            action='PRIORITY_ASSESSED',
            target_id=str(assessment.id),
            target_type='PriorityAssessment',
            metadata={**SEED_MARKER, 'complaint_id': str(complaint.id)},
        )
        return assessment

    def _review(self, assessment, reviewers):
        reviewer = self.rng.choice(reviewers)
        # Une revue sur quatre corrige le niveau proposé par l'IA.
        final_level = assessment.level
        if self.rng.random() < 0.25:
            final_level = self.rng.choice([lvl for lvl in LEVELS if lvl != assessment.level])
        decision = ReviewDecisionService().create_review_decision(
            assessment, reviewer, final_level, 'Décision factice générée pour la démonstration.'
        )
        decision.previous_level = assessment.level
        decision.save(update_fields=['previous_level'])
        AuditLogService.record(
            user=reviewer,
            action='PRIORITY_OVERRIDDEN' if decision.is_override else 'PRIORITY_CONFIRMED',
            target_id=str(decision.id),
            target_type='ReviewDecision',
            metadata={**SEED_MARKER, 'assessment_id': str(assessment.id)},
        )
