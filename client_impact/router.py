"""Client Impact Assessment — FastAPI Router.

Mounts all /cia endpoints under this router.
"""

import json
import logging
import asyncio
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException
from google.cloud.firestore_v1.base_query import FieldFilter
from pydantic import BaseModel, Field

from client_impact.config import TABLE_CRITICAL_FLAGGING, TABLE_REPORTS, get_firestore_client
from client_impact.models import CIAEvent, CIAReport
from client_impact.orchestrator import cia_orchestrator
from client_impact.fetch_events import _fetch_events_from_perplexity
from client_impact.tools.portfolio_db_tool import get_event, list_events
from client_impact.tools.report_store_tool import get_stored_report, store_report


def _get_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _get_report_direct(event_id: str, require_today: bool = False) -> str:
    """Fetch stored report from Cloud Firestore."""
    db = get_firestore_client()
    doc = db.collection(TABLE_REPORTS).document(event_id).get()
    if not doc.exists:
        return json.dumps({"error": f"Report not found for event: {event_id}"})
    item = doc.to_dict() or {}
    if require_today:
        stored_at = item.get("stored_at", "")
        if not stored_at.startswith(_get_today()):
            return json.dumps({"error": f"Report for {event_id} is stale (stored {stored_at})"})
    return item["report_json"]

logger = logging.getLogger(__name__)

_pipeline_lock = asyncio.Lock()

router = APIRouter(prefix="/cia", tags=["Client Impact Assessment"])


# ── Request Models ───────────────────────────────────────────────────────────


class AssessRequest(BaseModel):
    event_id: str = Field(..., description="Unique event identifier")
    title: str = Field(..., description="Event title")
    date: str = Field(..., description="Event date (ISO format)")
    severity_score: int = Field(..., ge=1, le=10, description="Event severity 1-10")
    summary: str = Field(..., description="Event description/summary text")


class AssessByIdRequest(BaseModel):
    event_id: str = Field(..., description="Event ID to fetch from cia_market_events table")


# ── Endpoints ────────────────────────────────────────────────────────────────


