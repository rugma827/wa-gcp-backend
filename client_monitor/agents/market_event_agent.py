"""market_event_agent.py — replaces boto3/DynamoDB reads and Neo4j writes.

Changes:
  - _read_graph_events: DynamoDB scan → Firestore cia_graph_events collection
  - _ingest_market_events: Neo4j MERGE → BQ MERGE into market_event table
  - market_simulation_handler: Neo4j reads/writes → execute_bq_query + bq_write/bq_insert_rows
  - run_market_scenarios: run_cypher → imports from action_agent (already migrated)
  - yfinance + numpy Monte Carlo: unchanged
"""

import difflib
import json
import logging
from datetime import datetime, timezone

import numpy as np
import yfinance as yf

from client_monitor.config import FS_CIA_GRAPH_EVENTS
from client_monitor.tools.bq_tool import bq_insert_rows, bq_write, get_firestore
from client_monitor.tools.cs_tool import _cs_table, execute_bq_query, lookup_context

logger = logging.getLogger(__name__)

_DOMAIN_TO_SECTOR: dict[str, str] = {
    "technology":             "Technology",
    "financials":             "Financials",
    "industrials":            "Industrials",
    "energy":                 "Energy",
    "healthcare":             "Healthcare",
    "consumer_discretionary": "Consumer Discretionary",
    "consumer_staples":       "Consumer Staples",
    "utilities":              "Utilities",
    "materials":              "Materials",
    "real_estate":            "Real Estate",
}

_SECTOR_ETFS: dict[str, str] = {
    "Technology":             "XLK",
    "Financials":             "XLF",
    "Industrials":            "XLI",
    "Energy":                 "XLE",
    "Healthcare":             "XLV",
    "Consumer Discretionary": "XLY",
    "Consumer Staples":       "XLP",
    "Utilities":              "XLU",
    "Materials":              "XLB",
    "Real Estate":            "XLRE",
}

_SCENARIO_MULTIPLIERS = {"mild": 0.5, "moderate": 1.0, "severe": 1.8}
_MONTE_CARLO_RUNS = 1000


# ── Firestore read ────────────────────────────────────────────────────────────

def _read_graph_events() -> list[dict]:
    """Read all MARKET_EVENT documents from Firestore cia_graph_events collection."""
    try:
        fs = get_firestore()
        docs = fs.collection(FS_CIA_GRAPH_EVENTS).where("pk", "==", "MARKET_EVENT").stream()
        return [doc.to_dict() for doc in docs]
    except Exception as e:
        logger.error("Failed to read Firestore %s: %s", FS_CIA_GRAPH_EVENTS, e)
        return []


# ── Sector name discovery ─────────────────────────────────────────────────────

def _get_known_sector_names() -> list[str]:
    """Return distinct sector/asset_class values from the instrument table via CS."""
    i_tbl = _cs_table("instrument")
    rows = execute_bq_query(f"SELECT DISTINCT asset_class AS name FROM {i_tbl} WHERE asset_class IS NOT NULL")
    return [r["name"] for r in rows if r.get("name") and "error" not in r]


def _normalize_domain(domain: str, sector_names: list[str]) -> str | None:
    exact = _DOMAIN_TO_SECTOR.get(domain.lower())
    if exact and exact in sector_names:
        return exact
    matches = difflib.get_close_matches(domain, sector_names, n=1, cutoff=0.5)
    return matches[0] if matches else None


# ── MarketEvent ingestion ─────────────────────────────────────────────────────

def _ingest_market_events(events: list[dict], sector_names: list[str]) -> None:
    """Delete previous market_event rows, MERGE new ones into BQ."""
    me_tbl = _cs_table("market_event")

    # Clear previous events
    bq_write(f"DELETE FROM {me_tbl} WHERE TRUE")
    logger.info("Cleared previous market_event rows")

    rows = []
    for item in events:
        event_id = item["event_id"]
        affected_raw = json.loads(item.get("affected_sectors", "[]"))
        normalized = []
        for domain in affected_raw:
            name = _normalize_domain(domain, sector_names)
            if name:
                normalized.append(name)
            else:
                logger.warning("No sector match for domain '%s' — skipping", domain)

        rows.append({
            "event_id":         event_id,
            "title":            item.get("title", ""),
            "event_date":       item.get("event_date", ""),
            "severity":         item.get("event_severity", "MEDIUM"),
            "summary":          item.get("summary", ""),
            "affected_sectors": json.dumps(normalized),
            "state":            "ACTIVE",
            "ingested_at":      datetime.now(timezone.utc).isoformat(),
        })
        logger.info("Prepared MarketEvent %s → %d sectors", event_id, len(normalized))

    if rows:
        bq_insert_rows("market_event", rows)


