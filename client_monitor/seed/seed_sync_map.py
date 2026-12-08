"""seed_sync_map.py — seeds datasource_map rows into BigQuery.

GCP equivalent of seed_datasource_map.py (Neo4j DataSourceMap nodes).
datasource_map is a BQ table registered in the Context Set.
data_agent reads from it to know how to sync each Firestore collection → BQ table.

Field mapping vs AWS:
  ddb_table  → fs_collection   (Firestore collection name, e.g. wm_crm)
  ddb_pk     → fs_pk_filter    (value of the 'pk' field to filter on, e.g. CLIENT)
  field_map  → field_map       (JSON string: Firestore field → BQ column)
  merge_key  → merge_key       (BQ primary key column for MERGE)
  depends_on → depends_on      (JSON array of node_label strings)
  refresh_hours → refresh_hours (unchanged)
"""
import json

from client_monitor.tools.bq_tool import bq_write
from client_monitor.tools.cs_tool import _cs_table

# One entry per (node_label, fs_pk_filter) pair — same shape as AWS DataSourceMap.
# Two Client entries (wm_crm + wm_kyc) mirror the original two DataSourceMap nodes
# that both merged into the Client node type.
SYNC_MAP: list[dict] = [
    {
        "map_id":        "client_crm",
        "node_label":    "client",
        "fs_collection": "wm_crm",
        "fs_pk_filter":  "CLIENT",
        "refresh_hours": 6,
        "field_map": json.dumps({
            "sk":                 "client_id",
            "name":               "name",
            "net_worth":          "net_worth",
            "cash_balance":       "cash_balance",
            "credit_score":       "credit_score",
            "lifecycle_stage":    "lifecycle_stage",
            "segment":            "segment",
            "profession":         "profession",
            "dob":                "dob",
            "country":            "country",
            "onboarded_date":     "onboarded_date",
            "relationship_bio":   "relationship_bio",
        }),
        "merge_key":  "client_id",
        "depends_on": json.dumps([]),
    },
    {
        "map_id":        "client_kyc",
        "node_label":    "client",
        "fs_collection": "wm_kyc",
        "fs_pk_filter":  "KYC",
        "refresh_hours": 6,
        "field_map": json.dumps({
            "sk":                    "client_id",
            "kyc_status":            "kyc_status",
            "pep_flag":              "pep_flag",
            "last_verified_date":    "last_verified_date",
            "stated_risk_tolerance": "stated_risk_tolerance",
            "stated_risk_score":     "stated_risk_score",
            "stated_horizon":        "stated_horizon",
        }),
        "merge_key":  "client_id",
        "depends_on": json.dumps(["client"]),
    },
    {
        "map_id":        "account",
        "node_label":    "account",
        "fs_collection": "wm_custodian",
        "fs_pk_filter":  "ACCOUNT",
        "refresh_hours": 12,
        "field_map": json.dumps({
            "sk":        "account_id",
            "type":      "type",
            "balance":   "balance",
            "client_id": "client_id",
        }),
        "merge_key":  "account_id",
        "depends_on": json.dumps(["client"]),
    },
    {
        "map_id":        "instrument",
        "node_label":    "instrument",
        "fs_collection": "wm_custodian",
        "fs_pk_filter":  "INSTRUMENT",
        "refresh_hours": 12,
        "field_map": json.dumps({
            "sk":          "instrument_id",
            "name":        "name",
            "asset_class": "asset_class",
        }),
        "merge_key":  "instrument_id",
        "depends_on": json.dumps([]),
    },
    {
        "map_id":        "holding",
        "node_label":    "holding",
        "fs_collection": "wm_custodian",
        "fs_pk_filter":  "HOLDING",
        "refresh_hours": 12,
        "field_map": json.dumps({
            "sk":            "holding_id",
            "market_value":  "market_value",
            "cost_basis":    "cost_basis",
            "weight_pct":    "weight_pct",
            "target_pct":    "target_pct",
            "account_id":    "account_id",
            "instrument_id": "instrument_id",
        }),
        "merge_key":  "holding_id",
        "depends_on": json.dumps(["account", "instrument"]),
    },
    {
        "map_id":        "interaction",
        "node_label":    "interaction",
        "fs_collection": "wm_crm",
        "fs_pk_filter":  "INTERACTION",
        "refresh_hours": 6,
        "field_map": json.dumps({
            "sk":        "interaction_id",
            "date":      "date",
            "channel":   "channel",
            "sentiment": "sentiment",
            "topic":     "topic",
            "summary":   "summary",
            "client_id": "client_id",
        }),
        "merge_key":  "interaction_id",
        "depends_on": json.dumps(["client"]),
    },
    {
        "map_id":        "decision",
        "node_label":    "decision",
        "fs_collection": "wm_crm",
        "fs_pk_filter":  "DECISION",
        "refresh_hours": 6,
        "field_map": json.dumps({
            "sk":             "decision_id",
            "date":           "date",
            "type":           "type",
            "initiated_by":   "initiated_by",
            "description":    "description",
            "interaction_id": "interaction_id",
            "client_id":      "client_id",
        }),
        "merge_key":  "decision_id",
        "depends_on": json.dumps(["interaction"]),
    },
    {
        "map_id":        "investment_objective",
        "node_label":    "investment_objective",
        "fs_collection": "wm_planning",
        "fs_pk_filter":  "GOAL",
        "refresh_hours": 12,
        "field_map": json.dumps({
            "sk":            "goal_id",
            "type":          "type",
            "target_amount": "target_amount",
            "target_date":   "target_date",
            "priority":      "priority",
            "client_id":     "client_id",
        }),
        "merge_key":  "goal_id",
        "depends_on": json.dumps(["client"]),
    },
    {
        "map_id":        "investment_policy_statement",
        "node_label":    "investment_policy_statement",
        "fs_collection": "wm_planning",
        "fs_pk_filter":  "IPS",
        "refresh_hours": 12,
        "field_map": json.dumps({
            "sk":                       "ips_id",
            "effective_date":           "effective_date",
            "rebalance_threshold_pct":  "rebalance_threshold_pct",
            "constraints":              "constraints",
            "client_id":                "client_id",
        }),
        "merge_key":  "ips_id",
        "depends_on": json.dumps(["client"]),
    },
    {
        "map_id":        "life_event",
        "node_label":    "life_event",
        "fs_collection": "wm_crm",
        "fs_pk_filter":  "LIFE_EVENT",
        "refresh_hours": 6,
        "field_map": json.dumps({
            "sk":                   "event_id",
            "type":                 "type",
            "date":                 "date",
            "amplification_weight": "amplification_weight",
            "confidence":           "confidence",
            "client_id":            "client_id",
        }),
        "merge_key":  "event_id",
        "depends_on": json.dumps(["client"]),
    },
    {
        "map_id":        "life_context",
        "node_label":    "life_context",
        "fs_collection": "wm_crm",
        "fs_pk_filter":  "LIFE_CONTEXT",
        "refresh_hours": 6,
        "field_map": json.dumps({
            "sk":                   "context_id",
            "type":                 "type",
            "amplification_weight": "amplification_weight",
            "active":               "active",
            "client_id":            "client_id",
        }),
        "merge_key":  "context_id",
        "depends_on": json.dumps(["client"]),
    },
    {
        "map_id":        "household",
        "node_label":    "household",
        "fs_collection": "wm_crm",
        "fs_pk_filter":  "HOUSEHOLD",
        "refresh_hours": 24,
        "field_map": json.dumps({
            "sk":   "household_id",
            "name": "name",
        }),
        "merge_key":  "household_id",
        "depends_on": json.dumps(["client"]),
    },
]


