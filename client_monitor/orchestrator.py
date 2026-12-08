"""orchestrator.py — GCP 1-to-1 equivalent of AWS orchestrator.py.

AWS                              GCP
─────────────────────────────────────────────────────
reset_dynamodb()             →  reset_firestore()
run_data_agent()             →  run_data_agent() (same call)
inject_demo_data() → DDB     →  inject_demo_data() → Firestore
_build_graph_data() → Neo4j  →  _build_graph_data() → BQ JOINs
run_monitor()                →  run_monitor() (same shape)
Gemini briefing (httpx)      →  unchanged
"""
import asyncio
import json
import logging
import re
from typing import Any

from client_monitor.config import GEMINI_MODEL_ID
from client_monitor.agents.action_agent import run_action_agent
from client_monitor.agents.data_agent import run_data_agent
from client_monitor.tools.bq_tool import bq_write, get_firestore
from client_monitor.tools.cs_tool import _cs_table, execute_bq_query
from client_monitor.tools.notify_tool import get_priority_board
from client_monitor.models import (
    MonitorResponse, PriorityClient, ClientProfile,
    StateSnapshot, TicketInfo, ResetResponse,
    GraphData, GraphNode, GraphEdge,
)

logger = logging.getLogger(__name__)

RUN_DATE  = "2026-07-17"
DEMO_DATE = "2026-07-18"

# Firestore wm_* collections — same names as DynamoDB tables
_WM_COLLECTIONS = ["wm_crm", "wm_custodian", "wm_kyc", "wm_planning"]

# BQ operational tables to truncate on reset (computed/derived tables only)
_RESET_BQ_TABLES = [
    "risk", "action_execution", "client_state",
    "market_event", "market_impact", "simulation_result", "goal_impact_assessment",
    "behavioural_profile",
]


# ── Firestore reset ───────────────────────────────────────────────────────────

def reset_firestore() -> int:
    """Delete all documents from wm_* Firestore collections.

    Returns total documents deleted.
    Equivalent of reset_dynamodb() in AWS version.
    """
    fs = get_firestore()
    total = 0
    for col_name in _WM_COLLECTIONS:
        col = fs.collection(col_name)
        docs = list(col.stream())
        batch = fs.batch()
        count = 0
        for doc in docs:
            batch.delete(doc.reference)
            count += 1
            if count % 499 == 0:
                batch.commit()
                batch = fs.batch()
        batch.commit()
        total += count
        logger.info("reset_firestore: deleted %d docs from %s", count, col_name)
    return total


def _truncate_bq_tables() -> None:
    """Truncate all computed BQ tables before a full reset."""
    for tbl_name in _RESET_BQ_TABLES:
        try:
            tbl = _cs_table(tbl_name)
            bq_write(f"DELETE FROM {tbl} WHERE TRUE")
        except Exception as e:
            logger.warning("truncate failed for %s: %s", tbl_name, e)


# ── Full reset ────────────────────────────────────────────────────────────────

async def run_reset() -> ResetResponse:
    """Full reset: truncate BQ computed tables + wipe Firestore + reseed + sync.

    Equivalent of run_reset() in AWS version.
    """
    # 1. Truncate computed BQ tables
    await asyncio.to_thread(_truncate_bq_tables)

    # 2. Wipe Firestore wm_* collections
    deleted = await asyncio.to_thread(reset_firestore)

    # 3. Reseed scenarios + sync map
    from client_monitor.seed.seed_scenarios import seed_scenarios
    from client_monitor.seed.seed_sync_map import seed_sync_map
    await asyncio.to_thread(seed_scenarios)
    await asyncio.to_thread(seed_sync_map)

    # 4. Force-sync Firestore → BQ
    summary = await asyncio.to_thread(run_data_agent, True)
    synced = sum(v for v in summary.values() if v > 0)

    # 5. Run enrichment
    from client_monitor.seed.seed_enrichment import run_enrichment
    await asyncio.to_thread(run_enrichment)

    return ResetResponse(status="ready", nodes_deleted=deleted, nodes_synced=synced)


# ── Demo data injection ───────────────────────────────────────────────────────

