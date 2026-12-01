# Wealth Advisory — GCP 1:1 Migration Reference (`Integrated/` Modules)

> **Migration Scope:** Pure **1:1 framework-to-framework & service-to-service migration** to **Google Cloud Platform (GCP Enterprise)** for three backend modules inside `Integrated/`:
> 1. **Module 1 (Active Focus):** Client Report Generation (`Integrated/client_report/`)
> 2. **Module 2 (Next):** Market Research (`Integrated/market_research/`)
> 3. **Module 3 (Next):** Client Impact Assessment (`Integrated/client_impact/`)
>
> **Core Principle:** **Zero architecture changes.** Preserve existing FastAPI endpoints, request/response schemas, orchestrator flows, agent responsibilities, skill prompts, and business logic. Only replace AWS/non-GCP frameworks, SDKs, and managed services with their direct 1:1 GCP equivalents.

---

## 1. 1:1 AWS / Legacy → GCP Service & Framework Mapping

| Layer | Current Stack (AWS / Local) | 1:1 GCP Target | Notes |
|---|---|---|---|
| **Operational NoSQL DB** | Amazon DynamoDB / Local JSON | **Cloud Firestore (Native Mode)** | Pure operational document DB. **Do NOT use BigQuery** (analytical/OLAP). |
| **Object / File Storage** | Amazon S3 / Local Disk (`temp/`, `output/`) | **Google Cloud Storage (GCS)** | Replace S3 presigned URLs with GCS V4 signed URLs. |
| **LLM Platform** | Amazon Bedrock / AI Studio `GEMINI_API_KEY` | **Vertex AI (Gemini)** | Authenticate via GCP Enterprise ADC / Service Account (`GCP_PROJECT_ID`, `GCP_LOCATION`). |
| **Agent Framework (Module 1)** | LangChain (`langchain-google-genai`) | **LangChain on Vertex AI** (`langchain-google-vertexai` / `ChatGoogleGenerativeAI(..., vertexai=True)`) | Keep exact 8-step orchestrator & agent classes. |
| **Agent Framework (Modules 2 & 3)** | AWS Strands Agents (`strands-agents`) | **Google ADK** (Agent Development Kit) | Keep identical agent roles, tools, and JSON skill prompts. |
| **Secrets & Config** | `.env` / AWS IAM Keys | **Cloud Secret Manager** + `.env` (local dev) | Use Application Default Credentials (ADC) in GCP; never commit keys. |
| **Web API Runtime** | FastAPI + Uvicorn (EC2) | **FastAPI + Uvicorn** (Cloud Run / GCE) | Unchanged web framework and route contracts. |
| **Auth (Shared — Later)** | Amazon Cognito + DynamoDB sessions | **Identity Platform** + **Cloud Firestore** | Out of scope for Module 1 initial branch unless requested. |
| **Market Data** | `yfinance`, Perplexity API | **Unchanged** | Cloud-agnostic external data providers. |

---

## 2. Git & Branching Workflow

Because this migration is being executed in a teammate's separate GCP repository on a dedicated feature branch before merging:

- **One module per branch** (start with Module 1):
  - `feat/gcp-migrate-client-report` *(current)*
  - `feat/gcp-migrate-market-research`
  - `feat/gcp-migrate-client-impact`
- **Keep diffs tightly scoped** to the active module directory (plus `requirements.txt` / `.env.example` additions as needed) to avoid merge conflicts with teammates working on other modules or shared `main.py`.
- **Do not refactor unrelated modules** or modify API contracts consumed by `frontend/`.

---

## 3. Module 1 (Active Focus): Client Report Generation (`Integrated/client_report/`)

### 3.1 Current Architecture (Preserved 1:1)

- **Router:** `Integrated/client_report/router.py` (prefix `/api`, tag `Client Report Generation`)
- **Orchestrator:** `Integrated/client_report/core/orchestrator.py` (`ReportOrchestrator`)
- **State Manager:** `Integrated/client_report/core/state_manager.py` (`WorkflowState`, `StateManager`)
- **Workflow Schema:** `Integrated/client_report/core/report_schema.py` (8-step dependency graph)

