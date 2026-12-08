"""seed_enrichment.py — enriches BQ tables with derived fields.

Replaces Neo4j SET + DynamoDB reads with BQ UPDATE/MERGE.
Source of truth is BQ itself — no external JSON files or DynamoDB reads needed.

Steps:
  1. enrich_instruments  — compute/backfill benchmark_index, expense_ratio on instrument
  2. enrich_ips          — backfill missing IPS band columns from stated_risk_tolerance
  3. enrich_holdings     — compute actual_weight, weight_drift, unrealized_pnl per holding
  4. enrich_clients      — backfill enriched_at timestamp on client rows
"""

import logging
from datetime import datetime, timezone

from client_monitor.tools.bq_tool import bq_write
from client_monitor.tools.cs_tool import _cs_table, execute_bq_query, lookup_context

logger = logging.getLogger(__name__)

_NOW = datetime.now(timezone.utc).isoformat()

# Default IPS bands by risk tolerance — used when IPS rows are missing band columns
_IPS_DEFAULTS: dict[str, dict[str, float]] = {
    "conservative":    {"equity_target": 30.0, "equity_min": 20.0, "equity_max": 40.0,
                        "bond_target": 50.0, "bond_min": 40.0, "bond_max": 60.0,
                        "cash_target": 20.0, "cash_min": 10.0, "cash_max": 30.0,
                        "max_single_fund_weight": 20.0},
    "moderate":        {"equity_target": 60.0, "equity_min": 50.0, "equity_max": 70.0,
                        "bond_target": 20.0, "bond_min": 15.0, "bond_max": 30.0,
                        "cash_target": 20.0, "cash_min": 5.0, "cash_max": 30.0,
                        "max_single_fund_weight": 20.0},
    "moderate growth": {"equity_target": 70.0, "equity_min": 60.0, "equity_max": 80.0,
                        "bond_target": 20.0, "bond_min": 15.0, "bond_max": 30.0,
                        "cash_target": 10.0, "cash_min": 5.0, "cash_max": 15.0,
                        "max_single_fund_weight": 20.0},
    "growth":          {"equity_target": 80.0, "equity_min": 70.0, "equity_max": 95.0,
                        "bond_target": 15.0, "bond_min": 5.0, "bond_max": 25.0,
                        "cash_target": 5.0, "cash_min": 2.0, "cash_max": 10.0,
                        "max_single_fund_weight": 20.0},
    "aggressive":      {"equity_target": 85.0, "equity_min": 75.0, "equity_max": 95.0,
                        "bond_target": 10.0, "bond_min": 0.0, "bond_max": 20.0,
                        "cash_target": 5.0, "cash_min": 2.0, "cash_max": 10.0,
                        "max_single_fund_weight": 20.0},
}
_IPS_DEFAULTS["aggressive growth"] = _IPS_DEFAULTS["aggressive"]
_IPS_DEFAULTS["low risk"] = _IPS_DEFAULTS["conservative"]


# ── 1. Instrument enrichment ──────────────────────────────────────────────────

def enrich_instruments() -> int:
    """Backfill enriched_at on instrument rows that are missing it."""
    i_tbl = _cs_table("instrument")
    affected = bq_write(f"""
        UPDATE {i_tbl}
        SET enriched_at = '{_NOW}'
        WHERE enriched_at IS NULL
    """)
    logger.info("enrich_instruments: stamped %d instrument rows", affected)
    return affected


# ── 2. IPS enrichment ─────────────────────────────────────────────────────────

def enrich_ips() -> int:
    """Backfill missing IPS band columns from client.stated_risk_tolerance."""
    lookup_context(["investment_policy_statement", "client"])
    ips_tbl = _cs_table("investment_policy_statement")
    c_tbl   = _cs_table("client")

    # Find IPS rows missing equity_min (proxy for un-enriched rows)
    rows = execute_bq_query(f"""
        SELECT i.ips_id, i.client_id, c.stated_risk_tolerance
        FROM {ips_tbl} i
        JOIN {c_tbl} c ON i.client_id = c.client_id
        WHERE i.equity_min IS NULL
    """)

    count = 0
    for row in rows:
        if "error" in row:
            continue
        tol = str(row.get("stated_risk_tolerance") or "moderate").strip().lower()
        bands = _IPS_DEFAULTS.get(tol, _IPS_DEFAULTS["moderate"])
        ips_id = row["ips_id"]

        set_parts = ", ".join(f"{k} = {v}" for k, v in bands.items())
        bq_write(f"""
            UPDATE {ips_tbl}
            SET {set_parts}, enriched_at = '{_NOW}'
            WHERE ips_id = '{ips_id}'
        """)
        count += 1

    logger.info("enrich_ips: enriched %d IPS rows", count)
    return count


# ── 3. Holding enrichment ─────────────────────────────────────────────────────

def enrich_holdings() -> int:
    """Compute actual_weight and weight_drift for all holdings.

    actual_weight = holding.market_value / sum(market_value) per account's client
    weight_drift  = actual_weight - target_weight (if target_weight exists)
    unrealized_pnl = market_value - cost_basis
    """
    lookup_context(["holding", "account"])
    h_tbl = _cs_table("holding")
    a_tbl = _cs_table("account")

    # Compute actual_weight via window function, update in one MERGE
    affected = bq_write(f"""
        MERGE {h_tbl} T
        USING (
            SELECT
                h.holding_id,
                ROUND(100.0 * h.market_value / SUM(h.market_value)
                    OVER (PARTITION BY a.client_id), 4) AS actual_weight,
                ROUND(h.market_value - COALESCE(h.cost_basis, 0), 2) AS unrealized_pnl
            FROM {h_tbl} h
            JOIN {a_tbl} a ON h.account_id = a.account_id
            WHERE h.market_value IS NOT NULL AND h.market_value > 0
        ) S ON T.holding_id = S.holding_id
        WHEN MATCHED THEN UPDATE SET
            actual_weight  = S.actual_weight,
            unrealized_pnl = S.unrealized_pnl,
            weight_drift   = ROUND(S.actual_weight - COALESCE(T.target_weight, S.actual_weight), 4),
            enriched_at    = '{_NOW}'
    """)
    logger.info("enrich_holdings: updated %d holding rows", affected)
    return affected


# ── 4. Client enrichment ──────────────────────────────────────────────────────

def enrich_clients() -> int:
    """Stamp enriched_at on client rows that are missing it."""
    c_tbl = _cs_table("client")
    affected = bq_write(f"""
        UPDATE {c_tbl}
        SET enriched_at = '{_NOW}'
        WHERE enriched_at IS NULL
    """)
    logger.info("enrich_clients: stamped %d client rows", affected)
    return affected


# ── Entry point ───────────────────────────────────────────────────────────────

def run_enrichment() -> dict:
    """Run all enrichment steps. Returns summary counts."""
    summary = {}
    for name, fn in [
        ("instruments", enrich_instruments),
        ("ips",         enrich_ips),
        ("holdings",    enrich_holdings),
        ("clients",     enrich_clients),
    ]:
        try:
            summary[name] = fn()
        except Exception as e:
            logger.error("enrich_%s failed: %s", name, e, exc_info=True)
            summary[name] = -1

    logger.info("Enrichment complete: %s", summary)
    return summary
