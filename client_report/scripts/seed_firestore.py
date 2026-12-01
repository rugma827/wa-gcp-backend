"""One-time idempotent script to seed client_report JSON data into Cloud Firestore.

Usage:
    python -m client_report.scripts.seed_firestore
"""

import json
from pathlib import Path

from client_report.config.gcp_config import (
    CR_COLLECTION_CLIENTS,
    CR_COLLECTION_HOLDINGS,
    CR_COLLECTION_TRANSACTIONS,
    get_firestore_client,
)


def seed() -> None:
    data_dir = Path(__file__).resolve().parent.parent / "data"
    registry_path = data_dir / "clients_registry.json"
    if not registry_path.exists():
        raise FileNotFoundError(f"Registry not found: {registry_path}")

    with open(registry_path, "r", encoding="utf-8") as f:
        registry = json.load(f)

    clients = registry.get("clients", [])
    db = get_firestore_client()

    for client in clients:
        client_id = client["client_id"]
        db.collection(CR_COLLECTION_CLIENTS).document(client_id).set(client)
        print(f"[SEED] Client -> {CR_COLLECTION_CLIENTS}/{client_id} ({client.get('name')})")

        holdings_rel = client.get("data_files", {}).get("holdings")
        if holdings_rel:
            holdings_path = data_dir / "holdings" / Path(holdings_rel).name
            if holdings_path.exists():
                with open(holdings_path, "r", encoding="utf-8") as hf:
                    holdings_data = json.load(hf)
                db.collection(CR_COLLECTION_HOLDINGS).document(client_id).set(holdings_data)
                print(f"[SEED] Holdings -> {CR_COLLECTION_HOLDINGS}/{client_id}")

        tx_rel = client.get("data_files", {}).get("transactions")
        if tx_rel:
            tx_path = data_dir / "transactions" / Path(tx_rel).name
            if tx_path.exists():
                with open(tx_path, "r", encoding="utf-8") as tf:
                    tx_data = json.load(tf)
                db.collection(CR_COLLECTION_TRANSACTIONS).document(client_id).set(tx_data)
                print(f"[SEED] Transactions -> {CR_COLLECTION_TRANSACTIONS}/{client_id}")

    print(f"Done. Seeded {len(clients)} clients into Firestore.")


if __name__ == "__main__":
    seed()
