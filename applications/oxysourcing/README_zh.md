# OxySourcing

**Agent 资源召回平台** — 面向 Agent 场景的 Skill / Tool / Sub-Agent 语义召回（路由）构建、评测、可视化与持续优化工作台。

[English](./README.md) | 简体中文

---

## 为什么需要 OxySourcing

Agent 在运行时，需要把用户的自然语言请求路由到正确的 Skill / Tool / Sub-Agent。主流做法是基于向量语义召回：为每个资源配置一组"用户可能怎么问"的描述短语，写入向量数据库，再把用户 query 向量化后做相似度匹配。

这套流程在实际工程中有四类痛点：

- **语料编写靠拍脑袋** — 每个资源都需要手写几十条"用户会怎么问"，耗时且容易遗漏长尾表达。
- **改动无法量化** — 新语料到底让 Recall@N / MRR 变好还是变差，上线前没有指标可验证。
- **Bad Case 排查低效** — 人工比对"期望命中 vs 实际命中"，单条要 10–30 分钟。
- **生产反馈无闭环** — 哪些意图没被覆盖、哪些 query 置信度低，系统没有感知。

OxySourcing 把这条链路做成可量化、AI 辅助的完整闭环：**写语料 → 建索引 → 跑评测 → 排查归因 → 优化迭代 → 生产监控**。

---

## 核心特性

### 资源建模

- **Pool** 是隔离的命名空间（多租户设计），每个 Pool 拥有独立的资源集合、向量空间与历史记录。
- 每个 **Resource** 把 Skill / Tool / Agent 建模为三段式结构：
  - **Descriptors** — 生产环境生效的描述短语，参与向量索引与召回。
  - **Candidates** — 候选短语池（通常由 LLM 生成），等待人工审核转正。
  - **Test Queries** — 评测用的 held-out 查询，不参与生产召回。
  - 另支持 `content`、`notes`、`tags` 以及 Pool 级自定义字段。
- 支持批量操作、SSE 进度流、CSV / JSON 导入导出，以及带 diff 的跨池发布（Promote）。

### 语义召回

- **Vearch 3.3** 向量存储与检索（InnerProduct + FLAT），每个 Pool 一个独立 space。
- 可插拔 **Embedding** 后端：Triton Inference Server（默认）或任意 OpenAI-compatible `/embeddings` 接口。
- **Recall Endpoints** — 命名召回入口，支持安全过滤表达式（白名单 Python AST 子集），可下推到 Vearch 的 `term` / `terms` / `range` 过滤，支持 `{{placeholder}}` 参数化。
- 分数分解（`/api/recall/explain`）、最近邻描述符查询、单资源健康度 / 长期未召回资源检测。

### 评测与诊断

- 一键评测，输出 **Recall@N**、**MRR@N**、加权指标与负例 **误召率（FP Rate）**。
- 评测历史、与前一次评测的回归检查、按 tag / 资源 / 自定义字段的分组 breakdown、失败用例聚类。
- **t-SNE / PCA 向量地图**，支持 query 投影，一眼看出冲突聚集区与空白区。
- 跨资源描述符**冲突扫描**（Scan），支持直接处理冲突。
- 生产监控：QPS、延迟分位数、分数直方图、低置信 query 聚类、覆盖率缺口（Coverage Gaps）。

### AI 辅助优化（L0 → L4）

平台逐级释放 AI 的决策权限，同时坚守一条红线：**生产描述符永不自动写入** — 所有 AI 动作都经过沙盒预演、待审队列、审批与审计，可追溯、可回滚。

| 等级 | 能力 | AI 做什么 | 人做什么 |
|------|------|-----------|----------|
| L0 | 工具平台 | — | 写语料、跑评测、排查、改语料 |
| L1 | 候选语料生成 | LLM 根据资源描述生成候选短语 | 筛选并转正 |
| L2 | 上下文感知诊断 | AI Resource Drafter（一句话生成完整 Resource 草稿）、AI Diagnose Failure（根因 + 可一键应用的补丁）、Mine LLM 标注 | 逐条 Approve / Reject / Modify |
| L3 | 目标驱动自主循环 | Optimizer Agent 在内存沙盒中执行 plan → diagnose → simulate → decide，直到达标或无进展 | 设定目标与约束，在 Patch Tray 审批补丁 |
| L4 | 持续自主运营 | Autopilot 快照 KPI、阈值违规触发 Mining + Optimizer 流水线、Webhook 通知（Slack / 飞书 / 钉钉 / 通用），内置熔断与反射冷却 | 定策略与阈值，审批补丁 |

配套能力：

- **Prompt 模板管理** — 模板版本化、回滚、回放（Replay），以及 LLM 调用遥测 / Token 用量仪表盘。
- **Query Mining** — 生产 query 聚类、LLM 意图标注、审批后写入评测元数据、语义漂移检测。
- **审计日志** — 每次变更都可追溯到操作人与动作。

### Web 控制台

14 个功能页面，零构建工具链（原生 HTML + jQuery + ECharts），支持中英文切换：

