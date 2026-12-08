"""Assist — FastAPI Router (GCP-native).

Intent recognition via Vertex AI (Gemini), then dispatches to internal services.

Endpoints (UI contract):
  POST /assist/chat                  → intent classify + dispatch
  GET  /assist/progress/{task_id}    → SSE progress stream (Firestore)
  POST /assist/rebalance/confirm     → confirm borderline rebalance
"""

import asyncio
import json
import logging
import os
import re
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from google import genai

from auth_dependency import verify_token
from google.cloud import firestore as _firestore
from meeting_prep.router import (
    _call_mcp_tool,
    _get_fs,
    _poll_firestore_progress,
    _ensure_meeting_context,
    _is_calendar_event_id,
    _resolve_client_name_from_event,
)
from bq_cache import put_cached, today as cache_today
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assist", tags=["Assist"])

_PROJECT = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
_LOCATION = os.getenv("GCP_LOCATION", "us-west1")

# ── Gemini client (Vertex AI via ADC) ────────────────────────────────────────

_genai_client = genai.Client(vertexai=True, project=_PROJECT, location="global")
_GEMINI_MODEL = os.getenv("GEMINI_MODEL_ID", "gemini-2.0-flash-lite")

# ── Activity log (Firestore) ─────────────────────────────────────────────────

