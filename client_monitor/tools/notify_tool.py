"""notify_tool.py — replaces Neo4j Cypher queries with Context Set-discovered BQ SQL.

All table references resolved via the Dataplex Context Set (cs_tool._cs_table).
Reads use execute_bq_query; writes (action_execution, risk) use bq_tool.bq_write.
"""

import json
import logging
from typing import Any

from client_monitor.tools.cs_tool import _cs_table, execute_bq_query, lookup_context

logger = logging.getLogger(__name__)

_TIER_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "NIL": 4}


def get_priority_board(today: str, weights: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """Query today's client_state + previous state + open action tickets via Context Set.

    Returns ranked client list — same shape as the original Neo4j version.
    """
    # Pre-warm CS context for all tables used in this function
    lookup_context([
        "client_state", "client", "account", "holding",
        "action_execution", "risk",
    ])

    cs_tbl      = _cs_table("client_state")
    c_tbl       = _cs_table("client")
    a_tbl       = _cs_table("account")
    h_tbl       = _cs_table("holding")
    ae_tbl      = _cs_table("action_execution")
    risk_tbl    = _cs_table("risk")

    # ── Current state (today) ────────────────────────────────────────────────
    current_rows = execute_bq_query(f"""
        WITH ranked AS (
            SELECT
                cs.*,
                ROW_NUMBER() OVER (PARTITION BY cs.client_id ORDER BY cs.priority_score DESC) AS rn
            FROM {cs_tbl} cs
            WHERE cs.date = '{today}'
        ),
        portfolio AS (
            SELECT
                a.client_id,
                SUM(h.market_value) AS total_mv,
                SUM(h.cost_basis)   AS total_cb
            FROM {h_tbl} h
            JOIN {a_tbl} a ON h.account_id = a.account_id
            GROUP BY a.client_id
        )
        SELECT
            c.client_id, c.name,
            c.net_worth, c.credit_score,
            c.stated_risk_tolerance, c.segment,
            c.lifecycle_stage, c.dob, c.profession,
            CASE WHEN p.total_cb > 0
                 THEN ROUND((p.total_mv - p.total_cb) / p.total_cb * 10000) / 100.0
                 ELSE NULL END AS portfolio_return,
            r.tier, r.priority_score,
            r.open_risks, r.next_best_actions
        FROM ranked r
        JOIN {c_tbl} c ON r.client_id = c.client_id
        LEFT JOIN portfolio p ON p.client_id = c.client_id
        WHERE r.rn = 1
        ORDER BY r.priority_score DESC
    """)

    # ── Previous state (most recent before today) ────────────────────────────
    prev_rows = execute_bq_query(f"""
        WITH ranked AS (
            SELECT
                client_id, tier, priority_score, open_risks, next_best_actions,
                ROW_NUMBER() OVER (PARTITION BY client_id ORDER BY date DESC) AS rn
            FROM {cs_tbl}
            WHERE date < '{today}'
        )
        SELECT client_id, tier, priority_score, open_risks, next_best_actions
        FROM ranked
        WHERE rn = 1
    """)

    prev_map = {r["client_id"]: r for r in prev_rows if "error" not in r}

    # ── Open action tickets (PROPOSED with open risk evidence) ───────────────
    ticket_rows = execute_bq_query(f"""
        SELECT
            ae.client_id,
            ae.exec_id,
            COALESCE(ae.action_id, ae.exec_id) AS action,
            ae.status,
            ae.justification
        FROM {ae_tbl} ae
        JOIN {risk_tbl} rv ON ae.risk_id = rv.risk_id
        WHERE ae.status = 'PROPOSED'
          AND rv.status = 'OPEN'
    """)

    tickets_map: dict[str, list[dict]] = {}
    for t in ticket_rows:
        if "error" in t:
            continue
        cid = t["client_id"]
        tickets_map.setdefault(cid, []).append({
            "exec_id":       t["exec_id"],
            "action":        t["action"],
            "status":        t["status"],
            "justification": t.get("justification") or "",
        })

    # ── Assemble result ──────────────────────────────────────────────────────
    result = []
    for row in current_rows:
        if "error" in row or not row.get("name"):
            continue
        cid = row["client_id"]
        p = prev_map.get(cid)
        tier = row.get("tier") or "NIL"
        score = row.get("priority_score") or 0
        prev_tier = p["tier"] if p else "NIL"

        open_risks = row.get("open_risks") or []
        next_actions = row.get("next_best_actions") or []
        if isinstance(open_risks, str):
            try:
                open_risks = json.loads(open_risks)
            except Exception:
                open_risks = []
        if isinstance(next_actions, str):
            try:
                next_actions = json.loads(next_actions)
            except Exception:
                next_actions = []

        result.append({
            "client_id": cid,
            "name": row["name"],
            "net_worth": row.get("net_worth"),
            "credit_score": row.get("credit_score"),
            "stated_risk_tolerance": row.get("stated_risk_tolerance"),
            "segment": row.get("segment"),
            "lifecycle_stage": row.get("lifecycle_stage"),
            "dob": str(row["dob"]) if row.get("dob") else None,
            "profession": row.get("profession"),
            "portfolio_return": row.get("portfolio_return"),
            "current_state": {
                "tier": tier,
                "priority_score": score,
                "open_risks": open_risks,
                "next_best_actions": next_actions,
            },
            "previous_state": {
                "tier": p["tier"],
                "priority_score": p.get("priority_score") or 0,
                "open_risks": p.get("open_risks") or [],
                "next_best_actions": p.get("next_best_actions") or [],
            } if p else None,
            "tier_change": f"{prev_tier} → {tier}",
            "tickets": tickets_map.get(cid, []),
        })

    result.sort(key=lambda r: (
        _TIER_RANK.get(r["current_state"]["tier"], 4),
        -r["current_state"]["priority_score"],
        r["name"],
    ))
    return result
