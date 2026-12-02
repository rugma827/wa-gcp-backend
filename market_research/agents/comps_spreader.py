"""Comps Spreader Agent — Pulls live trading multiples for a defined peer set.

Skills: comps_analysis.json
Tools: yfinance_tool (get_comps_data)
Security: Tier 2 — no untrusted docs, read + yfinance only.
"""

import json
import logging

import numpy as np

from market_research.config import SKILLS_DIR, create_adk_agent, run_adk_agent_sync
from market_research.models import CompsSpreadOutput, CompanyComps, CompsStatistics
from market_research.tools.yfinance_tool import get_comps_data

logger = logging.getLogger(__name__)


def _load_skill(filename: str) -> str:
    with open(SKILLS_DIR / filename, "r", encoding="utf-8") as f:
        return json.load(f)["agent_instructions"]


def run_comps_spreader(peer_universe: list[str]) -> CompsSpreadOutput:
    """Pull trading multiples for the peer set and spread with consistent definitions.

    Uses yfinance directly for data + statistics (deterministic), then LLM only
    for outlier rationale (where natural language adds value).

    Args:
        peer_universe: List of validated ticker strings.

    Returns:
        CompsSpreadOutput with companies, statistics, and outlier flags.
    """
    # ── Step 1: Pull data deterministically from yfinance ────────────────────
    tickers_json = json.dumps(peer_universe)
    raw_result = json.loads(get_comps_data(tickers=tickers_json))

    companies = []
    for c in raw_result.get("companies", []):
        if "error" in c:
            continue
        normalized = _normalize_company(c)
        if normalized:
            companies.append(normalized)

    metrics = raw_result.get("metrics", [])
    statistics = _build_statistics(raw_result.get("statistics", {}), companies)

    # ── Step 2: Use LLM only for outlier rationale ───────────────────────────
    outliers = _generate_outlier_rationale(peer_universe, companies, statistics)

    return CompsSpreadOutput(
        metrics=metrics,
        companies=companies,
        statistics=statistics,
        outliers=outliers,
    )


def _build_statistics(stats_raw: dict, companies: list[CompanyComps]) -> CompsStatistics:
    """Use yfinance-computed statistics, fall back to local recomputation."""
    statistics = CompsStatistics(
        median=stats_raw.get("median", {}),
        percentile_75=stats_raw.get("percentile_75", {}),
        percentile_25=stats_raw.get("percentile_25", {}),
        maximum=stats_raw.get("maximum", {}),
        minimum=stats_raw.get("minimum", {}),
    )

    if not statistics.median:
        statistics = _compute_statistics_from_companies(companies)

    return statistics


def _generate_outlier_rationale(
    peer_universe: list[str],
    companies: list[CompanyComps],
    statistics: CompsStatistics,
) -> list[str]:
    """Use LLM to generate rich outlier rationale from the comps data."""
    agent = create_adk_agent(
        name="comps_spreader_outlier",
        instruction=(
            "You are a senior equity research analyst. Given comps data and statistics, "
            "identify outliers and explain WHY they trade differently from peers. "
            "Return ONLY a JSON array of strings. Each string: 'TICKER — rationale'. "
            "No markdown, no explanation outside the array."
        ),
        tools=[],
    )

    comps_summary = json.dumps([c.model_dump() for c in companies], indent=2)
    stats_summary = json.dumps(statistics.model_dump(), indent=2)

    prompt = (
        f"Peer universe: {json.dumps(peer_universe)}\n\n"
        f"--- COMPS DATA ---\n{comps_summary}\n\n"
        f"--- STATISTICS ---\n{stats_summary}\n\n"
        "Flag companies trading at >1.5x median EV/EBITDA, P/E >1.5x the 75th percentile, "
        "declining revenue, or negative EBITDA. For each, explain the rationale with "
        "specific numbers. Return ONLY a JSON array of strings."
    )

    response = run_adk_agent_sync(agent, prompt)
    logger.debug("Comps Spreader outlier ADK response length: %d", len(response))

    try:
        text = response.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        outliers = json.loads(text)
        if isinstance(outliers, list):
            return _normalize_outliers(outliers)
    except (json.JSONDecodeError, ValueError) as e:
        logger.warning("LLM outlier rationale failed: %s, using basic flags", e)

    return _basic_outlier_flags(companies, statistics)


