"""data_agent.py — Firestore wm_* → BigQuery sync agent.

GCP 1-to-1 equivalent of AWS data_agent.py.

AWS                              GCP
─────────────────────────────────────────────────────
DynamoDB wm_* tables         →  Firestore wm_* collections
Neo4j DataSourceMap nodes    →  BQ datasource_map table (via CS)
run_cypher MERGE             →  bq_write MERGE
_is_stale (synced_at on node)→  _is_stale (MIN synced_at in BQ table)
_wire_relationships          →  dropped (BQ has relational joins natively)
_post_sync_sector_wiring     →  dropped (asset_class already in instrument table)
_post_sync_position_snapshots→  dropped (BQ has no graph snapshot nodes)
_post_sync_peer_of           →  dropped (no graph edges in BQ)
force=True bypasses gate     →  same
"""
import json
import logging
from datetime import datetime, timezone
from typing import Any

from client_monitor.tools.bq_tool import bq_write, get_firestore
from client_monitor.tools.cs_tool import _BQ, _bq_ref, _cache_get, _cache_set, _cs_table, _serialize, execute_bq_query
from client_monitor.config import SKIP_DATA_SYNC

logger = logging.getLogger(__name__)


# ── Freshness gate ────────────────────────────────────────────────────────────

def _is_stale(node_label: str, refresh_hours: int) -> bool:
    """Return True if the oldest synced_at in the BQ table is older than refresh_hours."""
    tbl = _cs_table(node_label)
    rows = execute_bq_query(
        f"SELECT MIN(synced_at) AS oldest FROM {tbl} WHERE synced_at IS NOT NULL"
    )
    if not rows or rows[0].get("oldest") is None or "error" in rows[0]:
        return True  # no rows yet — always sync
    oldest_raw = rows[0]["oldest"]
    try:
        if isinstance(oldest_raw, str):
            oldest = datetime.fromisoformat(oldest_raw.replace("Z", "+00:00"))
        else:
            oldest = oldest_raw
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - oldest).total_seconds() / 3600
        return age_hours >= refresh_hours
    except Exception:
        return True


# ── Topological sort ──────────────────────────────────────────────────────────

def _topological_sort(dsm_rows: list[dict]) -> list[dict]:
    """Sort datasource_map rows so dependencies come before dependents."""
    label_to_rows: dict[str, list[dict]] = {}
    for d in dsm_rows:
        label_to_rows.setdefault(d["node_label"], []).append(d)

    visited: set[str] = set()
    order: list[dict] = []

    def visit(label: str):
        if label in visited:
            return
        visited.add(label)
        # visit all deps first
        for d in label_to_rows.get(label, []):
            deps = json.loads(d.get("depends_on") or "[]")
            for dep in deps:
                if dep in label_to_rows:
                    visit(dep)
        for d in label_to_rows.get(label, []):
            order.append(d)

    for label in label_to_rows:
        visit(label)
    return order


# ── Firestore read ────────────────────────────────────────────────────────────

def _read_firestore(fs_collection: str, fs_pk_filter: str) -> list[dict]:
    """Read all documents from a Firestore collection where pk == fs_pk_filter."""
    try:
        fs = get_firestore()
        docs = fs.collection(fs_collection).where("pk", "==", fs_pk_filter).stream()
        return [doc.to_dict() for doc in docs]
    except Exception as e:
        logger.error("Firestore read failed for %s/%s: %s", fs_collection, fs_pk_filter, e)
        return []


# ── BQ MERGE builder ──────────────────────────────────────────────────────────

# BQ columns that must be INT64
_INT_COLS = {"priority", "refresh_hours"}

def _coerce(val: Any, col: str = "") -> Any:
    """Flatten Firestore types to BQ-safe primitives."""
    if isinstance(val, bool):
        return val
    if hasattr(val, "isoformat"):          # datetime / date
        return val.isoformat()
    if isinstance(val, (list, dict)):
        return json.dumps(val)
    if col in _INT_COLS and isinstance(val, float):
        return int(val)
    if isinstance(val, str) and val.strip() == "":
        return None  # empty string → NULL (avoids DATE/INT cast errors)
    return val


def _sql_val(val: Any) -> str:
    """Render a Python value as a SQL literal."""
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    return "'" + str(val).replace("'", "\\'") + "'"


def _get_col_types(tbl_ref: str, node_label: str) -> dict[str, str]:
    """Return {col_name: BQ_type} for all columns in a table."""
    cache_key = f"_col_types_{node_label}"
    cached = _cache_get(cache_key)
    if cached:
        return cached
    try:
        schema = _BQ.get_table(tbl_ref.strip("`")).schema
        result = {f.name: f.field_type for f in schema}
    except Exception:
        result = {}
    _cache_set(cache_key, result)
    return result