# ── Market simulation ─────────────────────────────────────────────────────────

def market_simulation_handler(today: str) -> None:
    """Pre-compute handler for market_exposure_risk scenario.

    Called by ActionAgent._run_pre_compute when pre_compute_type == 'market_simulation'.
    Writes market_impact, updates holding.exposure_pct, writes simulation_result,
    writes goal_impact_assessment.
    """
    lookup_context([
        "market_event", "market_impact", "simulation_result",
        "goal_impact_assessment", "holding", "account", "client",
        "investment_objective",
    ])

    me_tbl = _cs_table("market_event")
    event_rows = execute_bq_query(
        f"SELECT event_id, event_date, affected_sectors FROM {me_tbl} WHERE state = 'ACTIVE'"
    )
    if not event_rows or (len(event_rows) == 1 and "error" in event_rows[0]):
        logger.info("market_simulation_handler: no active market_event rows — skipping")
        return

    events_map: dict[str, dict] = {}
    for row in event_rows:
        eid = row["event_id"]
        sectors_raw = row.get("affected_sectors") or "[]"
        sectors = json.loads(sectors_raw) if isinstance(sectors_raw, str) else sectors_raw
        events_map[eid] = {"event_date": row["event_date"], "sectors": sectors}

    logger.info("market_simulation_handler: %d active event(s)", len(events_map))

    # Read all client holdings once
    h_tbl  = _cs_table("holding")
    a_tbl  = _cs_table("account")
    c_tbl  = _cs_table("client")
    i_tbl  = _cs_table("instrument")

    holding_rows = execute_bq_query(f"""
        SELECT
            c.client_id, c.net_worth,
            h.holding_id, h.market_value, h.weight_pct,
            i.asset_class AS sector_name
        FROM {h_tbl} h
        JOIN {a_tbl} a ON h.account_id = a.account_id
        JOIN {c_tbl} c ON a.client_id = c.client_id
        JOIN {i_tbl} i ON h.instrument_id = i.instrument_id
    """)

    clients: dict[str, dict] = {}
    for row in holding_rows:
        if "error" in row:
            continue
        cid = row["client_id"]
        if cid not in clients:
            clients[cid] = {"net_worth": float(row.get("net_worth") or 0), "holdings": []}
        clients[cid]["holdings"].append({
            "holding_id":   row["holding_id"],
            "market_value": float(row.get("market_value") or 0),
            "weight_pct":   float(row.get("weight_pct") or 0),
            "sector_name":  row.get("sector_name"),
        })

    mi_tbl  = _cs_table("market_impact")
    sr_tbl  = _cs_table("simulation_result")
    gia_tbl = _cs_table("goal_impact_assessment")
    io_tbl  = _cs_table("investment_objective")

    for event_id, edata in events_map.items():
        affected_sectors = edata["sectors"]
        event_date_raw   = edata["event_date"]

        sector_magnitudes = _fetch_sector_magnitudes(affected_sectors, event_date_raw, event_id)

        # Write market_impact rows
        mi_rows = []
        for sector_name, mag in sector_magnitudes.items():
            mi_rows.append({
                "impact_id":     f"{event_id}_{sector_name.replace(' ', '_')}",
                "event_id":      event_id,
                "sector_name":   sector_name,
                "direction":     "negative" if mag["moderate_pct"] < 0 else "positive",
                "magnitude_pct": mag["moderate_pct"],
                "mild_pct":      mag["mild_pct"],
                "moderate_pct":  mag["moderate_pct"],
                "severe_pct":    mag["severe_pct"],
                "method":        mag["method"],
                "computed_at":   datetime.now(timezone.utc).isoformat(),
            })
        if mi_rows:
            bq_insert_rows("market_impact", mi_rows)

        # Per-client simulation
        sr_rows, gia_rows = [], []
        for client_id, cdata in clients.items():
            total_mv = sum(h["market_value"] for h in cdata["holdings"])
            if total_mv <= 0:
                continue

            holding_exposures = []
            exposure_updates  = []
            for h in cdata["holdings"]:
                sname = h["sector_name"]
                if sname in affected_sectors:
                    exp = h["market_value"] / total_mv
                    exposure_updates.append((h["holding_id"], round(exp, 4)))
                else:
                    exp = 0.0
                holding_exposures.append({
                    "holding_id":   h["holding_id"],
                    "exposure_pct": exp,
                    "sector_name":  sname,
                })

            # Update holding.exposure_pct for affected holdings
            for hid, exp in exposure_updates:
                bq_write(
                    f"UPDATE {h_tbl} SET exposure_pct = {exp} WHERE holding_id = '{hid}'"
                )

            sim = _run_monte_carlo(holding_exposures, sector_magnitudes, total_mv)

            sector_exp: dict[str, float] = {}
            for h in holding_exposures:
                sn = h["sector_name"] or ""
                if sn in affected_sectors:
                    sector_exp[sn] = sector_exp.get(sn, 0.0) + h["exposure_pct"]
            max_sector = max(sector_exp, key=sector_exp.get) if sector_exp else ""
            max_exp    = sector_exp.get(max_sector, 0.0)

            sr_rows.append({
                "sim_id":                 f"{client_id}_{event_id}",
                "event_id":               event_id,
                "client_id":              client_id,
                "p5_impact_pct":          round(sim["p5"] * 100, 4),
                "p50_impact_pct":         round(sim["p50"] * 100, 4),
                "p95_impact_pct":         round(sim["p95"] * 100, 4),
                "p5_impact_usd":          round(sim["p5"] * total_mv, 2),
                "p50_impact_usd":         round(sim["p50"] * total_mv, 2),
                "p95_impact_usd":         round(sim["p95"] * total_mv, 2),
                "max_sector_exposure_pct": round(max_exp * 100, 4),
                "max_sector_name":        max_sector,
                "computed_at":            datetime.now(timezone.utc).isoformat(),
            })

            # GoalImpactAssessment
            bq_write(
                f"DELETE FROM {gia_tbl} "
                f"WHERE client_id = '{client_id}' AND event_id = '{event_id}'"
            )
            goal_rows = execute_bq_query(
                f"SELECT goal_id, target_amount, type FROM {io_tbl} "
                f"WHERE client_id = '{client_id}'"
            )
            net_worth        = cdata["net_worth"]
            post_nw_p50      = net_worth * (1 + sim["p50"])

            for gr in goal_rows:
                if "error" in gr:
                    continue
                target = float(gr.get("target_amount") or 0)
                if target <= 0:
                    continue
                gap_pct          = round((target - post_nw_p50) / target * 100, 2) if post_nw_p50 < target else 0.0
                pre_event_gap    = round((target - net_worth) / target * 100, 2) if net_worth < target else 0.0
                at_risk          = gap_pct > 20.0 and (gap_pct - pre_event_gap) >= 5.0

                gia_rows.append({
                    "gia_id":                    f"{client_id}_{gr['goal_id']}_{event_id}",
                    "event_id":                  event_id,
                    "client_id":                 client_id,
                    "goal_id":                   gr["goal_id"],
                    "gap_pct":                   gap_pct,
                    "at_risk":                   at_risk,
                    "post_event_net_worth_p50":  round(post_nw_p50, 2),
                    "computed_at":               datetime.now(timezone.utc).isoformat(),
                })

        if sr_rows:
            bq_insert_rows("simulation_result", sr_rows)
        if gia_rows:
            bq_insert_rows("goal_impact_assessment", gia_rows)

        logger.info("market_simulation_handler: event %s complete, %d clients", event_id, len(clients))

    # Mitigate goal_at_risk for clients where at_risk is now false
    risk_tbl = _cs_table("risk")
    bq_write(f"""
        UPDATE {risk_tbl}
        SET status = 'MITIGATED'
        WHERE type = 'goal_at_risk'
          AND status = 'OPEN'
          AND client_id NOT IN (
              SELECT DISTINCT client_id FROM {gia_tbl} WHERE at_risk = TRUE
          )
    """)

    logger.info("market_simulation_handler complete: %d event(s), %d clients", len(events_map), len(clients))


