"""cs_registry.py — Catalog scope registry for all modules.

Maps each module + scope to the exact entry names passed to LookupContext.
BQ table entries come from the CS entry group (auto-discovered via enrichment).
Rule / domain / lineage entries come from their dedicated entry groups directly.

Entry name format:
  projects/{project}/locations/{location}/entryGroups/{eg}/entries/{entry_id}
"""

import os

_PROJECT  = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
_LOCATION = os.getenv("DATAPLEX_LOCATION", "us-west1")

# ── Entry group names ─────────────────────────────────────────────────────────

EG_RULES    = "wealth-advisor-rules"
EG_DOMAIN   = "wealth-advisor-domain"
EG_LINEAGE  = "wealth-advisor-lineage"
EG_LEGACY   = "wealth-advisor-cs-v1"   # BQ entries only after migration

# CS entry group names (the entry group Dataplex creates when you enrich a CS)
# For client-monitoring-cs this is confirmed. Others stubbed — will be updated
# once those CS are created in GCP Console and their entry group names confirmed.
_CS_ENTRY_GROUPS: dict[str, str] = {
    "client-monitoring-cs":    "client-monitoring-cs",
    "client-engagement-cs":    EG_LEGACY,   # stub — swap once CS created
    "portfolio-risk-cs":       EG_LEGACY,   # stub — swap once CS created
    "market-intelligence-cs":  EG_LEGACY,   # stub — swap once CS created
}

# ── Entry name builders ───────────────────────────────────────────────────────

def _eg(entry_group: str) -> str:
    return f"projects/{_PROJECT}/locations/{_LOCATION}/entryGroups/{entry_group}"

def _bq(cs_id: str, table: str) -> str:
    eg = _CS_ENTRY_GROUPS[cs_id]
    return f"{_eg(eg)}/entries/assets/bigquery/{_PROJECT}/wealth_advisor/{table}"

def _rule(entry_id: str) -> str:
    return f"{_eg(_CS_ENTRY_GROUPS['client-monitoring-cs'])}/entries/{entry_id}"

def _domain(entry_id: str) -> str:
    return f"{_eg(_CS_ENTRY_GROUPS['client-monitoring-cs'])}/entries/{entry_id}"

def _lineage(entry_id: str) -> str:
    return f"{_eg(_CS_ENTRY_GROUPS['client-monitoring-cs'])}/entries/{entry_id}"

# ── BQ table lists per CS ─────────────────────────────────────────────────────

_BQ_MONITORING = [
    "client", "account", "holding", "instrument", "interaction", "decision",
    "investment_objective", "investment_policy_statement", "life_event",
    "life_context", "household", "datasource_map", "evaluation_scenario",
    "risk", "action_execution", "client_state", "behavioural_profile",
    "market_event", "market_impact", "simulation_result", "goal_impact_assessment",
]

_BQ_ENGAGEMENT = [
    "client", "account", "holding", "instrument", "interaction", "decision",
    "investment_objective", "investment_policy_statement", "life_event",
    "life_context", "household", "client_state", "behavioural_profile",
    "simulation_result", "goal_impact_assessment",
]

_BQ_PORTFOLIO_RISK = [
    "client", "account", "holding", "instrument", "investment_policy_statement",
    "client_state", "risk", "market_event", "market_impact",
    "simulation_result", "goal_impact_assessment",
]

_BQ_MARKET_INTEL = ["instrument", "market_event", "market_impact"]

# ── All rule / domain / lineage entry IDs ────────────────────────────────────

_ALL_RULES = [
    "cash_drag_severe", "cash_drag_moderate", "kyc_expired", "interaction_silence",
    "sentiment_trend_negative", "critical_credit_score", "low_credit_score",
    "goal_proximity_near_term", "goal_proximity_target_gap", "ips_breach",
    "behavioural_anomaly", "behaviour_ips_combined", "market_exposure_risk",
    "goal_at_risk", "concentration_risk",
]

_ALL_DOMAIN = [
    "client-tier-model", "priority-score-weights", "ips-risk-tolerance-map",
    "kyc-policy", "behavioural-heat-formula", "cash-drag-thresholds",
    "interaction-silence-window",
]

_ALL_LINEAGE = [
    "firestore-to-bq", "data-to-computed", "computed-to-state", "state-to-board",
]

# ── Scope definitions ─────────────────────────────────────────────────────────
# Each scope is a callable that returns the list of full entry names.
# Lambdas take cs_id so BQ entry names resolve to the correct entry group.

_SCOPES: dict[str, dict[str, list[str]]] = {}

