"""Loss Estimator Tool — 3-scenario impact calculation per client.

Implements Steps 1–4 from CIA_impact_calculations.md plus enhancements:
  Step 1: Identify exposed holdings
  Step 2: Direct loss/gain estimation (P6: stock-level when available)
  Step 3: Indirect/contagion impact (P2: VIX-adjusted)
  Step 4: Hedge/buffer assessment
  P1: Hidden concentration detection (stock overlap across funds)
  P4: Currency/DXY impact on international holdings
  P5: Sector vs benchmark comparison

# DEPLOYMENT: LOCAL
# FUTURE: Extract to MCP server for shared use across CIA and MSP agents.
"""

import json

from client_impact.config import (
    HIDDEN_CONCENTRATION_THRESHOLD,
    SCENARIO_MULTIPLIERS,
    SP500_SECTOR_WEIGHTS,
    VIX_BASELINE,
    VIX_FACTOR_CAP,
)


def _to_float(val, default: float = 0.0) -> float:
    """Safely convert numeric or string values (e.g. '150000.0', '$1,200') to float."""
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


def loss_estimator_tool(
    holdings_json: str,
    price_moves_json: str,
    total_portfolio_value: float,
    affected_domains_json: str,
    domain_directions_json: str,
    event_severity_score: int,
    fund_domain_map_json: str,
    fund_sector_weights_json: str = "{}",
    fund_top_holdings_json: str = "{}",
    vix_level: float = 0.0,
    dxy_change_pct: float = 0.0,
    stock_moves_json: str = "{}",
) -> str:
    """Compute 3-scenario loss estimates for a client's portfolio.

    Args:
        holdings_json: JSON array of client holdings (fund_id, asset_class, current_value, cost_basis_total, actual_weight).
        price_moves_json: JSON with scenario price moves, e.g. {"mild": {"energy": 6.0}, ...}.
        total_portfolio_value: Client's total AUM in USD.
        affected_domains_json: JSON list of affected domain strings.
        domain_directions_json: JSON dict mapping domain to "positive" or "negative".
        event_severity_score: Event severity 1-10.
        fund_domain_map_json: JSON dict mapping fund_id to domain.
        fund_sector_weights_json: JSON dict mapping fund_id to {sector: weight%}. For P5 sector comparison.
        fund_top_holdings_json: JSON dict mapping fund_id to {stock: weight%}. For P1/P6. Loaded from FundMaster DB.
        vix_level: Current VIX level (0 = unavailable, skip VIX adjustment). P2.
        dxy_change_pct: USD index change % over event period (0 = unavailable). P4.
        stock_moves_json: JSON dict mapping stock ticker to price move %. P6.

    Returns:
        JSON with exposure, scenarios, hedge_ratio, deep_loss_positions,
        hidden_concentration, sector_vs_benchmark, top_holdings_impact.
    """
    holdings = json.loads(holdings_json)
    price_moves = json.loads(price_moves_json)
    affected_domains = json.loads(affected_domains_json)
    domain_directions = json.loads(domain_directions_json)
    fund_domain_map = json.loads(fund_domain_map_json)
    fund_sector_weights = json.loads(fund_sector_weights_json)
    fund_top_holdings = json.loads(fund_top_holdings_json)
    stock_moves = json.loads(stock_moves_json)

    # Enrich holdings with domain
    for h in holdings:
        h["domain"] = fund_domain_map.get(h.get("fund_id", ""), "unknown")

    # Normalize field names & numeric types from DB schema
    total_portfolio_value = _to_float(total_portfolio_value)
    vix_level = _to_float(vix_level)
    dxy_change_pct = _to_float(dxy_change_pct)
    event_severity_score = int(_to_float(event_severity_score))

    for h in holdings:
        raw_mv = h.get("market_value", h.get("current_value"))
        h["market_value"] = _to_float(raw_mv)
        raw_cb = h.get("cost_basis", h.get("cost_basis_total"))
        h["cost_basis"] = _to_float(raw_cb, h["market_value"])
        raw_wt = h.get("weight_pct", h.get("actual_weight"))
        h["weight_pct"] = _to_float(raw_wt)
        if "asset_class" not in h:
            h["asset_class"] = "Equity"

    # ── P2: VIX Factor ───────────────────────────────────────────────────────
    vix_factor = 1.0
    if vix_level and vix_level > 0:
        vix_factor = min(vix_level / VIX_BASELINE, VIX_FACTOR_CAP)

    # ── Step 1: Identify exposed holdings ────────────────────────────────────
    exposed = [h for h in holdings if h["domain"] in affected_domains]
    exposed_value = sum(h["market_value"] for h in exposed)
    exposure_pct = (exposed_value / total_portfolio_value * 100) if total_portfolio_value > 0 else 0.0
    exposed_domains = list(set(h["domain"] for h in exposed))

    # ── P4: Identify international holdings ──────────────────────────────────
    international_funds = {"VTIAX", "AEPGX", "RIGIX", "CWBFX"}  # funds with significant intl exposure
    intl_holdings = [h for h in holdings if h.get("fund_id", "") in international_funds]
    intl_value = sum(h["market_value"] for h in intl_holdings)

    # ── Scenarios ────────────────────────────────────────────────────────────
    scenarios = {}
    for scenario in ["mild", "moderate", "severe"]:
        moves = price_moves.get(scenario, {})

        # Step 2: Direct impact (includes ALL exposed holdings — both positive and negative directions)
        direct_usd = 0.0
        for h in exposed:
            domain_move = _to_float(moves.get(h["domain"], 0.0))
            direct_usd += h["market_value"] * (domain_move / 100)

        # Step 3: Indirect/contagion (P2: VIX-adjusted)
        contagion_base = {"mild": 0.3, "moderate": 0.6, "severe": 1.0}
        contagion_mult = (event_severity_score / 10) * contagion_base[scenario] * vix_factor

        indirect_holdings = [
            h for h in holdings
            if h["domain"] not in affected_domains
            and h.get("asset_class") in ("Equity", "equity")
        ]
        negative_moves = [_to_float(v) for v in moves.values() if _to_float(v) < 0]
        proxy_move = min(negative_moves) if negative_moves else 0.0
        indirect_value = sum(h["market_value"] for h in indirect_holdings)
        indirect_usd = indirect_value * (proxy_move * contagion_mult / 100)

        total_loss_usd = direct_usd + indirect_usd

        # Step 4: Hedge/buffer
        # Only count positive-direction holdings NOT already in affected_domains.
        # Holdings in affected_domains with positive direction are already captured
        # in direct_impact_usd (their gain is part of the direct calculation).
        hedge_holdings = [
            h for h in holdings
            if h["domain"] in domain_directions
            and domain_directions.get(h["domain"]) == "positive"
            and h["domain"] not in affected_domains
        ]
        hedge_offset_usd = 0.0
        for h in hedge_holdings:
            domain_move = _to_float(moves.get(h["domain"], 0.0))
            hedge_offset_usd += h["market_value"] * (domain_move / 100)

        # P4: Currency impact
        currency_impact_usd = 0.0
        if dxy_change_pct and intl_value > 0:
            # Stronger USD = negative for international returns
            scenario_mult = SCENARIO_MULTIPLIERS[scenario]
            currency_impact_usd = intl_value * (dxy_change_pct * scenario_mult / 100) * -1

        net_impact_usd = total_loss_usd - hedge_offset_usd + currency_impact_usd
        net_impact_pct = (net_impact_usd / total_portfolio_value * 100) if total_portfolio_value > 0 else 0.0

        # Average base move
        domain_moves = [_to_float(moves.get(d, 0.0)) for d in affected_domains if d in moves]
        avg_base_move = sum(domain_moves) / len(domain_moves) if domain_moves else 0.0

        scenarios[scenario] = {
            "etf_base_move_pct": round(avg_base_move, 2),
            "scenario_multiplier": SCENARIO_MULTIPLIERS[scenario],
            "direct_impact_usd": round(direct_usd, 2),
            "indirect_impact_usd": round(indirect_usd, 2),
            "hedge_offset_usd": round(hedge_offset_usd, 2),
            "currency_impact_usd": round(currency_impact_usd, 2),
            "net_impact_usd": round(net_impact_usd, 2),
            "net_impact_pct": round(net_impact_pct, 2),
            "vix_level": round(vix_level, 2) if vix_level else None,
            "vix_factor": round(vix_factor, 2),
        }

    # ── Hedge ratio ──────────────────────────────────────────────────────────
    # Only non-exposed positive-direction holdings count as hedges
    hedge_value = sum(
        h["market_value"] for h in holdings
        if h["domain"] in domain_directions
        and domain_directions.get(h["domain"]) == "positive"
        and h["domain"] not in affected_domains
    )
    hedge_ratio = (hedge_value / total_portfolio_value) if total_portfolio_value > 0 else 0.0

    # ── Deep loss positions ──────────────────────────────────────────────────
    deep_loss_positions = []
    moderate_moves = price_moves.get("moderate", {})
    for h in exposed:
        domain_move = _to_float(moderate_moves.get(h["domain"], 0.0))
        impact_usd = h["market_value"] * (domain_move / 100)
        post_event_value = h["market_value"] + impact_usd
        cost_basis = h.get("cost_basis", h["market_value"])
        if cost_basis > 0:
            unrealised_gl_pct = ((post_event_value - cost_basis) / cost_basis) * 100
            if unrealised_gl_pct < -20:
                deep_loss_positions.append({
                    "asset_name": h.get("fund_id", "unknown"),
                    "post_event_value": round(post_event_value, 2),
                    "unrealised_gl_pct": round(unrealised_gl_pct, 2),
                })

    # ── P1: Hidden Concentration (stock overlap across funds) ────────────────
    hidden_concentration = _compute_hidden_concentration(holdings, total_portfolio_value, fund_top_holdings)

    # ── P5: Sector vs Benchmark ──────────────────────────────────────────────
    sector_vs_benchmark = _compute_sector_vs_benchmark(holdings, fund_sector_weights, total_portfolio_value)

    # ── P6: Top Holdings Impact ──────────────────────────────────────────────
    top_holdings_impact = _compute_top_holdings_impact(
        holdings, stock_moves, total_portfolio_value, fund_top_holdings
    )

    return json.dumps({
        "exposure": {
            "exposed_value": round(exposed_value, 2),
            "exposure_pct": round(exposure_pct, 2),
            "exposed_domains": exposed_domains,
        },
        "scenarios": scenarios,
        "hedge_ratio": round(hedge_ratio, 4),
        "deep_loss_positions": deep_loss_positions,
        "hidden_concentration": hidden_concentration,
        "sector_vs_benchmark": sector_vs_benchmark,
        "top_holdings_impact": top_holdings_impact,
    })


