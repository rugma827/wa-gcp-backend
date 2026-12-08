"""BQ tool — replaces graph_tool.py.

Provides:
  bq_query(sql, params)        — read-only SELECT, returns list[dict]
  bq_write(sql, params)        — INSERT / MERGE / UPDATE
  bq_insert_rows(table, rows)  — streaming insert for low-latency single-row writes
  get_bq_client()              — shared BigQuery client singleton
  get_firestore()              — shared Firestore client singleton
  table(name)                  — returns fully qualified BQ table reference
"""

import logging
import math
from datetime import date, datetime, time as dtime
from typing import Any

from google.cloud import bigquery, firestore

from client_monitor.config import BQ_DATASET, GCP_PROJECT_ID

logger = logging.getLogger(__name__)

_BQ: bigquery.Client | None = None
_FS: firestore.Client | None = None


def get_bq_client() -> bigquery.Client:
    global _BQ
    if _BQ is None:
        _BQ = bigquery.Client(project=GCP_PROJECT_ID)
    return _BQ


def get_firestore() -> firestore.Client:
    global _FS
    if _FS is None:
        _FS = firestore.Client(project=GCP_PROJECT_ID)
    return _FS


def table(name: str) -> str:
    """Return fully qualified BQ table reference for use in SQL strings."""
    if "." in name:
        return f"`{name}`"
    return f"`{GCP_PROJECT_ID}.{BQ_DATASET}.{name}`"


def _serialize(row: dict) -> dict:
    """Convert BQ row types to JSON-safe primitives."""
    out = {}
    for k, v in row.items():
        if isinstance(v, (datetime, date, dtime)):
            out[k] = v.isoformat()
        elif isinstance(v, float) and not math.isfinite(v):
            out[k] = None
        else:
            out[k] = v
    return out


def _build_job_config(params: dict[str, Any] | None) -> bigquery.QueryJobConfig | None:
    if not params:
        return None
    qp = []
    for name, val in params.items():
        if isinstance(val, bool):
            qp.append(bigquery.ScalarQueryParameter(name, "BOOL", val))
        elif isinstance(val, int):
            qp.append(bigquery.ScalarQueryParameter(name, "INT64", val))
        elif isinstance(val, float):
            qp.append(bigquery.ScalarQueryParameter(name, "FLOAT64", val))
        else:
            qp.append(bigquery.ScalarQueryParameter(name, "STRING", str(val) if val is not None else ""))
    return bigquery.QueryJobConfig(query_parameters=qp)


def bq_query(sql: str, params: dict[str, Any] | None = None) -> list[dict]:
    """Execute a read-only SELECT against BigQuery. Returns list of dicts.

    Replaces run_cypher() for read operations.
    """
    try:
        rows = get_bq_client().query(sql, job_config=_build_job_config(params)).result()
        return [_serialize(dict(r)) for r in rows]
    except Exception as e:
        logger.error("bq_query failed: %s | sql: %s", e, sql[:200])
        return []


def bq_write(sql: str, params: dict[str, Any] | None = None) -> int:
    """Execute a write query (INSERT / MERGE / UPDATE / DELETE) against BigQuery.

    Replaces run_cypher() for write operations.
    Returns DML affected row count where available, else 0.
    """
    try:
        job = get_bq_client().query(sql, job_config=_build_job_config(params))
        job.result()
        return job.num_dml_affected_rows or 0
    except Exception as e:
        logger.error("bq_write failed: %s | sql: %s", e, sql[:200])
        return 0


def bq_insert_rows(table_name: str, rows: list[dict]) -> None:
    """Streaming insert rows into a BQ table.

    Use for low-latency single-row operational writes (risk, client_state, etc.).
    """
    if not rows:
        return
    full_table = f"{GCP_PROJECT_ID}.{BQ_DATASET}.{table_name}"
    try:
        errors = get_bq_client().insert_rows_json(full_table, rows)
        if errors:
            logger.error("bq_insert_rows errors for %s: %s", table_name, errors)
    except Exception as e:
        logger.error("bq_insert_rows failed for %s: %s", table_name, e)
