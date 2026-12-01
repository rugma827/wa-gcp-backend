# AGENT.md — GCP 1:1 Migration Instructions

This file defines the **non-negotiable rules, constraints, service mappings, and verification steps** for any AI coding agent assisting with the GCP migration of the Wealth Advisory `Integrated/` modules.

---

## 1. Mission & Strict Boundaries

We are performing a **pure 1:1 migration** (framework-to-framework, service-to-service) of three modules inside `Integrated/` to **Google Cloud Platform (GCP Enterprise)**:

1. **Phase 1 (ACTIVE NOW):** `Integrated/client_report/` — Client Report Generation
2. **Phase 2 (LATER):** `Integrated/market_research/` — Market Research
3. **Phase 3 (LATER):** `Integrated/client_impact/` — Client Impact Assessment

### Hard Rules (NEVER Violate)
1. **NO Architecture Changes:** Do NOT redesign the agent topology, merge/split agents, change orchestration flow, alter step numbers/schemas, or rewrite business/financial math.
2. **NO API Contract Breaking Changes:** Preserve all FastAPI route prefixes, HTTP methods, WebSocket message payloads, query params, and Pydantic response models so `frontend/` works without changes.
3. **NO BigQuery:** Use **Cloud Firestore (Native Mode)** for all operational NoSQL data (replacing DynamoDB and local JSON stores). BigQuery is analytical and must NOT be used.
4. **GCP Enterprise Auth Only (ADC):** Use Application Default Credentials (`google.auth.default()` / Vertex AI SDK / Firestore client / GCS client). Do NOT hardcode credentials, service account JSON paths, or rely on personal AI Studio `GEMINI_API_KEY` for migrated Vertex AI calls.
5. **Branch Isolation:** We work on a separate branch in a shared team repo and will merge later. **Only touch files belonging to the active module** (currently `Integrated/client_report/`) plus minimal additive entries in `Integrated/requirements.txt` and `Integrated/.env.example`. Do NOT modify `main.py` or other modules unless explicitly instructed.
6. **Zero `boto3` in Migrated Modules:** Once a module is migrated, it must have zero imports or calls to `boto3`, `botocore`, `s3`, `dynamodb`, or `bedrock`.

---

## 2. Canonical 1:1 Service & Framework Mapping

| Source (AWS / Legacy) | Target (GCP Enterprise) | Python SDK / Package |
|---|---|---|
| Amazon DynamoDB | **Cloud Firestore (Native Mode)** | `google-cloud-firestore` |
| Amazon S3 (uploads, downloads, presigned URLs) | **Google Cloud Storage (GCS)** | `google-cloud-storage` |
| Amazon Bedrock / AI Studio `GEMINI_API_KEY` | **Vertex AI (Gemini)** | `google-genai` (with `vertexai=True`) / `langchain-google-vertexai` |
| LangChain (`ChatGoogleGenerativeAI` via API key) — *Module 1* | **LangChain on Vertex AI** (`ChatVertexAI` or `ChatGoogleGenerativeAI(..., vertexai=True)`) | `langchain-google-vertexai` (or `langchain-google-genai>=2.x` w/ Vertex) |
| AWS Strands Agents (`strands.Agent`, `@tool`) — *Modules 2 & 3* | **Google ADK** | `google-adk` |
| AWS Secrets Manager | **Cloud Secret Manager** (optional; `.env` for local) | `google-cloud-secret-manager` |
| `yfinance` / Perplexity / `pdfkit` / `python-docx` / `python-pptx` | **Keep unchanged** | Existing packages |

---

## 3. Phase 1 Playbook: `Integrated/client_report/` (Active Now)

When migrating `Integrated/client_report/`, execute these exact 1:1 swaps in order:

### Step 1 — Centralized GCP Config & Vertex AI Factory
- Create `Integrated/client_report/config/gcp_config.py` (reads `GCP_PROJECT_ID`, `GCP_LOCATION`, `VERTEX_MODEL_ID`, `FIRESTORE_DATABASE`, `GCS_BUCKET`, `GCS_SIGNED_URL_EXPIRY`, `MORNING_NOTES_MCP_URL`).
- Provide a factory function `get_vertex_llm(temperature: float = 0.0, model: str | None = None)` returning a Vertex AI-backed LangChain chat model using GCP Enterprise ADC.
- Provide lazy singletons `get_firestore_client()` and `get_gcs_bucket()`.

### Step 2 — Swap LLM Instantiation (8 Files, Zero Prompt Changes)
Replace `ChatGoogleGenerativeAI(model="gemini-2.5-flash", ..., google_api_key=os.getenv("GEMINI_API_KEY"))` with `get_vertex_llm(temperature=...)` in:
1. `Integrated/client_report/core/orchestrator.py`
2. `Integrated/client_report/agents/planner_agent.py`
3. `Integrated/client_report/agents/parameters_agent.py`
4. `Integrated/client_report/agents/client_lookup_agent.py`
5. `Integrated/client_report/agents/performance_agent.py`
6. `Integrated/client_report/agents/commentary_agent.py`
7. `Integrated/client_report/agents/market_commentary_agent.py`
8. `Integrated/client_report/agents/planning_agent.py`

