"""Lightweight Google ADK observability adapter.

Preserves the observer pattern used across client_report agents without
requiring LangChain or external Langfuse callbacks. Logs structured agent
telemetry (latency, operation, status) to Python logging (Cloud Logging on
Cloud Run) and optionally reports runs to BaseConnector when enabled.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from client_report.config.gcp_config import run_adk_agent
from client_report.observability.connector import BaseConnector
from client_report.observability.schemas import (
    AgentRunReport,
    Framework,
    LLMJudgeConfig,
    RunStatus,
)

logger = logging.getLogger(__name__)


class ADKObservabilityAdapter(BaseConnector):
    """Observability adapter for Google ADK LlmAgent invocations."""

    def __init__(
        self,
        agent_name: str,
        description: str = "",
        version: str = "1.0.0",
        evaluators: list[str] | None = None,
        llm_judge_dimensions: list[str] | None = None,
        llm_judge_model: str = "gemini-2.5-flash",
        control_plane_url: str | None = None,
        enabled: bool | None = None,
    ) -> None:
        self.llm_judge_dimensions = llm_judge_dimensions or [
            "helpfulness",
            "accuracy",
            "hallucination",
            "safety",
        ]
        judge_cfg = (
            LLMJudgeConfig(
                dimensions=self.llm_judge_dimensions,
                model=llm_judge_model,
            )
            if evaluators and "llm_judge" in evaluators
            else None
        )
        # Default to disabled unless OBSERVABILITY_ENABLED=true is explicitly set
        if enabled is None:
            enabled = os.getenv("OBSERVABILITY_ENABLED", "false").lower() in (
                "1",
                "true",
                "yes",
            )
        super().__init__(
            name=agent_name,
            description=description,
            framework=Framework.GENERIC,
            version=version,
            evaluators=evaluators or [],
            llm_judge_config=judge_cfg,
            control_plane_url=control_plane_url,
            enabled=enabled,
        )

    def _setup_tracing(self) -> None:
        pass

    async def ainvoke(
        self,
        agent: Any,
        prompt: str,
        metadata: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> str:
        """Run an ADK LlmAgent asynchronously and record structured telemetry."""
        op = (metadata or {}).get("operation", "invoke")
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        status = RunStatus.SUCCESS
        error_msg: Optional[str] = None
        output = ""

        try:
            output = await run_adk_agent(agent, prompt, session_id=session_id)
            return output
        except Exception as exc:
            status = RunStatus.ERROR
            error_msg = str(exc)
            raise
        finally:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            logger.info(
                "[ADK] agent=%s op=%s status=%s latency_ms=%.1f",
                self.name,
                op,
                status.value,
                latency_ms,
            )
            if self.enabled:
                report = AgentRunReport(
                    agent_name=self.name,
                    framework=self.framework,
                    trace_id=f"{self.name}-{int(t0 * 1000)}",
                    status=status,
                    started_at=started_at,
                    completed_at=datetime.now(timezone.utc),
                    latency_ms=latency_ms,
                    error=error_msg,
                    metadata=metadata or {},
                )
                await self._report_run_async(report)