# ── Market scenarios runner ───────────────────────────────────────────────────

def run_market_scenarios(today: str) -> dict:
    """Run only market EvaluationScenarios (execution_order >= 100).

    Called by sync_market_events after ingestion.
    """
    from client_monitor.agents.action_agent import (
        _run_pre_compute,
        _write_action_execution,
        _write_client_state,
        _write_risk,
    )

    es_tbl = _cs_table("evaluation_scenario")
    scenarios = execute_bq_query(f"""
        SELECT scenario_id, risk_type, action_id,
               pre_compute_query, pre_compute_type,
               detection_query, signal_query, version
        FROM {es_tbl}
        WHERE active = TRUE AND execution_order >= 100
        ORDER BY execution_order ASC
    """)

    if not scenarios or (len(scenarios) == 1 and "error" in scenarios[0]):
        logger.warning("No market scenarios found (execution_order >= 100)")
        return {"risks_written": 0, "clients_touched": 0}

    fired_clients: set[str] = set()
    risks_written = 0

    for scenario in scenarios:
        if "error" in scenario:
            continue
        sid = scenario["scenario_id"]

        if scenario.get("pre_compute_query") or scenario.get("pre_compute_type") == "market_simulation":
            logger.info("run_market_scenarios: pre_compute for %s", sid)
            try:
                _run_pre_compute(scenario, today)
            except Exception as e:
                logger.error("pre_compute failed for %s: %s", sid, e, exc_info=True)
                continue

        try:
            fired = execute_bq_query(
                scenario["detection_query"].replace("$today", f"'{today}'")
            )
        except Exception as e:
            logger.error("detection_query failed for %s: %s", sid, e, exc_info=True)
            continue

        fired = [r for r in fired if "error" not in r]
        logger.info("run_market_scenarios: %s fired for %d client(s)", sid, len(fired))

        for row in fired:
            client_id = row["client_id"]
            fired_clients.add(client_id)

            try:
                signal_rows = execute_bq_query(
                    scenario["signal_query"]
                    .replace("$client_id", f"'{client_id}'")
                    .replace("$today", f"'{today}'")
                )
                signal = signal_rows[0] if signal_rows and "error" not in signal_rows[0] else {}
            except Exception as e:
                logger.error("signal_query failed for %s / %s: %s", sid, client_id, e, exc_info=True)
                signal = {}

            try:
                _write_risk(client_id, scenario, signal, today)
                risks_written += 1
            except Exception as e:
                logger.error("_write_risk failed for %s / %s: %s", sid, client_id, e, exc_info=True)

            try:
                _write_action_execution(client_id, scenario, signal, today)
            except Exception as e:
                logger.error("_write_action_execution failed for %s / %s: %s", sid, client_id, e, exc_info=True)

    # Mitigate stale market risks not seen today
    risk_tbl = _cs_table("risk")
    bq_write(f"""
        UPDATE {risk_tbl}
        SET status = 'MITIGATED'
        WHERE status = 'OPEN'
          AND type IN ('market_exposure_risk', 'goal_at_risk', 'concentration_risk')
          AND last_seen < '{today}'
    """)

    for client_id in fired_clients:
        try:
            _write_client_state(client_id, today)
        except Exception as e:
            logger.error("_write_client_state failed for %s: %s", client_id, e, exc_info=True)

    logger.info("run_market_scenarios complete: %d risks, %d clients", risks_written, len(fired_clients))
    return {"risks_written": risks_written, "clients_touched": len(fired_clients)}


