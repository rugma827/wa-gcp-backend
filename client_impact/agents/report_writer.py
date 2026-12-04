"""Report Writer Agent — Assembles the final CIAReport JSON.

Skills: report_assembler.json
Tools: None (pure LLM assembly from computed data)

Strategy: LLM generates only narrative fields (summary, portfolio_impact_narrative,
event_severity). The rest is assembled programmatically from full impact cards.
This avoids max_tokens issues and preserves all numeric precision.
"""

import json
import logging
from datetime import datetime, timezone

from client_impact.config import SKILLS_DIR, create_adk_agent, run_adk_agent_sync
from client_impact.models import CIAEvent, CIAReport, DomainImpact, ImpactCard

logger = logging.getLogger(__name__)


def _load_skill(filename: str) -> str:
    with open(SKILLS_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)["agent_instructions"]


def run_report_writer(
    event: CIAEvent,
    affected_domains: list[DomainImpact],
    impact_cards: list[ImpactCard],
) -> CIAReport:
    """Assemble the final CIA report from event data and impact cards.

    The LLM only generates narrative text. All structured data is assembled
    programmatically to avoid token limits and preserve numeric accuracy.
    """
    # ── Compute aggregates programmatically ──────────────────────────────
    severity_counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    total_loss = 0.0
    total_exposure = 0.0

    for card in impact_cards:
        label = card.severity.label if card.severity else "LOW"
        severity_counts[label] = severity_counts.get(label, 0) + 1
        moderate = card.scenarios.get("moderate") if card.scenarios else None
        total_loss += moderate.net_impact_usd if moderate else 0
        total_exposure += card.total_portfolio_value or 0

    clients_affected = len(impact_cards)
    avg_loss_pct = round(
        (total_loss / total_exposure * 100) if total_exposure else 0, 3
    )

    # Determine event severity from BOTH event score AND worst client severity
    # Event score provides a floor; client severity can escalate above it
    event_severity = _determine_event_severity(
        event.severity_score, severity_counts
    )

    portfolio_impact = {
        "clients_affected": clients_affected,
        "critical": severity_counts["CRITICAL"],
        "high": severity_counts["HIGH"],
        "medium": severity_counts["MEDIUM"],
        "low": severity_counts["LOW"],
        "total_estimated_loss": round(total_loss, 2),
        "total_exposure_aum": round(total_exposure, 2),
        "avg_loss_pct": avg_loss_pct,
    }

    # ── LLM generates only narrative text ────────────────────────────────
    agent = create_adk_agent(
        name="cia_report_writer",
        instruction=_load_skill("report_assembler.json"),
        tools=[],
    )

    # Build a compact summary for the LLM
    client_summaries = []
    for card in impact_cards:
        moderate = card.scenarios.get("moderate") if card.scenarios else None
        client_summaries.append({
            "client_name": card.client_name,
            "risk_profile": card.risk_profile,
            "severity": card.severity.label if card.severity else "LOW",
            "override_reason": card.severity.override_reason if card.severity else None,
            "exposure_pct": card.exposure.exposure_pct if card.exposure else 0,
            "net_impact_pct": moderate.net_impact_pct if moderate else 0,
            "impact_narrative": card.impact_narrative,
            "recommended_action": card.recommended_action,
        })

    prompt = (
        f"Generate ONLY a JSON object with these 2 fields:\n"
        f"1. \"summary\" - A 2-3 sentence event summary incorporating market context\n"
        f"2. \"portfolio_impact_narrative\" - A 2-3 sentence narrative about overall portfolio impact\n\n"
        f"Event: {event.title} (severity {event.severity_score}/10, date {event.date})\n"
        f"Event description: {event.summary}\n"
        f"Affected domains: {json.dumps([{'domain': d.domain, 'direction': d.impact.value} for d in affected_domains])}\n"
        f"Report severity: {event_severity} (event_score={event.severity_score}/10, "
        f"client_critical={severity_counts['CRITICAL']}, client_high={severity_counts['HIGH']})\n"
        f"Portfolio stats: {clients_affected} clients affected, "
        f"total estimated loss ${abs(total_loss):,.0f}, avg impact {avg_loss_pct}%\n\n"
        f"Client summaries:\n{json.dumps(client_summaries, indent=2)}\n\n"
        f"Return ONLY valid JSON, no markdown:\n"
        f"{{\"summary\": \"...\", \"portfolio_impact_narrative\": \"...\"}}"
    )

    response = run_adk_agent_sync(agent, prompt)
    logger.info("[CIA] report_writer completed")

    # Parse narrative from LLM
    try:
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()
        elif "{" in text:
            text = text[text.find("{"):text.rfind("}") + 1]
        narratives = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        # Fallback narratives if LLM fails
        narratives = {
            "summary": event.summary,
            "portfolio_impact_narrative": f"{clients_affected} clients affected with estimated total loss of ${abs(total_loss):,.0f}.",
        }

    # ── Assemble full report programmatically ────────────────────────────
    clients_data = [card.model_dump() for card in impact_cards]

    return CIAReport(
        event_id=event.event_id,
        event_title=event.title,
        event_date=event.date,
        event_severity=event_severity,
        affected_domains=[d.model_dump() for d in affected_domains],
        summary=narratives.get("summary", event.summary),
        portfolio_impact_narrative=narratives.get("portfolio_impact_narrative", ""),
        portfolio_impact=portfolio_impact,
        clients=clients_data,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def _determine_event_severity(
    event_severity_score: int,
    severity_counts: dict[str, int],
) -> str:
    """Determine final report event_severity from both event score and client severities.

    Logic:
      1. Event score provides a FLOOR:
         - score >= 9 → at least HIGH
         - score >= 7 → at least MEDIUM
         - score >= 5 → at least LOW
      2. Client severities can ESCALATE above the floor:
         - Any CRITICAL client → CRITICAL
         - Any HIGH client → at least HIGH
         - Any MEDIUM client → at least MEDIUM

    The final severity is the MAX of the event floor and client escalation.
    """
    # Event score floor
    if event_severity_score >= 9:
        event_floor = "HIGH"
    elif event_severity_score >= 7:
        event_floor = "MEDIUM"
    else:
        event_floor = "LOW"

    # Client escalation (worst client severity)
    if severity_counts.get("CRITICAL", 0) > 0:
        client_level = "CRITICAL"
    elif severity_counts.get("HIGH", 0) > 0:
        client_level = "HIGH"
    elif severity_counts.get("MEDIUM", 0) > 0:
        client_level = "MEDIUM"
    else:
        client_level = "LOW"

    # Return the higher of the two
    severity_order = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
    if severity_order[client_level] >= severity_order[event_floor]:
        return client_level
    return event_floor
