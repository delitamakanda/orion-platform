from django.utils.dateparse import parse_datetime

from apps.complaints.models import Complaint

REQUIRED_FIELDS = ("id", "reference", "source_system", "category", "incident_date", "declared_urgency", "received_at")


class InvalidComplaintPayload(ValueError):
    """Raised when an external complaint payload cannot be mapped."""


def _parse_date(payload, field):
    value = payload[field]
    try:
        parsed = parse_datetime(value) if isinstance(value, str) else None
    except ValueError:
        parsed = None
    if parsed is None:
        raise InvalidComplaintPayload(f"Invalid date for '{field}': {value!r}")
    return parsed


class ComplaintMappingService:
    def map_external_to_internal(self, payload) -> dict:
        if not isinstance(payload, dict):
            raise InvalidComplaintPayload("Payload must be an object.")
        missing = [f for f in REQUIRED_FIELDS if payload.get(f) in (None, "")]
        if missing:
            raise InvalidComplaintPayload(f"Missing required field(s): {', '.join(missing)}")

        urgency = payload["declared_urgency"]
        if isinstance(urgency, bool) or not isinstance(urgency, int):
            raise InvalidComplaintPayload(f"Invalid declared_urgency: {urgency!r}")

        facts = payload.get("facts") or {}
        location = payload.get("location") or {}
        complainant = payload.get("complainant") or {}

        return {
            "original_external_id": payload["id"],
            "reference": payload["reference"],
            "title": facts.get("title", ""),
            "description": facts.get("description", ""),
            "status": Complaint.Status.IMPORTED,
            "source_system": payload["source_system"],
            "category": payload["category"],
            "location": f"{location.get('city', '')}, {location.get('country', '')}",
            "incident_date": _parse_date(payload, "incident_date"),
            "declared_urgency": urgency,
            "vulnerability_victim": bool(complainant.get("is_vulnerable", False)),
            "raw_payload": payload,
            "received_at": _parse_date(payload, "received_at"),
        }
