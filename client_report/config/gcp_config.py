"""Centralized GCP Enterprise configuration, clients, and Google ADK runner.

Replaces per-agent ChatGoogleGenerativeAI(api_key=GEMINI_API_KEY) and AWS/local
storage with:
  - Google ADK (LlmAgent + Runner) backed by Vertex AI via ADC
  - Cloud Firestore (Native Mode) for operational NoSQL state & client data
  - Google Cloud Storage (GCS) for uploaded portfolio files and generated PDFs
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Callable, Optional

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# ── GCP Enterprise Settings ───────────────────────────────────────────────────
GCP_PROJECT_ID: str = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
GCP_LOCATION: str = os.getenv("GCP_LOCATION", "us-central1")
VERTEX_LOCATION: str = os.getenv("VERTEX_LOCATION", GCP_LOCATION)
VERTEX_MODEL_ID: str = os.getenv("VERTEX_MODEL_ID", "gemini-2.5-flash")

# Configure Google GenAI / ADK to use Vertex AI via Application Default Credentials
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_PROJECT", GCP_PROJECT_ID)
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", VERTEX_LOCATION)

# ── Cloud Firestore Collections ───────────────────────────────────────────────
FIRESTORE_DATABASE: str = os.getenv("FIRESTORE_DATABASE", "(default)")
CR_COLLECTION_CLIENTS: str = os.getenv("CR_COLLECTION_CLIENTS", "cr_clients")
CR_COLLECTION_HOLDINGS: str = os.getenv("CR_COLLECTION_HOLDINGS", "cr_holdings")
CR_COLLECTION_TRANSACTIONS: str = os.getenv("CR_COLLECTION_TRANSACTIONS", "cr_transactions")
CR_COLLECTION_SESSIONS: str = os.getenv("CR_COLLECTION_SESSIONS", "cr_sessions")

# ── Google Cloud Storage ──────────────────────────────────────────────────────
GCS_BUCKET: str = os.getenv("GCS_BUCKET", "")
GCS_UPLOAD_PREFIX: str = os.getenv("GCS_UPLOAD_PREFIX", "client_report/uploads")
GCS_REPORT_PREFIX: str = os.getenv("GCS_REPORT_PREFIX", "client_report/reports")

# ── External Service URLs ─────────────────────────────────────────────────────
MORNING_NOTES_MCP_URL: str = os.getenv("MORNING_NOTES_MCP_URL", "http://127.0.0.1:7000").rstrip("/")

# ── Lazy GCP Clients ──────────────────────────────────────────────────────────
_firestore_client = None
_storage_client = None
_adk_session_service = None


def get_firestore_client():
    """Return a lazy-initialized Cloud Firestore client using GCP ADC."""
    global _firestore_client
    if _firestore_client is None:
        from google.cloud import firestore

        kwargs: dict[str, Any] = {"project": GCP_PROJECT_ID}
        if FIRESTORE_DATABASE and FIRESTORE_DATABASE != "(default)":
            kwargs["database"] = FIRESTORE_DATABASE
        _firestore_client = firestore.Client(**kwargs)
        logger.info("Initialized Firestore client (project=%s, db=%s)", GCP_PROJECT_ID, FIRESTORE_DATABASE)
    return _firestore_client


def get_gcs_client():
    """Return a lazy-initialized Google Cloud Storage client using GCP ADC."""
    global _storage_client
    if _storage_client is None:
        from google.cloud import storage

        _storage_client = storage.Client(project=GCP_PROJECT_ID)
        logger.info("Initialized GCS client (project=%s)", GCP_PROJECT_ID)
    return _storage_client


def get_gcs_bucket():
    """Return the configured GCS Bucket object."""
    if not GCS_BUCKET:
        raise RuntimeError("GCS_BUCKET environment variable is not configured")
    return get_gcs_client().bucket(GCS_BUCKET)


def _get_session_service():
    global _adk_session_service
    if _adk_session_service is None:
        from google.adk.sessions import InMemorySessionService

        _adk_session_service = InMemorySessionService()
    return _adk_session_service


# ── Google ADK Agent Factory & Runner ─────────────────────────────────────────

def create_adk_agent(
    name: str,
    instruction: str,
    temperature: float = 0.0,
    tools: Optional[list[Callable[..., Any]]] = None,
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


async def run_adk_agent(
    agent: Any,
    prompt: str,
    app_name: str = "client_report",
    user_id: str = "advisor",
    session_id: Optional[str] = None,
) -> str:
    """Execute a Google ADK LlmAgent for a single prompt and return final text."""
    from google.adk.runners import Runner
    from google.genai import types

    session_service = _get_session_service()
    sid = session_id or f"{agent.name}_{uuid.uuid4().hex}"

    existing = await session_service.get_session(
        app_name=app_name, user_id=user_id, session_id=sid
    )
    if existing is None:
        await session_service.create_session(
            app_name=app_name, user_id=user_id, session_id=sid
        )

    runner = Runner(
        agent=agent,
        app_name=app_name,
        session_service=session_service,
    )

    content = types.Content(
        role="user",
        parts=[types.Part.from_text(text=prompt)],
    )

    final_parts: list[str] = []
    async for event in runner.run_async(
        user_id=user_id,
        session_id=sid,
        new_message=content,
    ):
        if event.is_final_response() and event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None):
                    final_parts.append(part.text)

    return "".join(final_parts).strip()
