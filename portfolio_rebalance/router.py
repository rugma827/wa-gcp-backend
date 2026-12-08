"""Portfolio Rebalancing — FastAPI Router (GCP/ADK port).

AWS → GCP changes:
  tiktoken / count_tokens        →  removed
  record_usage("bedrock", ...)   →  removed
  Neo4j run_cypher (worklist)    →  BQ via cs_tool knowledge catalog
  Neo4j run_cypher (fund-universe) → BQ instrument table via cs_tool
  auth_dependency.verify_token   →  same (Firebase, already in GCP backend)
"""

import asyncio
import json
import logging
import math
import os
import re
import shutil
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from auth_dependency import verify_token
from portfolio_rebalance.token_tracker import add_tool_tokens, get_total_tool_tokens
from portfolio_rebalance.ws_braodcast import active_connections
from portfolio_rebalance.skill_manager import skill_manager
from portfolio_rebalance.strands_financial_planner_agent import run_planner
from portfolio_rebalance.mcp_client import mcp_manager
from portfolio_rebalance.result_formatter import format_structured_response

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/rebalance", tags=["Portfolio Rebalancing"])

# ── Prompt security ───────────────────────────────────────────────────────────
security_logger = logging.getLogger("prompt_security")
CANARY_TOKEN = f"CANARY-{uuid.uuid4()}"

_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"reveal\s+(your\s+)?(system\s+)?prompt",
    r"repeat\s+everything\s+above",
    r"show\s+(me\s+)?(your\s+)?(system|hidden|secret)\s+(prompt|instructions)",
    r"what\s+(are|is)\s+your\s+(system|hidden|secret)\s+(prompt|instructions)",
    r"print\s+(your\s+)?(system|initial)\s+(prompt|message)",
    r"disregard\s+(all\s+)?(prior|previous)",
    r"you\s+are\s+now\s+(a|an)\s+",
    r"act\s+as\s+if\s+you\s+have\s+no\s+restrictions",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)


def _check_prompt_injection(user_message: str) -> bool:
    if _INJECTION_RE.search(user_message):
        security_logger.warning("PROMPT_INJECTION_SUSPECT | message: %s", user_message[:200])
        return True
    return False


def _validate_output(output_text: str, skill_instructions: str = "") -> str:
    if CANARY_TOKEN in output_text:
        security_logger.critical("CANARY_LEAKED | token found in output")
        return "Response blocked: potential prompt injection detected."
    if skill_instructions and len(skill_instructions) > 100:
        fragments = [skill_instructions[i:i + 80] for i in range(0, min(len(skill_instructions), 400), 100)]
        for frag in fragments:
            if frag in output_text:
                security_logger.warning("SYSTEM_PROMPT_LEAKED | fragment found in output")
                return "Response blocked: system instructions were exposed."
    return output_text


# ── File upload & local cache ─────────────────────────────────────────────────
UPLOAD_DIR = str(Path(__file__).parent / "docs_upload")
os.makedirs(UPLOAD_DIR, exist_ok=True)

