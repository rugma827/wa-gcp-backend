"""CIA Graph Event Writer — writes completed CIA reports to cia_graph_events Firestore collection.

Called only from _run_assess_latest() after new events are processed.
NOT called on cache-hit returns (latest_run).
"""

import json
import logging
from datetime import datetime, timezone

from client_impact.config import TABLE_GRAPH_EVENTS, get_firestore_client

logger = logging.getLogger(__name__)


def _clear_collection(db, collection_name: str) -> None:
    """Delete all existing documents from the Firestore collection."""
    docs = list(db.collection(collection_name).stream())
    if not docs:
        return
    batch = db.batch()
    count = 0
    for doc in docs:
        batch.delete(doc.reference)
        count += 1
        if count % 450 == 0:
            batch.commit()
            batch = db.batch()
    if count % 450 != 0:
        batch.commit()
    logger.info("Cleared %d docs from %s", count, collection_name)


def write_cia_graph_events(reports: list, run_date: str) -> int:
    """Write completed CIA reports to cia_graph_events Firestore collection.

    Args:
        reports: list of CIAReport model_dump() dicts.
        run_date: ISO date string e.g. '2026-07-18'.

    Returns:
        Number of documents written.
    """
    db = get_firestore_client()
    _clear_collection(db, TABLE_GRAPH_EVENTS)

    written = 0
    written_at = datetime.now(timezone.utc).isoformat()
    col = db.collection(TABLE_GRAPH_EVENTS)

    for report in reports:
        if "error" in report:
            continue

        event_id = report.get("event_id", "")
        if not event_id:
            continue

        affected_domains = report.get("affected_domains", [])
        affected_sectors = [d["domain"] for d in affected_domains]
        sector_details = [
            {
                "domain": d["domain"],
                "impact": d.get("impact", "negative"),
                "severity": d.get("severity", "MEDIUM"),
                "confidence": str(d.get("confidence", 0.5)),
            }
            for d in affected_domains
        ]

        col.document(event_id).set({
            "pk": "MARKET_EVENT",
            "sk": event_id,
            "event_id": event_id,
            "title": report.get("event_title", ""),
            "event_date": report.get("event_date", run_date),
            "severity_score": str(report.get("portfolio_impact", {}).get("clients_affected", 5)),
            "event_severity": report.get("event_severity", "MEDIUM"),
            "summary": report.get("summary", ""),
            "affected_sectors": json.dumps(affected_sectors),
            "sector_details": json.dumps(sector_details),
            "run_date": run_date,
            "written_at": written_at,
        })
        written += 1
        logger.info("Wrote graph event: %s (%d sectors)", event_id, len(affected_sectors))

    logger.info("write_cia_graph_events: %d events written to %s", written, TABLE_GRAPH_EVENTS)
    return written
