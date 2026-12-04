"""Market Data Tool — Fetches sector ETF price moves for CIA impact analysis.

# DEPLOYMENT: LOCAL
# This tool runs as a local @tool function within the Strands agent process.
# FUTURE: Extract to MCP server for shared use across agents (CIA, Morning Note).
# Migration: Replace this @tool with MCP client call, no skill JSON changes needed.
"""

import json
from datetime import datetime

import numpy as np
import yfinance as yf

from client_impact.config import SECTOR_ETFS, SCENARIO_MULTIPLIERS


def market_data_tool(affected_domains: str, event_date: str) -> str:
    """Fetch 5-day sector ETF returns, VIX, DXY, and benchmark return.

    Uses live yfinance data when market has reacted post-event.
    Falls back to beta-vs-oil estimate when market hasn't opened yet.
    Also fetches VIX (P2), DXY (P4), and SPY benchmark return (P3).

    Args:
        affected_domains: JSON list of domain strings, e.g. '["energy", "industrials"]'
        event_date: ISO date string, e.g. '2026-03-16'

    Returns:
        JSON with price_moves per scenario per domain, vix_level, dxy_change_pct,
        benchmark_return_pct, and metadata.
    """
    domains = json.loads(affected_domains)
    ev_date = datetime.strptime(event_date, "%Y-%m-%d").date()

    etf_tickers = [SECTOR_ETFS[d] for d in domains if d in SECTOR_ETFS]
    if not etf_tickers:
        return json.dumps({"error": "No matching ETFs for provided domains", "domains": domains})

    # Fetch sector ETFs + VIX + DXY + SPY in one call
    extra_tickers = ["^VIX", "DX-Y.NYB", "SPY"]
    all_tickers = etf_tickers + extra_tickers

    try:
        data = yf.download(
            all_tickers, period="5d", interval="1d",
            auto_adjust=True, progress=False
        )["Close"]
        data = data.dropna()

        if data.empty:
            return json.dumps({"error": "No market data returned from yfinance"})

        last_trading_day = data.index[-1].date() if len(data) > 0 else None

        if last_trading_day and last_trading_day > ev_date:
            base_moves = ((data.iloc[-1] / data.iloc[0]) - 1) * 100
            price_moves = _build_scenario_moves(domains, base_moves, etf_tickers)
            method = "etf_5day"
        else:
            price_moves = _beta_fallback(domains)
            method = "beta_fallback"

    except Exception as e:
        price_moves = _beta_fallback(domains)
        method = f"beta_fallback (yfinance error: {str(e)})"
        data = None

    # P2: VIX level
    vix_level = _extract_or_fetch(data, "^VIX", mode="last")

    # P4: DXY change over event period
    dxy_change_pct = _extract_or_fetch(data, "DX-Y.NYB", mode="change")

    # P3: Benchmark (SPY) return over event period
    benchmark_return_pct = _extract_or_fetch(data, "SPY", mode="change")

    return json.dumps({
        "price_moves": price_moves,
        "method": method,
        "event_date": event_date,
        "domains_queried": domains,
        "vix_level": vix_level,
        "dxy_change_pct": dxy_change_pct,
        "benchmark_return_pct": benchmark_return_pct,
    })


def _extract_or_fetch(data, ticker: str, mode: str) -> float | None:
    """Extract a value from bulk download data, or fetch separately as fallback.

    Args:
        data: DataFrame from bulk yfinance download (may be None).
        ticker: The ticker to extract (e.g. "^VIX", "SPY", "DX-Y.NYB").
        mode: "last" = return last closing value, "change" = return % change over period.

    Returns:
        Float value or None if all attempts fail.
    """
    # Try extracting from bulk data first
    value = _try_extract(data, ticker, mode)
    if value is not None:
        return value

    # Fallback: fetch individually
    try:
        single = yf.download(ticker, period="5d", interval="1d", auto_adjust=True, progress=False)["Close"]
        single = single.dropna()
        if single.empty or len(single) < 2:
            return None
        if mode == "last":
            return round(float(single.iloc[-1]), 2)
        else:  # change
            return round(((float(single.iloc[-1]) / float(single.iloc[0])) - 1) * 100, 2)
    except Exception:
        return None


def _try_extract(data, ticker: str, mode: str) -> float | None:
    """Try to extract value from existing DataFrame."""
    try:
        if data is None:
            return None
        if ticker in data.columns:
            series = data[ticker].dropna()
        elif hasattr(data, 'name') and data.name == ticker:
            series = data.dropna()
        else:
            return None

        if len(series) < 2:
            return None
        if mode == "last":
            return round(float(series.iloc[-1]), 2)
        else:
            return round(((float(series.iloc[-1]) / float(series.iloc[0])) - 1) * 100, 2)
    except Exception:
        return None


def _build_scenario_moves(
    domains: list[str], base_moves, etf_tickers: list[str]
) -> dict[str, dict[str, float]]:
    """Apply scenario multipliers to base ETF moves."""
    result = {"mild": {}, "moderate": {}, "severe": {}}

    for domain in domains:
        if domain not in SECTOR_ETFS:
            continue
        etf = SECTOR_ETFS[domain]
        if etf in base_moves.index:
            base = float(base_moves[etf])
        elif len(etf_tickers) == 1:
            # Single ticker — pandas returns Series not DataFrame
            base = float(base_moves.iloc[0]) if hasattr(base_moves, 'iloc') else float(base_moves)
        else:
            continue

        for scenario, multiplier in SCENARIO_MULTIPLIERS.items():
            result[scenario][domain] = round(base * multiplier, 2)

    return result


def _beta_fallback(domains: list[str]) -> dict[str, dict[str, float]]:
    """Estimate sector moves using beta vs oil (18-month history).

    Used when market hasn't reacted to the event yet.
    """
    tickers = [SECTOR_ETFS[d] for d in domains if d in SECTOR_ETFS] + ["CL=F"]

    try:
        data = yf.download(
            tickers, period="18mo", auto_adjust=True, progress=False
        )["Close"].dropna()
        returns = data.pct_change().dropna()
        oil_returns = returns["CL=F"]

        betas = {}
        for domain in domains:
            if domain not in SECTOR_ETFS:
                continue
            etf = SECTOR_ETFS[domain]
            if etf in returns.columns:
                cov = np.cov(returns[etf], oil_returns)[0, 1]
                var = np.var(oil_returns)
                betas[domain] = cov / var if var > 0 else 0.0

        # Assumed oil shock magnitudes per scenario
        oil_shocks = {"mild": 0.15, "moderate": 0.40, "severe": 0.70}
        result = {"mild": {}, "moderate": {}, "severe": {}}
        for scenario, shock in oil_shocks.items():
            for domain, beta in betas.items():
                result[scenario][domain] = round(beta * shock * 100, 2)

        return result

    except Exception:
        # Last resort — return zero moves
        result = {"mild": {}, "moderate": {}, "severe": {}}
        for domain in domains:
            for scenario in result:
                result[scenario][domain] = 0.0
        return result