def inject_demo_data() -> None:
    """Inject Marcus Thompson demo interaction + QQQ holding into Firestore.

    Equivalent of inject_demo_data() in AWS version.
    Writes to wm_crm and wm_custodian Firestore collections.
    Safe to call multiple times — set() is idempotent on same doc id.
    """
    fs = get_firestore()
    date_str   = "2026-07-16"
    updated_at = "2026-07-16T15:41:00Z"
    client_id  = "15623828"  # Marcus Thompson

    crm  = fs.collection("wm_crm")
    cust = fs.collection("wm_custodian")

    crm.document("INT_MARCUS_DEMO").set({
        "pk": "INTERACTION", "sk": "INT_MARCUS_DEMO",
        "client_id": client_id, "date": date_str,
        "channel": "phone", "sentiment": "excited",
        "topic": "wants_tech_exposure",
        "summary": "Client called excited about tech rally, insisted on buying QQQ despite low-risk profile.",
        "note_id": "NOTE_INT_MARCUS_DEMO", "updated_at": updated_at,
    })
    crm.document("DEC_MARCUS_DEMO").set({
        "pk": "DECISION", "sk": "DEC_MARCUS_DEMO",
        "client_id": client_id, "interaction_id": "INT_MARCUS_DEMO",
        "date": date_str, "type": "buy",
        "initiated_by": "client",
        "description": "Purchased $55,000 QQQ per client instruction despite low-risk IPS.",
        "updated_at": updated_at,
    })
    cust.document("QQQ").set({
        "pk": "INSTRUMENT", "sk": "QQQ",
        "name": "Invesco QQQ Trust", "asset_class": "Equity",
        "updated_at": updated_at,
    })
    cust.document("H_MARC_DEMO").set({
        "pk": "HOLDING", "sk": "H_MARC_DEMO",
        "account_id": "ACC_MARC_1", "instrument_id": "QQQ",
        "market_value": 55000.0,
        "cost_basis":   55000.0,
        "weight_pct":   58.6,
        "target_pct":   0.0,
        "updated_at":   updated_at,
    })


# ── KYC expiry inject ─────────────────────────────────────────────────────────

def inject_kyc_expired(client_id: str) -> None:
    """Set last_verified_date to >365 days ago to trigger kyc_expired risk."""
    fs = get_firestore()
    docs = list(
        fs.collection("wm_kyc").where("pk", "==", "KYC").where("sk", "==", client_id).stream()
    )
    if docs:
        docs[0].reference.update({"last_verified_date": "2025-07-17"})
    else:
        fs.collection("wm_kyc").document(client_id).set({
            "pk": "KYC", "sk": client_id,
            "last_verified_date": "2025-07-17",
        })


# ── Constants ─────────────────────────────────────────────────────────────────

