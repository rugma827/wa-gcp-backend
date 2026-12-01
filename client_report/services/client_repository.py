"""
Client Repository - Manages client data from Cloud Firestore (Native Mode).
"""
import json
import logging
import os
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional

from client_report.config.gcp_config import (
    CR_COLLECTION_CLIENTS,
    CR_COLLECTION_HOLDINGS,
    CR_COLLECTION_TRANSACTIONS,
    get_firestore_client,
)

logger = logging.getLogger(__name__)


class ClientRepository:
    """Manages client portfolio data backed by Cloud Firestore."""

    def __init__(self, data_dir: str = None):
        if data_dir is None:
            self.data_dir = Path(__file__).resolve().parent.parent / "data"
        else:
            self.data_dir = Path(data_dir)
        self.clients: List[Dict] = []
        self.clients_by_id: Dict[str, Dict] = {}
        self.clients_by_name: Dict[str, Dict] = {}
        self._loaded = False

    def _ensure_loaded(self):
        if not self._loaded:
            self.load_registry()

    def load_registry(self):
        """Load clients from Cloud Firestore (with optional local JSON fallback)."""
        self.clients = []
        self.clients_by_id = {}
        self.clients_by_name = {}

        try:
            db = get_firestore_client()
            docs = db.collection(CR_COLLECTION_CLIENTS).stream()
            self.clients = [doc.to_dict() for doc in docs if doc.exists]
        except Exception as exc:
            logger.warning("[ClientRepository] Firestore load_registry failed: %s", exc)
            if os.getenv("CR_LOCAL_FALLBACK", "false").lower() in ("1", "true", "yes"):
                self._load_registry_local()

        if not self.clients and os.getenv("CR_LOCAL_FALLBACK", "false").lower() in ("1", "true", "yes"):
            self._load_registry_local()

        for client in self.clients:
            client_id = client.get("client_id")
            if not client_id:
                continue
            self.clients_by_id[client_id] = client

            name_lower = client.get("name", "").lower()
            if name_lower:
                self.clients_by_name[name_lower] = client

            for variation in client.get("name_variations", []):
                self.clients_by_name[variation.lower()] = client

        self._loaded = True
        logger.info("[ClientRepository] Loaded %d clients", len(self.clients))

    def _load_registry_local(self):
        registry_path = self.data_dir / "clients_registry.json"
        if not registry_path.exists():
            return
        with open(registry_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.clients = data.get("clients", [])

    def find_client(self, name_or_id: str) -> Optional[Dict]:
        """Find client by name or ID with fuzzy matching."""
        self._ensure_loaded()
        if not name_or_id:
            return None

        search_key = name_or_id.lower().strip()

        # Exact match by ID (case-insensitive check as well)
        if search_key in self.clients_by_id:
            return self.clients_by_id[search_key]
        for cid, client in self.clients_by_id.items():
            if cid.lower() == search_key:
                return client

        # Exact match by name/variation
        if search_key in self.clients_by_name:
            return self.clients_by_name[search_key]

        # Fuzzy match — require both high overall similarity AND shared first token
        search_tokens = search_key.split()
        best_match = None
        best_score = 0.0

        for name, client in self.clients_by_name.items():
            score = SequenceMatcher(None, search_key, name).ratio()
            if score <= 0.75:
                continue
            name_tokens = name.split()
            if search_tokens and name_tokens and search_tokens[0] != name_tokens[0]:
                continue
            if score > best_score:
                best_score = score
                best_match = client

        if best_match:
            logger.info(
                "[ClientRepository] Fuzzy matched '%s' to '%s' (score: %.2f)",
                name_or_id,
                best_match.get("name"),
                best_score,
            )

        return best_match

    def get_holdings(self, client_id: str) -> Dict:
        """Load holdings document for client from Cloud Firestore."""
        self._ensure_loaded()
        try:
            db = get_firestore_client()
            doc = db.collection(CR_COLLECTION_HOLDINGS).document(client_id).get()
            if doc.exists:
                return doc.to_dict() or {}
        except Exception as exc:
            logger.warning("[ClientRepository] Firestore get_holdings failed for %s: %s", client_id, exc)

        if os.getenv("CR_LOCAL_FALLBACK", "false").lower() in ("1", "true", "yes"):
            client = self.clients_by_id.get(client_id)
            if client and "data_files" in client:
                holdings_path = self.data_dir / "holdings" / Path(client["data_files"]["holdings"]).name
                if holdings_path.exists():
                    with open(holdings_path, "r", encoding="utf-8") as f:
                        return json.load(f)
        return {}

    def get_transactions(self, client_id: str) -> List[Dict]:
        """Load transactions document for client from Cloud Firestore."""
        self._ensure_loaded()
        try:
            db = get_firestore_client()
            doc = db.collection(CR_COLLECTION_TRANSACTIONS).document(client_id).get()
            if doc.exists:
                data = doc.to_dict() or {}
                return data.get("transactions", [])
        except Exception as exc:
            logger.warning("[ClientRepository] Firestore get_transactions failed for %s: %s", client_id, exc)

        if os.getenv("CR_LOCAL_FALLBACK", "false").lower() in ("1", "true", "yes"):
            client = self.clients_by_id.get(client_id)
            if client and "data_files" in client:
                tx_path = self.data_dir / "transactions" / Path(client["data_files"]["transactions"]).name
                if tx_path.exists():
                    with open(tx_path, "r", encoding="utf-8") as f:
                        return json.load(f).get("transactions", [])
        return []

    def list_all_clients(self) -> List[Dict]:
        """Return all active clients."""
        self._ensure_loaded()
        return [c for c in self.clients if c.get("status") == "active"]

    def get_client_summary(self, client_id: str) -> str:
        """Get formatted client summary."""
        self._ensure_loaded()
        client = self.clients_by_id.get(client_id)
        if not client:
            return ""
        return f"{client['name']} (${client['aum']:,} AUM, {client['risk_profile']})"


# Global instance
client_repository = ClientRepository()