def _sync_node_type(dsm: dict) -> int:
    """Fetch Firestore docs for one datasource_map entry and batch-upsert into BQ.

    Uses a single MERGE with a UNION ALL SELECT source — one BQ job for all rows.
    Safe for tables with multiple pk_filters (e.g. client_crm + client_kyc) because
    MERGE only updates the columns present in this pk_filter's field_map.
    """
    node_label    = dsm["node_label"]
    fs_collection = dsm["fs_collection"]
    fs_pk_filter  = dsm["fs_pk_filter"]
    field_map     = json.loads(dsm["field_map"])
    merge_key     = dsm["merge_key"]
    refresh_hours = int(dsm.get("refresh_hours") or 6)

    if not _is_stale(node_label, refresh_hours):
        logger.info("DataAgent: %s (%s) is fresh — skipping", node_label, fs_pk_filter)
        return 0

    items = _read_firestore(fs_collection, fs_pk_filter)
    if not items:
        logger.info("DataAgent: no items in %s pk=%s", fs_collection, fs_pk_filter)
        return 0

    tbl = _cs_table(node_label)
    now = datetime.now(timezone.utc).isoformat()

    # Get DATE/TIMESTAMP cols for explicit CAST
    col_types = _get_col_types(tbl.strip("`"), node_label)

    def _cast(col: str, val: Any) -> str:
        sql = _sql_val(val)
        bq_type = col_types.get(col, "")
        if sql == "NULL":
            # Always cast NULL to the target type so UNION ALL column types are consistent
            if bq_type == "DATE":
                return "CAST(NULL AS DATE)"
            if bq_type in ("TIMESTAMP", "DATETIME"):
                return "CAST(NULL AS TIMESTAMP)"
            if bq_type == "STRING":
                return "CAST(NULL AS STRING)"
            if bq_type in ("INT64", "INTEGER"):
                return "CAST(NULL AS INT64)"
            if bq_type in ("FLOAT64", "FLOAT", "NUMERIC"):
                return "CAST(NULL AS FLOAT64)"
            if bq_type == "BOOLEAN":
                return "CAST(NULL AS BOOL)"
            return "NULL"
        if bq_type == "DATE":
            return f"CAST({sql} AS DATE)"
        if bq_type in ("TIMESTAMP", "DATETIME"):
            return f"CAST({sql} AS TIMESTAMP)"
        if bq_type == "STRING":
            return f"CAST({sql} AS STRING)"
        if bq_type in ("INT64", "INTEGER") and isinstance(val, float):
            return f"CAST({sql} AS INT64)"
        return sql

    # Build all row dicts — each row only contains columns present in this field_map
    all_props: list[dict[str, Any]] = []
    for item in items:
        props: dict[str, Any] = {}
        for fs_field, bq_col in field_map.items():
            raw = item.get(fs_field)
            props[bq_col] = _coerce(raw, bq_col) if raw is not None else None
        if merge_key not in props or props[merge_key] is None:
            continue
        props["synced_at"] = now
        props["sync_status"] = "FRESH"
        all_props.append(props)

    if not all_props:
        return 0

    # All rows share the same column set (same field_map)
    all_cols = list(all_props[0].keys())

    # Build UNION ALL SELECT source — BQ infers types per-column correctly
    union_rows = "\nUNION ALL\n".join(
        "SELECT " + ", ".join(
            f"{_cast(col, p[col])} AS {col}" for col in all_cols
        )
        for p in all_props
    )

    set_clause   = ", ".join(f"T.{col} = S.{col}" for col in all_cols if col != merge_key)
    insert_cols  = ", ".join(all_cols)
    insert_vals  = ", ".join(f"S.{col}" for col in all_cols)

    bq_write(f"""
        MERGE {tbl} T
        USING ({union_rows}) S
        ON T.{merge_key} = S.{merge_key}
        WHEN MATCHED THEN UPDATE SET {set_clause}
        WHEN NOT MATCHED THEN INSERT ({insert_cols}) VALUES ({insert_vals})
    """)

    count = len(all_props)
    logger.info("DataAgent: synced %d %s rows (pk=%s)", count, node_label, fs_pk_filter)
    return count


# ── Main entry point ──────────────────────────────────────────────────────────

def run_data_agent(force: bool = False) -> dict[str, Any]:
    """Run the full DataAgent sync.

    Reads datasource_map rows from BQ via CS.
    Syncs each Firestore collection → BQ table in dependency order.
    force=True bypasses the freshness gate (same as AWS force=True).

    Returns summary dict with counts per map_id.
    """
    if SKIP_DATA_SYNC():
        logger.info("DataAgent: SKIP_DATA_SYNC=true — skipping Firestore→BQ sync")
        return {"synced": 0}
    dsm_tbl = _bq_ref("datasource_map")
    _DSM_QUERY = (
        f"SELECT map_id, node_label, fs_collection, fs_pk_filter, "
        f"refresh_hours, field_map, merge_key, depends_on FROM {dsm_tbl}"
    )
    try:
        dsm_rows = [_serialize(dict(r)) for r in _BQ.query(_DSM_QUERY).result()]
    except Exception as e:
        logger.error("DataAgent: datasource_map query failed: %s", e)
        dsm_rows = []

    if not dsm_rows:
        logger.warning("DataAgent: no datasource_map rows found — run /monitor/seed first")
        return {"synced": 0}

    if force:
        # Stamp synced_at far in the past on all operational tables so _is_stale returns True
        for dsm in dsm_rows:
            if "error" in dsm:
                continue
            try:
                tbl = _cs_table(dsm["node_label"])
                bq_write(
                    f"UPDATE {tbl} SET synced_at = '2000-01-01T00:00:00+00:00' "
                    f"WHERE synced_at IS NOT NULL"
                )
            except Exception:
                pass  # table may be empty — fine

    ordered = _topological_sort([r for r in dsm_rows if "error" not in r])
    logger.info(
        "DataAgent: sync order: %s",
        [f"{d['node_label']}({d['fs_pk_filter']})" for d in ordered],
    )

    summary: dict[str, int] = {}
    for dsm in ordered:
        map_id = dsm["map_id"]
        try:
            n = _sync_node_type(dsm)
            summary[map_id] = n
        except Exception as e:
            logger.error("DataAgent: sync failed for %s: %s", map_id, e, exc_info=True)
            summary[map_id] = -1

    total = sum(v for v in summary.values() if v > 0)
    logger.info(
        "DataAgent complete: %d rows synced across %d map entries",
        total, len(ordered),
    )
    return summary