# ── Main entry point ──────────────────────────────────────────────────────────

def sync_market_events(today: str) -> dict:
    """Full sync: read Firestore cia_graph_events → ingest to BQ → run market scenarios."""
    events = _read_graph_events()
    if not events:
        logger.info("sync_market_events: no events in Firestore %s", FS_CIA_GRAPH_EVENTS)
        return {"status": "no_events", "events_ingested": 0, "risks_written": 0}

    sector_names = _get_known_sector_names()
    _ingest_market_events(events, sector_names)

    result = run_market_scenarios(today)
    return {
        "status":           "ok",
        "events_ingested":  len(events),
        "risks_written":    result["risks_written"],
        "clients_touched":  result["clients_touched"],
    }


# ── yfinance helpers (unchanged) ──────────────────────────────────────────────

def _fetch_sector_magnitudes(sector_names: list[str], event_date_raw, event_id: str) -> dict[str, dict]:
    try:
        if hasattr(event_date_raw, "isoformat"):
            event_date = event_date_raw
        else:
            from datetime import date
            event_date = datetime.strptime(str(event_date_raw), "%Y-%m-%d").date()
    except Exception:
        event_date = None

    tickers = [_SECTOR_ETFS[s] for s in sector_names if s in _SECTOR_ETFS]
    if not tickers:
        return {s: {"mild_pct": 0.0, "moderate_pct": 0.0, "severe_pct": 0.0, "method": "no_etf"} for s in sector_names}

    result = {}
    try:
        data = yf.download(tickers, period="5d", interval="1d", auto_adjust=True, progress=False)["Close"]
        data = data.dropna()
        if data.empty:
            raise ValueError("Empty yfinance response")

        last_day = data.index[-1].date() if len(data) > 0 else None
        use_observed = last_day and event_date and last_day > event_date
        method = "etf_5day" if use_observed else "beta_fallback"

        for sector_name in sector_names:
            etf = _SECTOR_ETFS.get(sector_name)
            if not etf:
                result[sector_name] = {"mild_pct": 0.0, "moderate_pct": 0.0, "severe_pct": 0.0, "method": "no_etf"}
                continue
            if use_observed:
                series = data if len(tickers) == 1 else (data[etf] if etf in data.columns else None)
                base = float(((series.iloc[-1] / series.iloc[0]) - 1) * 100) if series is not None and len(series) >= 2 else 0.0
            else:
                base = _beta_estimate(etf)
            result[sector_name] = {
                "mild_pct":     round(base * _SCENARIO_MULTIPLIERS["mild"], 2),
                "moderate_pct": round(base * _SCENARIO_MULTIPLIERS["moderate"], 2),
                "severe_pct":   round(base * _SCENARIO_MULTIPLIERS["severe"], 2),
                "method":       method,
            }
    except Exception as e:
        logger.warning("yfinance fetch failed for event %s: %s — using beta fallback", event_id, e)
        for sector_name in sector_names:
            etf = _SECTOR_ETFS.get(sector_name)
            base = _beta_estimate(etf) if etf else 0.0
            result[sector_name] = {
                "mild_pct":     round(base * _SCENARIO_MULTIPLIERS["mild"], 2),
                "moderate_pct": round(base * _SCENARIO_MULTIPLIERS["moderate"], 2),
                "severe_pct":   round(base * _SCENARIO_MULTIPLIERS["severe"], 2),
                "method":       "beta_fallback",
            }
    return result


