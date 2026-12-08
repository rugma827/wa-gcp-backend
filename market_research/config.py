"""Market Research — Centralized GCP Enterprise configuration & Google ADK runner.

Replaces AWS Bedrock/LiteLLM, DynamoDB, S3, and Strands with:
  - Google ADK (LlmAgent + Runner) backed by Vertex AI via ADC
  - Cloud Firestore (Native Mode) for operational report persistence & caching
  - Google Cloud Storage (GCS) for generated DOCX/PPTX reports & input docs
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# ── GCP Enterprise Settings ───────────────────────────────────────────────────
GCP_PROJECT_ID: str = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
GCP_LOCATION: str = os.getenv("GCP_LOCATION", "us-west1")
VERTEX_LOCATION: str = os.getenv("VERTEX_LOCATION", "global")
VERTEX_MODEL_ID: str = os.getenv("GEMINI_MODEL_ID", "gemini-2.0-flash-lite")

# Configure Google GenAI / ADK to use Vertex AI via Application Default Credentials
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_PROJECT", GCP_PROJECT_ID)
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", VERTEX_LOCATION)

# ── Cloud Firestore Collections ───────────────────────────────────────────────
FIRESTORE_DATABASE: str = os.getenv("FIRESTORE_DATABASE", "(default)")
MR_COLLECTION_REPORTS: str = os.getenv("MR_COLLECTION_REPORTS", "mr_reports")

# ── Google Cloud Storage ──────────────────────────────────────────────────────
GCS_BUCKET: str = os.getenv("GCS_BUCKET", "wa-client-reports-agentic-wealthadvisor")
GCS_REPORT_PREFIX: str = os.getenv("GCS_REPORT_PREFIX", "market_research/reports")
GCS_INPUT_DOCS_PREFIX: str = os.getenv("GCS_INPUT_DOCS_PREFIX", "market_research/input-docs")
GCS_SIGNED_URL_EXPIRY: int = int(os.getenv("GCS_SIGNED_URL_EXPIRY", "3600"))
GCS_SIGNING_SERVICE_ACCOUNT: str = os.getenv("GCS_SIGNING_SERVICE_ACCOUNT", "")

# ── Paths ─────────────────────────────────────────────────────────────────────
INPUT_DOCS_DIR: Path = Path(
    os.getenv("MR_INPUT_DOCS_DIR", str(Path(__file__).parent.parent / "input-docs"))
)
OUTPUT_DIR: Path = Path(
    os.getenv("MR_OUTPUT_DIR", str(Path(tempfile.gettempdir()) / "market_research_output"))
)
SKILLS_DIR: Path = Path(__file__).parent / "skills"

# ── Peer Universe Constraints ─────────────────────────────────────────────────
MAX_PEER_UNIVERSE: int = 15
MIN_PEER_UNIVERSE: int = 8

# ── Cache TTL ─────────────────────────────────────────────────────────────────
CACHE_TTL_HOURS: int = int(os.getenv("CACHE_TTL_HOURS", "24"))

# ── Lazy GCP Clients ──────────────────────────────────────────────────────────
_firestore_client = None
_storage_client = None


def get_firestore_client():
    """Return a lazy-initialized Cloud Firestore client using GCP ADC."""
    global _firestore_client
    if _firestore_client is None:
        from google.cloud import firestore

        kwargs: dict[str, Any] = {"project": GCP_PROJECT_ID}
        if FIRESTORE_DATABASE and FIRESTORE_DATABASE != "(default)":
            kwargs["database"] = FIRESTORE_DATABASE
        _firestore_client = firestore.Client(**kwargs)
        logger.info(
            "Initialized Firestore client (project=%s, db=%s)",
            GCP_PROJECT_ID,
            FIRESTORE_DATABASE,
        )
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
    app_name: str = "market_research",
    user_id: str = "analyst",
    session_id: Optional[str] = None,
) -> str:
    """Execute a Google ADK LlmAgent for a single prompt and return final text.

    Uses a fresh InMemorySessionService per invocation so concurrent worker
    threads can each run their own isolated asyncio event loop safely.
    """
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    session_service = InMemorySessionService()
    sid = session_id or f"{agent.name}_{uuid.uuid4().hex}"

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


def run_adk_agent_sync(
    agent: Any,
    prompt: str,
    app_name: str = "market_research",
    user_id: str = "analyst",
    session_id: Optional[str] = None,
) -> str:
    """Synchronous wrapper for run_adk_agent safe for ThreadPoolExecutor workers."""
    return asyncio.run(
        run_adk_agent(
            agent=agent,
            prompt=prompt,
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
        )
    )