def _compute_hidden_concentration(
    holdings: list[dict], total_portfolio_value: float, fund_top_holdings: dict
) -> list[dict]:
    """P1: Detect same stocks appearing across multiple funds."""
    stock_exposure: dict[str, dict] = {}

    for h in holdings:
        fund_id = h.get("fund_id", "")
        fund_weight = h.get("weight_pct", 0.0)
        top_holdings = fund_top_holdings.get(fund_id, {})

        for stock, stock_weight_in_fund in top_holdings.items():
            effective_weight = fund_weight * (_to_float(stock_weight_in_fund) / 100)
            if stock not in stock_exposure:
                stock_exposure[stock] = {"weight": 0.0, "funds": []}
            stock_exposure[stock]["weight"] += effective_weight
            stock_exposure[stock]["funds"].append(fund_id)

    # Flag stocks exceeding threshold
    flags = []
    for stock, info in stock_exposure.items():
        if info["weight"] >= HIDDEN_CONCENTRATION_THRESHOLD:
            flags.append({
                "stock": stock,
                "effective_weight_pct": round(info["weight"], 2),
                "funds_holding": list(set(info["funds"])),
            })

    flags.sort(key=lambda x: x["effective_weight_pct"], reverse=True)
    return flags


def _compute_sector_vs_benchmark(
    holdings: list[dict], fund_sector_weights: dict, total_portfolio_value: float
) -> list[dict]:
    """P5: Compute client's effective sector weights vs S&P 500."""
    client_sector_weights: dict[str, float] = {}

    for h in holdings:
        fund_id = h.get("fund_id", "")
        fund_weight = h.get("weight_pct", 0.0)
        sector_breakdown = fund_sector_weights.get(fund_id, {})

        for sector, sector_pct in sector_breakdown.items():
            if sector == "fixed_income":
                continue  # skip non-equity sectors for benchmark comparison
            effective = fund_weight * (float(sector_pct) / 100)
            client_sector_weights[sector] = client_sector_weights.get(sector, 0.0) + effective

    # Compare to S&P 500
    comparison = []
    all_sectors = set(list(client_sector_weights.keys()) + list(SP500_SECTOR_WEIGHTS.keys()))
    for sector in all_sectors:
        client_w = client_sector_weights.get(sector, 0.0)
        bench_w = SP500_SECTOR_WEIGHTS.get(sector, 0.0)
        if client_w > 0 or bench_w > 0:
            comparison.append({
                "sector": sector,
                "client_weight_pct": round(client_w, 2),
                "benchmark_weight_pct": bench_w,
                "over_under_pct": round(client_w - bench_w, 2),
            })

    comparison.sort(key=lambda x: abs(x["over_under_pct"]), reverse=True)
    return comparison


