# OxySourcing 测试套件

三层测试，每一层关心不同的失败模式：

```
tests/
├── unit/    93+ 个单元测试  → 业务逻辑 + 算法（无网络）
├── api/     35+ 个集成测试  → FastAPI 路由 + lifespan（无网络）
└── e2e/     冒烟测试        → 真实 Triton/Vearch/ES/LLM 服务器
```

## 安装与运行

```bash
pip install -r requirements-dev.txt

# 默认运行 unit + api 两层（< 1s）
pytest

# 仅单元层
pytest tests/unit -q

# 仅 API 集成层
pytest tests/api -q

# E2E 冒烟（需指向已运行的 OxySourcing）
OXYSOURCING_BASE_URL=http://localhost:8080 pytest tests/e2e -m e2e
```

## 各层覆盖范围

### unit — 直接打 Store / 工具函数

不经过 HTTP，直接对 `ResourceStore`、`Sandbox`、`PromptStore`、
`mine._cluster_by_cosine`、`filter_eval`、`notifications.dispatch_event` 等
模块做白盒测试。AI 调用通过 `tests.fakes.ScriptedLLM` 注入预设响应。

| 文件 | 覆盖 |
|---|---|
| `test_store_crud.py`        | 资源 CRUD、批量打标、自定义字段强制 |
| `test_store_recall.py`      | 召回、去重、post-filter、计数 |
| `test_store_eval.py`        | recall@N / MRR@N / 加权 / FP rate |
| `test_store_health.py`      | 单资源健康度 + Descriptor A/B |
| `test_filter_eval.py`       | 表达式安全编译、占位符、Vearch DSL pushdown |
| `test_optimizer_sandbox.py` | Overlay add/remove → 模拟 re-eval |
| `test_optimizer_loop.py`    | `run_optimizer` SSE 流 + 补丁落 Tray |
| `test_mine_cluster.py`      | 余弦聚类 + 噪声过滤 |
| `test_prompts_versioning.py`| Prompt 版本化、回滚、模板渲染 |
| `test_notifications.py`     | Slack/Lark/DingTalk/通用 webhook 信封 |
| `test_llm_client.py`        | chat/chat_json + telemetry sink + JSON 救援 |
| `test_promote_diff.py`      | Pool 间 diff 字段格式 |

### api — FastAPI TestClient + 假后端

启动真实的 FastAPI lifespan，但 `create_embedder` / `create_vector_db` /
`create_data_backend` / `create_global_backend` 全部被 monkey-patch 成
`tests/fakes.py` 中的内存版本。每个 test 拿到一个干净的 client + 默认 pool。

| 文件 | 覆盖 |
|---|---|
| `test_pools_api.py`     | Pool CRUD + 字段校验 |
| `test_resources_api.py` | 资源 CRUD/list/batch/批量标签/health/CSV 导出 |
| `test_recall_api.py`    | recall + endpoint filter + explain + nearest_descriptors |
| `test_eval_api.py`      | eval 持久化 + history + breakdown + 删除 |
| `test_scan_api.py`      | scan + coverage_gaps + recall_stats |
| `test_ai_features.py`   | mine/autopilot/patch_tray/prompts/llm_usage/审计 |
| `test_webhooks_api.py`  | autopilot 测试 webhook 分发 |
| `test_approvals_api.py` | Patch Tray approve/reject 全流程 |

### e2e — 真服务器冒烟

不预设任何 mock。对一个**已经跑起来**的 OxySourcing 实例发请求，确认网络
↔ 嵌入服务 ↔ 向量库 ↔ LLM 链路是通的。CI 默认 SKIP，要打开请设：

```bash
OXYSOURCING_BASE_URL=http://localhost:8080 pytest tests/e2e
```

## 假对象（fakes）

`tests/fakes.py` 是手工写的、确定性的、零网络依赖：

- `FakeEmbedder` — 32-D 哈希 + token attractor 的伪嵌入。语义相似的 token
  会落在相同 slot，所以 cosine 在测试里是**有意义的**信号，不是随机数。
- `InMemoryVectorDB` — 暴力余弦 + Vearch DSL filter 子集（term/terms/range）。
- `InMemoryDataBackend` / `InMemoryGlobalBackend` — 完整实现 ABC，所有方法
  按真后端的契约落字典。
- `ScriptedLLM` — `chat` / `chat_json` 用预填的 queue 响应；`calls` 列表
  记录每次调用，可断言 prompt_id / caller / 顺序。
- `WebhookCapture` — 替换 `httpx.post`，收集出站 webhook payload。
- `make_store(custom_fields=None)` — 一行拿到 `(store, embedder, vec, backend)`。

设计原则：**用 fake 不用 mock**。fake 强制被测代码走真实路径，捕获你在
生产真会撞到的 bug；mock 让你按测试需求骗过去，会漏掉契约不一致。