def _build_scopes() -> None:
    cm = "client-monitoring-cs"
    ce = "client-engagement-cs"
    pr = "portfolio-risk-cs"
    mi = "market-intelligence-cs"

    _SCOPES[cm] = {
        "data-sync": (
            [_bq(cm, t) for t in [
                "client", "account", "holding", "instrument", "interaction", "decision",
                "investment_objective", "investment_policy_statement", "life_event",
                "life_context", "household", "datasource_map", "evaluation_scenario",
            ]]
            + [_lineage("firestore-to-bq"), _lineage("data-to-computed")]
        ),
        "risk-detection": (
            [_bq(cm, t) for t in [
                "risk", "behavioural_profile", "client_state",
                "action_execution", "evaluation_scenario",
            ]]
            + [_rule(r) for r in _ALL_RULES]
            + [_domain(d) for d in [
                "priority-score-weights", "client-tier-model", "ips-risk-tolerance-map",
            ]]
        ),
        "graph-build": (
            [_bq(cm, t) for t in _BQ_MONITORING]
            + [_domain("client-tier-model")]
        ),
        "market-simulation": (
            [_bq(cm, t) for t in [
                "market_event", "market_impact", "simulation_result", "goal_impact_assessment",
            ]]
            + [_rule(r) for r in ["market_exposure_risk", "goal_at_risk", "concentration_risk"]]
        ),
        "briefing": (
            [_domain(d) for d in _ALL_DOMAIN]
            + [_bq(cm, "client_state")]
            + [_rule(r) for r in _ALL_RULES]
        ),
    }

    _SCOPES[ce] = {
        "meeting-context": (
            [_bq(ce, t) for t in [
                "client", "account", "holding", "interaction", "decision",
                "investment_objective", "investment_policy_statement",
                "life_event", "life_context", "household", "client_state", "behavioural_profile",
            ]]
            + [_domain(d) for d in _ALL_DOMAIN]
        ),
        "report-generation": (
            [_bq(ce, t) for t in _BQ_ENGAGEMENT]
            + [_domain(d) for d in [
                "client-tier-model", "ips-risk-tolerance-map",
                "priority-score-weights", "cash-drag-thresholds",
            ]]
        ),
    }

    _SCOPES[pr] = {
        "impact-detection": (
            [_bq(pr, t) for t in [
                "market_event", "market_impact", "simulation_result",
                "goal_impact_assessment", "client", "holding", "instrument",
            ]]
            + [_rule(r) for r in ["market_exposure_risk", "goal_at_risk", "concentration_risk"]]
        ),
        "rebalance-constraints": (
            [_bq(pr, t) for t in _BQ_PORTFOLIO_RISK]
            + [_rule(r) for r in [
                "ips_breach", "concentration_risk", "cash_drag_severe", "cash_drag_moderate",
            ]]
            + [_domain(d) for d in [
                "ips-risk-tolerance-map", "cash-drag-thresholds",
                "priority-score-weights", "client-tier-model",
            ]]
        ),
    }

    _SCOPES[mi] = {
        "sector-research": (
            [_bq(mi, t) for t in ["market_event", "market_impact"]]
            + [_domain(d) for d in _ALL_DOMAIN]
        ),
        "instrument-lookup": (
            [_bq(mi, "instrument")]
            + [_domain(d) for d in ["ips-risk-tolerance-map", "client-tier-model"]]
        ),
    }

_build_scopes()

# ── Module → CS + default scope ──────────────────────────────────────────────

MODULE_CS_MAP: dict[str, tuple[str, str]] = {
    "client_monitor.data_agent":         ("client-monitoring-cs",   "data-sync"),
    "client_monitor.action_agent":       ("client-monitoring-cs",   "risk-detection"),
    "client_monitor.market_event_agent": ("client-monitoring-cs",   "market-simulation"),
    "client_monitor.briefing":           ("client-monitoring-cs",   "briefing"),
    "client_monitor.graph_build":        ("client-monitoring-cs",   "graph-build"),
    "client_impact":                     ("portfolio-risk-cs",       "impact-detection"),
    "portfolio_rebalance":               ("portfolio-risk-cs",       "rebalance-constraints"),
    "market_research":                   ("market-intelligence-cs",  "sector-research"),
    "meeting_prep":                      ("client-engagement-cs",    "meeting-context"),
    "client_report":                     ("client-engagement-cs",    "report-generation"),
}

# ── Public API ────────────────────────────────────────────────────────────────

def resolve_entry_names(cs_id: str, scope: str) -> list[str]:
    """Return the full list of Dataplex entry names for a given CS + scope."""
    cs_scopes = _SCOPES.get(cs_id)
    if not cs_scopes:
        raise ValueError(f"Unknown cs_id: {cs_id!r}")
    entries = cs_scopes.get(scope)
    if entries is None:
        raise ValueError(f"Unknown scope {scope!r} for cs_id {cs_id!r}")
    return entries


def cs_entry_group_name(cs_id: str) -> str:
    """Return the full entry group resource name for a given CS ID."""
    return _eg(_CS_ENTRY_GROUPS[cs_id])


def bq_entry_names(cs_id: str) -> list[str]:
    """Return full entry names for all BQ tables in a CS (used by list_catalog_nodes)."""
    table_list = {
        "client-monitoring-cs":   _BQ_MONITORING,
        "client-engagement-cs":   _BQ_ENGAGEMENT,
        "portfolio-risk-cs":      _BQ_PORTFOLIO_RISK,
        "market-intelligence-cs": _BQ_MARKET_INTEL,
    }[cs_id]
    return [_bq(cs_id, t) for t in table_list]