NODE_DEFAULTS: dict = {
    "Client":       {"name": "NIL", "segment": "NIL", "net_worth": "NIL",
                     "lifecycle_stage": "NIL", "kyc_status": "NIL",
                     "stated_risk_tolerance": "NIL", "credit_score": "NIL",
                     "cash_balance": "NIL", "country": "NIL",
                     "onboarded_date": "NIL", "sync_status": "NIL"},
    "Account":      {"account_id": "NIL", "type": "NIL", "balance": "NIL"},
    "Holding":      {"holding_id": "NIL", "market_value": "NIL", "cost_basis": "NIL",
                     "weight_pct": "NIL", "target_pct": "NIL",
                     "actual_weight": "NIL", "unrealized_pnl": "NIL",
                     "weight_drift": "NIL"},
    "Instrument":   {"instrument_id": "NIL", "name": "NIL", "asset_class": "NIL"},
    "Interaction":  {"interaction_id": "NIL", "date": "NIL", "channel": "NIL",
                     "sentiment": "NIL", "topic": "NIL", "summary": "NIL"},
    "Decision":     {"decision_id": "NIL", "date": "NIL", "type": "NIL",
                     "initiated_by": "NIL", "description": "NIL"},
    "InvestmentObjective": {"goal_id": "NIL", "type": "NIL", "target_amount": "NIL",
                            "target_date": "NIL", "priority": "NIL"},
    "LifeEvent":    {"event_id": "NIL", "type": "NIL", "date": "NIL",
                     "amplification_weight": "NIL", "confidence": "NIL"},
    "LifeContext":  {"context_id": "NIL", "type": "NIL",
                     "amplification_weight": "NIL", "active": "NIL"},
    "InvestmentPolicyStatement": {"ips_id": "NIL", "effective_date": "NIL",
                                  "rebalance_threshold_pct": "NIL",
                                  "equity_target": "NIL", "bond_target": "NIL",
                                  "cash_target": "NIL"},
    "Household":    {"household_id": "NIL", "name": "NIL"},
    "BehaviouralProfile": {"n_interactions": "NIL", "mean_heat": "NIL",
                           "std_heat": "NIL", "last_computed": "NIL"},
    "Risk":         {"risk_id": "NIL", "type": "NIL", "status": "NIL",
                     "signal_value": "NIL", "signal_detail": "NIL",
                     "evidence": "NIL", "detected_on": "NIL"},
    "ClientState":  {"tier": "NIL", "priority_score": "NIL",
                     "open_risks": "NIL", "next_best_actions": "NIL"},
    "NBA":          {"tier": "NIL", "priority_score": "NIL",
                     "open_risks": "NIL", "next_best_actions": "NIL",
                     "ACT_CALL_TODAY": False, "ACT_REBALANCE": False,
                     "ACT_GOAL_REPLAN": False, "ACT_KYC_COMPLETE": False,
                     "ACT_SCHEDULE_CHECKIN": False, "ACT_CREDIT_REVIEW": False,
                     "ACT_DEPLOY_CASH": False, "ACT_REASSURANCE_CALL": False,
                     "ACT_MARKET_REVIEW": False},
    "ActionExecution": {"exec_id": "NIL", "action_id": "NIL",
                        "status": "NIL", "justification": "NIL"},
    "MarketEvent":  {"event_id": "NIL", "title": "NIL", "date": "NIL",
                     "severity": "NIL", "state": "NIL", "affected_sectors": "NIL"},
    "MarketImpact": {"impact_id": "NIL", "event_id": "NIL", "sector_name": "NIL",
                     "direction": "NIL", "magnitude_pct": "NIL"},
    "SimulationResult": {"sim_id": "NIL", "event_id": "NIL",
                         "p5_impact_pct": "NIL", "p50_impact_pct": "NIL",
                         "p95_impact_pct": "NIL", "max_sector_name": "NIL"},
    "GoalImpactAssessment": {"goal_id": "NIL", "event_id": "NIL",
                             "gap_pct": "NIL", "at_risk": "NIL",
                             "post_event_net_worth_p50": "NIL"},
    "PeerGroup":    {"count": "NIL", "segment": "NIL",
                     "lifecycle_stage": "NIL", "peers": "NIL"},
}

_RISK_SOURCE_MAP: dict[str, str] = {
    "behavioural_anomaly":       "BehaviouralProfile",
    "ips_breach":                "InvestmentPolicyStatement",
    "severe_cash_drag":          "Client",
    "cash_drag":                 "Client",
    "kyc_expired":               "Client",
    "interaction_silence":       "Interaction",
    "sentiment_trend_negative":  "Interaction",
    "critical_credit_score":     "Client",
    "low_credit_score":          "Client",
    "goal_proximity_near_term":  "InvestmentObjective",
    "goal_proximity_target_gap": "InvestmentObjective",
    "market_exposure_risk":      "Holding",
    "goal_at_risk":              "InvestmentObjective",
    "concentration_risk":        "Holding",
}

DEMO_NODE_IDS = {"H_MARC_DEMO", "INT_MARCUS_DEMO", "DEC_MARCUS_DEMO"}

ACTION_CATALOG = [
    ("ACT_CALL_TODAY",       "Call client today"),
    ("ACT_REBALANCE",        "Rebalance to IPS"),
    ("ACT_GOAL_REPLAN",      "Re-run goal plan"),
    ("ACT_KYC_REVERIFY",     "Re-verify KYC"),
    ("ACT_SCHEDULE_CHECKIN", "Schedule check-in"),
    ("ACT_CREDIT_REVIEW",    "Schedule credit review"),
    ("ACT_DEPLOY_CASH",      "Deploy excess cash"),
    ("ACT_REASSURANCE_CALL", "Schedule reassurance call"),
    ("ACT_MARKET_REVIEW",    "Review market exposure"),
]


def _safe(v: Any) -> Any:
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [_safe(i) for i in v]
    return v


def _parse_json_list(val: Any) -> list:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return []
    return []


# ── _build_graph_data ────────────────────────────────────────────────────────────

