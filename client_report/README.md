# Wealth Advisory — GCP 1:1 Migration Reference (`wa-gcp-backend`)

> **Migration Scope:** Pure **1:1 framework-to-framework & service-to-service migration** to **Google Cloud Platform (GCP Enterprise)** for three backend modules from `wealth-integrated-main/Integrated/`:
> 1. **Module 1 (DONE & VERIFIED):** Client Report Generation (`client_report/`)
> 2. **Module 2 (NEXT):** Market Research (`market_research/`)
> 3. **Module 3 (LATER):** Client Impact Assessment (`client_impact/`)
>
> **Core Principle:** **Zero architecture changes.** Preserve existing FastAPI endpoints, request/response schemas, orchestrator flows, agent responsibilities, skill prompts, and business logic. Only replace AWS/non-GCP frameworks, SDKs, and managed services with their direct 1:1 GCP equivalents.
>
> **Repo Layout Note:** `wa-gcp-backend` has a **flat root layout** (no `Integrated/` wrapper directory). Modules sit directly at the repo root alongside `main.py`, `requirements.txt`, and `Dockerfile`.

---

## 1. 1:1 AWS / Legacy → GCP Service & Framework Mapping

| Layer | Original Stack (AWS / Local) | 1:1 GCP Target (Verified) | Notes |
|---|---|---|---|
| **Operational NoSQL DB** | Amazon DynamoDB / Local JSON | **Cloud Firestore (Native Mode)** | Pure operational document DB in `us-west1` (`(default)`). **Do NOT use BigQuery** (analytical/OLAP). |
| **Object / File Storage** | Amazon S3 / Local Disk (`temp/`, `output/`) | **Google Cloud Storage (GCS)** | Bucket `wa-client-reports-agentic-wealthadvisor` (`us-west1`). Use V4 signed URLs or blob streaming. |
| **LLM Platform** | Amazon Bedrock / AI Studio `GEMINI_API_KEY` | **Vertex AI (`gemini-3.5-flash-lite`)** | Authenticate via GCP Enterprise ADC (`GCP_PROJECT_ID=agentic-wealthadvisor`, `VERTEX_LOCATION=global`). |
| **Agent Framework (All 3 Modules)** | LangChain (`client_report`) / AWS Strands (`market_research`, `client_impact`) | **Google ADK (`google-adk`)** | `LlmAgent` + `Runner` + `InMemorySessionService`, keeping identical agent roles, tools, and prompts. |
| **Secrets & Config** | `.env` / AWS IAM Keys | **Cloud Secret Manager** + `.env` (local/Cloud Shell) | Use Application Default Credentials (ADC) in GCP; never commit keys or `.env`. |
| **Web API Runtime** | FastAPI + Uvicorn (EC2) | **FastAPI + Uvicorn** (Cloud Run / port `8080`) | Unchanged web framework and route contracts. |
| **Auth (Shared)** | Amazon Cognito + DynamoDB sessions | **Firebase / Identity Platform** (`auth_dependency.py`) | Already migrated in `wa-gcp-backend`; `SKIP_AUTH=true` for local/Cloud Shell testing. |
| **Market Data** | `yfinance`, Perplexity API | **Unchanged** | Cloud-agnostic external data providers. |

---

## 2. Verified GCP Environment & Gotchas

- **Project:** `agentic-wealthadvisor`
- **Firestore Region:** `us-west1` (`(default)` Native Mode database)
- **Vertex AI:** `VERTEX_LOCATION=global`, `VERTEX_MODEL_ID=gemini-3.5-flash-lite` (Note: `gemini-2.5-flash` returned `404 NOT_FOUND` in this project)
- **GCS Bucket:** `wa-client-reports-agentic-wealthadvisor` (`us-west1`)
- **`.gitignore` rule:** `*.json` is ignored globally to block credential files—use `git add -f` if you intentionally add seed/skill `.json` files (e.g., `market_research/skills/*.json`, `client_impact/skills/*.json`).
- **Dependencies:** `google-adk` requires `fastapi>=0.133.0,<1.0.0` and `google-api-python-client>=2.157.0`. Keep `cryptography<48,>=46.0.0` for `meeting_prep`'s `pyopenssl` compatibility.

```bash
# Verified .env for local / Cloud Shell testing
GCP_PROJECT_ID=agentic-wealthadvisor
GCP_LOCATION=us-west1
VERTEX_LOCATION=global
VERTEX_MODEL_ID=gemini-3.5-flash-lite
GCS_BUCKET=wa-client-reports-agentic-wealthadvisor
OBSERVABILITY_ENABLED=false
SKIP_AUTH=true
MORNING_NOTES_MCP_URL=http://127.0.0.1:7000
```

---

## 3. Git & Branching Workflow

- **One module per branch** (branch off `main`):
  - `feat/gcp-migrate-client-report` *(complete & verified)*
  - `feat/gcp-migrate-market-research` *(next)*
  - `feat/gcp-migrate-client-impact`
- **Keep diffs tightly scoped** to the active module directory (plus minimal additive changes in `main.py`, `requirements.txt`, `Dockerfile`).

---

## 4. Module 1 (Complete & Verified): Client Report Generation (`client_report/`)

