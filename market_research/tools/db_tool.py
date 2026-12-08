"""DB Tool — Cloud Firestore persistence for market research reports.

Replaces DynamoDB mr_reports + GSIs with Cloud Firestore Native Mode.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from market_research.config import (
    CACHE_TTL_HOURS,
    MR_COLLECTION_REPORTS,
    get_firestore_client,
)

logger = logging.getLogger(__name__)


def _sanitize_for_firestore(obj: Any) -> Any:
    """Recursively replace NaN/Inf floats with None for Firestore compatibility."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _sanitize_for_firestore(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_for_firestore(i) for i in obj]
    return obj


def _is_fresh(generated_at: Optional[str]) -> bool:
    """Return True if ISO timestamp is within CACHE_TTL_HOURS."""
    if not generated_at:
        return False
    try:
        report_time = datetime.fromisoformat(generated_at)
        if report_time.tzinfo is None:
            report_time = report_time.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - report_time <= timedelta(hours=CACHE_TTL_HOURS)
    except ValueError:
        return False


def _pick_newest_fresh(docs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the newest document within TTL that has both docx and pptx paths."""
    fresh = [d for d in docs if _is_fresh(d.get("generated_at")) and d.get("files", {}).get("docx_path") and d.get("files", {}).get("pptx_path")]
    if not fresh:
        return None
    fresh.sort(key=lambda d: d.get("generated_at") or "", reverse=True)
    chosen = dict(fresh[0])
    chosen.pop("query_hash", None)
    return chosen


def store_report(report_json: str, query_hash: Optional[str] = None) -> str:
    """Store a completed research report in Cloud Firestore.

    Args:
        report_json: JSON string of the full MarketResearchReport.
        query_hash: Optional normalized query string for query-level caching.

    Returns:
        JSON with status and report_id, or error.
    """
    try:
        report = json.loads(report_json)
        report_id = report.get("report_id")
        if not report_id:
            return json.dumps({"error": "report_json missing report_id"})

        doc_data = _sanitize_for_firestore(report)
        if query_hash:
            doc_data["query_hash"] = query_hash.strip().lower()[:500]

        db = get_firestore_client()
        db.collection(MR_COLLECTION_REPORTS).document(report_id).set(doc_data)

        logger.info("Stored report %s to Firestore (%s)", report_id, MR_COLLECTION_REPORTS)
        return json.dumps({"status": "stored", "report_id": report_id})

    except Exception as e:
        logger.error("Failed to store report: %s", e)
        return json.dumps({"error": f"Failed to store report: {str(e)}"})


def find_cached_report_by_query(query: str) -> dict | None:
    """Find a cached report by raw query string (exact match, within TTL)."""
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter

        db = get_firestore_client()
        normalized_q = query.strip().lower()[:500]
        docs = (
            db.collection(MR_COLLECTION_REPORTS)
            .where(filter=FieldFilter("query_hash", "==", normalized_q))
            .stream()
        )
        items = [doc.to_dict() for doc in docs if doc.exists]
        report = _pick_newest_fresh(items)
        if report:
            logger.info("Query-level cache hit for query='%s'", query[:80])
        return report
    except Exception as e:
        logger.debug("Query cache lookup skipped: %s", e)
        return None


def find_cached_report(sector: str, angle: str) -> dict | None:
    """Find a recent report matching sector + angle within TTL."""
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter

        db = get_firestore_client()
        docs = (
            db.collection(MR_COLLECTION_REPORTS)
            .where(filter=FieldFilter("sector", "==", sector.lower()))
            .where(filter=FieldFilter("angle", "==", angle.lower()))
            .stream()
        )
        items = [doc.to_dict() for doc in docs if doc.exists]
        report = _pick_newest_fresh(items)
        if report:
            logger.info(
                "Cache hit for sector='%s' angle='%s' (report_id=%s)",
                sector,
                angle,
                report.get("report_id"),
            )
        return report
    except Exception as e:
        logger.warning("Cache lookup failed (non-fatal): %s", e)
        return None


def get_report(report_id: str) -> str:
    """Fetch a stored research report by ID from Cloud Firestore.

    Args:
        report_id: UUID of the report to retrieve.

    Returns:
        JSON of the stored report, or error.
    """
    try:
        db = get_firestore_client()
        doc = db.collection(MR_COLLECTION_REPORTS).document(report_id).get()
        if not doc.exists:
            return json.dumps({"error": f"Report not found: {report_id}"})

        data = doc.to_dict() or {}
        data.pop("query_hash", None)
        return json.dumps(data)

    except Exception as e:
        logger.error("Failed to fetch report %s: %s", report_id, e)
        return json.dumps({"error": f"Failed to fetch report: {str(e)}"})
