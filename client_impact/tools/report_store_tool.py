"""Report Store Tool — Persist CIA reports to Cloud Firestore.

Collection: cia_reports
  Doc ID: {event_id}

Storage strategy:
  - Full report stored as single JSON string (preserves field ordering, nulls, emails, client ordering)
"""

import json
from datetime import datetime, timezone

from client_impact.config import TABLE_REPORTS, get_firestore_client


def store_report(report_json: str) -> str:
    """Store a CIA report in the cia_reports Firestore collection.

    Args:
        report_json: Full CIAReport as JSON string.

    Returns:
        JSON confirmation with event_id and timestamp.
    """
    report = json.loads(report_json)
    db = get_firestore_client()

    timestamp = datetime.now(timezone.utc).isoformat()
    event_id = report.get("event_id", "unknown")

    db.collection(TABLE_REPORTS).document(event_id).set({
        "event_id": event_id,
        "client_id": "_full",
        "report_json": report_json,
        "stored_at": timestamp,
    })

    return json.dumps({
        "status": "stored",
        "event_id": event_id,
        "stored_at": timestamp,
    })


def get_stored_report(event_id: str) -> str:
    """Retrieve a stored CIA report by event_id from Cloud Firestore.

    Args:
        event_id: The event identifier, e.g. 'evt_2026_hormuz_oil_crisis'

    Returns:
        JSON string of the full report, or error if not found.
    """
    db = get_firestore_client()
    doc = db.collection(TABLE_REPORTS).document(event_id).get()

    if not doc.exists:
        return json.dumps({"error": f"Report not found for event: {event_id}"})

    data = doc.to_dict() or {}
    return data["report_json"]
