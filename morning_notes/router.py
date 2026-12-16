"""Morning Notes — FastAPI Router.

Mounts all /morning-notes endpoints under this router.
Generates AI morning notes via the StockStory MCP service.

Storage:
  - Config  → Firestore collection `morning_notes_config`
  - Metadata → Firestore collection `morning_notes`
  - Content  → GCS bucket `wa-morning-notes-store`
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytz
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import APIRouter, HTTPException
from google.cloud import firestore, storage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/morning-notes", tags=["Morning Notes"])

# ── Config ────────────────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "advisor_id": "default",
    "sectors": ["Macro", "Equities", "Fixed Income"],
    "tickers": [],
    "geography": "US",
    "tone": "brief",
    "sections": {
        "top_call": True,
        "overnight": True,
        "key_events": True,
        "trade_ideas": False,
        "earnings_table": False,
        "macro_rates": True,
    },
    "opinion": "balanced",
    "schedule": {
        "frequency": "once",
        "morning_time": "06:30",
        "afternoon_time": "13:00",
        "timezone": "US/Eastern",
        "days": ["Mon", "Tue", "Wed", "Thu", "Fri"],
        "paused": False,
    },
}

_GCP_PROJECT = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
_GCS_BUCKET = os.getenv("MORNING_NOTES_GCS_BUCKET", "wa-morning-notes-store")
_ADVISOR_ID = "default"

_DATA_DIR = Path(__file__).parent / "data"
_CONFIG_FILE = _DATA_DIR / "morning_notes_config.json"
_NOTES_DIR = _DATA_DIR / "morning_notes"
_DATA_DIR.mkdir(exist_ok=True)
_NOTES_DIR.mkdir(exist_ok=True)

_MCP_URL = os.getenv("MORNING_NOTES_MCP_URL", "http://107.21.43.216:7000")

# Lazy-init GCP clients
_fs_client: firestore.Client | None = None
_gcs_client: storage.Client | None = None


def _fs() -> firestore.Client:
    global _fs_client
    if _fs_client is None:
        _fs_client = firestore.Client(project=_GCP_PROJECT)
    return _fs_client


def _gcs() -> storage.Client:
    global _gcs_client
    if _gcs_client is None:
        _gcs_client = storage.Client(project=_GCP_PROJECT)
    return _gcs_client


# APScheduler
scheduler = AsyncIOScheduler()
_DAY_MAP = {
    "Mon": "mon", "Tue": "tue", "Wed": "wed",
    "Thu": "thu", "Fri": "fri", "Sat": "sat", "Sun": "sun",
}


# ── Storage Helpers ───────────────────────────────────────────────────────────


def _load_config() -> dict:
    try:
        doc = _fs().collection("morning_notes_config").document(_ADVISOR_ID).get()
        if doc.exists:
            data = doc.to_dict()
            data.pop("advisor_id", None)
            return data
    except Exception as e:
        logger.warning("Firestore config read failed: %s", e)
    try:
        if _CONFIG_FILE.exists():
            return json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return DEFAULT_CONFIG.copy()


def _save_config(config: dict):
    try:
        _fs().collection("morning_notes_config").document(_ADVISOR_ID).set(
            {"advisor_id": _ADVISOR_ID, **config}
        )
    except Exception as e:
        logger.warning("Firestore config write failed: %s", e)
    _CONFIG_FILE.write_text(json.dumps(config, indent=2), encoding="utf-8")


def _gcs_key(date_str: str) -> str:
    y, m, _ = date_str.split("-")
    return f"{_ADVISOR_ID}/{y}/{m}/{date_str}.md"


def _save_note(date_str: str, output: str, meta: dict):
    if output:
        try:
            bucket = _gcs().bucket(_GCS_BUCKET)
            blob = bucket.blob(_gcs_key(date_str))
            blob.upload_from_string(output.encode("utf-8"), content_type="text/markdown")
        except Exception as e:
            logger.warning("GCS write failed: %s", e)
            (_NOTES_DIR / f"{date_str}.md").write_text(output, encoding="utf-8")

    try:
        doc_data = {
            "advisor_id": _ADVISOR_ID,
            "date": date_str,
            "gcs_key": _gcs_key(date_str) if output else None,
            "status": meta.get("status"),
            "generated_at": meta.get("generated_at"),
            "word_count": meta.get("word_count", 0),
            "topics_covered": meta.get("topics_covered", []),
            "config_snapshot": json.dumps(meta.get("config_snapshot", {})),
            "trigger": meta.get("trigger", "manual"),
            "error": meta.get("error", ""),
            "ttl": datetime.now(timezone.utc).timestamp() + 365 * 24 * 3600,
        }
        _fs().collection("morning_notes").document(f"{_ADVISOR_ID}_{date_str}").set(doc_data)
    except Exception as e:
        logger.warning("Firestore note write failed: %s", e)
        (_NOTES_DIR / f"{date_str}.meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _load_note(date_str: str) -> dict | None:
    try:
        doc = _fs().collection("morning_notes").document(f"{_ADVISOR_ID}_{date_str}").get()
        if not doc.exists:
            return None
        item = doc.to_dict()
        if item.get("status") == "completed" and item.get("gcs_key"):
            try:
                bucket = _gcs().bucket(_GCS_BUCKET)
                blob = bucket.blob(item["gcs_key"])
                item["output"] = blob.download_as_text(encoding="utf-8")
            except Exception:
                item["output"] = ""
        return item
    except Exception:
        meta_file = _NOTES_DIR / f"{date_str}.meta.json"
        md_file = _NOTES_DIR / f"{date_str}.md"
        if meta_file.exists():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if md_file.exists():
                meta["output"] = md_file.read_text(encoding="utf-8")
            return meta
        return None


def _delete_note(date_str: str):
    try:
        _fs().collection("morning_notes").document(f"{_ADVISOR_ID}_{date_str}").delete()
    except Exception:
        pass
    try:
        bucket = _gcs().bucket(_GCS_BUCKET)
        bucket.blob(_gcs_key(date_str)).delete()
    except Exception:
        pass
    for ext in (".md", ".meta.json"):
        f = _NOTES_DIR / f"{date_str}{ext}"
        if f.exists():
            f.unlink()


def _load_history(limit: int = 7) -> list:
    try:
        docs = (
            _fs().collection("morning_notes")
            .where("advisor_id", "==", _ADVISOR_ID)
            .order_by("date", direction=firestore.Query.DESCENDING)
            .limit(limit)
            .stream()
        )
        return [d.to_dict() for d in docs]
    except Exception:
        meta_files = sorted(_NOTES_DIR.glob("*.meta.json"), reverse=True)[:limit]
        return [json.loads(f.read_text(encoding="utf-8")) for f in meta_files if f.exists()]


# ── Prompt Builder ────────────────────────────────────────────────────────────


def _build_prompt(config: dict) -> str:
    sectors = config.get("sectors", DEFAULT_CONFIG["sectors"])
    tickers = config.get("tickers", [])
    geography = config.get("geography", "US")
    tone = config.get("tone", "brief")
    sections = config.get("sections", DEFAULT_CONFIG["sections"])
    opinion = config.get("opinion", "balanced")

    prompt = "/morning-note"
    geo_map = {
        "US": "Focus on US markets only.", "Global": "Cover global markets.",
        "Asia-Pacific": "Focus on Asia-Pacific markets.", "Europe": "Focus on European markets.",
    }
    prompt += f"\n\n--- GEOGRAPHY ---\n{geo_map.get(geography, geo_map['US'])}"
    prompt += f"\n\n--- SECTORS ---\nFocus ONLY on: {', '.join(sectors)}."
    if tickers:
        prompt += f"\n\n--- WATCHLIST ---\nAlways check: {', '.join(tickers)}."
    tone_map = {
        "brief": "Bullets only, under 400 words.",
        "balanced": "Mix, under 700 words.",
        "detailed": "Full paragraphs, up to 1200 words.",
    }
    prompt += f"\n\n--- TONE ---\n{tone_map.get(tone, tone_map['brief'])}"
    disabled = [k for k, v in sections.items() if not v]
    if disabled:
        prompt += f"\n\n--- SKIP ---\nOmit: {', '.join(disabled)}."
    opinion_map = {
        "factual": "Facts only.", "balanced": "Moderate views.", "opinionated": "Strong directional calls.",
    }
    prompt += f"\n\n--- OPINION ---\n{opinion_map.get(opinion, opinion_map['balanced'])}"
    return prompt


def _extract_topics(output: str) -> list:
    keywords = {
        "tech": ["tech", "nvidia", "apple", "microsoft", "ai "],
        "macro": ["fed", "inflation", "gdp", "interest rate"],
        "earnings": ["earnings", "eps", "revenue"],
        "fixed_income": ["bond", "yield", "treasury"],
        "equities": ["equity", "stock", "s&p", "nasdaq"],
        "energy": ["oil", "energy", "crude"],
    }
    lower = output.lower()
    return [topic for topic, words in keywords.items() if any(w in lower for w in words)]


def _clean_output(output: str) -> str:
    cleaned = []
    skip = False
    for line in output.split("\n"):
        trimmed = line.strip()
        if "Completeness Checklist" in trimmed or "checklist" in trimmed.lower():
            skip = True
            continue
        if skip:
            if trimmed.startswith(("[x]", "[ ]", "*Note:")):
                continue
            if trimmed.startswith("**") and trimmed.endswith("**"):
                skip = False
            else:
                continue
        if trimmed == "***" or trimmed.startswith(("[x]", "[ ]")):
            continue
        cleaned.append(line)
    return "\n".join(cleaned).rstrip()


# ── Generation Core ───────────────────────────────────────────────────────────


async def _generate_and_store(config: dict) -> dict:
    date_str = datetime.now().strftime("%Y-%m-%d")
    generated_at = datetime.now().isoformat()

    _save_note(date_str, "", {
        "date": date_str, "status": "generating", "generated_at": generated_at,
        "word_count": 0, "topics_covered": [], "config_snapshot": config,
        "trigger": config.get("trigger", "manual"),
    })

    prompt = _build_prompt(config)
    try:
        logger.info("Calling StockStory MCP at %s/process_message", _MCP_URL)
        from shared.gcp_auth import get_identity_token
        from urllib.parse import urlparse
        _p = urlparse(_MCP_URL)
        _audience = f"{_p.scheme}://{_p.netloc}"
        token = get_identity_token(_audience) if _p.scheme == "https" else ""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"{_MCP_URL}/process_message",
                json={"message": prompt},
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()

        output = _clean_output(data.get("output", ""))
        word_count = len(output.split())
        topics = _extract_topics(output)

        meta = {
            "date": date_str, "status": "completed", "generated_at": generated_at,
            "word_count": word_count, "topics_covered": topics,
            "config_snapshot": config, "trigger": config.get("trigger", "manual"),
        }
        _save_note(date_str, output, meta)
        return {"success": True, "output": output, "timestamp": generated_at, "word_count": word_count, "topics_covered": topics}
    except Exception as e:
        logger.error("Morning notes generation failed: %s: %s", type(e).__name__, e, exc_info=True)
        error_msg = str(e)
        if "ConnectError" in type(e).__name__ or "connect" in error_msg.lower():
            error_msg = f"StockStory MCP unreachable at {_MCP_URL}. Check MORNING_NOTES_MCP_URL env var."
        meta = {
            "date": date_str, "status": "failed", "generated_at": generated_at,
            "word_count": 0, "topics_covered": [], "config_snapshot": config,
            "error": error_msg, "trigger": config.get("trigger", "manual"),
        }
        _save_note(date_str, "", meta)
        return {"success": False, "error": error_msg, "status": "failed"}


# ── Scheduler ─────────────────────────────────────────────────────────────────


async def _scheduled_job():
    logger.info("Morning note scheduled job fired")
    config = _load_config()
    try:
        await _generate_and_store({**config, "trigger": "scheduled"})
    except Exception as e:
        logger.error("Scheduled generation failed: %s", e)


def reschedule(config: dict):
    for job_id in ("mn_morning", "mn_afternoon"):
        if scheduler.get_job(job_id):
            scheduler.remove_job(job_id)

    schedule = config.get("schedule", {})
    if schedule.get("paused", False):
        return

    days = schedule.get("days", ["Mon", "Tue", "Wed", "Thu", "Fri"])
    day_of_week = ",".join(_DAY_MAP[d] for d in days if d in _DAY_MAP)
    try:
        tz_obj = pytz.timezone(schedule.get("timezone", "US/Eastern"))
    except Exception:
        tz_obj = pytz.timezone("US/Eastern")

    morning_time = schedule.get("morning_time", "06:30")
    h, m = morning_time.split(":")
    scheduler.add_job(
        _scheduled_job,
        CronTrigger(day_of_week=day_of_week, hour=int(h), minute=int(m), timezone=tz_obj),
        id="mn_morning", replace_existing=True,
    )

    if schedule.get("frequency") == "twice":
        afternoon_time = schedule.get("afternoon_time", "13:00")
        h2, m2 = afternoon_time.split(":")
        scheduler.add_job(
            _scheduled_job,
            CronTrigger(day_of_week=day_of_week, hour=int(h2), minute=int(m2), timezone=tz_obj),
            id="mn_afternoon", replace_existing=True,
        )


def start_scheduler():
    scheduler.start()
    config = _load_config()
    reschedule(config)
    logger.info("Morning notes scheduler started")


def stop_scheduler():
    scheduler.shutdown(wait=False)


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.post("")
@router.post("/generate")
async def generate_morning_note(request_data: dict = {}):
    """Generate morning notes using advisor config."""
    try:
        force = request_data.get("force", False)
        if not force:
            date_str = datetime.now().strftime("%Y-%m-%d")
            existing = _load_note(date_str)
            if existing and existing.get("status") in ("completed", "generating"):
                if existing.get("status") == "generating":
                    return {"success": False, "status": "generating", "message": "Morning note is already being generated."}
                return {
                    "success": True,
                    "data": {"output": existing.get("output", "")},
                    "timestamp": existing.get("generated_at"),
                    "word_count": existing.get("word_count"),
                    "topics_covered": existing.get("topics_covered", []),
                    "cached": True,
                }
        request_config = request_data.get("config")
        config = {**DEFAULT_CONFIG, **request_config} if request_config and isinstance(request_config, dict) else _load_config()
        result = await _generate_and_store(config)
        if not result.get("success"):
            raise HTTPException(status_code=503, detail="Morning note generation failed")
        return {
            "success": True,
            "data": {"output": result["output"]},
            "timestamp": result["timestamp"],
            "word_count": result["word_count"],
            "topics_covered": result["topics_covered"],
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("generate_morning_note failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/config")
async def get_config():
    """Return current morning notes config."""
    return {"success": True, "config": _load_config()}


@router.post("/config")
async def save_config(config_data: dict):
    """Save morning notes config and reschedule."""
    try:
        config = {**DEFAULT_CONFIG, **config_data}
        if not config.get("sectors"):
            config["sectors"] = DEFAULT_CONFIG["sectors"]
        _save_config(config)
        reschedule(config)
        return {"success": True, "config": config}
    except Exception as e:
        logger.error("save_config failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/history")
async def get_history(limit: int = 7):
    """Return metadata for last N morning notes."""
    try:
        history = _load_history(limit)
        return {"success": True, "history": history, "count": len(history)}
    except Exception as e:
        logger.error("get_history failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/today")
async def get_today():
    """Return today's note if already generated."""
    date_str = datetime.now().strftime("%Y-%m-%d")
    item = _load_note(date_str)
    if not item:
        return {"success": False, "status": "not_found"}
    if item.get("status") == "completed" and item.get("output"):
        return {
            "success": True, "status": "completed",
            "data": {"output": item["output"]},
            "timestamp": item.get("generated_at"),
            "word_count": item.get("word_count"),
            "topics_covered": item.get("topics_covered", []),
        }
    return {"success": False, "status": item.get("status", "unknown")}


@router.delete("/today/reset")
async def reset_today():
    """Delete today's note."""
    date_str = datetime.now().strftime("%Y-%m-%d")
    _delete_note(date_str)
    return {"success": True}


@router.get("/date/{date_str}")
async def get_by_date(date_str: str):
    """Return a specific date's note."""
    item = _load_note(date_str)
    if not item:
        return {"success": False, "status": "not_found"}
    if item.get("status") == "completed" and item.get("output"):
        return {
            "success": True, "status": "completed",
            "data": {"output": item["output"]},
            "timestamp": item.get("generated_at"),
            "word_count": item.get("word_count"),
            "topics_covered": item.get("topics_covered", []),
        }
    return {"success": False, "status": item.get("status", "unknown")}


@router.get("/scheduler/status")
async def scheduler_status():
    """Show scheduler job state."""
    jobs = []
    for job_id in ("mn_morning", "mn_afternoon"):
        job = scheduler.get_job(job_id)
        if job:
            jobs.append({
                "job_id": job_id,
                "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
                "trigger": str(job.trigger),
            })
    config = _load_config()
    return {
        "scheduler_running": scheduler.running,
        "paused": config.get("schedule", {}).get("paused", False),
        "jobs": jobs,
    }
