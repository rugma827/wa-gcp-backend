import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env", override=True)


def _require_env(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return val


GCP_PROJECT_ID     = _require_env("GCP_PROJECT_ID")
GCP_LOCATION       = _require_env("GCP_LOCATION")
DATAPLEX_LOCATION  = os.getenv("DATAPLEX_LOCATION", "us-west1")
BQ_DATASET         = os.getenv("BQ_DATASET", "wealth_advisor")

GEMINI_MODEL_ID = os.getenv("GEMINI_MODEL_ID", "gemini-3.5-flash-lite")

def SKIP_DATA_SYNC() -> bool:
    return os.getenv("SKIP_DATA_SYNC", "false").lower() == "true"

def SKIP_MARKET_EVENTS() -> bool:
    return os.getenv("SKIP_MARKET_EVENTS", "false").lower() == "true"

SKILLS_DIR = Path(__file__).parent / "skills"

# Firestore collection names
FS_CIA_GRAPH_EVENTS  = "cia_graph_events"
FS_MONITOR_CACHE     = "monitor_run_cache"
FS_MONITOR_PROGRESS  = "monitor_progress"