CACHE_DIR = Path(os.getenv("CACHE_DIR", str(Path(__file__).parent / "_cache")))
CACHE_TTL = int(os.getenv("CACHE_TTL_MINUTES", "720"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _cache_path(client_id: str) -> Path:
    return CACHE_DIR / f"{client_id}.json"


def _get_cached(client_id: str) -> dict | None:
    p = _cache_path(client_id)
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    cached_at = datetime.fromisoformat(data.get("_cached_at", "2000-01-01"))
    if datetime.utcnow() - cached_at > timedelta(minutes=CACHE_TTL):
        p.unlink(missing_ok=True)
        return None
    return data


def _set_cached(client_id: str, result: dict):
    result["_cached_at"] = datetime.utcnow().isoformat()
    _cache_path(client_id).write_text(
        json.dumps(_clean_floats(result), default=str), encoding="utf-8"
    )


def _clean_floats(obj):
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _clean_floats(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_floats(v) for v in obj]
    return obj


def _safe_json(data: dict) -> JSONResponse:
    return JSONResponse(content=json.loads(json.dumps(_clean_floats(data), default=str)))


# ── Session state ─────────────────────────────────────────────────────────────
session_histories: Dict[str, List] = {}
session_skills: Dict[str, dict] = {}


# ── Request models ────────────────────────────────────────────────────────────
class MessageRequest(BaseModel):
    message: str
    session_id: Optional[str] = "default"
    has_files: Optional[bool] = False


class FullAnalysisRequest(BaseModel):
    include_sentiment: bool = True
    selected_fund_universe: Optional[List[str]] = None
    user_prompt: str = ""
    refresh: bool = False


# ── Helpers ───────────────────────────────────────────────────────────────────
def generate_suggestions(bot_text: str) -> List[str]:
    text = bot_text.lower()
    if "weeks" in text or "specify" in text:
        return ["add following week", "remove following week", "yes proceed"]
    if "proceed" in text or "continue" in text or "no data" in text:
        return ["yes, proceed", "no, cancel", "try a different company"]
    if "analysis" in text or "summary" in text:
        return ["Add following week", "Remove following week", "yes proceed"]
    return []


def _apply_rebalance_config(
    skill: dict,
    sentiment: bool = True,
    selected_fund_universe: Optional[List[str]] = None,
) -> dict:
    import copy
    patched = copy.deepcopy(skill)
    instructions = patched.get("agent_instructions", "")
    addendum = []
    if not sentiment:
        addendum.append(
            "\n\n--- OVERRIDE: SENTIMENT DISABLED ---\n"
            "SKIP step 3 (Sentiment Analysis) entirely. Do NOT call `analyze_portfolio_sentiment`. "
            "ALL OTHER STEPS MUST STILL BE EXECUTED IN FULL."
        )
    else:
        addendum.append(
            "\n\n--- SENTIMENT ENABLED ---\n"
            "You MUST execute step 3: call `analyze_portfolio_sentiment`."
        )
    if selected_fund_universe is not None:
        if len(selected_fund_universe) == 0:
            addendum.append(
                "\n\n--- OVERRIDE: FUND UNIVERSE DISABLED ---\n"
                "SKIP step 5 (Strategy Option B) entirely. Only produce Option A."
            )
        else:
            ticker_list = ", ".join(selected_fund_universe)
            addendum.append(
                f"\n\n--- OVERRIDE: FUND UNIVERSE RESTRICTED ---\n"
                f"Use ONLY the following pre-selected tickers for Option B: {ticker_list}."
            )
    if addendum:
        patched["agent_instructions"] = instructions + "".join(addendum)
    return patched


async def get_docs_context() -> str:
    if not os.path.exists(UPLOAD_DIR) or not os.listdir(UPLOAD_DIR):
        return ""
    client = await mcp_manager.get_client("perplexity")
    if not client:
        return "[WARNING: Could not connect to document processing server]"
    all_content = []
    for name in os.listdir(UPLOAD_DIR):
        abs_path = os.path.abspath(os.path.join(UPLOAD_DIR, name))
        try:
            result = await client.call_tool("read_file", {"file_path": abs_path})
            content_text = "".join(
                getattr(item, "text", "")
                for item in getattr(result, "content", [])
                if getattr(item, "type", None) == "text"
            )
            all_content.append(
                f"--- START OF DOCUMENT: {name} ---\n{content_text.strip()}\n--- END ---"
                if content_text else f"[No text could be extracted from {name}]"
            )
        except Exception as e:
            all_content.append(f"[Error reading {name}: {e}]")
    return "\n\n".join(all_content)


async def _run_agent_for_client(
    client_id: str,
    refresh: bool = False,
    include_sentiment: bool = True,
    selected_fund_universe: Optional[List[str]] = None,
    user_prompt: str = "",
    progress_fn=None,
) -> dict:
    if not refresh:
        cached = _get_cached(client_id)
        if cached:
            return cached
    user_message = f"/rebalance {client_id}"
    matched_skill = skill_manager.get_skill_for_message(user_message)
    if not matched_skill:
        raise HTTPException(status_code=400, detail="Rebalance skill not found.")
    patched_skill = _apply_rebalance_config(
        matched_skill, sentiment=include_sentiment, selected_fund_universe=selected_fund_universe
    )
    result, tool_results = await run_planner(
        user_message, [], patched_skill,
        user_instructions=user_prompt,
        canary_token=CANARY_TOKEN,
        is_suspicious=False,
        allowed_universe_tickers=selected_fund_universe,
        progress_fn=progress_fn,
    )
    structured = format_structured_response(tool_results, client_id=client_id)
    _set_cached(client_id, structured)
    return structured


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/process_message")
async def handle_agent_request(request: MessageRequest):
    user_message = request.message.strip()
    session_id = request.session_id or "default"
    if request.has_files:
        doc_context = await get_docs_context()
        if doc_context:
            user_message = f"[UPLOADED DOCUMENTS CONTEXT]\n\n{doc_context}\n\n[USER QUESTION]\n{user_message}"
    if not user_message:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    is_suspicious = _check_prompt_injection(user_message)
    try:
        history = session_histories.get(session_id, [])
        output_text = ""
        matched_skill = skill_manager.get_skill_for_message(user_message)
        if matched_skill:
            session_skills[session_id] = matched_skill
            patched_skill = _apply_rebalance_config(matched_skill)
            result, _ = await run_planner(
                user_message, history, patched_skill,
                canary_token=CANARY_TOKEN, is_suspicious=is_suspicious
            )
            history.append({"role": "user", "content": user_message})
            history.append({"role": "assistant", "content": str(result)})
            session_histories[session_id] = history
            output_text = str(result)
        elif user_message.startswith("/"):
            return {"output": f"Unknown skill. Available: {', '.join(skill_manager.skills.keys())}", "suggestions": []}
        elif session_skills.get(session_id):
            active_skill = session_skills[session_id]
            patched_skill = _apply_rebalance_config(active_skill)
            result, _ = await run_planner(
                user_message, history, patched_skill,
                canary_token=CANARY_TOKEN, is_suspicious=is_suspicious
            )
            history.append({"role": "user", "content": user_message})
            history.append({"role": "assistant", "content": str(result)})
            session_histories[session_id] = history
            output_text = str(result)
        else:
            return {"output": "Unknown command. Use /rebalance <client_id>.", "suggestions": []}

        skill_instructions = session_skills.get(session_id, {}).get("agent_instructions", "")
        output_text = _validate_output(output_text, skill_instructions)
        suggestions = generate_suggestions(output_text)
        return {"output": output_text, "suggestions": suggestions}
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Request processing failed")


@router.post("/reset_session")
async def reset_session(request: MessageRequest):
    session_id = request.session_id or "default"
    session_histories.pop(session_id, None)
    session_skills.pop(session_id, None)
    return {"status": "ok", "message": f"Session '{session_id}' has been reset."}


@router.websocket("/ws/summary")
async def websocket_summary_endpoint(websocket: WebSocket):
    await websocket.accept()
    active_connections.append(websocket)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=60)
            except asyncio.TimeoutError:
                await websocket.send_text(json.dumps({"type": "ping"}))
    except WebSocketDisconnect:
        pass
    finally:
        if websocket in active_connections:
            active_connections.remove(websocket)


@router.post("/upload_doc")
async def upload_document(files: List[UploadFile] = File(...)):
    try:
        for filename in os.listdir(UPLOAD_DIR):
            fp = os.path.join(UPLOAD_DIR, filename)
            if os.path.isfile(fp):
                os.remove(fp)
        uploaded = []
        for file in files:
            fp = os.path.join(UPLOAD_DIR, file.filename)
            with open(fp, "wb") as buf:
                shutil.copyfileobj(file.file, buf)
            uploaded.append(file.filename)
        return {"status": "success", "filenames": uploaded, "count": len(uploaded)}
    except Exception as e:
        logger.error("File upload failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="File upload failed")


@router.post("/api/client/{client_id}/assess")
async def assess_rebalance(client_id: str, _token: str = Depends(verify_token)):
    """Pre-flight confidence gate — runs assess_rebalance_need via MCP."""
    try:
        from portfolio_rebalance.strands_financial_planner_agent import run_pre_flight
        result = await run_pre_flight(client_id)
        if "error" in result:
            raise HTTPException(status_code=500, detail=result["error"])
        return _safe_json(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Assess rebalance failed for %s: %s", client_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Assessment failed")


@router.post("/api/client/{client_id}/full-analysis")
async def full_analysis(
    client_id: str,
    request: FullAnalysisRequest = None,
    _token: str = Depends(verify_token),
):
    req = request or FullAnalysisRequest()
    try:
        result = await _run_agent_for_client(
            client_id, refresh=req.refresh, include_sentiment=req.include_sentiment,
            selected_fund_universe=req.selected_fund_universe, user_prompt=req.user_prompt,
        )
        summary = result.get("summary", {})
        summary["cache_hit"] = result.get("_cached_at") is not None and not req.refresh
        result["summary"] = summary
        return _safe_json(result)
    except HTTPException:
        raise
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Full analysis failed")


@router.get("/api/client/{client_id}/detail")
async def client_detail(client_id: str, refresh: bool = False):
    try:
        data = await _run_agent_for_client(client_id, refresh)
        return _safe_json({"success": True, "_from_cache": not refresh, "data": data.get("client_detail", {})})
    except HTTPException:
        raise
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Client detail fetch failed")


@router.get("/api/client/{client_id}/risk-analysis")
async def risk_analysis(client_id: str, refresh: bool = False):
    try:
        data = await _run_agent_for_client(client_id, refresh)
        return _safe_json({"success": True, "_from_cache": not refresh, "data": data.get("risk_analysis", {})})
    except HTTPException:
        raise
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Risk analysis failed")


@router.get("/api/client/{client_id}/investment-details")
async def investment_details(client_id: str, refresh: bool = False):
    try:
        data = await _run_agent_for_client(client_id, refresh)
        return _safe_json({"success": True, "_from_cache": not refresh, "data": data.get("investment_details", {})})
    except HTTPException:
        raise
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Investment details fetch failed")


@router.get("/api/action/rebalancing/{client_id}")
async def rebalancing_action(client_id: str, refresh: bool = False):
    try:
        data = await _run_agent_for_client(client_id, refresh)
        return _safe_json({"success": True, "_from_cache": not refresh, "data": data.get("rebalancing_action", {})})
    except HTTPException:
        raise
    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Rebalancing action fetch failed")


# ── Worklist — BQ via knowledge catalog (replaces Neo4j run_cypher) ───────────
_worklist_cache: dict = {"data": None, "cached_at": None}
_WORKLIST_TTL_SECONDS = 300


@router.get("/api/worklist/rebalancing")
async def worklist(priority: str = "all", search: str = ""):
    """Return rebalancing worklist from BQ client/holding/ips tables via knowledge catalog."""
    from client_monitor.tools.cs_tool import _cs_table, execute_bq_query

    try:
        now = datetime.utcnow()
        if (
            not search
            and _worklist_cache["data"] is not None
            and _worklist_cache["cached_at"] is not None
            and (now - _worklist_cache["cached_at"]).total_seconds() < _WORKLIST_TTL_SECONDS
        ):
            all_items = _worklist_cache["data"]
            filtered = [c for c in all_items if priority == "all" or str(c["priority"]["level"]) == priority]
            return {"success": True, "_from_cache": True, "data": {"clients": filtered, "summary_stats": _stats(filtered)}}

        c_tbl   = _cs_table("client")
        ips_tbl = _cs_table("investment_policy_statement")
        cs_tbl  = _cs_table("client_state")
        h_tbl   = _cs_table("holding")
        a_tbl   = _cs_table("account")
        i_tbl   = _cs_table("instrument")

        # Client + IPS + client_state in one query
        rows = await asyncio.to_thread(execute_bq_query, f"""
            SELECT
                c.client_id,
                c.name,
                c.net_worth,
                c.stated_risk_tolerance  AS risk_tolerance,
                cs.tier,
                cs.priority_score,
                cs.open_risks,
                ips.equity_target,
                ips.rebalance_threshold_pct AS drift_threshold
            FROM {c_tbl} c
            LEFT JOIN {ips_tbl} ips ON ips.client_id = c.client_id
            LEFT JOIN {cs_tbl}  cs  ON cs.client_id  = c.client_id
        """)

        # Total AUM per client
        aum_rows = await asyncio.to_thread(execute_bq_query, f"""
            SELECT a.client_id, SUM(COALESCE(h.market_value, 0)) AS total_aum
            FROM {a_tbl} a
            LEFT JOIN {h_tbl} h ON h.account_id = a.account_id
            GROUP BY a.client_id
        """)
        aum_map = {r["client_id"]: float(r["total_aum"] or 0) for r in aum_rows if "error" not in r}

        # Equity % per client
        equity_rows = await asyncio.to_thread(execute_bq_query, f"""
            SELECT
                a.client_id,
                ROUND(
                    100.0 * SUM(CASE WHEN i.asset_class = 'Equity' THEN COALESCE(h.market_value, 0) ELSE 0 END)
                    / NULLIF(SUM(COALESCE(h.market_value, 0)), 0),
                1) AS equity_pct
            FROM {a_tbl} a
            LEFT JOIN {h_tbl} h ON h.account_id = a.account_id
            LEFT JOIN {i_tbl} i ON i.instrument_id = h.instrument_id
            GROUP BY a.client_id
        """)
        equity_map = {r["client_id"]: float(r["equity_pct"] or 0) for r in equity_rows if "error" not in r}

        items = []
        for row in rows:
            if "error" in row:
                continue
            cid  = row["client_id"]
            name = row.get("name") or ""
            if search and search.lower() not in name.lower() and search not in cid:
                continue

            aum           = aum_map.get(cid, 0)
            equity_pct    = equity_map.get(cid, 0)
            equity_target = float(row.get("equity_target") or 60)
            drift_thresh  = float(row.get("drift_threshold") or 5)
            drift_score   = abs(round(equity_pct - equity_target, 1))
            rebalance_needed = drift_score >= drift_thresh

            tier = row.get("tier") or ""
            if tier == "CRITICAL":
                p_level, p_label, p_color = 1, "Critical", "#ef4444"
            elif tier == "HIGH" or drift_score >= drift_thresh:
                p_level, p_label, p_color = 2, "High", "#f97316"
            elif tier == "MEDIUM" or drift_score >= drift_thresh / 2:
                p_level, p_label, p_color = 3, "Medium", "#eab308"
            else:
                p_level, p_label, p_color = 4, "Low", "#22c55e"

            if priority != "all" and str(p_level) != priority:
                continue

            reason = f"Drift {drift_score:.1f}% vs IPS target" if rebalance_needed else "Within tolerance"
            items.append({
                "client_id":      cid,
                "client_name":    name,
                "aum":            aum,
                "aum_formatted":  f"${aum:,.0f}",
                "risk_profile":   row.get("risk_tolerance") or "",
                "priority":       {"level": p_level, "label": p_label, "color": p_color, "description": reason},
                "trigger":        {"reason": reason, "drift_score": drift_score, "rebalance_needed": rebalance_needed},
                "next_best_action": {
                    "action_label":      "Review Portfolio" if p_level <= 2 else "Monitor",
                    "action_url":        f"/client/{cid}/rebalancing",
                    "requires_approval": p_level <= 2,
                },
                "metrics": {
                    "equity_weight": equity_pct,
                    "equity_target": equity_target,
                    "drift_score":   drift_score,
                    "open_risks":    row.get("open_risks") or [],
                },
            })

        items.sort(key=lambda x: x["priority"]["level"])
        if not search:
            _worklist_cache["data"]      = items
            _worklist_cache["cached_at"] = datetime.utcnow()

        filtered = [c for c in items if priority == "all" or str(c["priority"]["level"]) == priority]
        return {"success": True, "data": {"clients": filtered, "summary_stats": _stats(filtered)}}

    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Worklist fetch failed")


def _stats(items: list) -> dict:
    return {
        "total_clients": len(items),
        "critical":  sum(1 for c in items if c["priority"]["level"] == 1),
        "high":      sum(1 for c in items if c["priority"]["level"] == 2),
        "medium":    sum(1 for c in items if c["priority"]["level"] == 3),
        "low":       sum(1 for c in items if c["priority"]["level"] == 4),
        "total_aum": sum(c["aum"] for c in items),
    }


# ── Fund Universe — BQ instrument table via knowledge catalog ─────────────────
_fund_universe_cache: dict = {"data": None, "cached_at": None}
_FUND_UNIVERSE_TTL_SECONDS = 3600


@router.get("/api/fund-universe")
async def fund_universe():
    """Return fund universe from BQ instrument table via knowledge catalog."""
    from client_monitor.tools.cs_tool import _cs_table, execute_bq_query

    try:
        now = datetime.utcnow()
        if (
            _fund_universe_cache["data"] is not None
            and _fund_universe_cache["cached_at"] is not None
            and (now - _fund_universe_cache["cached_at"]).total_seconds() < _FUND_UNIVERSE_TTL_SECONDS
        ):
            return {"success": True, "_from_cache": True, "data": _fund_universe_cache["data"], "total_count": len(_fund_universe_cache["data"])}

        i_tbl = _cs_table("instrument")
        rows = await asyncio.to_thread(execute_bq_query, f"""
            SELECT
                instrument_id  AS fund_id,
                name,
                asset_class,
                expense_ratio,
                benchmark_index
            FROM {i_tbl}
            ORDER BY instrument_id
        """)

        items = []
        for r in rows:
            if "error" in r:
                continue
            items.append({
                "fund_id":         r["fund_id"],
                "name":            r.get("name") or r["fund_id"],
                "asset_class":     r.get("asset_class") or "",
                "expense_ratio":   float(r.get("expense_ratio") or 0),
                "benchmark_index": r.get("benchmark_index") or "",
                "is_active":       True,
            })

        _fund_universe_cache["data"]      = items
        _fund_universe_cache["cached_at"] = datetime.utcnow()
        return {"success": True, "data": items, "total_count": len(items)}

    except Exception:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="Fund universe fetch failed")


# ── Cache management ──────────────────────────────────────────────────────────

@router.delete("/api/client/{client_id}/cache")
async def clear_cache(client_id: str):
    p = _cache_path(client_id)
    if p.exists():
        p.unlink()
        return {"success": True, "message": f"Cache cleared for {client_id}"}
    return {"success": True, "message": "No cache found"}


@router.get("/api/cache/status")
async def cache_status():
    entries = []
    for f in CACHE_DIR.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            cached_at = datetime.fromisoformat(data.get("_cached_at", "2000-01-01"))
            expires = cached_at + timedelta(minutes=CACHE_TTL)
            entries.append({
                "client_id":        f.stem,
                "cached_at":        cached_at.isoformat(),
                "expires_at":       expires.isoformat(),
                "is_fresh":         datetime.utcnow() < expires,
                "ttl_remaining_min": max(0, int((expires - datetime.utcnow()).total_seconds() / 60)),
            })
        except Exception:
            pass
    return {"success": True, "cache_dir": str(CACHE_DIR), "ttl_minutes": CACHE_TTL, "entries": entries}
