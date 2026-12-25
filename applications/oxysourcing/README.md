# OxySourcing

**Agent Resource Recall Platform** — build, evaluate, visualize, and continuously optimize semantic recall (routing) for Agent resources such as Skills, Tools, and Sub-Agents.

English | [简体中文](./README_zh.md)

---

## Why OxySourcing

At runtime, an Agent needs to route a user's natural-language request to the right Skill / Tool / Sub-Agent. The mainstream approach is vector semantic recall: write a set of natural-language phrases for each resource, store them in a vector database, and match the user query against them.

That workflow is painful in practice:

- **Corpus authoring is guesswork** — every resource needs dozens of "how would a user phrase this?" phrases written by hand.
- **No way to measure changes** — did the new phrase set improve or hurt Recall@N / MRR? Unknown until users complain.
- **Bad cases are slow to diagnose** — comparing expected vs. actual hits by hand takes 10–30 minutes per case.
- **No production feedback loop** — uncovered intents and low-confidence queries are invisible.

OxySourcing turns that loop into a measurable, AI-assisted workbench: **author corpus → index → evaluate → diagnose → optimize → monitor production**.

---

## Core Features

### Resource modeling

- Each **Pool** is an isolated namespace (multi-tenant by design) with its own resources, vector space, and history.
- Each **Resource** models a Skill / Tool / Agent as:
  - **Descriptors** — production-active phrases that are embedded and matched at recall time.
  - **Candidates** — staged candidate phrases (often LLM-generated) waiting for human review.
  - **Test Queries** — held-out evaluation queries that never participate in production recall.
  - Optional `content`, `notes`, `tags`, and custom fields defined per pool.
- Bulk operations, SSE progress streams, CSV / JSON import and export, and cross-pool promotion with diff.

### Semantic recall

- **Vearch 3.3** vector storage and search (InnerProduct + FLAT), one space per pool.
- Pluggable **Embedding** backends: Triton Inference Server (default) or any OpenAI-compatible `/embeddings` endpoint.
- **Recall Endpoints** — named recall entry points with a safe filter expression (whitelisted Python AST subset) that is compiled to Vearch `term` / `terms` / `range` filters when possible, with `{{placeholder}}` parameters.
- Score explanations (`/api/recall/explain`), nearest-descriptor lookup, and per-resource health / stale-resource detection.

### Evaluation & diagnosis

- One-click evaluation computing **Recall@N**, **MRR@N**, weighted metrics, and negative-sample **false-positive rate**.
- Evaluation history, regression checks against previous runs, per-tag / per-resource / per-field breakdowns, and failure clustering.
- **t-SNE / PCA vector map** with query projection to see collisions and empty regions.
- Cross-resource descriptor **collision scan** with conflict resolution actions.
- Production monitoring: QPS, latency percentiles, score histogram, low-confidence query clustering, and coverage gaps.

### AI-assisted optimization (L0 → L4)

The platform releases AI decision authority level by level, while keeping one hard rule: **production descriptors are never written automatically** — every AI action is sandboxed, queued for human approval, audited, and reversible.

| Level | Capability | What AI does | What the human does |
|-------|------------|--------------|---------------------|
| L0 | Tools platform | — | Author corpus, run evals, diagnose, edit |
| L1 | Generate candidates | LLM generates candidate phrases | Pick and promote |
| L2 | Context-aware diagnosis | AI Resource Drafter (one sentence → full Resource draft), AI Diagnose Failure (root cause + applicable patch), Mine LLM Triage | Approve / reject / modify each suggestion |
| L3 | Goal-driven loop | Optimizer Agent runs plan → diagnose → simulate (in-memory Sandbox) → decide until the goal is met or progress stalls | Set goal and constraints, approve patches in Patch Tray |
| L4 | Continuous autonomy | Autopilot snapshots KPIs, detects threshold breaches, runs Mining + Optimizer pipelines, fires webhooks (Slack / Lark / DingTalk / generic) with circuit breaker and reflection cooldown | Set strategy / thresholds, approve patches |

Supporting pieces:

- **Prompt template management** — versioned prompts, rollback, replay, and per-call LLM telemetry / token usage dashboard.
- **Query Mining** — cluster production queries, label intent with an LLM, inject accepted queries as test metadata, detect semantic drift.
- **Audit log** — every change is traceable to a user and action.

### Web console

14 pages, zero build toolchain (plain HTML + jQuery + ECharts), bilingual (English / 简体中文):

`Insights` · `Resources` · `Recall` · `Eval` · `Pools` · `Mine` · `Prompts` · `Approvals` · `Promote` · `Scan` · `Storage` · `Audit` · `Usage` · `Help`

---

## Architecture

