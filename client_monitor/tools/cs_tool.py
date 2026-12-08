"""cs_tool.py — Dataplex Context Set infrastructure for client_monitor.

Ported from wealth-advisor-gcp-mcp-vishnu/agents_meeting_prep/tools.py.
Provides:
  list_catalog_nodes()          — list all BQ tables registered in the CS
  lookup_schema(table)          — schema + overview for a table via CS
  lookup_context(tables)        — LookupContext API (YAML context blob)
  lookup_catalog_rule(concept)  — look up a rule/policy document from CS
  execute_bq_query(sql)         — read-only SELECT, auto-qualifies table names
  _cs_table(table)              — resolve fully-qualified BQ ref via CS
"""

import logging
import math
import re
import time
from datetime import date, datetime, time as dtime
from typing import Any

import google.auth
import google.auth.transport.requests
import requests
from google.cloud import bigquery, dataplex_v1
from google.cloud.dataplex_v1 import EntryView, GetEntryRequest, ListEntriesRequest

from client_monitor.config import (
    BQ_DATASET,
    CONTEXT_SET_ID,
    GCP_LOCATION,
    GCP_PROJECT_ID,
)

logger = logging.getLogger(__name__)

_BQ = bigquery.Client(project=GCP_PROJECT_ID)
_CATALOG = dataplex_v1.CatalogServiceClient()

CS_EG_NAME = (
    f"projects/{GCP_PROJECT_ID}/locations/{GCP_LOCATION}"
    f"/entryGroups/{CONTEXT_SET_ID}"
)
_LOOKUP_URL = (
    f"https://dataplex.googleapis.com/v1"
    f"/projects/{GCP_PROJECT_ID}/locations/{GCP_LOCATION}:lookupContext"
)

_CACHE: dict = {}
_CACHE_TTL = 3600


def _cache_get(key: str) -> Any:
    e = _CACHE.get(key)
    if e and (time.time() - e["ts"]) < _CACHE_TTL:
        return e["val"]
    return None


def _cache_set(key: str, val: Any) -> None:
    _CACHE[key] = {"val": val, "ts": time.time()}


def _bearer_token() -> str:
    cached = _cache_get("__bearer__")
    if cached:
        return cached
    creds, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    creds.refresh(google.auth.transport.requests.Request())
    _cache_set("__bearer__", creds.token)
    return creds.token


def _serialize(row: dict) -> dict:
    out = {}
    for k, v in row.items():
        if isinstance(v, (datetime, date, dtime)):
            out[k] = v.isoformat()
        elif isinstance(v, float) and not math.isfinite(v):
            out[k] = None
        else:
            out[k] = v
    return out


def _bq_ref(table: str) -> str:
    return f"`{GCP_PROJECT_ID}.{BQ_DATASET}.{table}`"


def _cs_entry_name(table: str) -> str:
    return (
        f"{CS_EG_NAME}/entries/assets/bigquery"
        f"/{GCP_PROJECT_ID}/{BQ_DATASET}/{table}"
    )


def _get_entry(entry_name: str):
    cached = _cache_get(entry_name)
    if cached:
        return cached
    entry = _CATALOG.get_entry(
        request=GetEntryRequest(name=entry_name, view=EntryView.ALL)
    )
    _cache_set(entry_name, entry)
    return entry


def _get_overview(entry_name: str) -> str:
    try:
        entry = _get_entry(entry_name)
    except Exception:
        return ""
    for k, v in entry.aspects.items():
        if k.endswith(".overview"):
            return dict(v.data).get("content", "")
    return ""


# ── Public CS tools ──────────────────────────────────────────────────────────