def _build_graph_data(client_id: str, is_demo: bool = False) -> GraphData:
    """Build GraphData for a client using BQ JOINs.

    Replaces Neo4j subgraph traversal with BQ SQL queries.
    Output shape (GraphNode/GraphEdge) is identical to the AWS version.
    """
    cid = client_id
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []

    c_tbl   = _cs_table("client")
    a_tbl   = _cs_table("account")
    h_tbl   = _cs_table("holding")
    i_tbl   = _cs_table("instrument")
    int_tbl = _cs_table("interaction")
    dec_tbl = _cs_table("decision")
    io_tbl  = _cs_table("investment_objective")
    ips_tbl = _cs_table("investment_policy_statement")
    le_tbl  = _cs_table("life_event")
    lc_tbl  = _cs_table("life_context")
    hh_tbl  = _cs_table("household")
    bp_tbl  = _cs_table("behavioural_profile")
    me_tbl  = _cs_table("market_event")
    mi_tbl  = _cs_table("market_impact")
    sr_tbl  = _cs_table("simulation_result")
    gia_tbl = _cs_table("goal_impact_assessment")
    risk_tbl = _cs_table("risk")
    ae_tbl   = _cs_table("action_execution")
    cs_tbl   = _cs_table("client_state")

    def _node(row: dict, ntype: str, label_key: str, node_id: str,
               is_new: bool = False) -> GraphNode:
        defaults = NODE_DEFAULTS.get(ntype, {})
        attrs = {**defaults, **{k: _safe(v) for k, v in row.items()}}
        label = str(row.get(label_key) or row.get("name") or node_id)
        return GraphNode(id=node_id, node_type=ntype, label=label,
                         attrs=attrs, is_new=is_new)

    # ── Client ────────────────────────────────────────────────────────────────
    c_rows = execute_bq_query(f"SELECT * FROM {c_tbl} WHERE client_id = '{cid}' LIMIT 1")
    client_row = c_rows[0] if c_rows and "error" not in c_rows[0] else {}
    client_node_id = f"client_{cid}"
    client_gnode = _node(client_row, "Client", "name", client_node_id)
    nodes.append(client_gnode)

    # ── Accounts ──────────────────────────────────────────────────────────────
    acc_rows = execute_bq_query(
        f"SELECT * FROM {a_tbl} WHERE client_id = '{cid}'"
    )
    acc_ids = []
    for r in acc_rows:
        if "error" in r:
            continue
        nid = f"acc_{r['account_id']}"
        acc_ids.append(r["account_id"])
        nodes.append(_node(r, "Account", "account_id", nid))
        edges.append(GraphEdge(id=f"e_c_a_{r['account_id']}",
                               source=client_node_id, target=nid,
                               rel_type="HAS_ACCOUNT"))

    # ── Holdings + Instruments ────────────────────────────────────────────────
    if acc_ids:
        acc_list = ", ".join(f"'{a}'" for a in acc_ids)
        h_rows = execute_bq_query(
            f"SELECT h.*, i.name AS inst_name, i.asset_class "
            f"FROM {h_tbl} h "
            f"JOIN {i_tbl} i ON h.instrument_id = i.instrument_id "
            f"WHERE h.account_id IN ({acc_list})"
        )
        seen_inst: set[str] = set()
        for r in h_rows:
            if "error" in r:
                continue
            hid  = f"h_{r['holding_id']}"
            iid  = f"inst_{r['instrument_id']}"
            anid = f"acc_{r['account_id']}"
            is_new = is_demo and r.get("holding_id") in DEMO_NODE_IDS
            nodes.append(_node(r, "Holding", "holding_id", hid, is_new))
            edges.append(GraphEdge(id=f"e_a_h_{r['holding_id']}",
                                   source=anid, target=hid,
                                   rel_type="HAS_HOLDING", is_new=is_new))
            if r["instrument_id"] not in seen_inst:
                seen_inst.add(r["instrument_id"])
                inst_row = {"instrument_id": r["instrument_id"],
                            "name": r.get("inst_name", ""),
                            "asset_class": r.get("asset_class", "")}
                nodes.append(_node(inst_row, "Instrument", "name", iid))
            edges.append(GraphEdge(id=f"e_h_i_{r['holding_id']}",
                                   source=hid, target=iid,
                                   rel_type="OF_INSTRUMENT"))

    # ── Interactions + Decisions ──────────────────────────────────────────────
    int_rows = execute_bq_query(
        f"SELECT * FROM {int_tbl} WHERE client_id = '{cid}' ORDER BY date DESC"
    )
    int_rows = [r for r in int_rows if "error" not in r]
    # Keep 3 most recent; collapse rest
    kept = int_rows[:3]
    hidden = int_rows[3:]
    for r in kept:
        iid = f"int_{r['interaction_id']}"
        is_new = is_demo and r.get("interaction_id") in DEMO_NODE_IDS
        nodes.append(_node(r, "Interaction", "interaction_id", iid, is_new))
        edges.append(GraphEdge(id=f"e_c_int_{r['interaction_id']}",
                               source=client_node_id, target=iid,
                               rel_type="HAD_INTERACTION", is_new=is_new))
    if hidden:
        summary_node = GraphNode(
            id="SUMMARY_interactions", node_type="Interaction",
            label=f"+ {len(hidden)} earlier interactions",
            attrs={"count": len(hidden),
                   "date_range": f"{hidden[-1].get('date','')} → {hidden[0].get('date','')}",
                   "_note": "Collapsed for display"},
            is_new=False,
        )
        nodes.append(summary_node)
        edges.append(GraphEdge(id="e_c_summary_int", source=client_node_id,
                               target="SUMMARY_interactions",
                               rel_type="HAD_INTERACTION"))

    kept_int_ids = {r["interaction_id"] for r in kept}
    dec_rows = execute_bq_query(
        f"SELECT * FROM {dec_tbl} WHERE client_id = '{cid}'"
    )
    for r in dec_rows:
        if "error" in r or r.get("interaction_id") not in kept_int_ids:
            continue
        did = f"dec_{r['decision_id']}"
        is_new = is_demo and r.get("decision_id") in DEMO_NODE_IDS
        nodes.append(_node(r, "Decision", "decision_id", did, is_new))
        edges.append(GraphEdge(id=f"e_int_dec_{r['decision_id']}",
                               source=f"int_{r['interaction_id']}", target=did,
                               rel_type="MADE_DURING", is_new=is_new))

    # ── Goals ─────────────────────────────────────────────────────────────────
    goal_rows = execute_bq_query(
        f"SELECT * FROM {io_tbl} WHERE client_id = '{cid}'"
    )
    for r in goal_rows:
        if "error" in r:
            continue
        gid = f"goal_{r['goal_id']}"
        nodes.append(_node(r, "InvestmentObjective", "goal_id", gid))
        edges.append(GraphEdge(id=f"e_c_goal_{r['goal_id']}",
                               source=client_node_id, target=gid,
                               rel_type="HAS_OBJECTIVE"))

    # ── IPS ───────────────────────────────────────────────────────────────────
    ips_rows = execute_bq_query(
        f"SELECT * FROM {ips_tbl} WHERE client_id = '{cid}' LIMIT 1"
    )
    for r in ips_rows:
        if "error" in r:
            continue
        iid = f"ips_{r['ips_id']}"
        nodes.append(_node(r, "InvestmentPolicyStatement", "ips_id", iid))
        edges.append(GraphEdge(id=f"e_c_ips_{r['ips_id']}",
                               source=client_node_id, target=iid,
                               rel_type="HAS_IPS"))

    # ── LifeEvents ────────────────────────────────────────────────────────────
    le_rows = execute_bq_query(
        f"SELECT * FROM {le_tbl} WHERE client_id = '{cid}'"
    )
    for r in le_rows:
        if "error" in r:
            continue
        lid = f"le_{r['event_id']}"
        nodes.append(_node(r, "LifeEvent", "event_id", lid))
        edges.append(GraphEdge(id=f"e_c_le_{r['event_id']}",
                               source=client_node_id, target=lid,
                               rel_type="EXPERIENCED"))

    # ── LifeContexts ──────────────────────────────────────────────────────────
    lc_rows = execute_bq_query(
        f"SELECT * FROM {lc_tbl} WHERE client_id = '{cid}'"
    )
    for r in lc_rows:
        if "error" in r:
            continue
        lid = f"lc_{r['context_id']}"
        nodes.append(_node(r, "LifeContext", "context_id", lid))
        edges.append(GraphEdge(id=f"e_c_lc_{r['context_id']}",
                               source=client_node_id, target=lid,
                               rel_type="HAS_CONTEXT"))

    # ── Household ─────────────────────────────────────────────────────────────
    if client_row.get("household_id"):
        hh_id = client_row["household_id"]
        hh_rows = execute_bq_query(
            f"SELECT * FROM {hh_tbl} WHERE household_id = '{hh_id}' LIMIT 1"
        )
        for r in hh_rows:
            if "error" in r:
                continue
            hhid = f"hh_{hh_id}"
            nodes.append(_node(r, "Household", "name", hhid))
            edges.append(GraphEdge(id=f"e_c_hh_{hh_id}",
                                   source=client_node_id, target=hhid,
                                   rel_type="MEMBER_OF"))

    # ── BehaviouralProfile ────────────────────────────────────────────────────
    bp_rows = execute_bq_query(
        f"SELECT * FROM {bp_tbl} WHERE client_id = '{cid}' LIMIT 1"
    )
    for r in bp_rows:
        if "error" in r:
            continue
        bpid = f"bp_{cid}"
        nodes.append(_node(r, "BehaviouralProfile", "profile_id", bpid))
        edges.append(GraphEdge(id=f"e_c_bp_{cid}",
                               source=client_node_id, target=bpid,
                               rel_type="HAS_PROFILE"))

    # ── MarketEvent / SimulationResult / GoalImpactAssessment / MarketImpact ──
    sr_rows = execute_bq_query(
        f"SELECT * FROM {sr_tbl} WHERE client_id = '{cid}'"
    )
    seen_events: set[str] = set()
    for r in sr_rows:
        if "error" in r:
            continue
        srid = f"sr_{r['sim_id']}"
        eid  = r["event_id"]
        nodes.append(_node(r, "SimulationResult", "sim_id", srid))
        edges.append(GraphEdge(id=f"e_c_sr_{r['sim_id']}",
                               source=client_node_id, target=srid,
                               rel_type="HAS_SIMULATION"))
        if eid not in seen_events:
            seen_events.add(eid)
            me_rows = execute_bq_query(
                f"SELECT * FROM {me_tbl} WHERE event_id = '{eid}' AND state = 'ACTIVE' LIMIT 1"
            )
            for mr in me_rows:
                if "error" in mr:
                    continue
                meid = f"me_{eid}"
                nodes.append(_node(mr, "MarketEvent", "event_id", meid))
                edges.append(GraphEdge(id=f"e_me_sr_{r['sim_id']}",
                                       source=meid, target=srid,
                                       rel_type="HAS_SIMULATION"))
                mi_rows = execute_bq_query(
                    f"SELECT * FROM {mi_tbl} WHERE event_id = '{eid}'"
                )
                for mir in mi_rows:
                    if "error" in mir:
                        continue
                    miid = f"mi_{mir['impact_id']}"
                    nodes.append(_node(mir, "MarketImpact", "impact_id", miid))
                    edges.append(GraphEdge(id=f"e_me_mi_{mir['impact_id']}",
                                           source=meid, target=miid,
                                           rel_type="HAS_IMPACT"))
        gia_rows = execute_bq_query(
            f"SELECT * FROM {gia_tbl} "
            f"WHERE client_id = '{cid}' AND event_id = '{eid}'"
        )
        for gr in gia_rows:
            if "error" in gr:
                continue
            giaid = f"gia_{gr['gia_id']}"
            nodes.append(_node(gr, "GoalImpactAssessment", "gia_id", giaid))
            edges.append(GraphEdge(id=f"e_c_gia_{gr['gia_id']}",
                                   source=client_node_id, target=giaid,
                                   rel_type="HAS_GOAL_IMPACT"))

    # ── Peer summary ──────────────────────────────────────────────────────────
    if client_row.get("segment") and client_row.get("lifecycle_stage"):
        seg = client_row["segment"].replace("'", "\\'")
        lcs = client_row["lifecycle_stage"].replace("'", "\\'")
        peer_rows = execute_bq_query(
            f"SELECT client_id, name FROM {c_tbl} "
            f"WHERE segment = '{seg}' AND lifecycle_stage = '{lcs}' "
            f"AND client_id != '{cid}'"
        )
        peer_rows = [r for r in peer_rows if "error" not in r]
        if peer_rows:
            peer_names = [r["name"] for r in peer_rows]
            nodes.append(GraphNode(
                id="PEER_summary", node_type="PeerGroup",
                label=f"{len(peer_rows)} peers",
                attrs={"count": len(peer_rows), "segment": seg,
                       "lifecycle_stage": lcs,
                       "peers": ", ".join(peer_names[:5])},
                is_new=False,
            ))
            edges.append(GraphEdge(id="e_c_peers", source=client_node_id,
                                   target="PEER_summary", rel_type="PEER_OF"))

    # ── NIL placeholders for absent node types ────────────────────────────────
    present_types = {n.node_type for n in nodes}
    for ntype in ["LifeEvent", "Household"]:
        if ntype not in present_types:
            nil_id = f"NIL_{ntype}"
            nodes.append(GraphNode(
                id=nil_id, node_type=ntype, label="NIL",
                attrs={**NODE_DEFAULTS.get(ntype, {}), "_note": "No data"},
                is_new=False,
            ))
            rel = {"LifeEvent": "EXPERIENCED", "Household": "MEMBER_OF"}
            edges.append(GraphEdge(id=f"e_nil_{ntype}",
                                   source=client_node_id, target=nil_id,
                                   rel_type=rel.get(ntype, "HAS")))

    # ── Risk rows ─────────────────────────────────────────────────────────────
    risk_rows = execute_bq_query(
        f"SELECT * FROM {risk_tbl} "
        f"WHERE client_id = '{cid}' AND status = 'OPEN' "
        f"AND type != 'behaviour_ips_combined'"
    )
    risk_rows = [r for r in risk_rows if "error" not in r]

    risk_nodes: list[GraphNode] = []
    risk_edges: list[GraphEdge] = []
    for rr in risk_rows:
        rid = f"RISK_{rr['risk_id']}"
        risk_nodes.append(GraphNode(
            id=rid, node_type="Risk",
            label=str(rr.get("type", "risk")),
            attrs={k: _safe(v) for k, v in rr.items()},
            is_new=False,
        ))
        risk_edges.append(GraphEdge(id=f"e_risk_nba_{rr['risk_id']}",
                                    source=rid, target="NBA_node",
                                    rel_type="SURFACES"))

    # ── ClientState + ActionExecution → NBA node ──────────────────────────────
    state_rows = execute_bq_query(
        f"SELECT * FROM {cs_tbl} WHERE client_id = '{cid}' "
        f"ORDER BY priority_score DESC LIMIT 1"
    )
    state = state_rows[0] if state_rows and "error" not in state_rows[0] else {}

    ae_rows = execute_bq_query(
        f"SELECT ae.* FROM {ae_tbl} ae "
        f"JOIN {risk_tbl} r ON ae.risk_id = r.risk_id "
        f"WHERE ae.client_id = '{cid}' AND ae.status = 'PROPOSED' AND r.status = 'OPEN'"
    )
    ae_rows = [r for r in ae_rows if "error" not in r]
    recommended_ids = {r["action_id"] for r in ae_rows if r.get("action_id")}
    ae_lookup = {r["action_id"]: r for r in ae_rows if r.get("action_id")}

    open_risks = _parse_json_list(state.get("open_risks"))
    next_actions = _parse_json_list(state.get("next_best_actions"))
    tier  = state.get("tier", "NIL")
    score = state.get("priority_score", 0)

    risk_sources: list[str] = []
    seen_src: set[str] = set()
    for rr in risk_rows:
        src = _RISK_SOURCE_MAP.get(rr.get("type", ""), "")
        if src and src not in seen_src:
            seen_src.add(src)
            risk_sources.append(src)

    nba_attrs: dict[str, Any] = {
        "tier": tier,
        "priority_score": score,
        "open_risks": ", ".join(open_risks) if open_risks else "NIL",
        "next_best_actions": ", ".join(next_actions) if next_actions else "NIL",
        "risk_sources": risk_sources,
    }
    for aid, _ in ACTION_CATALOG:
        nba_attrs[aid] = aid in recommended_ids

    nba_node = GraphNode(
        id="NBA_node", node_type="NBA", label="NBA",
        attrs=nba_attrs,
        is_new=is_demo and bool(recommended_ids),
    )

    ae_nodes: list[GraphNode] = []
    ae_edges: list[GraphEdge] = []
    for aid, aname in ACTION_CATALOG:
        if aid not in recommended_ids:
            continue
        r = ae_lookup.get(aid, {})
        ae_nodes.append(GraphNode(
            id=f"AE_{aid}", node_type="ActionExecution", label=aname,
            attrs={"exec_id": r.get("exec_id", "NIL"), "action_id": aid,
                   "status": r.get("status", "PROPOSED"),
                   "justification": r.get("justification", "NIL")},
            is_new=is_demo,
        ))
        ae_edges.append(GraphEdge(id=f"e_nba_{aid}",
                                  source="NBA_node", target=f"AE_{aid}",
                                  rel_type="RECOMMENDS", is_new=is_demo))

    nodes += risk_nodes + [nba_node] + ae_nodes
    edges += risk_edges + ae_edges
    edges.append(GraphEdge(id="e_client_nba", source=client_node_id,
                           target="NBA_node", rel_type="HAS_NBA",
                           is_new=is_demo and bool(recommended_ids)))

    # Animate edges whose source or target is a new node
    new_ids = {n.id for n in nodes if n.is_new}
    edges = [GraphEdge(id=e.id, source=e.source, target=e.target,
                       rel_type=e.rel_type, props=e.props,
                       is_new=e.is_new or e.source in new_ids or e.target in new_ids)
             for e in edges]

    return GraphData(nodes=nodes, edges=edges)