def _normalize_company(c: dict) -> CompanyComps | None:
    """Normalize company dict to match CompanyComps model fields."""
    field_map = {
        "market_cap_b": "market_cap",
        "market_cap_bn": "market_cap",
        "enterprise_value_b": "enterprise_value",
        "enterprise_value_bn": "enterprise_value",
        "ev_rev": "ev_revenue",
        "ev_revenue_x": "ev_revenue",
        "ev_ebitda_x": "ev_ebitda",
        "p_e": "pe",
        "pe_ratio": "pe",
        "trailing_pe": "pe",
        "rev_growth_pct": "revenue_growth_pct",
        "revenue_growth": "revenue_growth_pct",
        "ebitda_margin": "ebitda_margin_pct",
        "gross_margin": "gross_margin_pct",
        "fcf_yield": "fcf_yield_pct",
    }

    normalized = {}
    for key, value in c.items():
        mapped_key = field_map.get(key, key)
        if mapped_key in CompanyComps.model_fields or mapped_key in ("ticker", "company"):
            normalized[mapped_key] = value

    for key, value in list(normalized.items()):
        if isinstance(value, str) and value.lower() in ("n/a", "-", "na", "null", ""):
            normalized[key] = None

    for field in ("market_cap", "enterprise_value"):
        if field in normalized and normalized[field] is not None:
            val = normalized[field]
            if isinstance(val, (int, float)) and 0 < abs(val) < 10000:
                normalized[field] = val * 1_000_000_000

    if "ticker" not in normalized:
        return None

    try:
        return CompanyComps(**normalized)
    except Exception:
        safe = {k: v for k, v in normalized.items() if k in CompanyComps.model_fields}
        try:
            return CompanyComps(**safe)
        except Exception:
            return None


def _compute_statistics_from_companies(companies: list[CompanyComps]) -> CompsStatistics:
    """Deterministically compute statistics from parsed company data."""
    metric_keys = [
        "ev_revenue", "ev_ebitda", "pe",
        "revenue_growth_pct", "ebitda_margin_pct", "gross_margin_pct", "fcf_yield_pct"
    ]

    stats = {"median": {}, "percentile_75": {}, "percentile_25": {}, "maximum": {}, "minimum": {}}

    for key in metric_keys:
        values = [getattr(c, key) for c in companies if getattr(c, key, None) is not None]
        if not values:
            for stat in stats:
                stats[stat][key] = None
            continue

        arr = np.array(values)
        stats["median"][key] = round(float(np.median(arr)), 2)
        stats["percentile_75"][key] = round(float(np.percentile(arr, 75)), 2)
        stats["percentile_25"][key] = round(float(np.percentile(arr, 25)), 2)
        stats["maximum"][key] = round(float(np.max(arr)), 2)
        stats["minimum"][key] = round(float(np.min(arr)), 2)

    return CompsStatistics(**stats)


def _basic_outlier_flags(companies: list[CompanyComps], statistics: CompsStatistics) -> list[str]:
    """Basic outlier detection without LLM — mirrors yfinance_tool._flag_outliers logic."""
    outliers = []
    median = statistics.median
    p75 = statistics.percentile_75

    for c in companies:
        flags = []
        if c.ev_ebitda and median.get("ev_ebitda"):
            if median["ev_ebitda"] > 0 and c.ev_ebitda > median["ev_ebitda"] * 1.5:
                flags.append(f"premium EV/EBITDA ({c.ev_ebitda:.1f}x vs median {median['ev_ebitda']:.1f}x)")
        if c.pe and p75.get("pe"):
            if c.pe > p75["pe"] * 1.5:
                flags.append(f"elevated P/E ({c.pe:.1f}x vs p75 {p75['pe']:.1f}x)")
        if c.revenue_growth_pct is not None and c.revenue_growth_pct < 0:
            flags.append(f"declining revenue ({c.revenue_growth_pct:.1f}%)")
        if c.ebitda_margin_pct is not None and c.ebitda_margin_pct < 0:
            flags.append(f"negative EBITDA margin ({c.ebitda_margin_pct:.1f}%)")
        if flags:
            outliers.append(f"{c.ticker} — {', '.join(flags)}")

    return outliers


def _normalize_outliers(outliers: list) -> list[str]:
    """Normalize outliers — LLM may return dicts or strings."""
    result = []
    for item in outliers:
        if isinstance(item, str):
            result.append(item)
        elif isinstance(item, dict):
            ticker = item.get("ticker", "")
            rationale = item.get("rationale", item.get("reason", item.get("note", "")))
            result.append(f"{ticker} — {rationale}" if rationale else ticker)
    return result