#### 8-Step Agent Pipeline

| Step | Name | Agent Class | File | LLM Used? | Key Dependencies |
|---|---|---|---|---|---|
| 0 | Intent & Routing | `PlannerAgent` | `agents/planner_agent.py` | Yes (Gemini) | LangChain + Observability |
| 1 | `report_parameters` | `ParametersAgent` (+ `ClientLookupAgent`) | `agents/parameters_agent.py`, `agents/client_lookup_agent.py` | Yes (Gemini) | `ClientRepository`, `enhanced_excel_parser.py` |
| 2 | `performance_summary` | `PerformanceAgent` | `agents/performance_agent.py` | Yes (Gemini) | `PriceCache` (`yfinance` batch), `functions/performance.py` |
| 3 | `allocation_overview` | `AllocationAgent` | `agents/allocation_agent.py` | No | `functions/allocation.py`, `services/chart_service.py` |
| 4 | `holdings_detail` | `HoldingsAgent` | `agents/holdings_agent.py` | No | `PriceCache` |
| 5 | `market_commentary` | `CommentaryAgent` (+ `MarketCommentaryAgent`) | `agents/commentary_agent.py`, `agents/market_commentary_agent.py` | Yes (Gemini) | `yfinance` news, Gemini narrative |
| 6 | `activity_summary` | `ActivityAgent` | `agents/activity_agent.py` | No | `functions/advanced_calculations.py` |
| 7 | `planning_notes` | `PlanningAgent` | `agents/planning_agent.py` | Yes (Gemini) | Client goals, risk profile |
| 8 | `output` | `OutputAgent` | `agents/output_agent.py` | No | Jinja2 (`templates/report/base.html`), `pdfkit` / `wkhtmltopdf` |

