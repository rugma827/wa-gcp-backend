"""action_agent.py — replaces Neo4j Cypher MERGE with BigQuery INSERT/MERGE.

Reads EvaluationScenario rows from BQ evaluation_scenario table via Context Set.
Writes Risk, ActionExecution, ClientState rows via bq_tool write helpers.
Detection and signal queries stored in evaluation_scenario are executed verbatim
via execute_bq_query (same ;;; multi-step pattern as the original).
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any

from client_monitor.tools.bq_tool import bq_insert_rows, bq_write
from client_monitor.tools.cs_tool import _cs_table, execute_bq_query, lookup_context

logger = logging.getLogger(__name__)

_WEIGHTS = {
    "behavioural_anomaly":       40,
    "ips_breach":                30,
    "critical_credit_score":     25,
    "goal_at_risk":              10,
    "severe_cash_drag":          20,
    "goal_proximity_near_term":  20,
    "concentration_risk":        10,
    "sentiment_trend_negative":  18,
    "low_credit_score":          15,
    "market_exposure_risk":      15,
    "goal_proximity_target_gap": 12,
    "cash_drag":                 12,
    "kyc_expired":               10,
    "interaction_silence":        5,
    "behaviour_ips_combined":     0,
}

_TIER_THRESHOLDS = [
    (60, "CRITICAL"),
    (35, "HIGH"),
    (15, "MEDIUM"),
    (1,  "LOW"),
    (0,  "NIL"),
]


def _derive_tier(pscore: int) -> str:
    for threshold, tier in _TIER_THRESHOLDS:
        if pscore >= threshold:
            return tier
    return "NIL"


def _write_risk(client_id: str, scenario: dict[str, Any], signal: dict[str, Any], today: str,
                risk_tbl: str = "") -> None:
    risk_id = f"{client_id}_{scenario['risk_type']}"
    tbl = risk_tbl or _cs_table("risk")
    bq_write(f"""
        MERGE {tbl} T
        USING (SELECT '{risk_id}' AS risk_id) S
        ON T.risk_id = S.risk_id
        WHEN MATCHED THEN UPDATE SET
            client_id     = '{client_id}',
            status        = 'OPEN',
            last_seen     = '{today}',
            detected_on   = COALESCE(T.detected_on, '{today}'),
            signal_value  = {_sql_float(signal.get('signal_value'))},
            signal_detail = {_sql_str(signal.get('signal_detail', ''))},
            evidence      = {_sql_str(signal.get('evidence', ''))},
            source        = 'action_agent',
            version       = {_sql_str(scenario.get('version', 'v1.0'))}
        WHEN NOT MATCHED THEN INSERT
            (risk_id, client_id, type, status, detected_on, last_seen,
             signal_value, signal_detail, evidence, source, version)
        VALUES
            ('{risk_id}', '{client_id}', {_sql_str(scenario['risk_type'])},
             'OPEN', '{today}', '{today}',
             {_sql_float(signal.get('signal_value'))},
             {_sql_str(signal.get('signal_detail', ''))},
             {_sql_str(signal.get('evidence', ''))},
             'action_agent', {_sql_str(scenario.get('version', 'v1.0'))})
    """)


def _write_action_execution(client_id: str, scenario: dict[str, Any], signal: dict[str, Any], today: str,
                            ae_tbl: str = "") -> None:
    action_id = scenario.get("action_id")
    if not action_id:
        return
    risk_id = f"{client_id}_{scenario['risk_type']}"
    exec_id = f"{client_id}_{action_id}_{today}"
    tbl = ae_tbl or _cs_table("action_execution")
    bq_write(f"DELETE FROM {tbl} WHERE exec_id = '{exec_id}'")
    bq_write(f"""
        INSERT INTO {tbl}
            (exec_id, client_id, action_id, risk_id, status,
             proposed_date, justification, source)
        VALUES
            ('{exec_id}', '{client_id}', '{action_id}', '{risk_id}',
             'PROPOSED', '{today}',
             {_sql_str(signal.get('evidence', ''))}, 'action_agent')
    """)


def _write_client_state(client_id: str, today: str,
                        risk_tbl: str = "", ae_tbl: str = "", cs_tbl: str = "") -> None:
    """Read all OPEN risks for client, compute score + tier, INSERT into client_state."""
    risk_tbl = risk_tbl or _cs_table("risk")
    ae_tbl   = ae_tbl   or _cs_table("action_execution")

    risk_rows = execute_bq_query(
        f"SELECT type AS risk_type FROM {risk_tbl} "
        f"WHERE client_id = '{client_id}' AND status = 'OPEN'"
    )
    open_risks = [r["risk_type"] for r in risk_rows if "error" not in r]
    pscore = sum(_WEIGHTS.get(rt, 0) for rt in open_risks)
    tier = _derive_tier(pscore)

    action_rows = execute_bq_query(
        f"SELECT DISTINCT action_id FROM {ae_tbl} "
        f"WHERE client_id = '{client_id}' AND status = 'PROPOSED'"
    )
    next_best_actions = [r["action_id"] for r in action_rows if r.get("action_id") and "error" not in r]

    state_id = f"{client_id}_{today}"
    cs_tbl = cs_tbl or _cs_table("client_state")
    # Delete any stale/duplicate rows for this client+date before upserting
    bq_write(f"DELETE FROM {cs_tbl} WHERE client_id = '{client_id}' AND date = '{today}'")
    bq_write(f"""
        INSERT INTO {cs_tbl}
            (state_id, client_id, date, tier, priority_score,
             open_risks, next_best_actions, as_of)
        VALUES
            ('{state_id}', '{client_id}', '{today}', '{tier}', {pscore},
             {_sql_json(open_risks)}, {_sql_json(next_best_actions)},
             '{datetime.now(timezone.utc).isoformat()}')
    """)


def _run_pre_compute(scenario: dict[str, Any], today: str) -> None:
    """Run pre_compute_query steps. Supports multi-step SQL separated by ';;;'."""
    if scenario.get("pre_compute_type") == "market_simulation":
        from client_monitor.agents.market_event_agent import market_simulation_handler
        market_simulation_handler(today)
        return

    query = scenario.get("pre_compute_query")
    if not query:
        return

    for step in [s.strip() for s in query.split(";;;") if s.strip()]:
        bq_write(step.replace("'$today'", f"'{today}'").replace("$today", f"'{today}'"))


def _sql_str(val: Any) -> str:
    """Render a Python value as a SQL string literal or NULL."""
    if val is None:
        return "NULL"
    return "'" + str(val).replace("'", "\\'") + "'"


def _sql_float(val: Any) -> str:
    """Render a Python value as a SQL FLOAT64 literal or NULL."""
    if val is None:
        return "NULL"
    try:
        return str(float(val))
    except (TypeError, ValueError):
        return "NULL"


def _sql_json(val: list) -> str:
    """Render a Python list as a SQL JSON string literal."""
    return "'" + json.dumps(val).replace("'", "\\'") + "'"


# ── Main entry point ─────────────────────────────────────────────────────────

def run_action_agent(today: str, skip_market: bool = False) -> dict[str, Any]:
    """Run the full ActionAgent loop for the given date.

    skip_market — when True, skip scenarios with execution_order >= 100 (market scenarios).
    Also skipped when SKIP_MARKET_EVENTS=true in .env.
    Returns a summary dict with counts for logging/response.
    """
    from client_monitor.config import SKIP_MARKET_EVENTS
    skip_market = skip_market or SKIP_MARKET_EVENTS()
    # Pre-warm CS context for all tables used in this agent
    lookup_context([
        "evaluation_scenario", "risk", "action_execution", "client_state", "client",
    ])

    # Resolve all table refs once — avoids repeated Dataplex calls per client/scenario
    es_tbl     = _cs_table("evaluation_scenario")
    risk_tbl   = _cs_table("risk")
    ae_tbl     = _cs_table("action_execution")
    cs_tbl     = _cs_table("client_state")
    client_tbl = _cs_table("client")

    skip_clause = "AND execution_order < 100" if skip_market else ""

    scenarios = execute_bq_query(f"""
        SELECT
            scenario_id, risk_type, action_id,
            pre_compute_query, pre_compute_type,
            detection_query, signal_query, version
        FROM {es_tbl}
        WHERE active = TRUE {skip_clause}
        ORDER BY execution_order ASC
    """)

    if not scenarios or (len(scenarios) == 1 and "error" in scenarios[0]):
        logger.warning("No active evaluation_scenario rows found — run /monitor/seed first")
        return {"risks_written": 0, "clients_touched": 0}

    # Reset all OPEN risks before re-evaluating — prevents stale risks persisting
    bq_write(f"UPDATE {risk_tbl} SET status = 'MITIGATED' WHERE status = 'OPEN'")

    fired_clients: set[str] = set()
    risks_written = 0

    for scenario in scenarios:
        if "error" in scenario:
            continue
        sid = scenario["scenario_id"]

        # Pre-compute step
        if scenario.get("pre_compute_query") or scenario.get("pre_compute_type") == "market_simulation":
            logger.info("ActionAgent: pre_compute for %s", sid)
            try:
                _run_pre_compute(scenario, today)
            except Exception as e:
                logger.error("pre_compute failed for %s: %s", sid, e, exc_info=True)
                continue

        # Detection — which clients fire this scenario
        try:
            fired = execute_bq_query(
                scenario["detection_query"]
                .replace("'$today'", f"'{today}'")
                .replace("$today", f"'{today}'")
            )
        except Exception as e:
            logger.error("detection_query failed for %s: %s", sid, e, exc_info=True)
            continue

        fired = [r for r in fired if "error" not in r]
        logger.info("ActionAgent: %s fired for %d client(s)", sid, len(fired))

        for row in fired:
            client_id = row["client_id"]
            fired_clients.add(client_id)

            # Signal details
            try:
                signal_rows = execute_bq_query(
                    scenario["signal_query"]
                    .replace("'$client_id'", f"'{client_id}'")
                    .replace("$client_id", f"'{client_id}'")
                    .replace("'$today'", f"'{today}'")
                    .replace("$today", f"'{today}'")
                )
                signal = signal_rows[0] if signal_rows and "error" not in signal_rows[0] else {}
            except Exception as e:
                logger.error("signal_query failed for %s / %s: %s", sid, client_id, e, exc_info=True)
                signal = {}

            # Write Risk
            try:
                _write_risk(client_id, scenario, signal, today, risk_tbl)
                risks_written += 1
            except Exception as e:
                logger.error("_write_risk failed for %s / %s: %s", sid, client_id, e, exc_info=True)

            # Write ActionExecution
            try:
                _write_action_execution(client_id, scenario, signal, today, ae_tbl)
            except Exception as e:
                logger.error("_write_action_execution failed for %s / %s: %s", sid, client_id, e, exc_info=True)

    # Write ClientState for all fired clients
    for client_id in fired_clients:
        try:
            _write_client_state(client_id, today, risk_tbl, ae_tbl, cs_tbl)
        except Exception as e:
            logger.error("_write_client_state failed for %s: %s", client_id, e, exc_info=True)

    # Write NIL ClientState for clients with no open risks — batch all in 2 BQ jobs
    all_clients = execute_bq_query(f"SELECT client_id FROM {client_tbl}")
    nil_clients = [
        row["client_id"] for row in all_clients
        if "error" not in row and row["client_id"] not in fired_clients
    ]
    if nil_clients:
        as_of = datetime.now(timezone.utc).isoformat()
        nil_ids_sql = ", ".join(f"'{c}'" for c in nil_clients)
        bq_write(f"DELETE FROM {cs_tbl} WHERE client_id IN ({nil_ids_sql}) AND date = '{today}'")
        nil_values = ",\n".join(
            f"('{c}_{today}', '{c}', '{today}', 'NIL', 0, '[]', '[]', '{as_of}')"
            for c in nil_clients
        )
        bq_write(f"""
            INSERT INTO {cs_tbl}
                (state_id, client_id, date, tier, priority_score,
                 open_risks, next_best_actions, as_of)
            VALUES {nil_values}
        """)

    logger.info(
        "ActionAgent complete: %d risks written, %d clients touched",
        risks_written, len(fired_clients),
    )
    return {
        "risks_written": risks_written,
        "clients_touched": len(fired_clients),
    }
