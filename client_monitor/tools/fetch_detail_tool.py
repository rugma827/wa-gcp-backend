"""fetch_detail_tool.py — reads raw entity data from Firestore wm_* collections.

GCP 1-to-1 equivalent of the original DynamoDB fetch_detail_tool.py.

AWS                              GCP
─────────────────────────────────────────────────────
boto3 DynamoDB query(pk=X)   →  Firestore .where("pk", "==", X)
wm_crm / wm_custodian /      →  same collection names in Firestore
  wm_kyc / wm_planning

fetch_detail(pk, sk) signature unchanged.
Returns JSON string — same contract as original.
"""

import json
import logging
import re

from client_monitor.tools.bq_tool import get_firestore

logger = logging.getLogger(__name__)

# Maps DynamoDB pk value → Firestore collection name (same as original ddb_table)
_PK_TO_COLLECTION: dict[str, str] = {
    "CLIENT":       "wm_crm",
    "KYC":          "wm_kyc",
    "INTERACTION":  "wm_crm",
    "NOTE":         "wm_crm",
    "DECISION":     "wm_crm",
    "LIFE_EVENT":   "wm_crm",
    "LIFE_CONTEXT": "wm_crm",
    "HOUSEHOLD":    "wm_crm",
    "EMPLOYER":     "wm_crm",
    "ACCOUNT":      "wm_custodian",
    "INSTRUMENT":   "wm_custodian",
    "HOLDING":      "wm_custodian",
    "ISSUER":       "wm_custodian",
    "GOAL":         "wm_planning",
    "IPS":          "wm_planning",
}


def _safe_sk(sk: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]", "", sk or "")


def _query_firestore(pk: str, sk: str | None = None) -> list[dict]:
    """Query Firestore collection for pk, optionally filtering by sk."""
    collection = _PK_TO_COLLECTION.get(pk.upper())
    if not collection:
        logger.warning("fetch_detail: unknown pk=%s", pk)
        return []
    try:
        fs = get_firestore()
        q = fs.collection(collection).where("pk", "==", pk.upper())
        if sk:
            q = q.where("sk", "==", sk)
        return [doc.to_dict() for doc in q.stream()]
    except Exception as e:
        logger.error("Firestore query failed pk=%s sk=%s: %s", pk, sk, e)
        return []


# ── Per-entity fetchers (mirror original DynamoDB fetchers) ──────────────────

def _get_client(sk: str) -> dict:
    """Fetch CLIENT + KYC fields for a client_id (sk)."""
    rows = _query_firestore("CLIENT", sk)
    result = rows[0] if rows else {}
    # Merge KYC fields on top (same as original two-table merge)
    kyc_rows = _query_firestore("KYC", sk)
    if kyc_rows:
        result.update({k: v for k, v in kyc_rows[0].items() if k not in ("pk", "sk")})
    return result


def _get_holdings(sk: str) -> list[dict]:
    """Fetch all HOLDINGs for a client_id (sk = client_id via account lookup)."""
    # sk here is client_id — find accounts first, then holdings
    accounts = _query_firestore("ACCOUNT")
    client_accounts = {a["sk"] for a in accounts if a.get("client_id") == sk}
    holdings = _query_firestore("HOLDING")
    client_holdings = [h for h in holdings if h.get("account_id") in client_accounts]
    # Enrich with instrument name
    instruments = {i["sk"]: i for i in _query_firestore("INSTRUMENT")}
    for h in client_holdings:
        inst = instruments.get(h.get("instrument_id"), {})
        h["fund_name"]  = inst.get("name", "")
        h["asset_class"] = inst.get("asset_class", "")
    return client_holdings


def _get_ips(sk: str) -> dict:
    """Fetch IPS for a client_id."""
    rows = _query_firestore("IPS")
    for r in rows:
        if r.get("client_id") == sk or r.get("sk", "").startswith(sk):
            return r
    return {}


def _get_goals(sk: str) -> list[dict]:
    """Fetch all GOALs for a client_id."""
    rows = _query_firestore("GOAL")
    return [r for r in rows if r.get("client_id") == sk]


def _get_interactions(sk: str) -> list[dict]:
    """Fetch recent INTERACTIONs for a client_id."""
    rows = _query_firestore("INTERACTION")
    client_rows = [r for r in rows if r.get("client_id") == sk]
    # Sort by date desc, limit 10
    client_rows.sort(key=lambda r: r.get("date", ""), reverse=True)
    return client_rows[:10]


def _get_by_pk(pk: str, sk: str) -> list[dict]:
    """Generic: fetch all docs with given pk, optionally filtered by sk."""
    rows = _query_firestore(pk, sk if sk else None)
    return rows


# ── Dispatch map ─────────────────────────────────────────────────────────────

_PK_MAP = {
    "CLIENT":       _get_client,
    "KYC":          _get_client,
    "HOLDING":      _get_holdings,
    "ACCOUNT":      _get_holdings,
    "IPS":          _get_ips,
    "GOAL":         _get_goals,
    "INTERACTION":  _get_interactions,
    "NOTE":         _get_interactions,
    "DECISION":     _get_interactions,
    "LIFE_EVENT":   lambda sk: _get_by_pk("LIFE_EVENT", sk),
    "LIFE_CONTEXT": lambda sk: _get_by_pk("LIFE_CONTEXT", sk),
    "HOUSEHOLD":    lambda sk: _get_by_pk("HOUSEHOLD", sk),
}


def fetch_detail(pk: str, sk: str) -> str:
    """Fetch entity data from Firestore wm_* collections.

    pk — entity type (CLIENT, HOLDING, IPS, GOAL, INTERACTION, KYC, ...)
    sk — client_id or specific record sk
    Returns JSON string — same contract as original DynamoDB version.
    """
    sk = _safe_sk(sk)
    fetcher = _PK_MAP.get(pk.upper())
    if not fetcher:
        logger.warning("fetch_detail: unknown pk=%s, falling back to generic", pk)
        fetcher = lambda s: _get_by_pk(pk.upper(), s)
    try:
        result = fetcher(sk)
        return json.dumps(result, default=str)
    except Exception as e:
        logger.error("fetch_detail failed pk=%s sk=%s: %s", pk, sk, e)
        return "{}"
