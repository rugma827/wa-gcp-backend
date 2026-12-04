"""Mail Dispatcher Agent — Generates personalized emails per impacted client.

Skills: email_composer.json
Tools: None (pure LLM composition — actual sending is UI-triggered)
"""

import json
import logging

from client_impact.config import SKILLS_DIR, create_adk_agent, run_adk_agent_sync
from client_impact.models import CIAReport, EmailContent

logger = logging.getLogger(__name__)


def _load_skill(filename: str) -> str:
    with open(SKILLS_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)["agent_instructions"]


def run_mail_dispatcher(report: CIAReport) -> list[EmailContent]:
    """Generate personalized email content for each impacted client.

    Args:
        report: Full CIAReport with impact cards and narratives.

    Returns:
        List of EmailContent objects (one per client). Actual sending is UI-triggered.
    """
    agent = create_adk_agent(
        name="cia_mail_dispatcher",
        instruction=_load_skill("email_composer.json"),
        tools=[],
    )

    # Prepare report summary for LLM
    report_data = report.model_dump()

    prompt = (
        f"Compose personalized emails for all impacted clients in this CIA report:\n\n"
        f"{json.dumps(report_data, indent=2)}"
    )

    response = run_adk_agent_sync(agent, prompt)
    logger.info("[CIA] mail_dispatcher completed")

    # Parse LLM response
    try:
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()
        elif "[" in text:
            text = text[text.find("["):text.rfind("]") + 1]

        emails_raw = json.loads(text)
        return [EmailContent(**e) for e in emails_raw]
    except (json.JSONDecodeError, ValueError) as e:
        raise RuntimeError(f"Mail Dispatcher failed to parse LLM response: {e}\nRaw: {response}")
