# Client Impact Assessment (`client_impact`) — GCP 1:1 Migration Guide & Troubleshooting

> **Repo:** `https://github.com/rugma827/wa-gcp-backend`  
> **Branch:** `feat/gcp-migrate-client-impact`  
> **GCP Project:** `agentic-wealthadvisor` (Firestore: `(default)` in `us-west1`, Vertex AI: `global` / `gemini-3.5-flash-lite`)  
> **Migration Rule:** Pure **1:1 migration** (zero architecture or API contract changes). Uses **Google ADK + Vertex AI** and **Cloud Firestore** only (no BigQuery, no GCS/S3, no SES).

---

## 1. What Was Migrated (Before vs. After)

| Component | Before (AWS `Integrated/client_impact`) | After (GCP `wa-gcp-backend/client_impact`) |
|---|---|---|
| **Agent Framework** | AWS Strands (`strands.Agent`, `@tool`) | **Google ADK** (`LlmAgent`, `Runner`, `InMemorySessionService`, plain Python function tools) |
| **LLM Backend** | Amazon Bedrock / LiteLLM (`get_bedrock_model`, `get_haiku_model`) | **Vertex AI (`gemini-3.5-flash-lite`, `VERTEX_LOCATION=global`)** via GCP Enterprise ADC |
| **Database (8 tables)** | Amazon DynamoDB (`boto3`, `Decimal` wrappers) | **8 Cloud Firestore collections** (native Python floats/ints) |
| **Token Logging** | `from token_logger import log_tokens` (missing in `wa-gcp-backend`) | Structured Python `logger.info(...)` |
| **Async / Threading Safety** | Sync `cia_orchestrator` called directly in `async def` routes | Loop-safe `run_adk_agent_sync()` in `config.py` + `asyncio.to_thread(cia_orchestrator, ...)` in `router.py` |
| **Unchanged** | `orchestrator.py`, `models.py`, `fetch_events.py` (Perplexity `sonar-pro`), `yfinance` calls, 8 JSON skills in `skills/`, 6 `/cia/*` routes | **100% Preserved** |

---

## 2. Module File Map

- **`config.py`**: GCP Enterprise env vars (`GCP_PROJECT_ID`, `GCP_LOCATION`, `VERTEX_LOCATION`, `VERTEX_MODEL_ID`), lazy `get_firestore_client()`, `create_adk_agent()`, loop-safe/thread-safe `run_adk_agent_sync()`, and all domain/risk constants (`SECTOR_ETFS`, `SCENARIO_MULTIPLIERS`, `RISK_TOLERANCE_THRESHOLDS`, `TARGET_ALLOCATIONS`, VIX/S&P 500 constants).
- **`orchestrator.py`**: Plain Python `cia_orchestrator(event)` routing sequentially through the 5 sub-agents and persisting the final `CIAReport`.
- **`router.py`** (prefix `/cia`):
  - `POST /cia/assess` — Assess a supplied event payload (returns cached report if already stored)
  - `POST /cia/assess-by-id` — Look up event in `cia_market_events` and run pipeline (returns cached report if already stored)
  - `POST /cia/assess-latest` — Fetch live events via Perplexity (`PERPLEXITY_API_KEY`), store in `cia_critical_event_flagging`, run pipeline, write `cia_graph_events`
  - `GET /cia/latest-run` — Return cached results from today's `/assess-latest` run
  - `GET /cia/events` — List all `_meta` events from `cia_market_events`
  - `GET /cia/report/{event_id}` — Fetch stored `CIAReport` from `cia_reports`
- **`agents/` (5 Google ADK sub-agents)**:
  1. `domain_analyst.py` — `LlmAgent(tools=[])`, skill `domain_tagger.json`
  2. `client_screener.py` — `LlmAgent(tools=[get_all_clients, get_client_holdings, get_fund_details])`, skills `portfolio_reader.json` + `exposure_calculator.json`
  3. `impact_evaluator.py` — `ThreadPoolExecutor` per-client math (`loss_estimator_tool`, `severity_classifier_tool`, `market_data_tool`) + 2 `LlmAgent(tools=[])` calls (fund-to-domain mapping + `impact_narrative.json`)
  4. `report_writer.py` — Aggregates totals/severity in Python + `LlmAgent(tools=[])` (`report_assembler.json`) for summary & portfolio narrative
  5. `mail_dispatcher.py` — Conditional `LlmAgent(tools=[])` (`email_composer.json`) when any client is `HIGH` or `CRITICAL` (composes drafts only; no SES)
- **`tools/`**:
  - `portfolio_db_tool.py` — Firestore reads for `cia_market_events`, `cia_client_master`, `cia_holdings`, `cia_fund_master`, `cia_ips`
  - `report_store_tool.py` — Firestore read/write for `cia_reports/{event_id}`
  - `graph_event_writer.py` — Firestore batch clear/write for `cia_graph_events/{event_id}`
  - `loss_estimator_tool.py`, `market_data_tool.py`, `severity_classifier_tool.py` — Pure Python calculation / `yfinance` functions (`@tool` / `strands` removed)
