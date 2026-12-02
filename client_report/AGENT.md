# AGENT.md — GCP 1:1 Migration Instructions

This file defines the **non-negotiable rules, constraints, service mappings, and verification steps** for any AI coding agent assisting with the GCP migration of the Wealth Advisory backend modules in `wa-gcp-backend`.

---

## 1. Mission & Strict Boundaries

We are performing a **pure 1:1 migration** (framework-to-framework, service-to-service) of three modules into **Google Cloud Platform (GCP Enterprise)** inside `wa-gcp-backend` (flat root layout — no `Integrated/` wrapper):

1. **Phase 1 (COMPLETE & VERIFIED):** `client_report/` — Client Report Generation
2. **Phase 2 (NEXT):** `market_research/` — Market Research
3. **Phase 3 (LATER):** `client_impact/` — Client Impact Assessment

### Hard Rules (NEVER Violate)
1. **NO Architecture Changes:** Do NOT redesign the agent topology, merge/split agents, change orchestration flow, alter step numbers/schemas, or rewrite business/financial math.
2. **NO API Contract Breaking Changes:** Preserve all FastAPI route prefixes, HTTP methods, WebSocket message payloads, query params, and Pydantic response models so `frontend/` works without changes.
3. **NO BigQuery for Operational Data:** Use **Cloud Firestore (Native Mode)** in `us-west1` (`(default)`) for all operational NoSQL data (replacing DynamoDB and local JSON stores). BigQuery is analytical and must NOT be used here.
4. **GCP Enterprise Auth Only (ADC):** Use Application Default Credentials via Vertex AI, Firestore, and GCS SDKs. Do NOT hardcode credentials, service account JSON paths, or rely on personal AI Studio `GEMINI_API_KEY`.
5. **Verified Vertex AI Model & Location:** In project `agentic-wealthadvisor`, use `VERTEX_LOCATION=global` and `VERTEX_MODEL_ID=gemini-3.5-flash-lite` (do NOT default to `gemini-2.5-flash`, which returns `404 NOT_FOUND` in this project).
6. **Branch Isolation:** Work on one module per feature branch (`feat/gcp-migrate-market-research`, `feat/gcp-migrate-client-impact`). Only touch files belonging to the active module plus minimal additive entries in `main.py`, `requirements.txt`, and `Dockerfile`.
7. **Zero `boto3` / Legacy AI SDKs in Migrated Modules:** Once a module is migrated, it must have zero imports or calls to `boto3`, `botocore`, `s3`, `dynamodb`, `bedrock`, `strands`, or `langchain`.
8. **`.gitignore` Watchout:** Root `.gitignore` ignores `*.json` to protect credentials. When adding module data/skill JSON files (`market_research/skills/*.json`, `client_impact/skills/*.json`, `client_report/data/**/*.json`), stage them explicitly with `git add -f`.

---

## 2. Canonical 1:1 Service & Framework Mapping

| Source (AWS / Legacy) | Target (GCP Enterprise) | Python SDK / Package |
|---|---|---|
| Amazon DynamoDB / Local JSON | **Cloud Firestore (Native Mode)** | `google-cloud-firestore` |
| Amazon S3 / Local Disk | **Google Cloud Storage (GCS)** (`wa-client-reports-agentic-wealthadvisor`) | `google-cloud-storage` |
| Amazon Bedrock / AI Studio `GEMINI_API_KEY` | **Vertex AI (`gemini-3.5-flash-lite`, `global`)** | `google-genai` (via `GOOGLE_GENAI_USE_VERTEXAI=TRUE`) |
| LangChain (`client_report`) / AWS Strands (`market_research`, `client_impact`) | **Google ADK** (`LlmAgent`, `Runner`, `InMemorySessionService`) | `google-adk` |
| AWS Secrets Manager | **Cloud Secret Manager** (`.env` for local/Cloud Shell) | `google-cloud-secret-manager` |
| `yfinance` / Perplexity / `pdfkit` / `python-docx` / `python-pptx` | **Keep unchanged** | Existing packages |

---

## 3. Reference Pattern from Phase 1 (`client_report/`)

