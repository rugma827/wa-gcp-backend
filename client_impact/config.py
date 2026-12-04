"""CIA — Configuration (GCP-native).

Loads environment variables, sets up Cloud Firestore and Google ADK (Vertex AI),
and defines all domain/risk constants.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# ── Load .env from project root ──────────────────────────────────────────────

_ENV_PATH = Path(__file__).parent.parent / ".env"
load_dotenv(_ENV_PATH)

# ── GCP Enterprise Settings ──────────────────────────────────────────────────

GCP_PROJECT_ID: str = os.environ.get("GCP_PROJECT_ID", "agentic-wealthadvisor")
GCP_LOCATION: str = os.environ.get("GCP_LOCATION", "us-west1")
VERTEX_LOCATION: str = os.environ.get("VERTEX_LOCATION", "global")
VERTEX_MODEL_ID: str = os.environ.get("VERTEX_MODEL_ID", "gemini-3.5-flash-lite")
FIRESTORE_DATABASE: str = os.environ.get("FIRESTORE_DATABASE", "(default)")

# Route Google GenAI / ADK to Vertex AI via Application Default Credentials
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_PROJECT", GCP_PROJECT_ID)
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", VERTEX_LOCATION)

# ── Firestore Collection Names ───────────────────────────────────────────────

TABLE_MARKET_EVENTS = os.environ.get("TABLE_MARKET_EVENTS", "cia_market_events")
TABLE_CLIENT_MASTER = os.environ.get("TABLE_CLIENT_MASTER", "cia_client_master")
TABLE_HOLDINGS = os.environ.get("TABLE_HOLDINGS", "cia_holdings")
TABLE_FUND_MASTER = os.environ.get("TABLE_FUND_MASTER", "cia_fund_master")
TABLE_IPS = os.environ.get("TABLE_IPS", "cia_ips")
TABLE_REPORTS = os.environ.get("TABLE_CIA_REPORTS", os.environ.get("TABLE_REPORTS", "cia_reports"))
TABLE_CRITICAL_FLAGGING = os.environ.get("TABLE_CRITICAL_FLAGGING", "cia_critical_event_flagging")
TABLE_GRAPH_EVENTS = os.environ.get("TABLE_GRAPH_EVENTS", "cia_graph_events")

# ── Sector ETF Mapping (for market_data_tool) ────────────────────────────────

SECTOR_ETFS: dict[str, str] = {
    "energy": "XLE",
    "technology": "XLK",
    "financials": "XLF",
    "industrials": "XLI",
    "consumer_discretionary": "XLY",
    "consumer_staples": "XLP",
    "utilities": "XLU",
    "healthcare": "XLV",
    "materials": "XLB",
    "real_estate": "XLRE",
}

# ── Scenario Multipliers ─────────────────────────────────────────────────────

SCENARIO_MULTIPLIERS: dict[str, float] = {
    "mild": 0.5,
    "moderate": 1.0,
    "severe": 1.8,
}

# ── Risk Tolerance Thresholds (% loss that triggers severity) ────────────────

RISK_TOLERANCE_THRESHOLDS: dict[str, float] = {
    "Conservative": 2.0,
    "Low Risk": 3.0,
    "Moderate": 4.0,
    "Moderate Growth": 6.0,
    "Aggressive Growth": 10.0,
}

# ── Target Allocation by Risk Profile ────────────────────────────────────────

TARGET_ALLOCATIONS: dict[str, dict[str, float]] = {
    "Conservative": {"Equity": 30.0, "Bond": 55.0, "Commodity": 5.0, "Cash": 10.0},
    "Low Risk": {"Equity": 40.0, "Bond": 45.0, "Commodity": 6.0, "Cash": 9.0},
    "Moderate": {"Equity": 50.0, "Bond": 35.0, "Commodity": 8.0, "Cash": 7.0},
    "Moderate Growth": {"Equity": 65.0, "Bond": 25.0, "Commodity": 7.0, "Cash": 3.0},
    "Aggressive Growth": {"Equity": 80.0, "Bond": 10.0, "Commodity": 8.0, "Cash": 2.0},
}

# ── Concentration Thresholds ─────────────────────────────────────────────────

DOMAIN_CONCENTRATION_LIMIT = 25.0  # % — flag if single domain exceeds this
HOLDING_CONCENTRATION_LIMIT = 15.0  # % — flag if single holding exceeds this
DRIFT_REBALANCE_THRESHOLD = 5.0  # % — trigger rebalancing if max drift exceeds this
HIDDEN_CONCENTRATION_THRESHOLD = 5.0  # % — flag if single stock's effective weight across funds exceeds this

# ── VIX Baseline (P2) ────────────────────────────────────────────────────────

VIX_BASELINE = 18.0  # long-term average VIX
VIX_FACTOR_CAP = 2.0  # max multiplier from VIX adjustment

# ── S&P 500 Sector Weights (P5 — Benchmark Comparison) ───────────────────────

SP500_SECTOR_WEIGHTS: dict[str, float] = {
    "technology": 29.0,
    "financials": 13.0,
    "healthcare": 12.0,
    "consumer_discretionary": 11.0,
    "industrials": 9.0,
    "communication_services": 10.0,
    "consumer_staples": 6.0,
    "energy": 4.0,
    "utilities": 2.0,
    "materials": 3.0,
    "real_estate": 1.0,
}

# ── Impact Evaluator Concurrency ─────────────────────────────────────────────

MAX_CONCURRENT_ASSESSMENTS = int(os.environ.get("MAX_CONCURRENT_ASSESSMENTS", "5"))

# ── Major Sector Identification ──────────────────────────────────────────────

MAJOR_SECTOR_TOP_N = 2  # top N sectors considered "major"
MAJOR_SECTOR_MIN_WEIGHT = 0.15  # minimum weight to qualify as major sector

# ── Skills Directory ─────────────────────────────────────────────────────────

SKILLS_DIR = Path(__file__).parent / "skills"

# ── Cloud Firestore Client (lazy) ────────────────────────────────────────────

_firestore_client = None


def get_firestore_client():
    """Return a lazy-initialized Cloud Firestore client using GCP ADC."""
    global _firestore_client
    if _firestore_client is None:
        from google.cloud import firestore

        kwargs: dict[str, Any] = {"project": GCP_PROJECT_ID}
        if FIRESTORE_DATABASE and FIRESTORE_DATABASE != "(default)":
            kwargs["database"] = FIRESTORE_DATABASE
        _firestore_client = firestore.Client(**kwargs)
        logger.info("Initialized CIA Firestore client (project=%s, db=%s)", GCP_PROJECT_ID, FIRESTORE_DATABASE)
    return _firestore_client


# ── Google ADK Agent Factory & Sync Runner ───────────────────────────────────


def create_adk_agent(
    name: str,
    instruction: str,
    tools: Optional[list[Callable[..., Any]]] = None,
    temperature: float = 0.0,
    model: Optional[str] = None,
):
    """Create a Google ADK LlmAgent configured for Vertex AI."""
    from google.adk.agents import LlmAgent
    from google.genai import types

    return LlmAgent(
        name=name,
        model=model or VERTEX_MODEL_ID,
        instruction=instruction,
        tools=tools or [],
        generate_content_config=types.GenerateContentConfig(
            temperature=temperature,
        ),
    )


async def _run_adk_async(
    agent: Any,
    prompt: str,
    app_name: str = "client_impact",
    user_id: str = "advisor",
) -> str:
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    session_service = InMemorySessionService()
    sid = f"{agent.name}_{uuid.uuid4().hex}"
    await session_service.create_session(app_name=app_name, user_id=user_id, session_id=sid)

    runner = Runner(
        agent=agent,
        app_name=app_name,
        session_service=session_service,
    )

    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    final_parts: list[str] = []
    async for event in runner.run_async(user_id=user_id, session_id=sid, new_message=content):
        if event.is_final_response() and event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None):
                    final_parts.append(part.text)

    return "".join(final_parts).strip()


def run_adk_agent_sync(
    agent: Any,
    prompt: str,
    app_name: str = "client_impact",
    user_id: str = "advisor",
) -> str:
    """Execute a Google ADK LlmAgent synchronously (thread-safe and loop-safe)."""
    try:
        asyncio.get_running_loop()
        # Running inside an active event loop — execute in a dedicated worker thread
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(
                asyncio.run,
                _run_adk_async(agent, prompt, app_name=app_name, user_id=user_id),
            ).result()
    except RuntimeError:
        # No active event loop in this thread
        return asyncio.run(_run_adk_async(agent, prompt, app_name=app_name, user_id=user_id))
