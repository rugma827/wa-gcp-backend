"""Impact Evaluator Agent — Computes 3-scenario losses, severity, and narratives.

Skills: loss_estimator.json, severity_classifier.json, impact_narrative.json
Tools: market_data_tool, loss_estimator_tool, severity_classifier_tool, get_client_holdings, get_client_ips, get_fund_details, get_event_sector_moves

Uses ThreadPoolExecutor for parallel per-client assessment.

Key design note: Holdings in DB have fund_id + asset_class but NO domain/sector field.
This agent uses LLM reasoning to map fund_id → domain based on fund name and benchmark.
The event table provides pre-computed per-sector price_move_pct as the primary price source.

Enhancements (P1–P6):
  P1: Hidden concentration — stock overlap across funds
  P2: VIX volatility adjustment — scales contagion multiplier
  P3: Relative performance — alpha vs SPY benchmark
  P4: Currency/DXY impact — FX drag on international holdings
  P5: Sector vs benchmark — over/underweight vs S&P 500
  P6: Top holdings impact — per-stock price move impact
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor

import yfinance as yf

from client_impact.config import (
    MAX_CONCURRENT_ASSESSMENTS,
    SCENARIO_MULTIPLIERS,
    SKILLS_DIR,
    create_adk_agent,
    run_adk_agent_sync,
)
from client_impact.models import CIAEvent, DomainImpact, ImpactCard, ScreenedClient
from client_impact.tools.loss_estimator_tool import loss_estimator_tool
from client_impact.tools.market_data_tool import market_data_tool
from client_impact.tools.portfolio_db_tool import (
    get_client_holdings,
    get_client_ips,
    get_fund_details,
    get_event_sector_moves,
)
from client_impact.tools.severity_classifier_tool import severity_classifier_tool

logger = logging.getLogger(__name__)


# In-process cache for fund→domain mapping — fund data doesn't change between runs
_FUND_DOMAIN_CACHE: dict[str, str] = {}


def _load_skill(filename: str) -> str:
    with open(SKILLS_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)["agent_instructions"]


def run_impact_evaluator(
    event: CIAEvent,
    screened_clients: list[ScreenedClient],
    affected_domains: list[DomainImpact],
) -> list[ImpactCard]:
    """Compute full impact cards for all screened clients.

    Fetches market data once (from event table + yfinance), maps funds to domains
    via LLM, then fans out per-client assessment in parallel.
    """
    domain_names = [d.domain for d in affected_domains]
    domain_directions = {d.domain: d.impact.value for d in affected_domains}

    # ── Step 1: Get price moves + VIX + DXY + benchmark ──────────────────────
    price_moves, vix_level, dxy_change_pct, benchmark_return_pct = _get_market_data(
        event, domain_names
    )

    # ── Step 1b: Enforce sign alignment between price moves and domain directions ──
    price_moves = _align_price_move_signs(price_moves, domain_directions)

    # ── Step 2: Build fund→domain map via LLM ────────────────────────────────
    all_fund_ids = set()
    client_holdings_cache: dict[str, list[dict]] = {}

    for client in screened_clients:
        holdings_raw = get_client_holdings(client_id=client.client_id)
        holdings = json.loads(holdings_raw)
        client_holdings_cache[client.client_id] = holdings
        for h in holdings:
            all_fund_ids.add(h.get("fund_id", ""))

    all_fund_ids.discard("")

    # Fetch fund details for all funds
    fund_details = {}
    for fid in all_fund_ids:
        details_raw = get_fund_details(fund_id=fid)
        details = json.loads(details_raw)
        if "error" not in details:
            fund_details[fid] = details

    # LLM maps funds to domains
    fund_domain_map = _map_funds_to_domains(fund_details, domain_names)

    # Build fund sector weights + top holdings dicts from FundMaster
    fund_sector_weights = {}
    fund_top_holdings = {}
    for fid, details in fund_details.items():
        sb = details.get("sector_breakdown", {})
        if sb:
            fund_sector_weights[fid] = sb
        th = details.get("top_holdings", {})
        if th:
            fund_top_holdings[fid] = th

    # ── Step 3: Fetch stock price moves for top holdings (P6) ────────────────
    stock_moves = _get_stock_moves(event, fund_top_holdings)

    # ── Step 4: Per-client assessment (parallel) ─────────────────────────────

    def assess_client(client: ScreenedClient) -> ImpactCard:
        holdings = client_holdings_cache[client.client_id]

        # Fetch IPS
        ips_raw = get_client_ips(client_id=client.client_id)
        ips = json.loads(ips_raw)
        if "error" in ips:
            ips = {}

        total_pv = client.total_portfolio_value

        # Run loss estimator tool (with P1, P2, P4, P5, P6 inputs)
        loss_result_raw = loss_estimator_tool(
            holdings_json=json.dumps(holdings),
            price_moves_json=json.dumps(price_moves),
            total_portfolio_value=total_pv,
            affected_domains_json=json.dumps(domain_names),
            domain_directions_json=json.dumps(domain_directions),
            event_severity_score=event.severity_score,
            fund_domain_map_json=json.dumps(fund_domain_map),
            fund_sector_weights_json=json.dumps(fund_sector_weights),
            fund_top_holdings_json=json.dumps(fund_top_holdings),
            vix_level=vix_level or 0.0,
            dxy_change_pct=dxy_change_pct or 0.0,
            stock_moves_json=json.dumps(stock_moves),
        )
        loss_result = json.loads(loss_result_raw)

        # Run severity classifier tool (with P1 hidden concentration + event severity)
        moderate_net_pct = loss_result["scenarios"]["moderate"]["net_impact_pct"]
        severity_result_raw = severity_classifier_tool(
            net_impact_pct_moderate=moderate_net_pct,
            risk_profile=client.risk_profile.value,
            holdings_json=json.dumps(holdings),
            total_portfolio_value=total_pv,
            ips_json=json.dumps(ips),
            hidden_concentration_json=json.dumps(
                loss_result.get("hidden_concentration", [])
            ),
            event_severity_score=event.severity_score,
        )
        severity_result = json.loads(severity_result_raw)

        # P3: Relative performance (alpha)
        moderate_impact_pct = loss_result["scenarios"]["moderate"]["net_impact_pct"]
        relative_perf = None
        if benchmark_return_pct is not None:
            relative_perf = round(moderate_impact_pct - benchmark_return_pct, 2)

        # Build impact card
        card = ImpactCard(
            client_id=client.client_id,
            client_name=client.client_name,
            age=client.age,
            risk_profile=client.risk_profile,
            total_portfolio_value=total_pv,
            portfolio_ytd_return=None,
            exposure=loss_result["exposure"],
            scenarios=loss_result["scenarios"],
            severity=severity_result["severity"],
            allocation=severity_result["allocation"],
            concentration=severity_result["concentration"],
            deep_loss_positions=loss_result.get("deep_loss_positions", []),
            hedge_ratio=loss_result.get("hedge_ratio", 0.0),
            benchmark_return_pct=benchmark_return_pct,
            relative_performance_pct=relative_perf,
            sector_vs_benchmark=loss_result.get("sector_vs_benchmark", []),
            top_holdings_impact=loss_result.get("top_holdings_impact", []),
        )
        return card

    # Fan out
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_ASSESSMENTS) as executor:
        impact_cards = list(executor.map(assess_client, screened_clients))

    # ── Step 5: Generate narratives (LLM call) ───────────────────────────────

    narrative_agent = create_adk_agent(
        name="cia_impact_narrative",
        instruction=_load_skill("impact_narrative.json"),
        tools=[],
    )

    cards_for_narrative = [card.model_dump() for card in impact_cards]
    narrative_prompt = (
        f"Generate impact narratives and recommended actions for these impact cards:\n\n"
        f"{json.dumps(cards_for_narrative, indent=2)}"
    )

    narrative_response = run_adk_agent_sync(narrative_agent, narrative_prompt)
    logger.info("[CIA] impact_narrative completed")

    # Parse narratives
    try:
        text = narrative_response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "[" in text:
            text = text[text.find("[") : text.rfind("]") + 1]
        narratives = json.loads(text)

        narrative_map = {n["client_id"]: n for n in narratives}
        for card in impact_cards:
            if card.client_id in narrative_map:
                card.impact_narrative = narrative_map[card.client_id].get(
                    "impact_narrative"
                )
                card.recommended_action = narrative_map[card.client_id].get(
                    "recommended_action"
                )
    except (json.JSONDecodeError, ValueError):
        pass

    return impact_cards



def _align_price_move_signs(
    price_moves: dict[str, dict[str, float]],
    domain_directions: dict[str, str],
) -> dict[str, dict[str, float]]:
    """Enforce that price move signs align with declared domain directions.

    If a domain has direction "negative" but the fetched price move is positive,
    flip the sign (the market data doesn't reflect the event yet, or the 5-day
    window captured unrelated movement). Vice versa for "positive" domains.

    This ensures the impact calculation always reflects the event's expected
    directional effect on each sector.
    """
    aligned = {}
    for scenario, moves in price_moves.items():
        aligned[scenario] = {}
        for domain, move in moves.items():
            direction = domain_directions.get(domain)
            if direction == "negative" and move > 0:
                aligned[scenario][domain] = -abs(move)
            elif direction == "positive" and move < 0:
                aligned[scenario][domain] = abs(move)
            else:
                aligned[scenario][domain] = move
    return aligned


def _get_market_data(
    event: CIAEvent, domain_names: list[str]
) -> tuple[dict, float | None, float | None, float | None]:
    """Get price moves + VIX + DXY + benchmark return.

    Returns:
        (price_moves, vix_level, dxy_change_pct, benchmark_return_pct)
    """
    vix_level = None
    dxy_change_pct = None
    benchmark_return_pct = None

    # Primary: yfinance via market_data_tool
    try:
        market_raw = market_data_tool(
            affected_domains=json.dumps(domain_names),
            event_date=event.date,
        )
        market_result = json.loads(market_raw)
        price_moves = market_result.get("price_moves", {})
        vix_level = market_result.get("vix_level")
        dxy_change_pct = market_result.get("dxy_change_pct")
        benchmark_return_pct = market_result.get("benchmark_return_pct")

        if price_moves and price_moves.get("moderate"):
            return price_moves, vix_level, dxy_change_pct, benchmark_return_pct
    except Exception:
        pass

    # Fallback: event table pre-computed sector moves
    try:
        sector_moves_raw = get_event_sector_moves(event_id=event.event_id)
        sector_rows = json.loads(sector_moves_raw)

        if sector_rows:
            price_moves = {"mild": {}, "moderate": {}, "severe": {}}
            for row in sector_rows:
                sector = row.get("sector", "")
                base_move = float(row.get("price_move_pct", 0.0) or 0.0)
                if sector and sector != "_meta":
                    price_moves["mild"][sector] = round(
                        base_move * SCENARIO_MULTIPLIERS["mild"], 2
                    )
                    price_moves["moderate"][sector] = round(
                        base_move * SCENARIO_MULTIPLIERS["moderate"], 2
                    )
                    price_moves["severe"][sector] = round(
                        base_move * SCENARIO_MULTIPLIERS["severe"], 2
                    )

            if price_moves["moderate"]:
                return price_moves, vix_level, dxy_change_pct, benchmark_return_pct
    except Exception:
        pass

    return (
        {"mild": {}, "moderate": {}, "severe": {}},
        vix_level,
        dxy_change_pct,
        benchmark_return_pct,
    )


def _get_stock_moves(event: CIAEvent, fund_top_holdings: dict) -> dict[str, float]:
    """P6: Fetch price moves for top mega-cap stocks over event period.

    Returns dict mapping stock ticker to % move.
    """
    # Collect all unique stocks from fund_top_holdings (loaded from FundMaster DB)
    all_stocks = set()
    for fund_holdings in fund_top_holdings.values():
        all_stocks.update(fund_holdings.keys())

    # Skip non-tradeable identifiers (bond categories)
    skip_prefixes = (
        "US_",
        "INTL_",
        "FNMA",
        "FHLMC",
        "EM_",
        "FINANCIALS_",
        "INDUSTRIALS_",
    )
    tradeable = [
        s
        for s in all_stocks
        if not any(s.startswith(p) for p in skip_prefixes) and " " not in s
    ]

    if not tradeable:
        return {}

    # Split into US tickers (reliable) and foreign (may fail)
    us_tickers = [t for t in tradeable if "." not in t and t not in ("BRK-B",)]
    other_tickers = [t for t in tradeable if t not in us_tickers]

    result = {}

    # Fetch US tickers (most reliable)
    if us_tickers:
        result.update(_fetch_moves_batch(us_tickers))

    # Fetch other tickers separately (may partially fail)
    if other_tickers:
        result.update(_fetch_moves_batch(other_tickers))

    return result


def _fetch_moves_batch(tickers: list[str]) -> dict[str, float]:
    """Fetch 5-day price moves for a batch of tickers."""
    if not tickers:
        return {}

    try:
        if len(tickers) == 1:
            data = yf.download(
                tickers[0], period="5d", interval="1d", auto_adjust=True, progress=False
            )["Close"]
            data = data.dropna()
            if data.empty or len(data) < 2:
                return {}
            move = ((float(data.iloc[-1]) / float(data.iloc[0])) - 1) * 100
            return {tickers[0]: round(move, 2)}

        data = yf.download(
            tickers, period="5d", interval="1d", auto_adjust=True, progress=False
        )["Close"]

        if data.empty or len(data) < 2:
            return {}

        # Drop columns (tickers) that have NaN, keep rows intact
        data = data.dropna(axis=1)

        if data.empty:
            return {}

        moves = ((data.iloc[-1] / data.iloc[0]) - 1) * 100
        return {
            ticker: round(float(moves[ticker]), 2)
            for ticker in moves.index
            if moves[ticker] == moves[ticker]
        }  # skip NaN
    except Exception:
        return {}


def _map_funds_to_domains(
    fund_details: dict, affected_domains: list[str]
) -> dict[str, str]:
    """Map fund_ids to economic domains. Uses in-memory cache to avoid repeat LLM calls."""
    if not fund_details:
        return {}

    all_domains = set(
        affected_domains + ["technology", "financials", "healthcare", "other"]
    )
    result = {}
    needs_llm = []

    for fid, details in fund_details.items():
        # Return from cache if already mapped
        if fid in _FUND_DOMAIN_CACHE:
            result[fid] = _FUND_DOMAIN_CACHE[fid]
            continue

        sb = details.get("sector_breakdown", {})
        asset_class = details.get("asset_class", "")

        if asset_class in ("Cash", "Fixed Income"):
            result[fid] = "other"
            _FUND_DOMAIN_CACHE[fid] = "other"
            continue

        if sb:
            best_domain = None
            best_weight = 0
            for sector, weight in sb.items():
                w = float(weight) if not isinstance(weight, dict) else 0
                if sector in all_domains and w > best_weight:
                    best_weight = w
                    best_domain = sector
            if best_domain and best_weight >= 10:
                result[fid] = best_domain
                _FUND_DOMAIN_CACHE[fid] = best_domain
                continue

        needs_llm.append(fid)

    if needs_llm:
        fund_summary = [
            {
                "fund_id": fid,
                "name": fund_details[fid].get("name", ""),
                "asset_class": fund_details[fid].get("asset_class", ""),
                "benchmark_index": fund_details[fid].get("benchmark_index", ""),
            }
            for fid in needs_llm
        ]

        agent = create_adk_agent(
            name="cia_fund_domain_mapper",
            instruction=(
                "You are a fund classification specialist. Map each fund to its PRIMARY economic domain "
                "based on its name, asset class, and benchmark. Choose the domain where the fund has "
                "the most exposure. Use 'other' ONLY for cash, balanced, or income funds that don't "
                "clearly belong to one sector. Respond with ONLY a JSON object. No explanation."
            ),
            tools=[],
        )

        prompt = (
            f"Map these funds to domains.\n\n"
            f"Domains: {json.dumps(list(all_domains))}\n\n"
            f"Funds:\n{json.dumps(fund_summary, indent=2)}\n\n"
            f'Return JSON: {{"FUND_ID": "domain", ...}}'
        )

        response = run_adk_agent_sync(agent, prompt)
        logger.info("[CIA] fund_domain_mapping completed")
        try:
            text = response.strip()
            if "```json" in text:
                text = text.split("```json")[1].split("```")[0].strip()
            elif "{" in text:
                text = text[text.find("{") : text.rfind("}") + 1]
            llm_map = json.loads(text)
            result.update(llm_map)
            # Cache the LLM results so next CIA run skips this entirely
            _FUND_DOMAIN_CACHE.update(llm_map)
        except (json.JSONDecodeError, ValueError):
            for fid in needs_llm:
                result[fid] = "other"
                _FUND_DOMAIN_CACHE[fid] = "other"

    return result