Before starting Phase 2 or Phase 3, inspect `client_report/config/gcp_config.py` and `client_report/observability/adk_adapter.py` as the proven template:
- `GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `GOOGLE_CLOUD_PROJECT=agentic-wealthadvisor`, `GOOGLE_CLOUD_LOCATION=global`, `VERTEX_MODEL_ID=gemini-3.5-flash-lite`.
- `create_adk_agent(name, instruction, temperature, tools)` + `run_adk_agent(agent, prompt)`.
- Note: `observability/schemas.py` defines `RunStatus.COMPLETED` and `RunStatus.FAILED` (not `SUCCESS`/`ERROR`).
- Dependency pins in `requirements.txt`: keep `>=` (not `==`) for `fastapi>=0.133.0,<1.0.0` and `google-api-python-client>=2.157.0` (`google-adk` requirements), and `cryptography<48,>=46.0.0` if `meeting_prep`'s `pyopenssl` is present.

---

## 4. Phase 2 Playbook: `market_research/` (Next)

1. Copy `market_research/` into `wa-gcp-backend/market_research/` (excluding `__pycache__`).
2. Create `market_research/config.py` (or `gcp_config.py`) with ADK + Vertex AI (`gemini-3.5-flash-lite`, `global`), lazy `get_firestore_client()`, and lazy `get_gcs_bucket()` (`wa-client-reports-agentic-wealthadvisor`, prefix `market_research/reports/`).
3. Replace `strands.Agent` + `@tool` in `orchestrator.py`, `agents/sector_reader.py`, `agents/comps_spreader.py`, `agents/note_writer.py`, and `tools/*.py` with **Google ADK** `LlmAgent` + plain Python function tools, preserving all 5 JSON skills in `skills/` and all Pydantic models in `models.py`.
4. Replace `tools/db_tool.py` (DynamoDB `mr_reports` + GSIs `query-index`, `sector-angle-index`) with **Cloud Firestore** collection `mr_reports` (remove `Decimal` conversion helpers).
5. Replace `tools/s3_tool.py` & `router.py` S3 calls with **GCS** uploads, V4 signed URLs, and blob streaming for `/research/preview/{report_id}/{file_type}`.
6. Keep `tools/yfinance_tool.py`, `tools/output_formatter_tool.py`, and `tools/report_export_tool.py` (`python-docx`, `python-pptx`) intact.
7. Mount `market_research.router` in `main.py` and add `"market_research"` to `/health`.
8. Force-add `market_research/skills/` (`git add -f market_research/skills/`).

---

## 5. Phase 3 Playbook: `client_impact/` (Later)

1. Copy `client_impact/` into `wa-gcp-backend/client_impact/` (excluding `__pycache__`).
2. Replace `strands.Agent` + `@tool` across `orchestrator.py`, `agents/*.py`, and `tools/*.py` with **Google ADK** + **Vertex AI (`gemini-3.5-flash-lite`, `global`)**, preserving all 8 JSON skills in `skills/`.
3. Replace DynamoDB access in `tools/portfolio_db_tool.py`, `tools/report_store_tool.py`, `tools/graph_event_writer.py`, and `router.py` across all 8 tables (`cia_market_events`, `ClientMaster`, `Holdings`, `FundMaster`, `IPS`, `cia_reports`, `cia_critical_event_flagging`, `cia_graph_events`) with **Cloud Firestore** collections.
4. Preserve `fetch_events.py` (Perplexity), `tools/market_data_tool.py` (`yfinance`), and all `/cia/*` endpoints.
5. Mount `client_impact.router` in `main.py` and add `"client_impact"` to `/health`.

---

## 6. Verification Protocol Before Completing Any Migration Task

1. **Static Audit:** Zero `boto3`, `botocore`, `dynamodb`, `strands`, `langchain`, or `GEMINI_API_KEY` imports/usages remain inside the migrated module.
2. **Compile & Boot Test:** `python -m compileall` passes and `python -m uvicorn main:app --host 0.0.0.0 --port 8080 --workers 1 --ws wsproto` starts cleanly; `GET /health` includes the new module.
3. **Contract Check:** Every route path, HTTP method, and response shape matches the pre-migration router.
4. **Live GCP Smoke Test (Cloud Shell / VDI):**
   - Vertex AI ADK call succeeds via ADC (`gemini-3.5-flash-lite`, `global`).
   - Firestore read/write succeeds against `agentic-wealthadvisor`.
   - GCS upload + download succeeds against `wa-client-reports-agentic-wealthadvisor` (if module uses GCS).
5. **Diff Hygiene:** `git status` shows changes strictly confined to the active module (plus additive `main.py`, `requirements.txt`, `Dockerfile`).
