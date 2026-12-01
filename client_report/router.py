"""Client Report Generation — FastAPI Router.

Mounts all /report endpoints under this router.
Provides agentic multi-step portfolio report generation via WebSocket chat.
"""

import io
import json
import logging
import os
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile, File, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

_MODULE_DIR = Path(__file__).parent

from client_report.config.gcp_config import (
    GCS_BUCKET,
    GCS_REPORT_PREFIX,
    GCS_UPLOAD_PREFIX,
    MORNING_NOTES_MCP_URL,
    get_gcs_bucket,
)
from client_report.core.orchestrator import orchestrator
from client_report.services.client_repository import client_repository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["Client Report Generation"])


# ── Endpoints ────────────────────────────────────────────────────────────────


@router.post("/session/create")
async def create_session():
    """Create new report generation session."""
    session_id = orchestrator.create_session()
    return {"session_id": session_id, "created_at": datetime.now().isoformat()}


@router.get("/session/{session_id}")
async def get_session_status(session_id: str):
    """Get session status."""
    status = await orchestrator.get_session_status(session_id)
    if not status["exists"]:
        raise HTTPException(status_code=404, detail="Session not found")
    return status


@router.post("/upload")
async def upload_file(file: UploadFile = File(...)):
    """Upload portfolio file to Google Cloud Storage."""
    try:
        safe_name = Path(file.filename or "upload.xlsx").name
        blob_name = f"{GCS_UPLOAD_PREFIX}/{uuid.uuid4()}_{safe_name}"
        content = await file.read()
        bucket = get_gcs_bucket()
        blob = bucket.blob(blob_name)
        blob.upload_from_string(content, content_type=file.content_type or "application/octet-stream")
        gcs_uri = f"gs://{GCS_BUCKET}/{blob_name}"
        return {"success": True, "file_path": gcs_uri, "filename": safe_name}
    except Exception as e:
        logger.error("File upload failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="File upload failed")


@router.websocket("/ws/chat/{session_id}")
async def chat_websocket(websocket: WebSocket, session_id: str):
    """WebSocket endpoint for chat-based report generation."""
    await websocket.accept()
    orchestrator.active_websockets[session_id] = websocket

    try:
        await websocket.send_json({"type": "connected", "session_id": session_id})
        while True:
            data = await websocket.receive_json()
            if data["type"] == "message":
                response = await orchestrator.handle_message(
                    session_id,
                    data["content"],
                    data.get("file_path"),
                    data.get("benchmark"),
                )
                await websocket.send_json(response)
            elif data["type"] == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        logger.info("Client disconnected: %s", session_id)
    except Exception as e:
        logger.error("WS error session %s: %s", session_id, e)
        try:
            await websocket.send_json({"type": "error", "message": "An error occurred"})
        except Exception:
            pass
    finally:
        orchestrator.active_websockets.pop(session_id, None)


@router.post("/chat/{session_id}")
async def chat_http(session_id: str, message: dict):
    """HTTP fallback for chat (alternative to WebSocket)."""
    try:
        response = await orchestrator.handle_message(
            session_id, message.get("content", ""), message.get("file_path"), message.get("benchmark")
        )
        return response
    except Exception as e:
        logger.error("Chat HTTP error session %s: %s", session_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Chat request failed")


@router.post("/session/{session_id}/mode")
async def set_session_mode(session_id: str, mode_data: dict):
    """Set session mode (normal/research)."""
    from client_report.core.state_manager import state_manager

    state = state_manager.get_session(session_id)
    if not state:
        raise HTTPException(status_code=404, detail="Session not found")
    mode = mode_data.get("mode", "normal")
    if mode == "research":
        state.add_data("_research_mode", True)
    else:
        state.collected_data.pop("_research_mode", None)
    return {"success": True, "mode": mode}


@router.get("/clients")
async def list_clients():
    """List all active clients."""
    clients = client_repository.list_all_clients()
    return {
        "success": True,
        "total": len(clients),
        "clients": [
            {"client_id": c["client_id"], "name": c["name"], "aum": c["aum"], "risk_profile": c["risk_profile"], "advisor": c["advisor"]}
            for c in clients
        ],
    }


@router.get("/clients/{client_name}")
async def get_client(client_name: str):
    """Get specific client details."""
    client = client_repository.find_client(client_name)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return {"success": True, "client": client}


@router.get("/download/{filename}")
async def download_pdf(filename: str):
    """Download generated PDF report from Google Cloud Storage."""
    safe_name = Path(filename).name
    blob_name = f"{GCS_REPORT_PREFIX}/{safe_name}"
    try:
        bucket = get_gcs_bucket()
        blob = bucket.blob(blob_name)
        if not blob.exists():
            raise HTTPException(status_code=404, detail="File not found")
        pdf_bytes = blob.download_as_bytes()
        return StreamingResponse(
            io.BytesIO(pdf_bytes),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("PDF download failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to download PDF")


@router.post("/research/{session_id}")
async def research_query(session_id: str, request_data: dict):
    """Forward research queries to MCP service."""
    import httpx

    query = request_data.get("query", "")

    try:
        async with httpx.AsyncClient(timeout=240.0) as client:
            response = await client.post(f"{MORNING_NOTES_MCP_URL}/process_message", json={"message": f"/research-equity {query}"})
            if response.status_code == 200:
                data = response.json()
                return {"success": True, "answer": data.get("output", ""), "session_id": session_id}
            else:
                raise HTTPException(status_code=response.status_code, detail="Research service error")
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Research service timeout")
    except httpx.RequestError as e:
        logger.error("Research service connection error: %s", e)
        raise HTTPException(status_code=503, detail="Cannot connect to research service")


@router.post("/debug/save-response")
async def save_debug_response(response_data: dict):
    """Save LLM response for debugging."""
    try:
        temp_file = _MODULE_DIR / "temp" / "llm_response_debug.json"
        temp_file.parent.mkdir(exist_ok=True)
        temp_file.write_text(json.dumps(response_data, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}