@router.post("/assess", response_model=CIAReport)
def assess_event(req: AssessRequest) -> CIAReport:
    """Run the full CIA pipeline for a market event. Returns cached report if available."""
    logger.info("POST /cia/assess — event_id=%s title='%s'", req.event_id, req.title)
    # Return cached report if already computed
    cached_raw = _get_report_direct(event_id=req.event_id)
    cached = json.loads(cached_raw)
    if "error" not in cached:
        logger.info("Cache hit for event_id=%s — skipping pipeline", req.event_id)
        return cached
    event = CIAEvent(
        event_id=req.event_id, title=req.title, date=req.date,
        severity_score=req.severity_score, summary=req.summary,
    )
    try:
        report = cia_orchestrator(event)
        return report
    except Exception as e:
        logger.error("CIA pipeline failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="CIA pipeline execution failed")


@router.post("/assess-by-id", response_model=CIAReport)
def assess_event_by_id(req: AssessByIdRequest) -> CIAReport:
    """Run CIA pipeline for an event stored in DynamoDB. Returns cached report if available."""
    logger.info("POST /cia/assess-by-id — event_id=%s", req.event_id)
    # Return cached report if already computed
    cached_raw = _get_report_direct(event_id=req.event_id)
    cached = json.loads(cached_raw)
    if "error" not in cached:
        logger.info("Cache hit for event_id=%s — skipping pipeline", req.event_id)
        return cached
    event_raw = get_event(event_id=req.event_id)
    event_data = json.loads(event_raw)
    if "error" in event_data:
        raise HTTPException(status_code=404, detail=event_data["error"])
    meta = event_data.get("meta", event_data)
    event = CIAEvent(
        event_id=meta.get("event_id", req.event_id), title=meta.get("title", ""),
        date=meta.get("date", ""), severity_score=int(meta.get("severity_score", 5)),
        summary=meta.get("description", meta.get("summary", "")),
    )
    try:
        report = cia_orchestrator(event)
        return report
    except Exception as e:
        logger.error("CIA pipeline failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="CIA pipeline execution failed")


@router.get("/events")
def get_events():
    """List all available market events."""
    result = list_events()
    return json.loads(result)


@router.get("/report/{event_id}", response_model=CIAReport)
def get_report(event_id: str):
    """Fetch a previously stored CIA report by event_id."""
    result_raw = _get_report_direct(event_id=event_id)
    result = json.loads(result_raw)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


# ── Critical Event Flagging ──────────────────────────────────────────────────


def _clear_today_events(db, run_date: str):
    docs = (
        db.collection(TABLE_CRITICAL_FLAGGING)
        .where(filter=FieldFilter("run_date", "==", run_date))
        .stream()
    )
    for doc in docs:
        doc.reference.delete()


def _store_events(db, run_date: str, events: list):
    col = db.collection(TABLE_CRITICAL_FLAGGING)
    for e in events:
        doc_id = f"{run_date}__{e['event_id']}"
        col.document(doc_id).set({
            "run_date": run_date,
            "event_id": e["event_id"],
            "title": e["title"],
            "date": e["date"],
            "severity_score": int(e["severity_score"]),
            "summary": e["summary"],
        })


def _build_run_response(run_date: str, events: list, reports: list) -> dict:
    return {"run_date": run_date, "events_detected": len(events), "events": events, "reports": reports}


@router.post("/assess-latest")
async def assess_latest(days: int = 2, region: str = "US", min_severity: int = 8):
    """Fetch critical events via Perplexity, store to DB, run CIA pipeline for each."""
    async with _pipeline_lock:
        return await _run_assess_latest(days, region, min_severity)


async def _run_assess_latest(days: int, region: str, min_severity: int):
    run_date = _get_today()
    db = get_firestore_client()
    _clear_today_events(db, run_date)
    events = await _fetch_events_from_perplexity(days, region, min_severity)
    if not events:
        return _build_run_response(run_date, [], [])
    _store_events(db, run_date, events)
    reports = []
    for e in events:
        cia_event = CIAEvent(
            event_id=e["event_id"], title=e["title"], date=e["date"],
            severity_score=e["severity_score"], summary=e["summary"],
        )
        try:
            report = await asyncio.to_thread(cia_orchestrator, cia_event)
            reports.append(report.model_dump())
        except Exception as ex:
            logger.error("Pipeline failed for %s: %s", e["event_id"], ex, exc_info=True)
            reports.append({"event_id": e["event_id"], "error": "Pipeline execution failed"})
    # Write completed reports to cia_graph_events for graph sync
    try:
        from client_impact.tools.graph_event_writer import write_cia_graph_events
        completed = [r for r in reports if "error" not in r]
        if completed:
            write_cia_graph_events(completed, run_date)
    except Exception as ex:
        logger.error("write_cia_graph_events failed: %s", ex, exc_info=True)
    return _build_run_response(run_date, events, reports)


@router.get("/latest-run")
async def latest_run(date: Optional[str] = None, days: int = 2, region: str = "US", min_severity: int = 8):
    """Get cached results from the last /assess-latest run."""
    run_date = date or _get_today()
    db = get_firestore_client()
    docs = (
        db.collection(TABLE_CRITICAL_FLAGGING)
        .where(filter=FieldFilter("run_date", "==", run_date))
        .stream()
    )
    items = [doc.to_dict() for doc in docs if doc.exists]
    if _pipeline_lock.locked():
        return {"status": "processing", "message": "Pipeline is already running. Please wait."}
    if not items:
        # No events at all today — fetch fresh events + run full pipeline
        logger.info("No events for %s — triggering full assess-latest", run_date)
        return await assess_latest(days=days, region=region, min_severity=min_severity)
    events = []
    for item in items:
        events.append({
            "event_id": item["event_id"], "title": item["title"], "date": item["date"],
            "severity_score": int(item["severity_score"]),
            "summary": item["summary"],
        })
    reports = []
    for e in events:
        report_raw = _get_report_direct(event_id=e["event_id"], require_today=True)
        report = json.loads(report_raw)
        if "error" not in report:
            reports.append(report)

    if reports:
        # Today's reports exist in cia_reports — return immediately, no pipeline call
        logger.info("Today's reports found for %s — returning cached results", run_date)
        result = _build_run_response(run_date, events, reports)
        result["from_cache"] = True
        return result

    # Events exist but no today's reports — run CIA impact only for these events
    logger.info("Events found but no today's reports for %s — running CIA impact", run_date)
    async with _pipeline_lock:
        reports = []
        for e in events:
            cia_event = CIAEvent(
                event_id=e["event_id"], title=e["title"], date=e["date"],
                severity_score=e["severity_score"], summary=e["summary"],
            )
            try:
                report = await asyncio.to_thread(cia_orchestrator, cia_event)
                reports.append(report.model_dump())
            except Exception as ex:
                logger.error("Pipeline failed for %s: %s", e["event_id"], ex)
        return _build_run_response(run_date, events, reports)