- **`data/` & `scripts/seed_firestore.py`**:
  - 5 seed JSON files (`cia_client_master_v2.json`, `cia_fund_master_v2.json`, `cia_holdings_v2.json`, `cia_ips_v2.json`, `cia_market_events_v2.json`) and idempotent Firestore seeder (`python -m client_impact.scripts.seed_firestore`).

---

## 3. Firestore Collections Schema

| Collection (Env Var) | Doc ID | Query Pattern |
|---|---|---|
| `cia_client_master` (`TABLE_CLIENT_MASTER`) | `{client_id}` | Stream all |
| `cia_fund_master` (`TABLE_FUND_MASTER`) | `{fund_id}` | Direct get by `fund_id` |
| `cia_holdings` (`TABLE_HOLDINGS`) | `{client_id}__{fund_id}` | `where("client_id", "==", client_id)` |
| `cia_ips` (`TABLE_IPS`) | `{client_id}` | Direct get by `client_id` |
| `cia_market_events` (`TABLE_MARKET_EVENTS`) | `{event_id}__{sector}` | `where("event_id", "==", ...)` / `where("sector", "==", "_meta")` |
| `cia_reports` (`TABLE_CIA_REPORTS`) | `{event_id}` | Direct get/set by `event_id` |
| `cia_critical_event_flagging` (`TABLE_CRITICAL_FLAGGING`) | `{run_date}__{event_id}` | `where("run_date", "==", run_date)` |
| `cia_graph_events` (`TABLE_GRAPH_EVENTS`) | `{event_id}` | Batch clear & set |

---

## 4. Environment Variables (`.env`)

```bash
GCP_PROJECT_ID=agentic-wealthadvisor
GCP_LOCATION=us-west1
VERTEX_LOCATION=global
VERTEX_MODEL_ID=gemini-3.5-flash-lite
SKIP_AUTH=true
# Optional — only needed for POST /cia/assess-latest and GET /cia/latest-run
PERPLEXITY_API_KEY=<your_perplexity_key>
```

---

## 5. Cloud Shell Setup & Smoke Test Commands

### Shell 1 (Setup, Seed & Run Server)
```bash
cd ~/wa-gcp-backend
git fetch origin && git checkout feat/gcp-migrate-client-impact
pip install -r requirements.txt
pip install "cryptography<48,>=46.0.0"
python -m client_impact.scripts.seed_firestore
pkill -f uvicorn; python -m uvicorn main:app --host 0.0.0.0 --port 8080 --workers 1
```

### Shell 2 (Smoke Tests)
```bash
curl http://localhost:8080/health; echo ""
curl http://localhost:8080/cia/events; echo ""
curl -X POST http://localhost:8080/cia/assess-by-id -H "Content-Type: application/json" -d '{"event_id":"evt_2026_hormuz_oil_crisis"}'; echo ""
curl http://localhost:8080/cia/report/evt_2026_hormuz_oil_crisis; echo ""
```

---

## 6. Known Gotchas & Troubleshooting (for Antigravity / Developers)

1. **`AttributeError: module 'lib' has no attribute 'GEN_EMAIL'` on startup:** Caused by `meeting_prep` importing `googleapiclient` → `pyopenssl` when `cryptography>=48` is installed. Fix: `pip install "cryptography<48,>=46.0.0"`.
2. **`404 NOT_FOUND` on Vertex AI model:** Ensure `.env` uses `VERTEX_LOCATION=global` and `VERTEX_MODEL_ID=gemini-3.5-flash-lite` (do not use `gemini-2.5-flash`).
3. **`FileNotFoundError` for `skills/*.json` or `data/*.json`:** Root `.gitignore` ignores `*.json` to protect credentials. Always stage new JSON files with `git add -f client_impact/skills/ client_impact/data/`.
4. **Numeric string types in seeded Firestore docs:** Seed files (`cia_market_events_v2.json`, `cia_client_master_v2.json`, etc.) contain some numeric fields as strings (e.g., `"price_move_pct": "-3"`, `"severity_score": "9"`). If any math tool throws a `TypeError` on string arithmetic, cast to `float(...)` / `int(...)` where read (or normalize in `seed_firestore.py`).
5. **`POST /cia/assess-latest` returns empty or 500:** Requires `PERPLEXITY_API_KEY` in `.env` (uses `https://api.perplexity.ai/chat/completions`, model `sonar-pro`).
6. **Re-running `/cia/assess-by-id` after a failed/partial test:** Cached reports live in Firestore `cia_reports/{event_id}`. Delete that document in Firestore Console (or via script) if you want to force a fresh pipeline run for the same `event_id`.