- **Router:** `client_report/router.py` (prefix `/api`)
- **Config & ADK Runner:** `client_report/config/gcp_config.py` (`create_adk_agent`, `run_adk_agent`, `get_firestore_client`, `get_gcs_bucket`) — **use this as the reference pattern for Modules 2 & 3**
- **Orchestrator:** `client_report/core/orchestrator.py` (`ReportOrchestrator`)
- **State Manager:** `client_report/core/state_manager.py` (persists to Firestore `cr_sessions`)
- **Client Repository:** `client_report/services/client_repository.py` (reads Firestore `cr_clients`, `cr_holdings`, `cr_transactions`)
- **Seed Script:** `python -m client_report.scripts.seed_firestore`
- **Observability:** `client_report/observability/adk_adapter.py` (uses `RunStatus.COMPLETED` / `RunStatus.FAILED`)
- **Storage:** `POST /api/upload` → `gs://<GCS_BUCKET>/client_report/uploads/`; `OutputAgent` & `GET /api/download/{filename}` → `gs://<GCS_BUCKET>/client_report/reports/`

---

## 5. Module 2 (Next): Market Research (`market_research/`)

- **Source location (original repo):** `wealth-integrated-main/Integrated/market_research/`
- **Target location:** `wa-gcp-backend/market_research/`
- **Router:** `market_research/router.py` (prefix `/research`)
- **Endpoints:** `POST /research`, `GET /research/{report_id}`, `GET /research/{report_id}/docx`, `GET /research/{report_id}/pptx`, `GET /research/download/{s3_key:path}`, `GET /research/preview/{report_id}/{file_type}`
- **Agents (3):** `sector_reader.py`, `comps_spreader.py`, `note_writer.py` + `orchestrator.py` + 5 JSON skills in `skills/` *(remember `git add -f market_research/skills/`)*

### 1:1 GCP Migration Summary

| Current (AWS) | Files | 1:1 GCP Equivalent |
|---|---|---|
| AWS Strands `Agent` + `@tool` | `orchestrator.py`, `agents/*.py`, `tools/*.py` | **Google ADK** (`LlmAgent` + plain Python function tools, following `client_report/config/gcp_config.py`) preserving exact 3-agent sequence & 5 JSON skills |
| Bedrock / LiteLLM (`get_bedrock_model`) | `config.py`, `llm_provider.py` | **Vertex AI (`gemini-3.5-flash-lite`, `global`)** via GCP Enterprise ADC |
| DynamoDB `mr_reports` + GSIs (`query-index`, `sector-angle-index`) | `config.py`, `tools/db_tool.py` | **Cloud Firestore** collection `mr_reports` (remove `Decimal` conversion helpers; add Firestore indexes if querying `query_hash` or `sector`+`angle`) |
| S3 `mr-wealth-reports-*` + presigned URLs + streaming | `config.py`, `tools/s3_tool.py`, `router.py` | **Google Cloud Storage (GCS)** (`wa-client-reports-agentic-wealthadvisor`, prefix `market_research/reports/`) + V4 signed URLs + blob streaming for `/preview` |
| Local `input-docs/` reader | `tools/doc_reader_tool.py` | Local dir or **GCS** prefix `market_research/input-docs/` |
| `yfinance` | `tools/yfinance_tool.py` | Unchanged |

---

## 6. Module 3 (Later): Client Impact Assessment (`client_impact/`)

- **Source location (original repo):** `wealth-integrated-main/Integrated/client_impact/`
- **Target location:** `wa-gcp-backend/client_impact/`
- **Router:** `client_impact/router.py` (prefix `/cia`)
- **Endpoints:** `POST /cia/assess`, `POST /cia/assess-by-id`, `POST /cia/assess-latest`, `GET /cia/latest-run`, `GET /cia/events`, `GET /cia/report/{event_id}`
- **Agents (5):** `domain_analyst.py`, `client_screener.py`, `impact_evaluator.py`, `report_writer.py`, `mail_dispatcher.py` + `orchestrator.py` + 8 JSON skills in `skills/` *(remember `git add -f client_impact/skills/`)*

### 1:1 GCP Migration Summary

| Current (AWS) | Files | 1:1 GCP Equivalent |
|---|---|---|
| AWS Strands `Agent` + `@tool` | `orchestrator.py`, `agents/*.py`, `tools/*.py` | **Google ADK** + **Vertex AI (`gemini-3.5-flash-lite`, `global`)** preserving exact 5-agent pipeline & 8 JSON skills |
| DynamoDB `cia_market_events` (PK `event_id`, SK `sector`/`_meta`) | `tools/portfolio_db_tool.py` | **Cloud Firestore** `cia_market_events` (doc `{event_id}` + `sectors` subcollection or composite doc ID `{event_id}__{sector}`) |
| DynamoDB `ClientMaster`, `Holdings`, `FundMaster`, `IPS` | `tools/portfolio_db_tool.py` | **Cloud Firestore** collections `ClientMaster`, `Holdings` (`{client_id}__{fund_id}`), `FundMaster`, `IPS` |
| DynamoDB `cia_reports` (PK `event_id`, SK `client_id="_full"`) | `tools/report_store_tool.py`, `router.py` | **Cloud Firestore** collection `cia_reports` (doc ID `{event_id}`) |
| DynamoDB `cia_critical_event_flagging` (PK `run_date`, SK `event_id`) | `router.py` | **Cloud Firestore** collection `cia_critical_event_flagging` (query by `run_date`) |
| DynamoDB `cia_graph_events` (PK `pk`, SK `sk`) | `tools/graph_event_writer.py` | **Cloud Firestore** collection `cia_graph_events` |
| Perplexity API (`sonar-pro`) & `yfinance` | `fetch_events.py`, `tools/market_data_tool.py` | Unchanged |
