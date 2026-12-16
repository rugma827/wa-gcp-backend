"""shared/cs_tool.py — Scope-aware Dataplex catalog tool for all modules.

Drop-in replacement for client_monitor/tools/cs_tool.py.
Key difference: every public function accepts cs_id + scope params.
Entry names are resolved via cs_registry — no hardcoded entry group or table list.

Public API (unchanged signatures where possible):
  list_catalog_nodes(cs_id, scope?)     — BQ tables in scope
  lookup_schema(node_name, cs_id)       — schema + overview for one table
  lookup_context(table_names, cs_id, scope?, budget?) — LookupContext API
  lookup_catalog_rule(concept, scope?)  — rule entry from wealth-advisor-rules
  execute_bq_query(sql, cs_id?)         — read-only SELECT, auto-qualifies names
  _cs_table(table, cs_id)               — resolve fully-qualified BQ ref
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

from shared.cs_registry import (
    bq_entry_names,
    cs_entry_group_name,
    resolve_entry_names,
)

import os

_PROJECT  = os.getenv("GCP_PROJECT_ID", "agentic-wealthadvisor")
_LOCATION = os.getenv("DATAPLEX_LOCATION", "us-west1")
_BQ_DATASET = os.getenv("BQ_DATASET", "wealth_advisor")

_DEFAULT_CS    = "client-monitoring-cs"
_DEFAULT_SCOPE = "risk-detection"

logger = logging.getLogger(__name__)

_BQ      = bigquery.Client(project=_PROJECT)
_CATALOG = dataplex_v1.CatalogServiceClient()

_LOOKUP_URL = (
    f"https://dataplex.googleapis.com/v1"
    f"/projects/{_PROJECT}/locations/{_LOCATION}:lookupContext"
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
    return f"`{_PROJECT}.{_BQ_DATASET}.{table}`"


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


def _bq_entry_name(cs_id: str, table: str) -> str:
    eg = cs_entry_group_name(cs_id)
    return f"{eg}/entries/assets/bigquery/{_PROJECT}/{_BQ_DATASET}/{table}"


# ── Public API ────────────────────────────────────────────────────────────────

def list_catalog_nodes(cs_id: str = _DEFAULT_CS, scope: str = "") -> list[dict]:
    """List all BQ tables registered in the given CS."""
    cache_key = f"cs_list_nodes_{cs_id}"
    cached = _cache_get(cache_key)
    if cached:
        return cached

    eg_name = cs_entry_group_name(cs_id)
    try:
        stubs = list(
            _CATALOG.list_entries(
                request=ListEntriesRequest(parent=eg_name, page_size=200)
            )
        )
    except Exception as e:
        return [{"error": str(e)}]

    prefix = f"assets/bigquery/{_PROJECT}/{_BQ_DATASET}/"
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


def lookup_context(
    table_names: list[str],
    cs_id: str = _DEFAULT_CS,
    scope: str = "",
    context_budget: int = 12000,
) -> dict:
    """Call Dataplex LookupContext for the given tables + any rule/domain entries in scope.

    If scope is provided, the full scope entry list from the registry is used
    (BQ entries + rule/domain/lineage entries). Otherwise only the requested
    table_names are resolved as BQ entries.
    """
    table_names = [t.lower() for t in table_names]
    cache_key = f"cs_ctx_{cs_id}_{scope}_{'_'.join(sorted(table_names))}_{context_budget}"
    cached = _cache_get(cache_key)
    if cached and cached.get("context"):
        return cached

    if scope:
        # Full scope — registry provides the complete entry list
        entry_names = resolve_entry_names(cs_id, scope)
    else:
        # Table-only — just the requested BQ entries
        entry_names = [_bq_entry_name(cs_id, t) for t in table_names]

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


def lookup_schema(node_name: str, cs_id: str = _DEFAULT_CS) -> dict:
    """Look up schema for a BQ table via the catalog."""
    cache_key = f"cs_schema_{cs_id}_{node_name.lower()}"
    cached = _cache_get(cache_key)
    if cached and cached.get("bq_table"):
        return cached

    ctx_result = lookup_context([node_name.lower()], cs_id=cs_id)
    if "error" in ctx_result:
        return {"error": ctx_result["error"]}

    cols = _parse_columns_from_yaml(ctx_result.get("context", ""))
    if not cols:
        tname = re.sub(r"[^A-Za-z0-9_]", "", node_name.lower())
        try:
            bq_cols = _BQ.query(
                f"SELECT column_name AS name, data_type AS type, is_nullable AS mode "
                f"FROM `{_PROJECT}.{_BQ_DATASET}.INFORMATION_SCHEMA.COLUMNS` "
                f"WHERE LOWER(table_name) = '{tname}' ORDER BY ordinal_position"
            ).result()
            cols = [{"name": r["name"], "type": r["type"], "mode": r["mode"]} for r in bq_cols]
        except Exception as e:
            logger.warning("INFORMATION_SCHEMA fallback failed for %s: %s", node_name, e)

    entry_name = _bq_entry_name(cs_id, node_name.lower())
    overview = _get_overview(entry_name)
    result = {
        "node_name": node_name.lower(),
        "bq_table": _bq_ref(node_name.lower()),
        "columns": cols,
        "overview": overview[:3000] if overview else "",
    }
    _cache_set(cache_key, result)
    return result


def lookup_catalog_rule(concept_name: str, cs_id: str = _DEFAULT_CS, scope: str = "") -> dict:
    """Look up a rule entry from wealth-advisor-rules entry group."""
    cache_key = f"cs_rule_{concept_name.lower()}"
    cached = _cache_get(cache_key)
    if cached:
        return cached

    keyword = concept_name.lower().replace("-", "_").replace(" ", "_")
    eg_name = cs_entry_group_name(cs_id)

    try:
        stubs = list(
            _CATALOG.list_entries(
                request=ListEntriesRequest(parent=eg_name, page_size=50)
            )
        )
    except Exception as e:
        return {"error": str(e)}

    best_content, best_entry_id, best_score = "", "", -1
    for stub in stubs:
        entry_id = stub.name.split("/entries/")[-1]
        content = _get_overview(stub.name)
        if not content:
            continue
        score = (
            (100 if keyword.replace("_", "-") == entry_id or keyword == entry_id else 0)
            + (10 if keyword in content.lower() else 0)
            + sum(1 for p in keyword.split("_") if p and p in content.lower())
        )
        if score > best_score:
            best_score, best_content, best_entry_id = score, content, entry_id

    if not best_content:
        return {"error": f"No rule entry found for '{concept_name}'"}

    result = {
        "scenario_id": keyword,
        "display_name": keyword.replace("_", " ").title(),
        "description": best_content,
        "source_entry": best_entry_id,
    }
    _cache_set(cache_key, result)
    return result


def _qualify_table_names(sql: str, cs_id: str) -> str:
    if f"{_PROJECT}.{_BQ_DATASET}" in sql:
        return sql
    nodes = list_catalog_nodes(cs_id)
    table_map = {n["node_name"]: n["bq_table"] for n in nodes if n.get("bq_table")}

    def replacer(m):
        kw, tname = m.group(1), m.group(2).strip("`")
        return f"{kw} {table_map.get(tname, _bq_ref(tname))}"

    return re.sub(r"\b(FROM|JOIN)\s+`?(\w+)`?", replacer, sql, flags=re.IGNORECASE)


def execute_bq_query(sql: str, cs_id: str = _DEFAULT_CS) -> list[dict]:
    """Execute a read-only SELECT against BigQuery. Auto-qualifies table names."""
    blocked = ("INSERT", "UPDATE", "DELETE", "DROP", "MERGE", "TRUNCATE", "CREATE")
    if any(kw in sql.upper() for kw in blocked):
        return [{"error": "Only read-only SELECT queries are allowed."}]
    sql = _qualify_table_names(sql, cs_id)
    try:
        rows = _BQ.query(sql).result()
        return [_serialize(dict(r)) for r in rows]
    except Exception as e:
        return [{"error": str(e)}]


def _cs_table(table_name: str, cs_id: str = _DEFAULT_CS) -> str:
    """Resolve a fully-qualified BQ table reference via the catalog."""
    schema = lookup_schema(table_name, cs_id=cs_id)
    return schema.get("bq_table") or _bq_ref(table_name)
