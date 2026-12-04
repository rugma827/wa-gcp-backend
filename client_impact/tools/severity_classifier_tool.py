"""Severity Classifier Tool — Risk-adjusted severity + drift + concentration.

Implements Steps 5–8 from CIA_impact_calculations.md:
  Step 5: Risk-profile adjusted severity score
  Step 6: Portfolio drift from target allocation
  Step 7: Concentration risk flag

# DEPLOYMENT: LOCAL
# This tool runs as a local @tool function within the Strands agent process.
# FUTURE: Extract to MCP server for shared use across CIA and MSP agents.
# Migration: Replace this @tool with MCP client call, no skill JSON changes needed.
"""

import json

from client_impact.config import (
    DOMAIN_CONCENTRATION_LIMIT,
    DRIFT_REBALANCE_THRESHOLD,
    HIDDEN_CONCENTRATION_THRESHOLD,
    HOLDING_CONCENTRATION_LIMIT,
    RISK_TOLERANCE_THRESHOLDS,
)


def _to_float(val, default: float = 0.0) -> float:
    """Safely convert numeric or string values to float."""
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        cleaned = val.replace(",", "").replace("$", "").strip()
        try:
            return float(cleaned)
        except ValueError:
            return default
    return default


def severity_classifier_tool(
    net_impact_pct_moderate: float,
    risk_profile: str,
    holdings_json: str,
    total_portfolio_value: float,
    ips_json: str,
    hidden_concentration_json: str = "[]",
    event_severity_score: int = 0,
) -> str:
    """Classify severity and assess allocation drift + concentration risk.

    Args:
        net_impact_pct_moderate: Net impact % from moderate scenario (from loss_estimator_tool).
        risk_profile: Client's risk profile string (e.g. 'Moderate Growth').
        holdings_json: JSON array of all client holdings (with fund_id, asset_class, current_value, actual_weight, target_weight).
        total_portfolio_value: Client's total AUM in USD.
        ips_json: JSON with IPS data. Pass '{}' if unavailable.
        hidden_concentration_json: JSON array of hidden concentration flags from loss_estimator (P1).
        event_severity_score: Event severity 1-10. Used for severity floor logic.

    Returns:
        JSON with severity block, allocation drift, and concentration flags (including hidden concentration).
    """
    holdings = json.loads(holdings_json)
    ips = json.loads(ips_json)
    hidden_concentration = json.loads(hidden_concentration_json)

    for h in holdings:
        h["weight_drift"] = _to_float(h.get("weight_drift"))
        h["actual_weight"] = _to_float(h.get("actual_weight"))
        h["target_weight"] = _to_float(h.get("target_weight"))

    net_impact_pct_moderate = _to_float(net_impact_pct_moderate)
    total_portfolio_value = _to_float(total_portfolio_value)
    event_severity_score = int(_to_float(event_severity_score))

    # ── Step 5: Severity Classification ──────────────────────────────────────

    threshold = RISK_TOLERANCE_THRESHOLDS.get(risk_profile, 6.0)
    severity_ratio = abs(net_impact_pct_moderate) / threshold if threshold > 0 else 0.0

    if severity_ratio >= 1.5:
        label = "CRITICAL"
    elif severity_ratio >= 1.0:
        label = "HIGH"
    elif severity_ratio >= 0.5:
        label = "MEDIUM"
    else:
        label = "LOW"

    # Event severity floor: if event is severe (>=8) and ratio is meaningful (>=0.3),
    # ensure at least MEDIUM severity to reflect systemic risk
    override_reason = None
    if event_severity_score >= 8 and severity_ratio >= 0.3 and label == "LOW":
        label = "MEDIUM"
        override_reason = f"event_severity_floor: event_score={event_severity_score} with ratio={round(severity_ratio, 3)}"

    # Hard overrides from IPS
    # Check if any drift exceeds IPS drift_threshold_rebalance
    ips_drift_threshold = _to_float(ips.get("drift_threshold_rebalance", 5), 5.0)
    max_holding_drift = max(
        (abs(h.get("weight_drift", 0.0)) for h in holdings), default=0.0
    )
    ips_breach = max_holding_drift > ips_drift_threshold if ips_drift_threshold else False

    # Check for compliance flags (e.g. cash exceeding IPS max)
    cash_max = _to_float(ips.get("cash_max", 100), 100.0)
    cash_holdings = [h for h in holdings if h.get("asset_class") == "Cash"]
    cash_weight = sum(h.get("actual_weight", 0.0) for h in cash_holdings)
    compliance_flag = cash_weight > cash_max if cash_max else False

    if compliance_flag:
        if label not in ("CRITICAL",):
            label = "CRITICAL"
            override_reason = "compliance_flag: cash exceeds IPS max"
    elif ips_breach:
        if label in ("MEDIUM", "LOW"):
            label = "HIGH"
            override_reason = "ips_breach: drift exceeds IPS threshold"

    severity_block = {
        "label": label,
        "severity_ratio": round(severity_ratio, 3),
        "threshold_used": threshold,
        "based_on_scenario": "moderate",
        "override_reason": override_reason,
    }

    # ── Step 6: Allocation Drift ─────────────────────────────────────────────

    # Use IPS targets if available, otherwise use holdings target_weight
    # Group by asset_class
    actual_by_class: dict[str, float] = {}
    target_by_class: dict[str, float] = {}

    for h in holdings:
        ac = h.get("asset_class", "Other")
        actual_by_class[ac] = actual_by_class.get(ac, 0.0) + h.get("actual_weight", 0.0)
        target_by_class[ac] = target_by_class.get(ac, 0.0) + h.get("target_weight", 0.0)

    # Override with IPS targets if available
    if ips.get("equity_target"):
        target_by_class["Equity"] = float(ips["equity_target"])
    if ips.get("bond_target"):
        target_by_class["Fixed Income"] = float(ips["bond_target"])
    if ips.get("cash_target"):
        target_by_class["Cash"] = float(ips["cash_target"])

    drift: dict[str, float] = {}
    all_classes = set(list(actual_by_class.keys()) + list(target_by_class.keys()))
    for ac in all_classes:
        actual = actual_by_class.get(ac, 0.0)
        tgt = target_by_class.get(ac, 0.0)
        drift[ac] = round(actual - tgt, 2)

    max_drift_pct = max(abs(v) for v in drift.values()) if drift else 0.0
    rebalancing_needed = max_drift_pct > DRIFT_REBALANCE_THRESHOLD

    allocation_block = {
        "drift": drift,
        "max_drift_pct": round(max_drift_pct, 2),
        "rebalancing_needed": rebalancing_needed,
    }

    # ── Step 7: Concentration Risk ───────────────────────────────────────────

    flags = []

    # Single fund concentration (using actual_weight)
    max_fund_weight = _to_float(ips.get("max_single_fund_weight", HOLDING_CONCENTRATION_LIMIT), HOLDING_CONCENTRATION_LIMIT)
    for h in holdings:
        weight = h.get("actual_weight", 0.0)
        if weight > max_fund_weight:
            flags.append(f"fund:{h.get('fund_id', 'unknown')}={round(weight, 1)}%")

    # Asset class concentration
    max_sector = _to_float(ips.get("max_sector_weight", DOMAIN_CONCENTRATION_LIMIT), DOMAIN_CONCENTRATION_LIMIT)
    for ac, weight in actual_by_class.items():
        if weight > max_sector:
            flags.append(f"asset_class:{ac}={round(weight, 1)}%")

    # P1: Include hidden concentration flags
    for hc in hidden_concentration:
        stock = hc.get("stock", "unknown")
        weight = hc.get("effective_weight_pct", 0.0)
        flags.append(f"hidden_stock:{stock}={round(weight, 1)}%")

    concentration_block = {
        "flags": flags,
        "concentration_risk": len(flags) > 0,
        "hidden_concentration": hidden_concentration,
    }

    return json.dumps({
        "severity": severity_block,
        "allocation": allocation_block,
        "concentration": concentration_block,
    })