def seed_sync_map() -> int:
    """MERGE all datasource_map rows into BQ. Returns count seeded."""
    tbl = _cs_table("datasource_map")
    for row in SYNC_MAP:
        bq_write(f"""
            MERGE {tbl} T
            USING (SELECT '{row["map_id"]}' AS map_id) S
            ON T.map_id = S.map_id
            WHEN MATCHED THEN UPDATE SET
                node_label    = '{row["node_label"]}',
                fs_collection = '{row["fs_collection"]}',
                fs_pk_filter  = '{row["fs_pk_filter"]}',
                refresh_hours = {row["refresh_hours"]},
                field_map     = '{row["field_map"].replace("'", "\\'")}',
                merge_key     = '{row["merge_key"]}',
                depends_on    = '{row["depends_on"]}'
            WHEN NOT MATCHED THEN INSERT
                (map_id, node_label, fs_collection, fs_pk_filter,
                 refresh_hours, field_map, merge_key, depends_on)
            VALUES
                ('{row["map_id"]}', '{row["node_label"]}',
                 '{row["fs_collection"]}', '{row["fs_pk_filter"]}',
                 {row["refresh_hours"]},
                 '{row["field_map"].replace("'", "\\'")}',
                 '{row["merge_key"]}', '{row["depends_on"]}')
        """)
    return len(SYNC_MAP)