def _compute_top_holdings_impact(
    holdings: list[dict], stock_moves: dict, total_portfolio_value: float, fund_top_holdings: dict
) -> list[dict]:
    """P6: Compute per-stock impact using actual stock price moves."""
    if not stock_moves:
        return []

    stock_impact: dict[str, dict] = {}

    for h in holdings:
        fund_id = h.get("fund_id", "")
        fund_value = h.get("market_value", 0.0)
        top_holdings = fund_top_holdings.get(fund_id, {})

        for stock, stock_weight_in_fund in top_holdings.items():
            if stock in stock_moves:
                sw = _to_float(stock_weight_in_fund)
                sm = _to_float(stock_moves[stock])
                stock_value = fund_value * (sw / 100)
                impact = stock_value * (sm / 100)
                effective_weight = (_to_float(h.get("weight_pct", 0.0)) * sw / 100)

                if stock not in stock_impact:
                    stock_impact[stock] = {"weight": 0.0, "impact": 0.0}
                stock_impact[stock]["weight"] += effective_weight
                stock_impact[stock]["impact"] += impact

    results = []
    for stock, info in stock_impact.items():
        if abs(info["impact"]) > 0:
            results.append({
                "stock": stock,
                "effective_weight_pct": round(info["weight"], 2),
                "stock_move_pct": stock_moves[stock],
                "impact_usd": round(info["impact"], 2),
            })

    results.sort(key=lambda x: abs(x["impact_usd"]), reverse=True)
    return results[:10]  # top 10 by impact
