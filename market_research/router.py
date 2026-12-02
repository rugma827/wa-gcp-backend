"""Market Research — FastAPI Router.

Mounts all /research endpoints under this router.
"""

import json
import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from market_research.models import MarketResearchReport, ResearchRequest
from market_research.orchestrator import run_research_pipeline
from market_research.tools.db_tool import get_report
from market_research.tools.gcs_tool import generate_download_url, stream_report_blob

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/research", tags=["Market Research"])

_CONTENT_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


@router.post("", response_model=MarketResearchReport)
def run_research(req: ResearchRequest) -> MarketResearchReport:
    """Run the full market research pipeline."""
    logger.info("POST /research — query='%s'", req.query)
    try:
        report = run_research_pipeline(req)
        return report
    except Exception as e:
        logger.error("Research pipeline failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Pipeline execution failed")


# ── Specific routes MUST come before /{report_id} catch-all ──────────────────


@router.get("/preview/{report_id}/{file_type}")
def preview_file(report_id: str, file_type: str):
    """Stream the file from GCS so Office Online / frontend viewer can fetch it."""
    if file_type not in ("docx", "pptx"):
        raise HTTPException(status_code=400, detail="Invalid file type")
    report_data = _get_report_data(report_id)
    blob_path = report_data.get("files", {}).get(f"{file_type}_path")
    if not blob_path:
        raise HTTPException(status_code=404, detail=f"{file_type.upper()} not found")
    try:
        return StreamingResponse(
            stream_report_blob(blob_path),
            media_type=_CONTENT_TYPES[file_type],
            headers={
                "Content-Disposition": f'inline; filename="{blob_path.split("/")[-1]}"',
                "Access-Control-Allow-Origin": "*",
            },
        )
    except Exception as e:
        logger.error("Preview stream failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to stream file")


@router.get("/download/{s3_key:path}")
def download_file(s3_key: str, stream: bool = False):
    """Direct download by GCS blob path (preserves legacy /download/{s3_key} route)."""
    if stream:
        ext = "pptx" if s3_key.lower().endswith(".pptx") else "docx"
        try:
            return StreamingResponse(
                stream_report_blob(s3_key),
                media_type=_CONTENT_TYPES.get(ext, "application/octet-stream"),
                headers={
                    "Content-Disposition": f'attachment; filename="{s3_key.split("/")[-1]}"',
                },
            )
        except Exception as e:
            logger.error("Stream download failed for %s: %s", s3_key, e, exc_info=True)
            raise HTTPException(status_code=500, detail="Failed to stream file")

    url = _generate_download_url(s3_key, fallback_url=f"/research/download/{s3_key}?stream=true")
    return {"download_url": url}


@router.get("/{report_id}/docx")
def download_docx(report_id: str):
    """Download the generated DOCX."""
    report_data = _get_report_data(report_id)
    docx_path = report_data.get("files", {}).get("docx_path")
    if not docx_path:
        raise HTTPException(status_code=404, detail="DOCX not generated for this report")
    url = _generate_download_url(docx_path, fallback_url=f"/research/preview/{report_id}/docx")
    return {"download_url": url}


@router.get("/{report_id}/pptx")
def download_pptx(report_id: str):
    """Download the generated PPTX."""
    report_data = _get_report_data(report_id)
    pptx_path = report_data.get("files", {}).get("pptx_path")
    if not pptx_path:
        raise HTTPException(status_code=404, detail="PPTX not generated for this report")
    url = _generate_download_url(pptx_path, fallback_url=f"/research/preview/{report_id}/pptx")
    return {"download_url": url}


@router.get("/{report_id}", response_model=MarketResearchReport)
def fetch_report(report_id: str):
    """Fetch a previously stored research report by ID."""
    result_raw = get_report(report_id=report_id)
    result = json.loads(result_raw)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


# ── Helpers ───────────────────────────────────────────────────────────────────


def _get_report_data(report_id: str) -> dict:
    result_raw = get_report(report_id=report_id)
    result = json.loads(result_raw)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


def _generate_download_url(blob_path: str, fallback_url: str | None = None) -> str:
    try:
        return generate_download_url(blob_path, fallback_url=fallback_url)
    except Exception as e:
        logger.error("Failed to generate download URL for %s: %s", blob_path, e)
        raise HTTPException(status_code=500, detail="Failed to generate download URL")
