"""Domain Analyst Agent — Identifies affected economic domains from event text.

Skills: domain_tagger.json
Tools: None (pure LLM reasoning)
"""

import json
import logging

from client_impact.config import SKILLS_DIR, create_adk_agent, run_adk_agent_sync
from client_impact.models import CIAEvent, DomainImpact

logger = logging.getLogger(__name__)


def _load_skill(filename: str) -> str:
    with open(SKILLS_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)["agent_instructions"]


def run_domain_analyst(event: CIAEvent) -> list[DomainImpact]:
    """Analyze event text and return affected domains with direction and confidence.

    Args:
        event: CIAEvent with title, summary, severity_score (affected_domains empty).

    Returns:
        List of DomainImpact objects populated by LLM reasoning.
    """
    agent = create_adk_agent(
        name="cia_domain_analyst",
        instruction=_load_skill("domain_tagger.json"),
        tools=[],
    )

    prompt = (
        f"Event Title: {event.title}\n"
        f"Event Date: {event.date}\n"
        f"Severity Score: {event.severity_score}/10\n"
        f"Summary: {event.summary}"
    )

    response = run_adk_agent_sync(agent, prompt)
    logger.info("[CIA] domain_analyst completed")

    # Parse LLM JSON response into DomainImpact models
    try:
        # Handle potential markdown code blocks in response
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        domains_raw = json.loads(text)
        return [DomainImpact(**d) for d in domains_raw]
    except (json.JSONDecodeError, ValueError) as e:
        raise RuntimeError(f"Domain Analyst failed to parse LLM response: {e}\nRaw: {response}")