def _beta_estimate(etf: str) -> float:
    try:
        data = yf.download([etf, "SPY"], period="6mo", auto_adjust=True, progress=False)["Close"].dropna()
        if data.empty or len(data) < 10:
            return -2.0
        rets = data.pct_change().dropna()
        cov = np.cov(rets[etf], rets["SPY"])[0, 1]
        var = float(np.var(rets["SPY"]))
        beta = cov / var if var > 0 else 1.0
        return round(beta * -3.0, 2)
    except Exception:
        return -2.0


def _run_monte_carlo(holding_exposures: list[dict], sector_magnitudes: dict[str, dict], total_mv: float) -> dict[str, float]:
    rng = np.random.default_rng(42)
    portfolio_returns = np.zeros(_MONTE_CARLO_RUNS)
    for h in holding_exposures:
        sname = h["sector_name"] or ""
        exp = h["exposure_pct"]
        if exp <= 0 or sname not in sector_magnitudes:
            continue
        mag = sector_magnitudes[sname]
        moderate = mag["moderate_pct"] / 100.0
        severe   = mag["severe_pct"] / 100.0
        std = abs(severe - moderate) / 2 if severe != moderate else abs(moderate) * 0.3
        draws = rng.normal(loc=moderate, scale=max(std, 0.001), size=_MONTE_CARLO_RUNS)
        portfolio_returns += exp * draws
    return {
        "p5":  float(np.percentile(portfolio_returns, 5)),
        "p50": float(np.percentile(portfolio_returns, 50)),
        "p95": float(np.percentile(portfolio_returns, 95)),
    }