`Insights（向量地图）` · `Resources` · `Recall` · `Eval` · `Pools` · `Mine` · `Prompts` · `Approvals` · `Promote` · `Scan` · `Storage` · `Audit` · `Usage` · `Help`

---

## 系统架构

```
┌──────────────────────────────────────────────────────┐
│  前端层（static/）                                     │
│  纯静态 HTML + jQuery + ECharts，无构建工具            │
├──────────────────────────────────────────────────────┤
│  API 层（app/main.py）                                │
│  FastAPI 路由 → 校验 → 审计 → 序列化                   │
├──────────────────────────────────────────────────────┤
│  业务逻辑层                                            │
│  PoolManager · ResourceStore · PromptStore            │
├──────────────────────────────────────────────────────┤
│  AI Pipeline 层                                       │
│  Optimizer · Mine · Autopilot · LLM Client            │
├──────────────────────────────────────────────────────┤
│  基础设施层                                            │
│  Embedder（Triton / OpenAI）· VectorDB（Vearch）·     │
│  DataBackend（Elasticsearch）                         │
└──────────────────────────────────────────────────────┘
```

核心模块：

| 模块 | 职责 |
|------|------|
| `app/pool.py` — `PoolManager` | Pool CRUD 与 `ResourceStore` 惰性工厂 |
| `app/store.py` — `ResourceStore` | 资源 CRUD、向量映射、召回、评测、可视化、扫描、A/B 测试 |
| `app/vector_db.py` — `VearchVectorDB` | Vearch space 管理、搜索、过滤下推、批量搜索 |
| `app/data_backend.py` | per-pool ES 索引 + 全局 ES 后端（历史、审计、Prompt、遥测） |
| `app/embedder.py` | `TritonEmbedder` / `OpenAIEmbedder`，启动时探测维度 |
| `app/filter_eval.py` | 安全过滤表达式编译与求值 |
| `app/optimizer.py` + `optimizer_sandbox.py` | L3 Optimizer Agent 与内存叠加沙盒 |
| `app/mine.py` | Query 聚类、LLM 标注、漂移检测 |
| `app/autopilot.py` | L4 KPI 守望、触发规则、Pipeline 编排 |
| `app/prompts.py` | Prompt 模板、版本控制、Mustache 风格渲染 |
| `app/llm_client.py` | OpenAI-compatible 客户端，含 JSON 救援与遥测 |
| `app/notifications.py` + `url_validator.py` | Webhook 通知与 SSRF 防护 |

---

## 技术栈

| 层 | 技术 |
|----|------|
| Web 框架 | FastAPI + Uvicorn |
| 数据模型 | Pydantic v2 |
| 向量数据库 | Vearch 3.3（InnerProduct + FLAT） |
| 元数据存储 | Elasticsearch 7.x+ |
| 向量嵌入 | Triton Inference Server（默认）/ OpenAI-compatible HTTP |
| LLM | OpenAI-compatible chat completions |
| 降维可视化 | scikit-learn（t-SNE / PCA） |
| 前端 | HTML + jQuery + ECharts（本地静态资源） |
| 配置 | JSON + 环境变量覆盖 + `.env` |

---

## 快速开始

### 环境依赖

- Python 3.10+
- Elasticsearch 7.x+
- Vearch 3.3（Master + Router 两个端点）
- Embedding 服务：Triton Inference Server **或** OpenAI-compatible embeddings API
- OpenAI-compatible LLM 端点（可选，仅 AI 功能需要）

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 配置

```bash
cp config.json.example config.json
```

按环境修改 `config.json`（默认全部指向 `localhost`）。ES 密码、Embedding API Key、LLM API Key 等敏感项建议通过环境变量注入，而不是写入文件：

| 环境变量 | 覆盖目标 |
|----------|----------|
| `OXYSOURCING_ENV` | 生效的配置块：`development`（默认）或 `production` |
| `OXYSOURCING_ES_USER` | `es.user` |
| `OXYSOURCING_ES_PASSWORD` | `es.password` |
| `OXYSOURCING_OPENAI_API_KEY` | `embedding.openai.api_key` |
| `OXYSOURCING_LLM_API_KEY` | `llm.api_key` |
| `OXYSOURCING_AUTOPILOT` | 设为 `0` 关闭 Autopilot 调度器 |
| `OXYSOURCING_WARMUP_VIZ` | 设为 `0` 关闭后台 t-SNE 预热 |

### 3. 启动

```bash
python run.py
```

浏览器打开 <http://localhost:8080>。

### 4. 首次使用

1. **Pools** → 创建一个 Pool。
2. **Resources** → 点击 **Import sample data**（或使用 **AI Draft** / CSV 导入）载入内置示例工具集。
3. **Recall** → 输入自然语言 query，查看 Top-K 命中结果与分数。
4. **Eval** → 跑一次评测，拿到 recall@N / MRR / FP 基线。
5. **Insights** → 查看 t-SNE 向量地图与生产指标。
6. **Eval → Optimize** → 设定目标，让 Optimizer Agent 产出补丁到 **Approvals** 待审队列。

