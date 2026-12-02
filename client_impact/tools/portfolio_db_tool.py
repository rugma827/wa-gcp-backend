"""Portfolio DB Tool — Cloud Firestore reads for client data & market events.

Firestore collections:
- cia_client_master: Doc ID = client_id
- cia_holdings: Doc ID = {client_id}__{fund_id} (field client_id indexed)
- cia_fund_master: Doc ID = fund_id
- cia_ips: Doc ID = client_id
- cia_market_events: Doc ID = {event_id}__{sector} (_meta row has sector="_meta")
"""

import json
from google.cloud.firestore_v1.base_query import FieldFilter

from client_impact.config import (
    TABLE_CLIENT_MASTER,
    TABLE_FUND_MASTER,
    TABLE_HOLDINGS,
    TABLE_IPS,
    TABLE_MARKET_EVENTS,
    get_firestore_client,
)


def get_event(event_id: str) -> str:
    """Fetch a market event from cia_market_events Firestore collection.

    Returns the _meta row (event summary) plus all sector impact rows.

    Args:
        event_id: The event identifier, e.g. 'evt_2026_hormuz_oil_crisis'

    Returns:
        JSON with event metadata and per-sector impacts.
    """
    db = get_firestore_client()
    docs = (
        db.collection(TABLE_MARKET_EVENTS)
        .where(filter=FieldFilter("event_id", "==", event_id))
        .stream()
    )
    items = [doc.to_dict() for doc in docs if doc.exists]

    if not items:
        return json.dumps({"error": f"Event not found: {event_id}"})

    meta = None
    sector_impacts = []
    for item in items:
        if item.get("sector") == "_meta":
            meta = item
        else:
            sector_impacts.append(item)

    return json.dumps({
        "event_id": event_id,
        "meta": meta,
        "sector_impacts": sector_impacts,
    })


def list_events() -> str:
    """List all available market events from cia_market_events Firestore collection.

    Returns only _meta rows (one per event) with summary info.

    Returns:
        JSON array of event summaries.
    """
    db = get_firestore_client()
    docs = (
        db.collection(TABLE_MARKET_EVENTS)
        .where(filter=FieldFilter("sector", "==", "_meta"))
        .stream()
    )
    items = [doc.to_dict() for doc in docs if doc.exists]
    return json.dumps(items)


def get_all_clients() -> str:
    """Fetch all clients from cia_client_master Firestore collection.

    Returns:
        JSON array of client profiles (client_id, name, age, risk_tolerance,
        total_aum, primary_objective, gender, etc.).
    """
    db = get_firestore_client()
    docs = db.collection(TABLE_CLIENT_MASTER).stream()
    items = [doc.to_dict() for doc in docs if doc.exists]
    return json.dumps(items)


def get_client_holdings(client_id: str) -> str:
    """Fetch all holdings for a client from cia_holdings Firestore collection.

    Args:
        client_id: The client identifier, e.g. 'C001'

    Returns:
        JSON array of holdings (fund_id, asset_class, current_value,
        cost_basis_total, units, current_price, actual_weight, target_weight,
        weight_drift, unrealized_pnl).
    """
    db = get_firestore_client()
    docs = (
        db.collection(TABLE_HOLDINGS)
        .where(filter=FieldFilter("client_id", "==", client_id))
        .stream()
    )
    items = [doc.to_dict() for doc in docs if doc.exists]
    return json.dumps(items)


def get_fund_details(fund_id: str) -> str:
    """Fetch fund details from cia_fund_master Firestore collection.

    Args:
        fund_id: Fund identifier, e.g. 'FSPGX'

    Returns:
        JSON with fund metadata (name, asset_class, symbol, benchmark_index, expense_ratio).
    """
    db = get_firestore_client()
    doc = db.collection(TABLE_FUND_MASTER).document(fund_id).get()
    if not doc.exists:
        return json.dumps({"error": f"Fund not found: {fund_id}"})
    return json.dumps(doc.to_dict())


def get_client_ips(client_id: str) -> str:
    """Fetch Investment Policy Statement constraints for a client from Firestore.

    Args:
        client_id: The client identifier, e.g. 'C001'

    Returns:
        JSON with IPS constraints (equity_target, bond_target, cash_target,
        max_sector_weight, drift_threshold_rebalance, max_single_fund_weight, etc.).
    """
    db = get_firestore_client()
    doc = db.collection(TABLE_IPS).document(client_id).get()
    if not doc.exists:
        return json.dumps({"error": f"IPS not found for client: {client_id}"})
    return json.dumps(doc.to_dict())


def get_event_sector_moves(event_id: str) -> str:
    """Fetch per-sector price moves for an event from cia_market_events Firestore collection.

    Returns only the sector rows (not _meta), each with sector, price_move_pct, direction.

    Args:
        event_id: The event identifier.

    Returns:
        JSON array of sector impact rows.
    """
    db = get_firestore_client()
    docs = (
        db.collection(TABLE_MARKET_EVENTS)
        .where(filter=FieldFilter("event_id", "==", event_id))
        .stream()
    )
    sector_rows = [
        doc.to_dict()
        for doc in docs
        if doc.exists and (doc.to_dict() or {}).get("sector") != "_meta"
    ]
    return json.dumps(sector_rows)