def _log_activity(user_id: str, module: str, summary: str, params: dict):
    """Write a completed-task entry to Firestore assist_activity_log."""
    try:
        _get_fs().collection("assist_activity_log").add({
            "user_id": user_id,
            "module": module,
            "summary": summary,
            "params_used": params,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
    except Exception as e:
        logger.error("Activity log write failed: %s", e)


# ── Task progress registry (in-memory SSE) ───────────────────────────────────
# task_id → list of {message, pct, done, result} events

_tasks: dict[str, list] = {}


def _task_update(task_id: str, message: str, pct: int, done: bool = False, result: dict = None):
    event = {"message": message, "pct": pct, "done": done}
    if result is not None:
        event["result"] = result
    _tasks.setdefault(task_id, []).append(event)


# ── Module registry ───────────────────────────────────────────────────────────
# Adding a new module = one dict entry here. Router logic never changes.

MODULES = {
    "report": {
        "description": "Generate a client portfolio report. If a specific section is requested (holdings, performance, allocation, commentary, activity, planning), extract it as 'section'. Otherwise generate the full report.",
        "required_params": ["client_name", "period"],
        "param_descriptions": {
            "client_name": "Full name of the client (e.g. Sarah Mitchell)",
            "period": "Reporting period (e.g. Q4-2025, YTD-2025, Q1-2024). Normalise to Q#-YYYY or YTD-YYYY format.",
            "section": "Optional — specific section: holdings, performance, allocation, commentary, activity, or planning",
        },
        "example": "Generate Q4 2025 report for Sarah Mitchell",
    },
    "rebalance": {
        "description": "Run portfolio rebalancing analysis for a client — drift, trade proposals, risk.",
        "required_params": ["client_name"],
        "param_descriptions": {
            "client_name": "Full name of the client (e.g. David Chen)",
        },
        "example": "Rebalance portfolio for David Chen",
    },
    "meeting_prep": {
        "description": "Prepare a meeting brief for a client — portfolio snapshot, risks, talking points, next best actions.",
        "required_params": ["client_name"],
        "param_descriptions": {
            "client_name": "Full name of the client (e.g. Mary Hargrave)",
        },
        "example": "Prepare meeting brief for Mary Hargrave",
    },
    "research": {
        "description": "Market research on sectors, companies, ETFs, or investment themes.",
        "required_params": ["query"],
        "param_descriptions": {
            "query": "The research topic (e.g. large cap tech sector, renewable energy stocks, NVDA)",
        },
        "example": "Research large cap tech sector",
    },
}

# ── System prompt builder ─────────────────────────────────────────────────────

def _build_system_prompt() -> str:
    module_lines = []
    for name, cfg in MODULES.items():
        params = ", ".join(
            f"{p} ({cfg['param_descriptions'][p]})"
            for p in cfg["required_params"]
        )
        module_lines.append(
            f'- "{name}": {cfg["description"]} | Required params: {params} | Example: "{cfg["example"]}"'
        )
    modules_block = "\n".join(module_lines)

    return f"""You are an intent classifier for a wealth advisory platform assistant.

Your job is to analyse the user's message and conversation history, then return a JSON object.

Supported modules:
{modules_block}

Rules:
1. If the message is clearly unrelated to any supported module, set intent to "unknown". The rejection_message must be brief and professional.
2. If the intent is clear but required params are missing, set intent to the module name, list missing_params, and write a short follow_up_question asking for the first missing param only.
3. If the intent is clear and all required params are present (from the message or conversation history), set intent to the module name, populate params with all collected values, and set dispatch to true.
4. The current message is ALWAYS the source of truth for intent. History is only used to fill in missing params from a previous follow-up question.
5. Never ask for a param that was already provided.
6. Intent must be inferred from action words (e.g. "prepare", "brief", "rebalance", "report", "research", "generate") UNLESS the conversation history shows the assistant just asked for a missing param — in that case treat the current message as the answer.
7. A message that is ONLY a short value with no action word must NEVER be classified as a new module UNLESS history shows the assistant just asked for that value. If no such context exists, set intent to "unknown".
8. For "research", the query must be a topic, sector, company, ticker, or theme — never a person's name alone.
9. For "report" intent: if the message mentions a specific section (holdings, performance, allocation, commentary, activity, planning), include it as "section" in params. If no section is mentioned, omit "section" from params entirely.
10. For period: normalise to Q#-YYYY format (e.g. "Q4 2025" → "Q4-2025", "YTD" → "YTD-2025"). Current year is 2025.

Return ONLY valid JSON. No explanation, no markdown fences. Schema:
{{
  "intent": "<module_name> | unknown",
  "dispatch": true | false,
  "params": {{}},
  "missing_params": [],
  "follow_up_question": "<string or null>",
  "rejection_message": "<string or null — only when intent=unknown>"
}}"""


# ── LLM call ──────────────────────────────────────────────────────────────────

async def _classify_intent(message: str, history: list[dict]) -> dict:
    """One Gemini call to classify intent and identify missing params."""
    system = _build_system_prompt()

    # Build conversation turns as text block for Gemini
    history_text = ""
    if history:
        history_text = "\n".join(
            f"{m['role'].upper()}: {m['content']}" for m in history[-6:]
        )

    prompt = f"{system}\n\n{'Conversation history:\n' + history_text + chr(10) if history_text else ''}USER: {message}"

    raw = ""
    try:
        response = await asyncio.to_thread(
            _genai_client.models.generate_content,
            model=_GEMINI_MODEL,
            contents=prompt,
        )
        raw = (response.text or "").strip()

        if not raw:
            logger.error("Intent classifier returned empty response")
            return _fallback_classification()

        # Strip markdown fences if present
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        return json.loads(raw.strip())

    except json.JSONDecodeError as e:
        logger.error("Intent classifier JSON parse failed: %s | raw: %s", e, raw[:300])
        return _fallback_classification()
    except Exception as e:
        logger.error("Intent classifier LLM call failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Intent classification failed")


def _fallback_classification() -> dict:
    return {
        "intent": "unknown",
        "dispatch": False,
        "params": {},
        "missing_params": [],
        "follow_up_question": None,
        "rejection_message": "I'm having trouble understanding that right now. Could you rephrase?",
    }


# ── Dispatch helpers ──────────────────────────────────────────────────────────

async def _dispatch_meeting_prep(params: dict, uid: str, user_id: str = "default") -> dict:
    """Kick off meeting prep via MCP — returns pending result with task_id."""
    client_name = params["client_name"]

    if _is_calendar_event_id(client_name):
        resolved = _resolve_client_name_from_event(uid, client_name)
        if resolved:
            client_name = resolved

    task_id = uuid.uuid4().hex
    task = f"Generate full meeting brief for {client_name}"
    today = cache_today()

    async def _bg():
        try:
            result = await _call_mcp_tool("get_meeting_brief", {"task": task, "task_id": task_id})
            status = result.get("status")
            if status not in ("ok", "partial"):
                _get_fs().collection("meeting_prep_progress").document(task_id).set({
                    "pct": 100, "message": "Failed", "done": True,
                    "result": {"type": "error", "message": result.get("data", {}).get("message", "Meeting prep failed")},
                    "updated_at": _firestore.SERVER_TIMESTAMP,
                })
                return
            data = result.get("data", {})
            meeting_id = data.get("meeting_id") or f"direct_{uuid.uuid4().hex[:8]}"
            client_id = data.get("client_id", "")
            brief = data.get("result", data)
            if client_id and isinstance(brief.get("client"), dict) and not brief["client"].get("customerId") and not brief["client"].get("clientId"):
                brief["client"]["customerId"] = client_id
            _ensure_meeting_context(client_id, meeting_id, today)
            put_cached(f"cockpit#{meeting_id}", today, brief)
            _log_activity(user_id, "meeting_prep", f"Prepare meeting brief for {client_name}", params)
            _get_fs().collection("meeting_prep_progress").document(task_id).set({
                "pct": 100, "message": "Meeting brief ready", "done": True,
                "result": {"type": "meeting_prep", "data": brief, "meeting_id": meeting_id},
                "updated_at": _firestore.SERVER_TIMESTAMP,
            })
        except Exception as e:
            logger.error("[assist] meeting_prep bg task failed: %s", e, exc_info=True)
            try:
                _get_fs().collection("meeting_prep_progress").document(task_id).set({
                    "pct": 100, "message": "Failed", "done": True,
                    "result": {"type": "error", "message": str(e)},
                    "updated_at": _firestore.SERVER_TIMESTAMP,
                })
            except Exception:
                pass

    asyncio.create_task(_bg())
    return {"type": "meeting_prep_pending", "task_id": task_id}


def _resolve_client_id(client_name: str) -> str:
    """Resolve client_name → client_id via BQ. Returns empty string if not found."""
    try:
        from client_monitor.tools.cs_tool import _cs_table, execute_bq_query
        rows = execute_bq_query(
            f"SELECT client_id FROM {_cs_table('client')} "
            f"WHERE LOWER(name) = '{client_name.lower().replace(chr(39), '')}' LIMIT 1"
        )
        if rows and "error" not in rows[0]:
            return rows[0]["client_id"]
        words = [w for w in client_name.lower().split() if len(w) > 2]
        if words:
            like = "%" + "%".join(words) + "%"
            rows = execute_bq_query(
                f"SELECT client_id FROM {_cs_table('client')} "
                f"WHERE LOWER(name) LIKE '{like}' LIMIT 1"
            )
            if rows and "error" not in rows[0]:
                return rows[0]["client_id"]
    except Exception as e:
        logger.warning("[assist] client_id resolution failed for '%s': %s", client_name, e)
    return ""


async def _dispatch_rebalance(params: dict, user_id: str = "default", client_id: str = "", skip_preflight: bool = False) -> dict:
    """Resolve client → run pre-flight assess → fire full analysis as background task."""
    client_name = params["client_name"]
    try:
        cid = client_id or _resolve_client_id(client_name)
        if not cid:
            return {"type": "error", "message": f"Client '{client_name}' not found."}

        if skip_preflight:
            band = "proceed"
            assessment = {}
        else:
            from portfolio_rebalance.strands_financial_planner_agent import run_pre_flight
            assessment = await run_pre_flight(cid)

            if "error" in assessment:
                logger.warning("[assist] pre-flight failed for %s: %s — skipping gate", cid, assessment["error"])
                band = "proceed"
            else:
                band = assessment.get("band", "proceed")
                logger.info("[assist] pre-flight band=%s for %s | verdict=%s", band, cid, assessment.get("verdict", ""))

        if band == "no_rebalance":
            return {
                "type": "no_rebalance",
                "verdict": assessment.get("verdict", ""),
                "justification": assessment.get("justification", ""),
            }

        if band == "ask_user":
            return {
                "type": "rebalance_confirm",
                "client_id": cid,
                "client_name": client_name,
                "verdict": assessment.get("verdict", ""),
                "justification": assessment.get("justification", ""),
                "signals": assessment.get("signals", []),
            }

        task_id = uuid.uuid4().hex
        _task_update(task_id, "Starting rebalance", 0)

        def _run_in_thread():
            async def _inner():
                try:
                    _task_update(task_id, "Preparing analysis", 5)
                    _last_pct = [14]

                    def _progress(pct: int, message: str):
                        if pct <= _last_pct[0]:
                            return
                        _last_pct[0] = pct
                        _task_update(task_id, message, pct)

                    from portfolio_rebalance.router import _run_agent_for_client
                    result = await _run_agent_for_client(cid, refresh=False, progress_fn=_progress)
                    _log_activity(user_id, "rebalance", f"Rebalance portfolio for {client_name}", params)
                    _task_update(task_id, "Analysis complete", 100, done=True,
                                 result={"type": "rebalance", "data": result.get("rebalancing_action", result),
                                         "client_id": cid, "client_name": client_name})
                except Exception as e:
                    logger.error("[assist] rebalance bg task failed for %s: %s", cid, e, exc_info=True)
                    _task_update(task_id, "Failed", 100, done=True,
                                 result={"type": "error", "message": "Rebalancing failed. Please try again."})

            asyncio.run(_inner())

        import threading
        threading.Thread(target=_run_in_thread, daemon=True).start()

        return {
            "type": "rebalance_pending",
            "task_id": task_id,
            "verdict": assessment.get("verdict", ""),
            "band": assessment.get("band", "proceed"),
        }

    except Exception as exc:
        logger.error("[assist] rebalance dispatch failed: %s", exc, exc_info=True)
        return {"type": "error", "message": "Rebalance service unavailable"}


async def _dispatch_research(params: dict, user_id: str = "default") -> dict:
    """Call market research pipeline directly."""
    try:
        from market_research.models import ResearchRequest
        from market_research.orchestrator import run_research_pipeline
        req = ResearchRequest(query=params["query"], include_docx=True, include_pptx=True)
        report = await asyncio.to_thread(run_research_pipeline, req)
        summary = f"Research {params['query']}"
        _log_activity(user_id, "research", summary, params)
        return {"type": "research", "data": report.model_dump()}
    except Exception as exc:
        logger.error("[assist] research dispatch failed: %s", exc)
        return {"type": "error", "message": "Research service unavailable"}


async def _dispatch_report(params: dict, user_id: str = "default") -> dict:
    """Dispatch to client report orchestrator — mirrors integrated assist pattern."""
    try:
        from client_report.core.orchestrator import orchestrator
        from client_report.core.state_manager import state_manager
        from client_report.services.client_repository import client_repository

        client_name = params["client_name"]
        period = params["period"]
        section = params.get("section")

        if not client_repository.find_client(client_name):
            return {"type": "error", "message": f"Couldn't find data for **{client_name}**."}

        session_id = orchestrator.create_session()
        state = state_manager.get_or_create_session(session_id)
        state.add_data("client_name", client_name)
        state.add_data("period", period)

        await orchestrator.handle_message(session_id, client_name, None, None)

        if section:
            second_message = f"{section} for {client_name} {period}"
        else:
            second_message = f"generate report for {client_name} {period}"
        response = await orchestrator.handle_message(session_id, second_message, None, None)

        summary = f"Generate {period} {section + ' section' if section else 'report'} for {client_name}"
        _log_activity(user_id, "report", summary, params)
        return {"type": "report", "data": response, "session_id": session_id}
    except Exception as exc:
        logger.error("[assist] report dispatch failed: %s", exc, exc_info=True)
        return {"type": "error", "message": "Report service unavailable"}


_DISPATCHERS = {
    "report": _dispatch_report,
    "rebalance": _dispatch_rebalance,
    "meeting_prep": _dispatch_meeting_prep,
    "research": _dispatch_research,
}

_DISPATCH_NEEDS_UID = {"report", "research"}

# ── Request / Response models ─────────────────────────────────────────────────

class ChatMessage(BaseModel):
    role: str = Field(..., description="user or assistant")
    content: str


class AssistChatRequest(BaseModel):
    message: str = Field(..., description="The user's current message")
    session_id: Optional[str] = None
    conversation_history: list[ChatMessage] = Field(default_factory=list)
    user_id: Optional[str] = None


class RebalanceConfirmRequest(BaseModel):
    client_id: str
    client_name: str
    user_id: Optional[str] = None


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/chat")
async def assist_chat(req: AssistChatRequest, uid: str = Depends(verify_token)):
    """Classify intent via LLM and dispatch to the appropriate service."""
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    history = [{"role": m.role, "content": m.content} for m in req.conversation_history]

    classification = await _classify_intent(req.message, history)

    intent = classification.get("intent", "unknown")
    logger.info("Assist intent: %s | dispatch: %s | missing: %s",
                intent, classification.get("dispatch"), classification.get("missing_params"))

    # Unknown intent → reject
    if intent == "unknown":
        rejection = classification.get("rejection_message") or (
            "That's outside what I can help with here. I handle client reports, rebalancing, meeting prep, and market research."
        )
        return JSONResponse(content={"intent": "unknown", "dispatch": False, "reply": rejection})

    # Missing params → ask follow-up
    if not classification.get("dispatch"):
        follow_up = classification.get("follow_up_question") or (
            f"Could you provide the missing details: {', '.join(classification.get('missing_params', []))}?"
        )
        return JSONResponse(content={
            "intent": intent,
            "dispatch": False,
            "missing_params": classification.get("missing_params", []),
            "params": classification.get("params", {}),
            "reply": follow_up,
        })

    # All params collected → dispatch
    params = classification.get("params", {})
    # Use user_id from request body (email) — uid from token is Firebase UID which differs
    effective_user_id = req.user_id or uid

    dispatcher = _DISPATCHERS.get(intent)
    if not dispatcher:
        raise HTTPException(status_code=500, detail=f"No dispatcher for module: {intent}")

    try:
        if intent == "meeting_prep":
            result = await dispatcher(params, uid, effective_user_id)
        elif intent == "rebalance":
            result = await dispatcher(params, effective_user_id)
        elif intent in ("report", "research"):
            result = await dispatcher(params, effective_user_id)
        else:
            result = await dispatcher(params)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Dispatch failed for %s: %s", intent, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Module execution failed")

    return JSONResponse(content={"intent": intent, "dispatch": True, "params": params, "result": result})


@router.get("/progress/{task_id}")
async def assist_progress(task_id: str, uid: str = Depends(verify_token)):
    """SSE stream — drains in-memory event queue until done."""

    async def _stream():
        for _ in range(900):  # max 15 min
            queue = _tasks.get(task_id)
            if queue:
                while queue:
                    ev = queue.pop(0)
                    yield f"data: {json.dumps({'task_id': task_id, 'pct': ev['pct'], 'message': ev['message'], 'done': ev['done']})}\n\n"
                    if ev.get("done"):
                        if "result" in ev:
                            yield f"data: {json.dumps({'task_id': task_id, 'type': 'result', 'result': ev['result']})}\n\n"
                        _tasks.pop(task_id, None)
                        return
            # Firestore fallback for meeting_prep (still uses Firestore progress)
            doc = _poll_firestore_progress(task_id)
            if doc:
                pct = doc.get("pct", 0)
                yield f"data: {json.dumps({'task_id': task_id, 'pct': pct, 'message': doc.get('message', ''), 'done': doc.get('done', False)})}\n\n"
                if doc.get("done"):
                    result = doc.get("result")
                    if result:
                        yield f"data: {json.dumps({'task_id': task_id, 'type': 'result', 'result': result})}\n\n"
                    return
            await asyncio.sleep(1)
        yield f"data: {json.dumps({'task_id': task_id, 'pct': 100, 'message': 'Timed out', 'done': True})}\n\n"

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/rebalance/confirm")
async def rebalance_confirm(req: RebalanceConfirmRequest, uid: str = Depends(verify_token)):
    """Confirm a borderline rebalance after user approval — skips pre-flight."""
    cid = req.client_id or _resolve_client_id(req.client_name)
    if not cid:
        return JSONResponse(content={"intent": "rebalance", "dispatch": True,
                                     "result": {"type": "error", "message": f"Client '{req.client_name}' not found."}})
    result = await _dispatch_rebalance(
        {"client_name": req.client_name}, user_id=req.user_id or uid, client_id=cid, skip_preflight=True
    )
    return JSONResponse(content={"intent": "rebalance", "dispatch": True, "result": result})


@router.get("/activity-log")
async def activity_log(user_id: str, uid: str = Depends(verify_token)):
    """Return latest completed task log entries for SuggestedPrompts quick links."""
    try:
        # First check total docs in collection
        all_docs = list(_get_fs().collection("assist_activity_log").limit(5).stream())
        logger.info("[activity-log] total sample docs in collection: %d", len(all_docs))
        for d in all_docs:
            logger.info("[activity-log] sample doc: %s", d.to_dict())

        docs = list(
            _get_fs()
            .collection("assist_activity_log")
            .where("user_id", "==", user_id)
            .limit(50)
            .stream()
        )
        logger.info("[activity-log] user_id=%s matched %d docs", user_id, len(docs))
        logs = []
        for doc in docs:
            d = doc.to_dict()
            logs.append({
                "log_id": doc.id,
                "module": d.get("module", ""),
                "summary": d.get("summary", ""),
                "params_used": d.get("params_used", {}),
                "timestamp": d.get("timestamp", ""),
            })
        logs.sort(key=lambda x: x["timestamp"], reverse=True)
        return {"logs": logs[:20]}
    except Exception as exc:
        logger.warning("activity-log fetch failed: %s", exc, exc_info=True)
        return {"logs": []}
