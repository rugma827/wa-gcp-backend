"""
composer/router.py

POST /composer/plan     — intent → workflow graph (saved to Firestore canvas)
POST /composer/approve  — approve graph → mark canvas as approved
"""

import logging
import os
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from google.cloud import firestore
from pydantic import BaseModel

from auth_dependency import verify_token
from composer.planner import plan
from composer.codegen import download_workflow_code, upload_workflow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/composer", tags=["Composer"])

_CANVAS_COLLECTION = os.getenv("COMPOSER_CANVAS_COLLECTION", "composer_canvas")
_fs: Optional[firestore.Client] = None


def _get_fs() -> firestore.Client:
    global _fs
    if _fs is None:
        _fs = firestore.Client(project=os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor"))
    return _fs


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _next_version(wf_id: str) -> str:
    """Return next version string v1, v2, ... based on existing versions subcollection."""
    versions = list(_get_fs().collection(_CANVAS_COLLECTION).document(wf_id)
                    .collection("versions").stream())
    return f"v{len(versions) + 1}"


def _write_log(wf_id: str, event: str, version: str, detail: str) -> None:
    logs_ref = (_get_fs().collection(_CANVAS_COLLECTION)
                .document(wf_id).collection("logs"))
    existing = len(list(logs_ref.stream()))
    logs_ref.document(f"log_{existing + 1:03d}").set({
        "event": event,
        "version": version,
        "detail": detail,
        "timestamp": firestore.SERVER_TIMESTAMP,
    })


# ── Models ────────────────────────────────────────────────────────────────────

class PlanRequest(BaseModel):
    intent: str


class ApproveRequest(BaseModel):
    wf_id: str


class RunRequest(BaseModel):
    params: dict


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/plan")
async def composer_plan(req: PlanRequest, uid: str = Depends(verify_token)):
    """
    Takes a capability-level intent, calls the planner, saves graph to Firestore.

    Returns the graph + wf_id for the UI to render as a flow diagram.
    """
    if not req.intent.strip():
        raise HTTPException(status_code=422, detail="intent must not be empty")

    try:
        graph = await plan(req.intent.strip())
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        logger.error("composer/plan failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Planner failed — see logs")

    wf_id = graph["wf_id"]
    version = "v1"

    # Write canvas root document
    _get_fs().collection(_CANVAS_COLLECTION).document(wf_id).set({
        "wf_id": wf_id,
        "goal": graph.get("goal", req.intent),
        "summary": graph.get("summary", ""),
        "status": "draft",
        "active_version": version,
        "run_params": graph.get("run_params", []),
        "created_at": _now(),
        "created_by": uid,
    })

    # Write first version
    (_get_fs().collection(_CANVAS_COLLECTION).document(wf_id)
     .collection("versions").document(version).set({
         "graph": graph,
         "created_at": _now(),
         "note": "Initial graph from planner",
     }))

    # Write log
    _write_log(wf_id, "graph_created", version, "Planner generated initial graph from intent")

    return {
        "wf_id": wf_id,
        "graph": graph,
        "summary": graph.get("summary", ""),
        "run_params": graph.get("run_params", []),
    }


@router.post("/approve")
async def composer_approve(req: ApproveRequest, uid: str = Depends(verify_token)):
    """
    Marks the canvas as approved. Reads active_version graph from Firestore.

    Returns the endpoint and run_params for the test UI.
    """
    canvas_ref = _get_fs().collection(_CANVAS_COLLECTION).document(req.wf_id)
    canvas = canvas_ref.get()

    if not canvas.exists:
        raise HTTPException(status_code=404, detail=f"Workflow '{req.wf_id}' not found")

    data = canvas.to_dict()

    if data.get("status") == "approved":
        return {
            "wf_id": req.wf_id,
            "endpoint": data.get("endpoint"),
            "run_params": data.get("run_params", []),
            "gcs_path": data.get("codegen_gcs_path"),
            "status": "already_approved",
        }

    active_version = data.get("active_version", "v1")
    version_doc = canvas_ref.collection("versions").document(active_version).get()
    if not version_doc.exists:
        raise HTTPException(status_code=404, detail=f"Version '{active_version}' not found")

    graph = version_doc.to_dict().get("graph", {})

    try:
        gcs_uri = upload_workflow(graph)
    except Exception as e:
        logger.error("codegen upload failed wf_id=%s: %s", req.wf_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Codegen failed: {e}")

    endpoint = f"/composer/agents/{req.wf_id}/run"

    canvas_ref.update({
        "status": "approved",
        "endpoint": endpoint,
        "codegen_gcs_path": gcs_uri,
        "approved_at": _now(),
        "approved_by": uid,
    })

    _write_log(req.wf_id, "approved", active_version,
               f"Approved — codegen uploaded to {gcs_uri}")

    return {
        "wf_id": req.wf_id,
        "endpoint": endpoint,
        "run_params": data.get("run_params", []),
        "gcs_path": gcs_uri,
        "status": "approved",
    }


@router.post("/agents/{wf_id}/run")
async def composer_run(wf_id: str, req: RunRequest, uid: str = Depends(verify_token)):
    """
    Execute an approved workflow with runtime params.

    Request body: { "params": { "client_name": "John", "recipient_email": "..." } }
    """
    canvas_ref = _get_fs().collection(_CANVAS_COLLECTION).document(wf_id)
    canvas = canvas_ref.get()

    if not canvas.exists:
        raise HTTPException(status_code=404, detail=f"Workflow '{wf_id}' not found")

    data = canvas.to_dict()

    if data.get("status") != "approved":
        raise HTTPException(status_code=400, detail=f"Workflow '{wf_id}' is not approved — status: {data.get('status')}")

    gcs_uri = data.get("codegen_gcs_path")
    if not gcs_uri:
        raise HTTPException(status_code=400, detail=f"Workflow '{wf_id}' has no generated code — re-approve to trigger codegen")

    active_version = data.get("active_version", "v1")
    _write_log(wf_id, "run_started", active_version, f"Run triggered by {uid} with params: {list(req.params.keys())}")

    try:
        code = download_workflow_code(wf_id)
        module_globals: dict = {}
        exec(compile(code, f"{wf_id}.py", "exec"), module_globals)  # noqa: S102
        execute_fn = module_globals["execute"]
        result = await execute_fn(req.params)
    except Exception as e:
        logger.error("composer/run failed wf_id=%s: %s", wf_id, e, exc_info=True)
        _write_log(wf_id, "run_failed", active_version, str(e))
        raise HTTPException(status_code=500, detail=f"Execution failed: {e}")

    _write_log(wf_id, "run_completed", active_version, "Run completed successfully")

    return {
        "wf_id": wf_id,
        "version": active_version,
        "status": "done",
        "outputs": result.get("outputs", {}),
    }
