"""CIA Orchestrator — Routes calls and holds pipeline state.

This is a plain Python function, NOT an agent. It:
- Receives the event payload
- Calls each sub-agent in sequence, passing outputs as inputs to the next
- Holds all intermediate state in memory
- Persists the final report via report_store_tool
- Decides whether to trigger Mail Dispatcher based on severity
"""

import json
import logging

from client_impact.agents.domain_analyst import run_domain_analyst
from client_impact.agents.client_screener import run_client_screener
from client_impact.agents.impact_evaluator import run_impact_evaluator
from client_impact.agents.mail_dispatcher import run_mail_dispatcher
from client_impact.agents.report_writer import run_report_writer
from client_impact.models import CIAEvent, CIAReport, EmailContent
from client_impact.tools.report_store_tool import store_report

logger = logging.getLogger(__name__)


def cia_orchestrator(event: CIAEvent) -> CIAReport:
    """Run the full CIA pipeline for a given market event.

    Flow:
        1. Domain Analyst → affected domains
        2. Client Screener → impacted clients
        3. Impact Evaluator → per-client impact cards with narratives
        4. Report Writer → assembled CIAReport
        5. Store report → DynamoDB
        6. Mail Dispatcher → email content (if severity warrants)

    Args:
        event: CIAEvent payload (affected_domains starts empty, populated by step 1).

    Returns:
        CIAReport with full assessment results.
    """
    # ── Step 1: Domain Analysis ──────────────────────────────────────────────
    logger.info("CIA Pipeline: Step 1 — Domain Analyst for event '%s'", event.title)
    affected_domains = run_domain_analyst(event)
    event.affected_domains = affected_domains
    logger.info("Identified %d affected domains: %s",
                len(affected_domains), [d.domain for d in affected_domains])

    # ── Step 2: Client Screening ─────────────────────────────────────────────
    logger.info("CIA Pipeline: Step 2 — Client Screener")
    screened_clients = run_client_screener(affected_domains)
    logger.info("Screened %d impacted clients", len(screened_clients))

    if not screened_clients:
        # No clients impacted — return minimal report
        return CIAReport(
            event_id=event.event_id,
            event_title=event.title,
            event_date=event.date,
            event_severity=affected_domains[0].severity if affected_domains else "LOW",
            affected_domains=affected_domains,
            summary=event.summary,
            portfolio_impact_narrative="No client portfolios have material exposure to the affected domains.",
        )

    # ── Step 3: Impact Evaluation ────────────────────────────────────────────
    logger.info("CIA Pipeline: Step 3 — Impact Evaluator for %d clients", len(screened_clients))
    impact_cards = run_impact_evaluator(event, screened_clients, affected_domains)
    logger.info("Generated %d impact cards", len(impact_cards))

    # ── Step 4: Report Assembly ──────────────────────────────────────────────
    logger.info("CIA Pipeline: Step 4 — Report Writer")
    report = run_report_writer(event, affected_domains, impact_cards)
    logger.info("Report assembled: %d clients, severity=%s",
                report.portfolio_impact.clients_affected, report.event_severity)

    # ── Step 5: Mail Dispatcher (conditional) ────────────────────────────────
    # Only generate emails if at least one client is HIGH or CRITICAL
    has_urgent = any(
        card.severity.label in ("CRITICAL", "HIGH")
        for card in impact_cards
    )
    if has_urgent:
        logger.info("CIA Pipeline: Step 5 — Mail Dispatcher (urgent clients detected)")
        try:
            emails = run_mail_dispatcher(report)
            report.emails = emails
            logger.info("Generated %d email drafts", len(emails))
        except Exception as e:
            logger.error("Mail Dispatcher failed: %s", e)
    else:
        logger.info("CIA Pipeline: Step 5 — Skipped (no HIGH/CRITICAL clients)")

    # ── Step 6: Persist Report (after emails so they're included) ────────────
    logger.info("CIA Pipeline: Step 6 — Storing report")
    try:
        store_result = store_report(report_json=report.model_dump_json())
        logger.info("Report stored: %s", store_result)
    except Exception as e:
        logger.error("Failed to store report: %s", e)

    return report