```
┌──────────────────────────────────────────────────────┐
│  Frontend (static/)                                  │
│  HTML + jQuery + ECharts, no bundler                 │
├──────────────────────────────────────────────────────┤
│  API layer (app/main.py)                             │
│  FastAPI routes → validation → audit → serialization │
├──────────────────────────────────────────────────────┤
│  Business logic                                      │
│  PoolManager · ResourceStore · PromptStore           │
├──────────────────────────────────────────────────────┤
│  AI pipeline                                         │
│  Optimizer · Mine · Autopilot · LLM Client           │
├──────────────────────────────────────────────────────┤
│  Infrastructure                                      │
│  Embedder (Triton / OpenAI) · VectorDB (Vearch) ·    │
│  DataBackend (Elasticsearch)                         │
└──────────────────────────────────────────────────────┘
```

Key modules:

| Module | Responsibility |
|--------|----------------|
| `app/pool.py` — `PoolManager` | Pool CRUD and lazy `ResourceStore` factory |
| `app/store.py` — `ResourceStore` | Resource CRUD, vector mapping, recall, evaluation, visualization, scan, A/B test |
| `app/vector_db.py` — `VearchVectorDB` | Vearch space management, search, filter pushdown, batch search |
| `app/data_backend.py` | Per-pool ES indices + global ES backend (history, audit, prompts, telemetry) |
| `app/embedder.py` | `TritonEmbedder` / `OpenAIEmbedder` with dimension probing |
| `app/filter_eval.py` | Safe filter-expression compiler and evaluator |
| `app/optimizer.py` + `optimizer_sandbox.py` | L3 Optimizer Agent and in-memory overlay sandbox |
| `app/mine.py` | Query clustering, LLM triage, drift detection |
| `app/autopilot.py` | L4 KPI watcher, trigger rules, pipeline orchestration |
| `app/prompts.py` | Prompt templates, versioning, Mustache-style rendering |
| `app/llm_client.py` | OpenAI-compatible chat client with JSON salvage and telemetry |
| `app/notifications.py` + `url_validator.py` | Webhook notifications with SSRF protection |

---

## Tech Stack

| Layer | Technology |
|-------|------------|
| Web framework | FastAPI + Uvicorn |
| Data models | Pydantic v2 |
| Vector database | Vearch 3.3 (InnerProduct + FLAT) |
| Metadata store | Elasticsearch 7.x+ |
| Embedding | Triton Inference Server (default) or OpenAI-compatible HTTP |
| LLM | OpenAI-compatible chat completions |
| Dimensionality reduction | scikit-learn (t-SNE / PCA) |
| Frontend | HTML + jQuery + ECharts (local assets) |
| Config | JSON + environment-variable overrides + `.env` |

---

## Getting Started

### Prerequisites

- Python 3.10+
- Elasticsearch 7.x+
- Vearch 3.3 (Master + Router endpoints)
- An embedding service: Triton Inference Server **or** an OpenAI-compatible embeddings API
- An OpenAI-compatible LLM endpoint (optional — only needed for the AI features)

### 1. Install

```bash
pip install -r requirements.txt
```

### 2. Configure

```bash
cp config.json.example config.json
```

Edit `config.json` for your environment (all defaults point at `localhost`). Secrets such as the ES password, OpenAI embedding key, and LLM API key can be injected via environment variables instead of being stored in the file:

| Environment variable | Overrides |
|----------------------|-----------|
| `OXYSOURCING_ENV` | Active config block: `development` (default) or `production` |
| `OXYSOURCING_ES_USER` | `es.user` |
| `OXYSOURCING_ES_PASSWORD` | `es.password` |
| `OXYSOURCING_OPENAI_API_KEY` | `embedding.openai.api_key` |
| `OXYSOURCING_LLM_API_KEY` | `llm.api_key` |
| `OXYSOURCING_AUTOPILOT` | Set `0` to disable the Autopilot scheduler |
| `OXYSOURCING_WARMUP_VIZ` | Set `0` to disable background t-SNE warmup |

### 3. Run

```bash
python run.py
```

Open <http://localhost:8080>.

### 4. First run

1. **Pools** → create a pool.
2. **Resources** → click **Import sample data** (or use **AI Draft** / CSV import) to load the bundled sample tool set.
3. **Recall** → type a natural-language query and inspect top-K matches.
4. **Eval** → run an evaluation to get recall@N / MRR / FP baselines.
5. **Insights** → view the t-SNE vector map and production metrics.
6. **Eval → Optimize** → set a target and let the Optimizer Agent propose patches into **Approvals**.

---

## Configuration Overview

```jsonc
{
  "default": {
    "embedding": {
      "triton": { "url": "http://localhost:8001/v2/models/embedding/infer" },
      "openai": { "api_key": "", "base_url": "https://api.openai.com/v1", "model": "text-embedding-ada-002" }
    },
    "vector_backends": {
      "vearch": { "master_url": "http://localhost:8817", "router_url": "http://localhost:9001", "db_name": "oxysourcing" }
    },
    "es": { "hosts": ["http://localhost:9200"], "user": "", "password": "", "index_prefix": "oxysourcing" },
    "server": { "host": "0.0.0.0", "port": 8080 },
    "visualization": { "method": "tsne", "perplexity": 30 },
    "llm": { "api_key": "", "base_url": "http://localhost:8080/v1/chat/completions", "model": "" }
  },
  "development": {},
  "production": {}
}
```

