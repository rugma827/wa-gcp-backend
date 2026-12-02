"""YFinance Tool — Live market data for ticker validation and comps spreading."""

import json

import numpy as np
import yfinance as yf


def validate_tickers(tickers: str) -> str:
    """Validate a list of tickers against yfinance. Returns valid ones only.

    Args:
        tickers: JSON list of ticker strings, e.g. '["AMZN","MSFT","FAKE"]'

    Returns:
        JSON with valid_tickers and invalid_tickers lists.
    """
    ticker_list = json.loads(tickers)
    valid = []
    invalid = []

    for t in ticker_list:
        try:
            info = yf.Ticker(t).info
            # A valid ticker has a market cap or at least a shortName
            if info.get("marketCap") or info.get("shortName"):
                valid.append(t)
            else:
                invalid.append(t)
        except Exception:
            invalid.append(t)

    return json.dumps({"valid_tickers": valid, "invalid_tickers": invalid})


def get_comps_data(tickers: str) -> str:
    """Fetch trading multiples and fundamentals for a peer set.

    Pulls: market cap, enterprise value, P/E, EV/Revenue, EV/EBITDA,
    revenue growth, EBITDA margin, gross margin, FCF yield.

    Args:
        tickers: JSON list of ticker strings, e.g. '["AMZN","MSFT","GOOGL"]'

    Returns:
        JSON with per-company metrics and statistical summary.
    """
    ticker_list = json.loads(tickers)
    companies = []

    for t in ticker_list:
        try:
            info = yf.Ticker(t).info
            company_data = _extract_metrics(t, info)
            if company_data:
                companies.append(company_data)
        except Exception as e:
            companies.append({"ticker": t, "error": str(e)})

    # Compute statistics across valid companies
    valid_companies = [c for c in companies if "error" not in c]
    statistics = _compute_statistics(valid_companies)
    outliers = _flag_outliers(valid_companies, statistics)

    return json.dumps({
        "companies": companies,
        "statistics": statistics,
        "outliers": outliers,
        "metrics": [
            "EV/Revenue", "EV/EBITDA", "P/E",
            "Revenue Growth %", "EBITDA Margin %", "Gross Margin %", "FCF Yield %"
        ],
    })


def _extract_metrics(ticker: str, info: dict) -> dict | None:
    """Extract standardized metrics from yfinance info dict."""
    market_cap = info.get("marketCap")
    if not market_cap:
        return None

    enterprise_value = info.get("enterpriseValue")
    revenue = info.get("totalRevenue")
    ebitda = info.get("ebitda")
    gross_profit = info.get("grossProfits")
    free_cashflow = info.get("freeCashflow")
    trailing_pe = info.get("trailingPE")
    revenue_growth = info.get("revenueGrowth")  # already a decimal (0.12 = 12%)

    ev_revenue = None
    if enterprise_value and revenue and revenue > 0:
        ev_revenue = round(enterprise_value / revenue, 2)

    ev_ebitda = None
    if enterprise_value and ebitda and ebitda > 0:
        ev_ebitda = round(enterprise_value / ebitda, 2)

    ebitda_margin = None
    if ebitda and revenue and revenue > 0:
        ebitda_margin = round((ebitda / revenue) * 100, 1)

    gross_margin = None
    if gross_profit and revenue and revenue > 0:
        gross_margin = round((gross_profit / revenue) * 100, 1)

    fcf_yield = None
    if free_cashflow and market_cap and market_cap > 0:
        fcf_yield = round((free_cashflow / market_cap) * 100, 2)

    revenue_growth_pct = None
    if revenue_growth is not None:
        revenue_growth_pct = round(revenue_growth * 100, 1)

    return {
        "ticker": ticker,
        "company": info.get("shortName", ticker),
        "market_cap": market_cap,
        "enterprise_value": enterprise_value,
        "ev_revenue": ev_revenue,
        "ev_ebitda": ev_ebitda,
        "pe": round(trailing_pe, 1) if trailing_pe else None,
        "revenue_growth_pct": revenue_growth_pct,
        "ebitda_margin_pct": ebitda_margin,
        "gross_margin_pct": gross_margin,
        "fcf_yield_pct": fcf_yield,
    }


def _compute_statistics(companies: list[dict]) -> dict:
    """Compute median, quartiles, max, min for each metric."""
    metric_keys = [
        "ev_revenue", "ev_ebitda", "pe",
        "revenue_growth_pct", "ebitda_margin_pct", "gross_margin_pct", "fcf_yield_pct"
    ]

    stats = {"median": {}, "percentile_75": {}, "percentile_25": {}, "maximum": {}, "minimum": {}}

    for key in metric_keys:
        values = [c[key] for c in companies if c.get(key) is not None]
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

    return stats


def _flag_outliers(companies: list[dict], statistics: dict) -> list[str]:
    """Flag companies with metrics significantly above/below peers."""
    outliers = []
    median = statistics.get("median", {})
    p75 = statistics.get("percentile_75", {})

    for c in companies:
        ticker = c["ticker"]
        flags = []

        # EV/EBITDA premium
        if c.get("ev_ebitda") and median.get("ev_ebitda"):
            if median["ev_ebitda"] > 0 and c["ev_ebitda"] > median["ev_ebitda"] * 1.5:
                flags.append("premium EV/EBITDA")

        # P/E outlier
        if c.get("pe") and p75.get("pe"):
            if c["pe"] > p75["pe"] * 1.5:
                flags.append("elevated P/E")

        # Negative growth
        if c.get("revenue_growth_pct") is not None and c["revenue_growth_pct"] < 0:
            flags.append("declining revenue")

        if flags:
            outliers.append(f"{ticker} — {', '.join(flags)}")

    return outliers