---

## 配置概览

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

所有接口位于 `/api/` 下。服务启动后可通过 `/docs`（Swagger UI）查看交互式文档。

| 分组 | 示例 |
|------|------|
| Pool | `GET/POST /api/pools`、`DELETE /api/pools/{id}`、`GET /api/pools/{id}/stats` |
| 召回端点 | `GET/POST /api/pools/{id}/endpoints`、`POST /api/pools/{id}/endpoints/validate` |
| 资源 | `POST /api/resources`、`POST /api/resources/batch_stream`、`POST /api/resources/import_csv`、`GET /api/resources/export` |
| 召回 | `POST /api/recall`、`GET /api/nearest_descriptors`、`POST /api/recall/explain` |
| 评测 | `POST /api/eval`、`GET /api/eval_history`、`GET /api/eval_history/regression_check` |
| 可视化 / 扫描 | `GET /api/vectors/visualization`、`GET /api/scan`、`GET /api/coverage_gaps` |
| 生产统计 | `GET /api/recall_stats`、`GET /api/recall_stats/lowconf_clusters` |
| AI | `POST /api/generate_candidates`、`POST /api/ai/draft_resource`、`POST /api/ai/diagnose_failure`、`POST /api/ai/optimize_recall` |
| 审批 | `GET /api/patch_tray`、`POST /api/patch_tray/approve`、`POST /api/patch_tray/reject` |
| 流量挖掘 | `POST /api/mine/run`、`GET /api/mine/candidates`、`GET /api/mine/drift` |
| Autopilot | `GET/PUT /api/pools/{id}/autopilot`、`POST /api/pools/{id}/autopilot/run_pipeline` |
| Prompt / 用量 | `GET /api/prompts`、`PUT /api/prompts/{id}`、`POST /api/prompts/{id}/replay`、`GET /api/llm/usage/summary` |

### 快速示例

```bash
# 创建 Pool
curl -s -X POST http://localhost:8080/api/pools \
  -H "Content-Type: application/json" \
  -d '{"name": "demo"}'

# 创建资源（把返回的 Pool id 填到 pool_id）
curl -s -X POST "http://localhost:8080/api/resources?pool_id=<POOL_ID>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "search_web",
    "content": "搜索公网并返回 Top 结果",
    "descriptors": ["search the web", "google something", "find information online"],
    "test_queries": ["look up the latest release notes"],
    "tags": ["tool"]
  }'

# 召回
curl -s -X POST "http://localhost:8080/api/recall?pool_id=<POOL_ID>" \
  -H "Content-Type: application/json" \
  -d '{"query": "我想上网查点东西", "top_k": 5}'

# 评测
curl -s -X POST "http://localhost:8080/api/eval?pool_id=<POOL_ID>" \
  -H "Content-Type: application/json" \
  -d '{"top_n": 5}'
```

---

## 项目结构

```
OxySourcing/
├── app/                      # FastAPI 后端
│   ├── main.py               # 路由、lifespan、全部 API 端点
│   ├── config.py             # 配置加载（JSON + 环境变量覆盖）
│   ├── models.py             # Pydantic 数据模型
│   ├── store.py              # ResourceStore 核心业务逻辑
│   ├── pool.py               # PoolManager
│   ├── embedder.py           # Triton / OpenAI 向量嵌入
│   ├── vector_db.py          # Vearch 抽象层
│   ├── data_backend.py       # Elasticsearch 持久化层
│   ├── filter_eval.py        # 安全过滤表达式编译
│   ├── optimizer.py          # L3 Optimizer Agent
│   ├── optimizer_sandbox.py  # 内存叠加沙盒
│   ├── mine.py               # Query Mining Pipeline
│   ├── autopilot.py          # L4 Autopilot
│   ├── prompts.py            # Prompt 模板 + 版本管理
│   ├── llm_client.py         # LLM 客户端 + 遥测
│   ├── notifications.py      # Webhook 通知
│   ├── url_validator.py      # Webhook URL 的 SSRF 防护
│   └── sample_data.py        # 内置示例资源集
├── static/                   # Web 前端（HTML + CSS + JS + 本地依赖）
├── tests/                    # unit / api / e2e 测试
├── config.json.example       # 配置模板
├── requirements.txt
├── pytest.ini
└── run.py                    # 启动入口
```

---

## 设计说明

- **人在回路（Human-in-the-loop）** — Optimizer 与 Autopilot 不会直接写入生产描述符，所有 AI 生成的变更都要经过沙盒预演与 Patch Tray 审批。
- **无内置鉴权** — OxySourcing 设计为运行在可信内网或你自己的网关之后。前端传递的 `X-OxySourcing-User` 仅用于审计归因。
- **Pool 隔离** — 每个 Pool 拥有独立的 Vearch space 和 ES 索引，多个团队可安全共用同一部署。
- **后端可插拔** — Embedding、向量存储、元数据存储、LLM 均做了抽象，可按需替换为其他实现。