---

## API

All endpoints live under `/api/`. The interactive docs are available at `/docs` (Swagger UI) when the server is running.

| Group | Examples |
|-------|----------|
| Pools | `GET/POST /api/pools`, `DELETE /api/pools/{id}`, `GET /api/pools/{id}/stats` |
| Recall Endpoints | `GET/POST /api/pools/{id}/endpoints`, `POST /api/pools/{id}/endpoints/validate` |
| Resources | `POST /api/resources`, `POST /api/resources/batch_stream`, `POST /api/resources/import_csv`, `GET /api/resources/export` |
| Recall | `POST /api/recall`, `GET /api/nearest_descriptors`, `POST /api/recall/explain` |
| Eval | `POST /api/eval`, `GET /api/eval_history`, `GET /api/eval_history/regression_check` |
| Insights / Scan | `GET /api/vectors/visualization`, `GET /api/scan`, `GET /api/coverage_gaps` |
| Production stats | `GET /api/recall_stats`, `GET /api/recall_stats/lowconf_clusters` |
| AI | `POST /api/generate_candidates`, `POST /api/ai/draft_resource`, `POST /api/ai/diagnose_failure`, `POST /api/ai/optimize_recall` |
| Approvals | `GET /api/patch_tray`, `POST /api/patch_tray/approve`, `POST /api/patch_tray/reject` |
| Mining | `POST /api/mine/run`, `GET /api/mine/candidates`, `GET /api/mine/drift` |
| Autopilot | `GET/PUT /api/pools/{id}/autopilot`, `POST /api/pools/{id}/autopilot/run_pipeline` |
| Prompts / Usage | `GET /api/prompts`, `PUT /api/prompts/{id}`, `POST /api/prompts/{id}/replay`, `GET /api/llm/usage/summary` |

### Quick example

```bash
# Create a pool
curl -s -X POST http://localhost:8080/api/pools \
  -H "Content-Type: application/json" \
  -d '{"name": "demo"}'

# Create a resource (use the returned pool id as pool_id)
curl -s -X POST "http://localhost:8080/api/resources?pool_id=<POOL_ID>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "search_web",
    "content": "Search the public web and return top results.",
    "descriptors": ["search the web", "google something", "find information online"],
    "test_queries": ["look up the latest release notes"],
    "tags": ["tool"]
  }'

# Recall
curl -s -X POST "http://localhost:8080/api/recall?pool_id=<POOL_ID>" \
  -H "Content-Type: application/json" \
  -d '{"query": "I want to find something on the internet", "top_k": 5}'

# Evaluate
curl -s -X POST "http://localhost:8080/api/eval?pool_id=<POOL_ID>" \
  -H "Content-Type: application/json" \
  -d '{"top_n": 5}'
```

---

## Project Structure

```
OxySourcing/
├── app/                      # FastAPI backend
│   ├── main.py               # Routes, lifespan, all endpoints
│   ├── config.py             # Config loading (JSON + env overrides)
│   ├── models.py             # Pydantic models
│   ├── store.py              # ResourceStore core logic
│   ├── pool.py               # PoolManager
│   ├── embedder.py           # Triton / OpenAI embedding
│   ├── vector_db.py          # Vearch abstraction
│   ├── data_backend.py       # Elasticsearch persistence
│   ├── filter_eval.py        # Safe filter-expression compiler
│   ├── optimizer.py          # L3 Optimizer Agent
│   ├── optimizer_sandbox.py  # In-memory overlay sandbox
│   ├── mine.py               # Query Mining pipeline
│   ├── autopilot.py          # L4 Autopilot
│   ├── prompts.py            # Prompt templates + versioning
│   ├── llm_client.py         # LLM client + telemetry
│   ├── notifications.py      # Webhook notifications
│   ├── url_validator.py      # SSRF protection for webhook URLs
│   └── sample_data.py        # Bundled sample resource set
├── static/                   # Web UI (HTML + CSS + JS + local assets)
├── tests/                    # unit / api / e2e test suites
├── config.json.example       # Configuration template
├── requirements.txt
├── pytest.ini
└── run.py                    # Entry point
```

---

## Design Notes

- **Human-in-the-loop by design** — the Optimizer and Autopilot never write production descriptors directly; all AI-generated changes go through a sandbox and the Patch Tray for approval.
- **No built-in authentication** — OxySourcing is intended to run inside a trusted network or behind your own gateway. The web UI sends an `X-OxySourcing-User` header for audit attribution only.
- **Pool isolation** — each pool owns its Vearch space and ES indices, so multiple teams can share one deployment safely.
- **Extensible backends** — embedding, vector store, data store, and LLM are abstracted so alternative providers can be plugged in.