> Preserve every `temperature`, prompt template, `LangChainObservabilityAdapter` hook, and error-handling path.

### Step 3 — Migrate Client Data Store (`services/client_repository.py`) to Firestore
- Keep the exact `ClientRepository` class and public methods: `load_registry()`, `find_client()`, `get_holdings()`, `get_transactions()`, `list_all_clients()`, `get_client_summary()`.
- Read from Firestore collections:
  - `cr_clients` (doc ID = `client_id`)
  - `cr_holdings` (doc ID = `client_id`)
  - `cr_transactions` (doc ID = `client_id`)
- Add a standalone seed utility (e.g., `Integrated/client_report/scripts/seed_firestore.py`) to load `data/clients_registry.json`, `data/holdings/*.json`, and `data/transactions/*.json` into Firestore cleanly.

### Step 4 — Migrate Session State (`core/state_manager.py`) to Firestore
- Preserve `WorkflowState` and `StateManager` method signatures (`create_session`, `get_session`, `get_or_create_session`, `delete_session`, etc.).
- Back session persistence with Firestore collection `cr_sessions` (doc ID = `session_id`), keeping `_price_cache` or non-serializable runtime objects excluded from Firestore serialization.

### Step 5 — Migrate Uploads & PDF Reports to Google Cloud Storage (GCS)
- `Integrated/client_report/router.py`:
  - `POST /api/upload`: Upload file to GCS (`client_report/uploads/{uuid}_{filename}`) and pass a local temp copy or GCS URI to `enhanced_excel_parser.py` so parsing works identically.
  - `GET /api/download/{filename}`: Fetch PDF from GCS (`client_report/reports/{filename}`) and stream it with `media_type="application/pdf"` (or return signed URL only if frontend expects it — **check frontend before changing response format; default to streaming PDF bytes to preserve exact `FileResponse` contract**).
- `Integrated/client_report/agents/output_agent.py`:
  - Render PDF via `PDFGenerator` to a temp path, upload to GCS `client_report/reports/{filename}`, and clean up the temp file.
  - Note: This also resolves the existing path discrepancy between `output_agent.py` (`repo_root/output/reports`) and `router.py` (`client_report/output/reports`).

### Step 6 — Fix Hardcoded Local URL
- In `Integrated/client_report/core/orchestrator.py` (line 416), replace hardcoded `'http://127.0.0.1:7000/process_message'` with `f"{MORNING_NOTES_MCP_URL}/process_message"`.

### Step 7 — Update Dependencies & Env Template
- Add `google-cloud-firestore`, `google-cloud-storage`, `langchain-google-vertexai` to `Integrated/requirements.txt` (do not remove packages still used by other modules).
- Document new GCP env vars in `Integrated/.env.example`.

---

## 4. Phase 2 & Phase 3 Quick Reference (Do NOT Start Until Instructed)

### Phase 2: `Integrated/market_research/`
- Replace `strands.Agent` + `@tool` → **Google ADK** + **Vertex AI**.
- Replace `tools/db_tool.py` (DynamoDB `mr_reports` + GSIs `query-index`, `sector-angle-index`) → **Cloud Firestore** `mr_reports` (remove `Decimal` conversion helpers).
- Replace `tools/s3_tool.py` & `router.py` S3 calls → **GCS** uploads, V4 signed URLs, and blob streaming for `/research/preview/{report_id}/{file_type}`.
- Preserve all 5 JSON skills in `skills/` and all `/research/*` endpoints.

### Phase 3: `Integrated/client_impact/`
- Replace `strands.Agent` + `@tool` → **Google ADK** + **Vertex AI**.
- Replace DynamoDB access in `tools/portfolio_db_tool.py`, `tools/report_store_tool.py`, `tools/graph_event_writer.py`, and `router.py` across all 8 tables (`cia_market_events`, `ClientMaster`, `Holdings`, `FundMaster`, `IPS`, `cia_reports`, `cia_critical_event_flagging`, `cia_graph_events`) → **Cloud Firestore** collections.
- Preserve `fetch_events.py` (Perplexity), `tools/market_data_tool.py` (`yfinance`), all 8 JSON skills, and all `/cia/*` endpoints.

---

## 5. Verification Protocol Before Completing Any Migration Task

Before marking a module migration complete, verify:
1. **Static Audit:** Zero AWS SDK imports (`boto3`, `botocore`) and zero `GEMINI_API_KEY` references remain inside the migrated module.
2. **Import Check:** `python -c "import client_report.router"` succeeds cleanly with no missing dependencies.
3. **Contract Check:** Every route path, HTTP method, and response shape matches the pre-migration router.
4. **Live GCP Smoke Test (when credentials are active):**
   - Vertex AI call succeeds via ADC.
   - Firestore read/write succeeds against the configured GCP project.
   - GCS upload + download succeeds against `GCS_BUCKET`.
5. **Diff Hygiene:** `git status` shows changes strictly confined to the active module (plus additive `requirements.txt` / `.env.example` lines).
