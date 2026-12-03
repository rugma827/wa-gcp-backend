"""One-time idempotent script to seed CIA JSON data into Cloud Firestore.

Usage:
    python -m client_impact.scripts.seed_firestore
"""

import json
import re
from pathlib import Path
from typing import Any, Callable

from client_impact.config import (
    TABLE_CLIENT_MASTER,
    TABLE_FUND_MASTER,
    TABLE_HOLDINGS,
    TABLE_IPS,
    TABLE_MARKET_EVENTS,
    get_firestore_client,
)


_NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_PRESERVE_STRING_KEYS = {
    "client_id",
    "fund_id",
    "event_id",
    "activity_id",
    "performed_by",
    "symbol",
    "name",
    "title",
    "description",
    "source",
    "sector",
    "date",
    "timestamp",
    "last_updated",
    "updated_at",
    "created_at",
    "account_opened_date",
    "currency",
    "base_currency",
}


def _coerce_numerics(obj: Any, key: str | None = None) -> Any:
    """Recursively convert numeric string values to int/float, preserving IDs & dates."""
    if isinstance(obj, dict):
        return {k: _coerce_numerics(v, key=k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_coerce_numerics(v) for v in obj]
    if isinstance(obj, str) and key not in _PRESERVE_STRING_KEYS:
        s = obj.strip()
        if _NUMERIC_RE.match(s):
            return float(s) if "." in s else int(s)
    return obj


def _seed_collection(
    db,
    data_path: Path,
    collection_name: str,
    doc_id_fn: Callable[[dict], str],
) -> int:
    if not data_path.exists():
        print(f"[SKIP] Missing seed file: {data_path}")
        return 0

    with open(data_path, "r", encoding="utf-8") as f:
        items = json.load(f)

    col = db.collection(collection_name)
    batch = db.batch()
    count = 0

    for item in items:
        doc_id = doc_id_fn(item)
        batch.set(col.document(doc_id), _coerce_numerics(item))
        count += 1
        if count % 450 == 0:
            batch.commit()
            batch = db.batch()

    if count % 450 != 0:
        batch.commit()

    print(f"[SEED] {collection_name}: {count} documents written")
    return count


def seed() -> None:
    data_dir = Path(__file__).resolve().parent.parent / "data"
    db = get_firestore_client()

    _seed_collection(
        db,
        data_dir / "cia_client_master_v2.json",
        TABLE_CLIENT_MASTER,
        lambda item: item["client_id"],
    )
    _seed_collection(
        db,
        data_dir / "cia_fund_master_v2.json",
        TABLE_FUND_MASTER,
        lambda item: item["fund_id"],
    )
    _seed_collection(
        db,
        data_dir / "cia_holdings_v2.json",
        TABLE_HOLDINGS,
        lambda item: f"{item['client_id']}__{item['fund_id']}",
    )
    _seed_collection(
        db,
        data_dir / "cia_ips_v2.json",
        TABLE_IPS,
        lambda item: item["client_id"],
    )
    _seed_collection(
        db,
        data_dir / "cia_market_events_v2.json",
        TABLE_MARKET_EVENTS,
        lambda item: f"{item['event_id']}__{item['sector']}",
    )

    print("Done seeding CIA collections into Cloud Firestore.")


if __name__ == "__main__":
    seed()
