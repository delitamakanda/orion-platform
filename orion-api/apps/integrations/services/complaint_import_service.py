from django.db import IntegrityError, transaction

from apps.audits.services.audit_log_service import AuditLogService
from apps.complaints.models import Complaint
from apps.integrations.services.complaint_mapping_service import (
    ComplaintMappingService,
    InvalidComplaintPayload,
)


class ComplaintImportService:
    def __init__(self, client, mapper=None):
        self.client = client
        self.mapper = mapper or ComplaintMappingService()

    @transaction.atomic
    def import_complaint(self) -> dict:
        imported = 0
        updated = 0
        skipped = 0

        # Le client est appelé avant toute écriture : un échec ne laisse rien d'importé.
        external_complaints = self.client.fetch_complaints()
        for payload in external_complaints:
            try:
                data = self.mapper.map_external_to_internal(payload)
                # Savepoint : une plainte invalide est ignorée sans annuler le lot.
                with transaction.atomic():
                    _, created = Complaint.objects.update_or_create(
                        original_external_id=data['original_external_id'],
                        defaults=data,
                    )
            except (InvalidComplaintPayload, IntegrityError) as e:
                skipped += 1
                external_id = payload.get('id', '') if isinstance(payload, dict) else ''
                AuditLogService.record(
                    user=None,
                    action='SYNC_COMPLAINT_SKIPPED',
                    target_id=str(external_id),
                    target_type='Complaint',
                    metadata={'error_message': str(e)},
                )
                continue
            if created:
                imported += 1
            else:
                updated += 1

        return {
            'imported_count': imported,
            'updated_count': updated,
            'skipped_count': skipped,
        }