#### Exposed API Endpoints (Must Remain Unchanged)

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/session/create` | Create report generation session |
| `GET` | `/api/session/{session_id}` | Get workflow state & progress |
| `POST` | `/api/session/{session_id}/mode` | Toggle `normal` / `research` mode |
| `POST` | `/api/upload` | Upload portfolio Excel/CSV file |
| `WS` | `/api/ws/chat/{session_id}` | Interactive WebSocket report chat & live status |
| `POST` | `/api/chat/{session_id}` | HTTP fallback for chat |
| `GET` | `/api/clients` | List all active clients |
| `GET` | `/api/clients/{client_name}` | Get client profile by name/ID |
| `GET` | `/api/download/{filename}` | Download generated PDF report |
| `POST` | `/api/research/{session_id}` | Proxy equity research query to `MORNING_NOTES_MCP_URL` |
| `POST` | `/api/debug/save-response` | Save debug LLM response JSON |

### 3.2 Exact 1:1 GCP Migration Inventory for `client_report/`

| Component | Current Implementation | Exact Files | 1:1 GCP Target |
|---|---|---|---|
| **LLM Instantiation** | `ChatGoogleGenerativeAI(model="gemini-2.5-flash", google_api_key=os.getenv("GEMINI_API_KEY"))` duplicated in 8 files | `core/orchestrator.py`, `agents/planner_agent.py`, `agents/parameters_agent.py`, `agents/client_lookup_agent.py`, `agents/performance_agent.py`, `agents/commentary_agent.py`, `agents/market_commentary_agent.py`, `agents/planning_agent.py` | **Vertex AI** via centralized helper (e.g., `client_report/config/gcp_config.py`) returning `ChatVertexAI` (or `ChatGoogleGenerativeAI` with `vertexai=True`) using GCP Enterprise ADC (`GCP_PROJECT_ID`, `GCP_LOCATION`, `VERTEX_MODEL_ID`). |
| **Client Registry, Holdings & Transactions** | Local JSON files (`data/clients_registry.json`, `data/holdings/*.json`, `data/transactions/*.json`) | `services/client_repository.py` | **Cloud Firestore** collections (`cr_clients`, `cr_holdings`, `cr_transactions`). Preserve all `ClientRepository` method signatures; include a one-time seed script to upload `data/*.json` into Firestore. |
| **Uploaded Files & Generated PDFs** | Local filesystem (`client_report/temp/` for uploads, `output/reports/` for PDFs) | `router.py` (`/upload`, `/download/{filename}`), `agents/output_agent.py` | **Google Cloud Storage (GCS)** bucket (`GCS_BUCKET`, prefixes `client_report/uploads/` and `client_report/reports/`). Fix the existing path mismatch where `output_agent.py` writes to repo-root `output/reports/` while `router.py` reads from `client_report/output/reports/`. |
| **Session State** | In-memory dict `self.states` | `core/state_manager.py` | **Cloud Firestore** (`cr_sessions` collection) or in-memory with Firestore write-through (preserves `WorkflowState` API and supports multi-worker/Cloud Run). |
| **Hardcoded Research URL** | Hardcoded `http://127.0.0.1:7000/process_message` | `core/orchestrator.py` (line 416) | Read from `os.getenv("MORNING_NOTES_MCP_URL", "http://127.0.0.1:7000")` (matching `router.py`). |
| **Observability** | `LangChainObservabilityAdapter` (Langfuse + `CONTROL_PLANE_URL`) | `observability/connector.py`, `observability/langchain_adapter.py` | Keep cloud-agnostic & toggleable via `OBSERVABILITY_ENABLED=false` during migration; optional Cloud Logging. |
| **PDF Rendering** | `pdfkit` + `wkhtmltopdf` + Jinja2 | `services/pdf_generator.py`, `templates/report/base.html` | Keep as-is; ensure `wkhtmltopdf` is installed in the GCP container image (`apt-get install -y wkhtmltopdf`). |

### 3.3 Target Environment Variables (Module 1)

```bash
# GCP Enterprise Project
GCP_PROJECT_ID=<your-gcp-project-id>
GCP_LOCATION=us-central1
VERTEX_MODEL_ID=gemini-2.5-flash

# Cloud Firestore (uses ADC; optional database name)
FIRESTORE_DATABASE=(default)
CR_COLLECTION_CLIENTS=cr_clients
CR_COLLECTION_HOLDINGS=cr_holdings
CR_COLLECTION_TRANSACTIONS=cr_transactions
CR_COLLECTION_SESSIONS=cr_sessions

# Google Cloud Storage
GCS_BUCKET=<your-wealth-advisor-gcs-bucket>
GCS_SIGNED_URL_EXPIRY=3600

# External / Optional
MORNING_NOTES_MCP_URL=http://127.0.0.1:7000
OBSERVABILITY_ENABLED=false
DEFAULT_BENCHMARK=SPY
```

---

## 4. Module 2 (Next): Market Research (`Integrated/market_research/`)

- **Router:** `Integrated/market_research/router.py` (prefix `/research`)
- **Endpoints:** `POST /research`, `GET /research/{report_id}`, `GET /research/{report_id}/docx`, `GET /research/{report_id}/pptx`, `GET /research/download/{s3_key:path}`, `GET /research/preview/{report_id}/{file_type}`
- **Agents (3):** `sector_reader.py`, `comps_spreader.py`, `note_writer.py` + `orchestrator.py` + 5 JSON skills in `skills/`

### 1:1 GCP Migration Summary

| Current (AWS) | Files | 1:1 GCP Equivalent |
|---|---|---|
| AWS Strands `Agent` + `@tool` | `orchestrator.py`, `agents/*.py`, `tools/*.py` | **Google ADK** (`LlmAgent` / function tools) preserving exact 3-agent sequence & 5 JSON skills |
| Bedrock / LiteLLM (`get_bedrock_model`) | `config.py`, `Integrated/llm_provider.py` | **Vertex AI** (Gemini via GCP Enterprise ADC) |
| DynamoDB `mr_reports` + GSIs (`query-index`, `sector-angle-index`) | `config.py`, `tools/db_tool.py` | **Cloud Firestore** collection `mr_reports` + composite indexes (`query_hash`, `sector`+`angle`+`generated_at`). Remove `Decimal` conversion helpers. |
| S3 `mr-wealth-reports-*` + presigned URLs + streaming | `config.py`, `tools/s3_tool.py`, `router.py` | **Google Cloud Storage (GCS)** (`gcs_tool.py`) + V4 signed URLs + blob streaming for `/preview` |
| Local `input-docs/` reader | `tools/doc_reader_tool.py` | Local dir or **GCS** prefix `input-docs/` |
| `yfinance` | `tools/yfinance_tool.py` | Unchanged |

---

## 5. Module 3 (Next): Client Impact Assessment (`Integrated/client_impact/`)

- **Router:** `Integrated/client_impact/router.py` (prefix `/cia`)
- **Endpoints:** `POST /cia/assess`, `POST /cia/assess-by-id`, `POST /cia/assess-latest`, `GET /cia/latest-run`, `GET /cia/events`, `GET /cia/report/{event_id}`
- **Agents (5):** `domain_analyst.py`, `client_screener.py`, `impact_evaluator.py`, `report_writer.py`, `mail_dispatcher.py` + `orchestrator.py` + 8 JSON skills in `skills/`

### 1:1 GCP Migration Summary

| Current (AWS) | Files | 1:1 GCP Equivalent |
|---|---|---|
| AWS Strands `Agent` + `@tool` | `orchestrator.py`, `agents/*.py`, `tools/*.py` | **Google ADK** preserving exact 5-agent pipeline & 8 JSON skills |
| Bedrock / LiteLLM (`get_bedrock_model`, `get_haiku_model`) | `config.py` | **Vertex AI** (Gemini via GCP Enterprise ADC) |
| DynamoDB `cia_market_events` (PK `event_id`, SK `sector`/`_meta`) | `tools/portfolio_db_tool.py` | **Cloud Firestore** `cia_market_events` (doc `{event_id}` + `sectors` subcollection or composite doc ID `{event_id}__{sector}`) |
| DynamoDB `ClientMaster`, `Holdings`, `FundMaster`, `IPS` | `tools/portfolio_db_tool.py` | **Cloud Firestore** collections `ClientMaster`, `Holdings` (`{client_id}__{fund_id}`), `FundMaster`, `IPS` |
| DynamoDB `cia_reports` (PK `event_id`, SK `client_id="_full"`) | `tools/report_store_tool.py`, `router.py` | **Cloud Firestore** collection `cia_reports` (doc ID `{event_id}`) |
| DynamoDB `cia_critical_event_flagging` (PK `run_date`, SK `event_id`) | `router.py` | **Cloud Firestore** collection `cia_critical_event_flagging` (query by `run_date`) |
| DynamoDB `cia_graph_events` (PK `pk`, SK `sk`, auto-created) | `tools/graph_event_writer.py` | **Cloud Firestore** collection `cia_graph_events` (no table creation needed) |
| Perplexity API (`sonar-pro`) & `yfinance` | `fetch_events.py`, `tools/market_data_tool.py` | Unchanged |

---

## 6. Local Development & Verification (GCP Enterprise)

```bash
# 1. Authenticate with GCP Enterprise ADC
gcloud auth application-default login
gcloud config set project <your-gcp-project-id>

# 2. Install dependencies
cd Integrated
pip install -r requirements.txt

# 3. Start backend
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1 --ws wsproto
```

### Module 1 Smoke Test Checklist
1. `GET /health` returns `"client_report"` in `modules`.
2. `GET /api/clients` returns clients from Firestore.
3. `POST /api/session/create` returns a valid `session_id`.
4. `POST /api/chat/{session_id}` (or `WS /api/ws/chat/{session_id}`) runs the 8-step pipeline via Vertex AI without `GEMINI_API_KEY`.
5. `POST /api/upload` stores file in GCS and parses holdings/transactions.
6. `GET /api/download/{filename}` retrieves the generated PDF from GCS.