def list_catalog_nodes(layer: str = "") -> list[dict]:
    """List all BQ tables registered in the wealth-advisor-cs Context Set."""
    cache_key = "cs_list_nodes"
    cached = _cache_get(cache_key)
    if cached:
        return cached

    try:
        stubs = list(
            _CATALOG.list_entries(
                request=ListEntriesRequest(parent=CS_EG_NAME, page_size=100)
            )
        )
    except Exception as e:
        return [{"error": str(e)}]

    prefix = f"assets/bigquery/{GCP_PROJECT_ID}/{BQ_DATASET}/"
    results = []
    for e in stubs:
        eid = e.name.split("/entries/")[-1]
        if not eid.startswith(prefix):
            continue
        tname = eid[len(prefix):]
        if "/" in tname:
            continue
        results.append({
            "node_name": tname,
            "bq_table": _bq_ref(tname),
            "entry_name": e.name,
            "description": e.entry_source.description if e.entry_source else "",
        })

    _cache_set(cache_key, results)
    return results


def _parse_columns_from_yaml(yaml_str: str) -> list[dict]:
    columns, in_schema = [], False
    for line in yaml_str.splitlines():
        s = line.strip()
        if s == "schema:":
            in_schema = True
            continue
        if in_schema:
            if s.startswith("name:"):
                columns.append({"name": s.split(":", 1)[1].strip(), "type": "", "mode": ""})
            elif s.startswith("type:") and columns:
                columns[-1]["type"] = s.split(":", 1)[1].strip()
            elif s.startswith("mode:") and columns:
                columns[-1]["mode"] = s.split(":", 1)[1].strip()
            elif s and not s.startswith("-") and ":" in s:
                if s.split(":")[0].strip() not in ("name", "type", "mode", "description", "fields"):
                    in_schema = False
    return columns


def lookup_context(table_names: list[str], context_budget: int = 12000) -> dict:
    """Call Dataplex LookupContext API for the given table names."""
    table_names = [t.lower() for t in table_names]
    cache_key = f"cs_ctx_{'_'.join(sorted(table_names))}_{context_budget}"
    cached = _cache_get(cache_key)
    # Only return cache if it has actual context content (don't cache empty results)
    if cached and cached.get("context"):
        return cached

    entry_names = [_cs_entry_name(t) for t in table_names]
    chunks = [entry_names[i:i + 10] for i in range(0, len(entry_names), 10)]
    all_context = []

    for chunk in chunks:
        try:
            resp = requests.post(
                _LOOKUP_URL,
                headers={
                    "Authorization": f"Bearer {_bearer_token()}",
                    "Content-Type": "application/json",
                },
                json={
                    "resources": chunk,
                    "options": {"format": "yaml", "context_budget": str(context_budget)},
                },
            )
        except Exception as e:
            return {"error": str(e)}
        if resp.status_code != 200:
            return {"error": resp.text, "status_code": resp.status_code}
        ctx = resp.json().get("context", "")
        if ctx:
            all_context.append(ctx)

    merged = "\n".join(all_context)
    result = {"context": merged, "entry_names": entry_names, "char_count": len(merged)}
    _cache_set(cache_key, result)
    return result


def lookup_schema(node_name: str) -> dict:
    """Look up schema for a BQ table via the Context Set."""
    cache_key = f"cs_schema_{node_name.lower()}"
    cached = _cache_get(cache_key)
    # Only return cache if it has a valid bq_table (don't cache failed lookups)
    if cached and cached.get("bq_table"):
        return cached

    entry_name = _cs_entry_name(node_name.lower())
    ctx_result = lookup_context([node_name.lower()])
    if "error" in ctx_result:
        return {"error": ctx_result["error"]}

    cols = _parse_columns_from_yaml(ctx_result.get("context", ""))
    if not cols:
        tname = re.sub(r"[^A-Za-z0-9_]", "", node_name.lower())
        try:
            bq_cols = _BQ.query(
                f"SELECT column_name AS name, data_type AS type, is_nullable AS mode "
                f"FROM `{GCP_PROJECT_ID}.{BQ_DATASET}.INFORMATION_SCHEMA.COLUMNS` "
                f"WHERE LOWER(table_name) = '{tname}' ORDER BY ordinal_position"
            ).result()
            cols = [{"name": r["name"], "type": r["type"], "mode": r["mode"]} for r in bq_cols]
        except Exception as e:
            logger.warning("INFORMATION_SCHEMA fallback failed for %s: %s", node_name, e)

    overview = _get_overview(entry_name)
    result = {
        "node_name": node_name.lower(),
        "bq_table": _bq_ref(node_name.lower()),
        "columns": cols,
        "overview": overview[:3000] if overview else "",
    }
    _cache_set(cache_key, result)
    return result


