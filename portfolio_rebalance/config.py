"""portfolio_rebalance/config.py — GCP/ADK configuration.

Replaces AWS Bedrock + Strands with:
  - Google ADK LlmAgent backed by Vertex AI via ADC
  - Same create_adk_agent / run_adk_agent_async pattern as market_research
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env", override=True)

logger = logging.getLogger(__name__)

GCP_PROJECT_ID: str = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
GCP_LOCATION: str = os.getenv("GCP_LOCATION", "us-west1")
VERTEX_LOCATION: str = os.getenv("VERTEX_LOCATION", "global")
VERTEX_MODEL_ID: str = os.getenv("GEMINI_MODEL_ID", "gemini-2.0-flash-lite")

os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_PROJECT", GCP_PROJECT_ID)
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", VERTEX_LOCATION)

MCP_SERVER_URL: str = os.getenv("REBALANCE_MCP_URL", "")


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


async def run_adk_agent_async(
    agent: Any,
    prompt: str,
    app_name: str = "portfolio_rebalance",
    user_id: str = "planner",
    session_id: Optional[str] = None,
) -> str:
    """Execute a Google ADK LlmAgent for a single prompt, return final text."""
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