# ── run_monitor ────────────────────────────────────────────────────────────────

async def run_monitor(
    today: str,
    is_demo: bool = False,
    skip_market: bool = False,
    skip_data_sync: bool = False,
) -> MonitorResponse:
    """Main monitor run — same steps as AWS version."""
    # Step 1: sync stale Firestore nodes → BQ (skip if caller already synced)
    stale_count = 0
    if not skip_data_sync:
        data_summary = await asyncio.to_thread(run_data_agent)
        stale_count = sum(v for v in data_summary.values() if v > 0)

    # Step 2: run ActionAgent
    await asyncio.to_thread(run_action_agent, today, skip_market)

    # Step 3: priority board
    board = get_priority_board(today)

    # Step 4: Gemini briefing via Vertex AI (ADC — no API key)
    why_map: dict = {}
    briefing = ""
    try:
        from google.genai import Client
        from google.genai.types import GenerateContentConfig

        def _strip_dates(text: str) -> str:
            text = re.sub(r"\s*\(since \d{4}-\d{2}-\d{2}\)", "", text)
            text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "", text)
            text = re.sub(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", "", text)
            return re.sub(r"\s{2,}", " ", text).strip()

        client_summaries = []
        for row in board:
            cs = row["current_state"]
            tickets_text = "; ".join(
                _strip_dates(t["justification"])
                for t in row["tickets"] if t.get("justification")
            ) or "no ticket detail"
            client_summaries.append(
                f"- {row['name']} (tier={cs['tier']}, score={cs['priority_score']}, "
                f"risks={cs['open_risks']}, actions={cs['next_best_actions']}, "
                f"evidence={tickets_text})"
            )

        prompt = (
            f"Today is {today}. You are an AI wealth management assistant.\n\n"
            f"Priority board:\n" + "\n".join(client_summaries) + "\n\n"
            "For each client above, write exactly ONE concise paragraph (2-3 sentences) "
            "explaining why they are prioritised today. Use the evidence naturally, "
            "but do not mention any specific dates or date values. "
            "IMPORTANT: Do NOT expose internal calculation details. Never mention: "
            "z-score, z=, sigma, standard deviation, tier names, priority_score, "
            "or any numeric thresholds. Sound like a professional advisor note. "
            "Also write a 2-sentence overall briefing summary.\n\n"
            "Respond in this exact JSON format:\n"
            '{"briefing": "...", "why": {"<name>": "<paragraph>", ...}}'
        )

        genai_client = Client(vertexai=True, location="global")
        response = await asyncio.to_thread(
            genai_client.models.generate_content,
            model=GEMINI_MODEL_ID,
            contents=prompt,
            config=GenerateContentConfig(response_mime_type="application/json"),
        )
        raw = response.text.strip()
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        parsed = json.loads(raw)
        briefing = parsed.get("briefing", "")
        why_map  = parsed.get("why", {})
    except Exception as e:
        briefing = (
            f"[Briefing unavailable: {type(e).__name__}: {e}] "
            f"{len(board)} client(s) on priority board."
        )

    # Step 5: assemble response
    priority_clients = []
    for row in board:
        cs = row["current_state"]
        ps = row["previous_state"]
        priority_clients.append(PriorityClient(
            client_id=row["client_id"],
            name=row["name"],
            profile=ClientProfile(
                net_worth=row.get("net_worth"),
                credit_score=row.get("credit_score"),
                stated_risk_tolerance=row.get("stated_risk_tolerance"),
                segment=row.get("segment"),
                lifecycle_stage=row.get("lifecycle_stage"),
                dob=row.get("dob"),
                profession=row.get("profession"),
                portfolio_return=row.get("portfolio_return"),
            ),
            current_state=StateSnapshot(**cs),
            previous_state=StateSnapshot(**ps) if ps else None,
            tier_change=row["tier_change"],
            tickets=[
                TicketInfo(
                    exec_id=t["exec_id"],
                    action=t.get("action", ""),
                    status=t.get("status", ""),
                    justification=t.get("justification", ""),
                )
                for t in row["tickets"]
            ],
            why_prioritised=why_map.get(row["name"]),
        ))

    return MonitorResponse(
        run_date=today,
        stale_nodes_refreshed=stale_count,
        priority_clients=priority_clients,
        briefing=briefing,
    )