def _list_doc_entries() -> list[str]:
    cached = _cache_get("cs_doc_entries")
    if cached:
        return cached
    try:
        stubs = list(
            _CATALOG.list_entries(
                request=ListEntriesRequest(parent=CS_EG_NAME, page_size=100)
            )
        )
    except Exception:
        return []
    entries = [
        s.name for s in stubs
        if "/entries/documents/" in s.name
        and "/entries/documents/concepts/" not in s.name
        and s.name.split("/entries/documents/")[-1]
    ]
    _cache_set("cs_doc_entries", entries)
    return entries


def lookup_catalog_rule(concept_name: str) -> dict:
    """Look up a rule or policy document from the Context Set."""
    cache_key = f"cs_rule_{concept_name.lower()}"
    cached = _cache_get(cache_key)
    if cached:
        return cached

    keyword = concept_name.lower().replace("-", "_").replace(" ", "_")
    doc_names = _list_doc_entries()
    if not doc_names:
        return {"error": "No document entries found in CS"}

    best_content, best_doc_id, best_score = "", "", -1
    for entry_name in doc_names:
        doc_id = entry_name.split("/entries/documents/")[-1]
        content = _get_overview(entry_name)
        if not content:
            continue
        score = (
            (100 if keyword.replace("_", "-") in doc_id or keyword in doc_id else 0)
            + (10 if keyword.replace("_", " ") in content.lower() or keyword in content.lower() else 0)
            + sum(1 for p in keyword.split("_") if p and p in content.lower())
        )
        if score > best_score:
            best_score, best_content, best_doc_id = score, content, doc_id

    if not best_content:
        return {"error": f"No document content found in CS for '{concept_name}'"}

    result = {
        "scenario_id": keyword,
        "display_name": keyword.replace("_", " ").title(),
        "description": best_content,
        "source_doc": best_doc_id,
    }
    _cache_set(cache_key, result)
    return result


def _qualify_table_names(sql: str) -> str:
    """Auto-qualify bare table names in SQL using the CS node list."""
    if f"{GCP_PROJECT_ID}.{BQ_DATASET}" in sql:
        return sql
    nodes = list_catalog_nodes()
    table_map = {n["node_name"]: n["bq_table"] for n in nodes if n.get("bq_table")}

    def replacer(m):
        kw, tname = m.group(1), m.group(2).strip("`")
        return f"{kw} {table_map.get(tname, _bq_ref(tname))}"

    return re.sub(r"\b(FROM|JOIN)\s+`?(\w+)`?", replacer, sql, flags=re.IGNORECASE)


def execute_bq_query(sql: str) -> list[dict]:
    """Execute a read-only SELECT against BigQuery. Auto-qualifies table names via CS."""
    blocked = ("INSERT", "UPDATE", "DELETE", "DROP", "MERGE", "TRUNCATE", "CREATE")
    if any(kw in sql.upper() for kw in blocked):
        return [{"error": "Only read-only SELECT queries are allowed."}]
    sql = _qualify_table_names(sql)
    try:
        rows = _BQ.query(sql).result()
        return [_serialize(dict(r)) for r in rows]
    except Exception as e:
        return [{"error": str(e)}]


def _cs_table(table_name: str) -> str:
    """Resolve a fully-qualified BQ table reference via the Context Set."""
    schema = lookup_schema(table_name)
    return schema.get("bq_table") or _bq_ref(table_name)
