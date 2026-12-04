"""Client Screener Agent — Identifies impacted clients based on domain overlap.

Skills: portfolio_reader.json, exposure_calculator.json
Tools: get_all_clients, get_client_holdings, get_fund_details (from portfolio_db_tool)

Note: Holdings have fund_id + asset_class but no domain/sector field.
The LLM reasons about fund names to determine sector exposure and overlap with affected domains.
"""

import json
import logging

from client_impact.config import SKILLS_DIR, create_adk_agent, run_adk_agent_sync
from client_impact.models import DomainImpact, ScreenedClient
from client_impact.tools.portfolio_db_tool import get_all_clients, get_client_holdings, get_fund_details

logger = logging.getLogger(__name__)


def _load_skill(filename: str) -> str:
    with open(SKILLS_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)["agent_instructions"]


_RISK_PROFILE_MAP = {
    "conservative": "Conservative",
    "very conservative": "Conservative",
    "capital preservation": "Conservative",
    "low": "Low Risk",
    "low risk": "Low Risk",
    "moderate": "Moderate",
    "medium": "Moderate",
    "balanced": "Moderate",
    "moderate growth": "Moderate Growth",
    "growth": "Moderate Growth",
    "aggressive": "Aggressive Growth",
    "aggressive growth": "Aggressive Growth",
    "high": "Aggressive Growth",
}


def _normalize_risk_profile(value: object) -> str:
    """Map LLM/Firestore risk_tolerance variants to RiskProfile enum values."""
    if not isinstance(value, str):
        return "Moderate"
    cleaned = value.strip().lower()
    return _RISK_PROFILE_MAP.get(cleaned, "Moderate")


def run_client_screener(affected_domains: list[DomainImpact]) -> list[ScreenedClient]:
    """Screen all clients and return those with major sector overlap to affected domains.

    Args:
        affected_domains: List of DomainImpact from Domain Analyst.

    Returns:
        List of ScreenedClient objects ranked by exposure percentage.
    """
    system_prompt = (
        _load_skill("portfolio_reader.json")
        + "\n\n"
        + _load_skill("exposure_calculator.json")
        + "\n\n"
        "IMPORTANT CONTEXT ABOUT THE DATABASE SCHEMA:\n"
        "- ClientMaster fields: client_id, name, age, risk_tolerance, total_aum, primary_objective\n"
        "- Holdings fields: client_id, fund_id, asset_class, current_value, actual_weight, target_weight, weight_drift\n"
        "- FundMaster fields: fund_id, name, asset_class, benchmark_index\n"
        "- Holdings do NOT have a 'domain' or 'sector' field. You must infer the domain/sector "
        "from the fund name and benchmark (e.g. 'Fidelity Select Technology' → technology, "
        "'American Funds Capital Income Builder' → financials/income).\n"
        "- Use 'risk_tolerance' field as the risk_profile.\n"
        "- Use 'total_aum' field as total_portfolio_value.\n"
        "- Use 'name' field as client_name.\n"
    )

    agent = create_adk_agent(
        name="cia_client_screener",
        instruction=system_prompt,
        tools=[get_all_clients, get_client_holdings, get_fund_details],
    )

    domains_info = json.dumps([d.model_dump() for d in affected_domains])
    domain_names = [d.domain for d in affected_domains]

    prompt = (
        f"Affected domains from event analysis:\n{domains_info}\n\n"
        f"Domain names list: {json.dumps(domain_names)}\n\n"
        "Execute the portfolio-reader workflow:\n"
        "1. Call get_all_clients to get all client profiles\n"
        "2. For each client, call get_client_holdings to get their fund positions\n"
        "3. For each unique fund_id, call get_fund_details to get fund name and benchmark\n"
        "4. Infer each fund's primary domain/sector from its name and benchmark\n"
        "5. Build a consolidated sector weight map per client using actual_weight\n"
        "6. Identify major sectors (top 2 by weight, minimum 15%)\n\n"
        "Then execute the exposure-calculator workflow:\n"
        "7. Filter to clients whose major sectors overlap with affected domains\n"
        "8. Compute exposure_pct from overlapping major sector weights\n"
        "9. Return the screened client list sorted by exposure_pct descending\n\n"
        "CRITICAL: Return ONLY a JSON array with this exact structure per client:\n"
        "[\n"
        "  {\n"
        '    "client_id": "C001",\n'
        '    "client_name": "Alex Morgan",\n'
        '    "total_portfolio_value": 500000,\n'
        '    "risk_profile": "Moderate Growth",\n'
        '    "major_sectors": [{"domain": "energy", "weight": 0.35}],\n'
        '    "exposure_pct": 35.0,\n'
        '    "overlapping_domains": ["energy"]\n'
        "  }\n"
        "]\n"
        "Use risk_tolerance value for risk_profile. Use total_aum for total_portfolio_value. Use name for client_name."
    )

    response = run_adk_agent_sync(agent, prompt)
    logger.info("[CIA] client_screener completed")

    # Parse LLM JSON response
    try:
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()
        else:
            # Find the JSON array — look for the first '[{' pattern (start of object array)
            start = text.find('[\n  {')
            if start < 0:
                start = text.find('[{"')
            if start < 0:
                start = text.find('[\n{')
            if start < 0:
                start = text.find('[')
            end = text.rfind(']') + 1
            if start >= 0 and end > start:
                text = text[start:end]

        clients_raw = json.loads(text)
        for c in clients_raw:
            if isinstance(c, dict):
                c["risk_profile"] = _normalize_risk_profile(c.get("risk_profile"))
        return [ScreenedClient(**c) for c in clients_raw]
    except (json.JSONDecodeError, ValueError) as e:
        raise RuntimeError(f"Client Screener failed to parse LLM response: {e}\nRaw: {response}")
