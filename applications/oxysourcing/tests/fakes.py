"""In-memory fakes for the embedder / vector DB / data backends / LLM client.

Why fakes (not mocks):
  Most of OxySourcing's interesting logic is in `ResourceStore.run_evaluation`,
  `mine._cluster_by_cosine`, `optimizer.run_optimizer`, `recall_explain`, etc.
  Each of these expects its dependencies to behave consistently — return a
  vector of the right dim, return scores in a predictable order, persist a
  dict and read it back. Mocks would let us cheat per-test; fakes force the
  tested code to flow through realistic paths and catch the bugs you'd
  actually hit in production.

The fakes are hand-written, deterministic, and have ZERO network IO. That
means the unit + API test suites run in <5s on a laptop and do not require
Triton, Vearch, Elasticsearch, or an LLM server to be reachable.

How to use:
  * `install_fakes(app)` — for the API integration tests, patches the
    create_* factories on `app.main` (and on `app.pool`) so the FastAPI
    lifespan boots a PoolManager backed by these fakes.
  * `FakeEmbedder(seed=0)` — direct instantiation when you need a Store
    in isolation for a unit test.
  * `ScriptedLLM(events=[...])` — set a queue of canned LLM responses
    plus a list to record requests; assert the optimizer / drafter
    consumed them in the expected order.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from app.data_backend import DataBackend, GlobalDataBackend, VectorMeta
from app.embedder import Embedder
from app.models import Resource
from app.vector_db import BaseVectorDB


# ---------- Embedder ----------

class FakeEmbedder(Embedder):
    """Deterministic, hash-based embedder.

    Maps each text to a fixed 32-D unit vector. Rules:
      * Same text → same vector.
      * Texts that share a "topic word" (any whitespace-separated token of
        length >= 3) get a strong attractor component on a deterministic
        slot, so cosine similarity reflects token overlap. This means
        ``cluster_by_cosine`` can group queries that share key words even
        though we never call a real model.

    `dim` is fixed at 32 — small enough to be fast, big enough that random
    collisions are very unlikely for the test corpus sizes we use.
    """

    DIM = 32

    def __init__(self, dim: int = DIM):
        self._dim = dim

    def get_dimension(self) -> int:
        return self._dim

    def encode(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self._dim), dtype="float32")
        for i, t in enumerate(texts):
            out[i] = self._encode_one(t)
        # L2 normalize so cosine == dot (matches real embedders).
        norms = np.linalg.norm(out, axis=1, keepdims=True) + 1e-12
        return out / norms

    def _encode_one(self, t: str) -> np.ndarray:
        v = np.zeros(self._dim, dtype="float32")
        # Per-text hash component so identical strings collide exactly.
        h = hashlib.sha1(t.encode("utf-8")).digest()
        for k in range(self._dim):
            v[k] += (h[k % len(h)] / 255.0) * 0.05
        # Per-token attractor component — gives semantic similarity to
        # texts that share key tokens.
        for token in re.findall(r"[a-zA-Z一-鿿]{3,}", t.lower()):
            slot = int(hashlib.md5(token.encode("utf-8")).hexdigest()[:8], 16) % self._dim
            v[slot] += 1.0
        return v


# ---------- Vector DB ----------

class InMemoryVectorDB(BaseVectorDB):
    """Brute-force cosine search over a dict of (id -> vec). Plenty fast for tests.

    Implements the same contract as `VearchVectorDB` so calling code can't
    tell the difference. Filter pushdown is honored when the metadata
    matches a small subset of Vearch DSL (term / range), see
    ``_filter_match`` for the supported shapes.
    """

    def __init__(self, dim: int):
        self._dim = dim
        self._vecs: dict[int, np.ndarray] = {}
        self._meta: dict[int, dict] = {}     # rid → arbitrary side data, optional
        self._lock = threading.Lock()

    def add(self, vectors: np.ndarray, ids: np.ndarray, metadata: list[dict] | None = None) -> None:
        with self._lock:
            for i, vid in enumerate(ids):
                self._vecs[int(vid)] = np.asarray(vectors[i], dtype="float32")
                if metadata and i < len(metadata):
                    self._meta[int(vid)] = dict(metadata[i] or {})

    def remove(self, ids: np.ndarray) -> None:
        with self._lock:
            for vid in ids:
                self._vecs.pop(int(vid), None)
                self._meta.pop(int(vid), None)

    def search(self, query: np.ndarray, top_k: int, filter_clauses: list | None = None) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            if not self._vecs:
                return (np.zeros((1, top_k), dtype="float32"),
                        np.full((1, top_k), -1, dtype="int64"))
            ids = list(self._vecs.keys())
            mat = np.stack([self._vecs[i] for i in ids])
            scores = (mat @ query[0])
            order = np.argsort(-scores)
            picked_ids: list[int] = []
            picked_scores: list[float] = []
            for idx in order:
                vid = ids[int(idx)]
                if filter_clauses and not self._filter_match(self._meta.get(vid, {}), filter_clauses):
                    continue
                picked_ids.append(vid)
                picked_scores.append(float(scores[int(idx)]))
                if len(picked_ids) >= top_k:
                    break
            # Pad to top_k for shape consistency.
            while len(picked_ids) < top_k:
                picked_ids.append(-1)
                picked_scores.append(0.0)
            return (np.array([picked_scores], dtype="float32"),
                    np.array([picked_ids], dtype="int64"))

    def _filter_match(self, meta: dict, clauses: list) -> bool:
        # Minimal pushdown: every clause must hold (AND).
        for clause in clauses or []:
            if not isinstance(clause, dict):
                return False
            if "term" in clause:
                for k, v in clause["term"].items():
                    if meta.get(k) != v:
                        return False
            elif "terms" in clause:
                for k, vs in clause["terms"].items():
                    if meta.get(k) not in vs:
                        return False
            elif "range" in clause:
                for k, ranges in clause["range"].items():
                    val = meta.get(k)
                    if val is None:
                        return False
                    if "gte" in ranges and val < ranges["gte"]:
                        return False
                    if "gt" in ranges and not (val > ranges["gt"]):
                        return False
                    if "lte" in ranges and val > ranges["lte"]:
                        return False
                    if "lt" in ranges and not (val < ranges["lt"]):
                        return False
        return True

    def reconstruct_all(self) -> tuple[list[int], np.ndarray]:
        with self._lock:
            if not self._vecs:
                return [], np.zeros((0, self._dim), dtype="float32")
            ids = list(self._vecs.keys())
            mat = np.stack([self._vecs[i] for i in ids])
            return ids, mat

    @property
    def total(self) -> int:
        return len(self._vecs)

    def save(self) -> None:
        pass

    def load(self) -> None:
        pass


# ---------- Per-pool data backend ----------

class InMemoryDataBackend(DataBackend):
    """Stores resources + vector mapping in plain dicts. One per pool."""

    def __init__(self):
        self._resources: dict[str, Resource] = {}
        self._vector_mapping: dict[int, VectorMeta] = {}
        self._next_vector_id: int = 0

    def load_resources(self) -> dict[str, Resource]:
        # Hand back deep copies so callers can mutate without affecting state.
        return {k: v.model_copy(deep=True) for k, v in self._resources.items()}

    def load_vector_mapping(self) -> tuple[dict[int, VectorMeta], int]:
        copy = {k: VectorMeta(resource_id=v.resource_id, text=v.text, vec_type=v.vec_type)
                for k, v in self._vector_mapping.items()}
        return copy, self._next_vector_id

    def save_resources(self, resources: dict[str, Resource]):
        self._resources = {k: v.model_copy(deep=True) for k, v in resources.items()}

    def save_vector_mapping(self, mapping: dict[int, VectorMeta], next_vector_id: int):
        self._vector_mapping = dict(mapping)
        self._next_vector_id = max(self._next_vector_id, next_vector_id)

    def save_resource(self, resource_id: str, resource: Resource):
        self._resources[resource_id] = resource.model_copy(deep=True)

    def save_vector_entries(self, entries: dict[int, VectorMeta], next_vector_id: int):
        for vid, meta in entries.items():
            self._vector_mapping[vid] = meta
        self._next_vector_id = max(self._next_vector_id, next_vector_id)

    def delete_resource_data(self, resource_id: str, vector_ids: list[int]):
        self._resources.pop(resource_id, None)
        for vid in vector_ids:
            self._vector_mapping.pop(vid, None)


# ---------- Global (cross-pool) backend ----------

class InMemoryGlobalBackend(GlobalDataBackend):
    """Implements every method GlobalDataBackend exposes — pools, prompts,
    recall history, eval history, audit, endpoints, patch tray, mine
    candidates, test metadata, autopilot config / KPIs / runs, and LLM
    call telemetry."""

    def __init__(self):
        self._pools: dict = {}
        self._prompts: dict = {}
        self._recall: dict[str, list[dict]] = defaultdict(list)
        self._eval: dict[str, list[dict]] = defaultdict(list)
        self._audit: list[dict] = []
        self._endpoints: dict[str, dict] = defaultdict(dict)
        self._patches: list[dict] = []
        self._mine: list[dict] = []
        self._test_meta: dict[str, list[dict]] = defaultdict(list)
        self._autopilot_config: dict[str, dict] = {}
        self._kpi: dict[str, list[dict]] = defaultdict(list)
        self._runs: dict[str, list[dict]] = defaultdict(list)
        self._llm: list[dict] = []
        self._lock = threading.Lock()

    # Pools
    def load_pools(self) -> dict:
        return dict(self._pools)

    def save_pools(self, pools: dict):
        self._pools = dict(pools)

    # Prompts
    def load_prompts(self) -> dict:
        return json.loads(json.dumps(self._prompts)) if self._prompts else {}

    def save_prompts(self, prompts: dict):
        self._prompts = json.loads(json.dumps(prompts))

    # Recall history
    def load_recall_history(self, pool_id: str, limit: int = 50, since_ts: str | None = None) -> list[dict]:
        rows = list(self._recall.get(pool_id, []))
        if since_ts:
            rows = [r for r in rows if (r.get("timestamp") or "") >= since_ts]
        rows.sort(key=lambda r: r.get("timestamp") or "")
        return rows[-limit:]

    def save_recall_entry(self, pool_id: str, entry: dict):
        self._recall[pool_id].append(dict(entry))

    def clear_recall_history(self, pool_id: str):
        self._recall[pool_id] = []

    def delete_recall_entry(self, pool_id: str, entry_id: str) -> bool:
        before = len(self._recall.get(pool_id, []))
        self._recall[pool_id] = [r for r in self._recall.get(pool_id, []) if r.get("id") != entry_id]
        return before != len(self._recall.get(pool_id, []))

    # Eval history
    def save_eval_result(self, pool_id: str, entry: dict):
        self._eval[pool_id].append(dict(entry))

    def load_eval_history(self, pool_id: str, limit: int = 50) -> list[dict]:
        return list(self._eval.get(pool_id, []))[-limit:]

    def delete_eval_result(self, pool_id: str, eval_id: str) -> bool:
        before = len(self._eval.get(pool_id, []))
        self._eval[pool_id] = [e for e in self._eval.get(pool_id, []) if e.get("id") != eval_id]
        return before != len(self._eval.get(pool_id, []))

    # Audit
    def save_audit_log(self, entry: dict):
        self._audit.append(dict(entry))

    def load_audit_logs(self, pool_id: str | None, limit: int = 50, offset: int = 0, action: str | None = None) -> list[dict]:
        rows = list(self._audit)
        if pool_id:
            rows = [r for r in rows if r.get("pool_id") == pool_id]
        if action:
            rows = [r for r in rows if r.get("action") == action]
        rows.sort(key=lambda r: r.get("timestamp") or "", reverse=True)
        return rows[offset:offset + limit]

    # Endpoints
    def load_recall_endpoints(self, pool_id: str) -> dict:
        return dict(self._endpoints.get(pool_id, {}))

    def save_recall_endpoints(self, pool_id: str, endpoints: dict):
        self._endpoints[pool_id] = dict(endpoints)

    # Patch tray
    def save_patches(self, pool_id: str, entries: list[dict]):
        for e in entries:
            self._patches.append({**e, "pool_id": pool_id})

    def load_patches(self, pool_id: str, status: str | None = None) -> list[dict]:
        rows = [r for r in self._patches if r.get("pool_id") == pool_id]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return [dict(r) for r in rows]

    def update_patch_status(self, pool_id: str, patch_id: str, status: str, note: str = "", actor: str = "") -> bool:
        for r in self._patches:
            if r.get("pool_id") == pool_id and r.get("id") == patch_id:
                r["status"] = status
                r["decision_note"] = note
                if actor:
                    r["approved_by"] = actor
                return True
        return False

    def delete_patches(self, pool_id: str, run_id: str | None = None, patch_id: str | None = None) -> int:
        before = len(self._patches)
        self._patches = [
            r for r in self._patches
            if not (
                r.get("pool_id") == pool_id
                and (run_id is None or r.get("run_id") == run_id)
                and (patch_id is None or r.get("id") == patch_id)
            )
        ]
        return before - len(self._patches)

    # Mining candidates
    def save_mine_candidates(self, pool_id: str, entries: list[dict]):
        for e in entries:
            self._mine.append({**e, "pool_id": pool_id})

    def load_mine_candidates(self, pool_id: str, status: str | None = None, limit: int = 1000) -> list[dict]:
        rows = [r for r in self._mine if r.get("pool_id") == pool_id]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return [dict(r) for r in rows[:limit]]

    def update_mine_candidate(self, pool_id: str, candidate_id: str, fields: dict) -> bool:
        for r in self._mine:
            if r.get("pool_id") == pool_id and r.get("id") == candidate_id:
                r.update(fields)
                return True
        return False

    def delete_mine_candidates(self, pool_id: str, run_id: str | None = None, candidate_id: str | None = None) -> int:
        before = len(self._mine)
        self._mine = [
            r for r in self._mine
            if not (
                r.get("pool_id") == pool_id
                and (run_id is None or r.get("run_id") == run_id)
                and (candidate_id is None or r.get("id") == candidate_id)
            )
        ]
        return before - len(self._mine)

    # Test metadata
    def save_test_metadata(self, pool_id: str, entries: list[dict]):
        self._test_meta[pool_id] = list(entries)

    def load_test_metadata(self, pool_id: str) -> list[dict]:
        return list(self._test_meta.get(pool_id, []))

    def upsert_test_metadata(self, pool_id: str, entry: dict) -> bool:
        rows = self._test_meta.setdefault(pool_id, [])
        for r in rows:
            if r.get("query") == entry.get("query"):
                r.update(entry)
                return True
        rows.append(dict(entry))
        return True

    def delete_test_metadata(self, pool_id: str, query: str | None = None) -> int:
        rows = self._test_meta.get(pool_id, [])
        if query is None:
            removed = len(rows)
            self._test_meta[pool_id] = []
            return removed
        before = len(rows)
        self._test_meta[pool_id] = [r for r in rows if r.get("query") != query]
        return before - len(self._test_meta[pool_id])

    # Autopilot
    def load_autopilot_config(self, pool_id: str) -> dict:
        return dict(self._autopilot_config.get(pool_id, {}))

    def save_autopilot_config(self, pool_id: str, config: dict):
        self._autopilot_config[pool_id] = dict(config)

    def save_kpi_snapshot(self, pool_id: str, snapshot: dict):
        self._kpi[pool_id].append(dict(snapshot))

    def load_kpi_snapshots(self, pool_id: str, since_ts: str | None = None, limit: int = 200) -> list[dict]:
        rows = list(self._kpi.get(pool_id, []))
        if since_ts:
            rows = [r for r in rows if (r.get("timestamp") or "") >= since_ts]
        return rows[-limit:]

    def save_autopilot_run(self, pool_id: str, run: dict):
        self._runs[pool_id].append(dict(run))

    def update_autopilot_run(self, pool_id: str, run_id: str, fields: dict) -> bool:
        for r in self._runs.get(pool_id, []):
            if r.get("id") == run_id:
                r.update(fields)
                return True
        return False

    def load_autopilot_runs(self, pool_id: str, limit: int = 50) -> list[dict]:
        rows = list(self._runs.get(pool_id, []))
        rows.sort(key=lambda r: r.get("started_at") or "", reverse=True)
        return rows[:limit]

    # LLM call telemetry
    def save_llm_call(self, entry: dict):
        self._llm.append(dict(entry))

    def load_llm_calls(self, *, prompt_id: str | None = None, since_ts: str | None = None, limit: int = 200) -> list[dict]:
        rows = list(self._llm)
        if prompt_id:
            rows = [r for r in rows if r.get("prompt_id") == prompt_id]
        if since_ts:
            rows = [r for r in rows if (r.get("ts") or "") >= since_ts]
        rows.sort(key=lambda r: r.get("ts") or "", reverse=True)
        return rows[:limit]

    def summarize_llm_usage(self, *, since_ts: str | None = None) -> dict:
        from collections import Counter
        rows = self.load_llm_calls(since_ts=since_ts, limit=10000)
        by_prompt: dict[str, dict] = {}
        for r in rows:
            pid = r.get("prompt_id") or "(unknown)"
            b = by_prompt.setdefault(pid, {
                "calls": 0, "ok_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "cost_usd": 0.0, "_lat_sum": 0, "_lat_n": 0,
            })
            b["calls"] += 1
            if r.get("ok"):
                b["ok_calls"] += 1
            b["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
            b["completion_tokens"] += int(r.get("completion_tokens") or 0)
            b["total_tokens"] += int(r.get("total_tokens") or 0)
            b["cost_usd"] += float(r.get("cost_usd") or 0)
            lat = r.get("latency_ms")
            if isinstance(lat, (int, float)):
                b["_lat_sum"] += int(lat)
                b["_lat_n"] += 1
        for b in by_prompt.values():
            b["avg_latency_ms"] = int(b["_lat_sum"] / b["_lat_n"]) if b["_lat_n"] else 0
            b.pop("_lat_sum", None)
            b.pop("_lat_n", None)
            b["cost_usd"] = round(b["cost_usd"], 6)
        # by_day
        by_day_acc: dict[str, dict] = {}
        for r in rows:
            day = (r.get("ts") or "")[:10]
            if not day:
                continue
            d = by_day_acc.setdefault(day, {
                "date": day + "T00:00:00.000Z",
                "calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "cost_usd": 0.0,
            })
            d["calls"] += 1
            d["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
            d["completion_tokens"] += int(r.get("completion_tokens") or 0)
            d["total_tokens"] += int(r.get("total_tokens") or 0)
            d["cost_usd"] += float(r.get("cost_usd") or 0)
        by_day = sorted(by_day_acc.values(), key=lambda d: d["date"])
        for d in by_day:
            d["cost_usd"] = round(d["cost_usd"], 6)
        totals = {
            "calls": sum(b["calls"] for b in by_prompt.values()),
            "prompt_tokens": sum(b["prompt_tokens"] for b in by_prompt.values()),
            "completion_tokens": sum(b["completion_tokens"] for b in by_prompt.values()),
            "total_tokens": sum(b["total_tokens"] for b in by_prompt.values()),
            "cost_usd": round(sum(b["cost_usd"] for b in by_prompt.values()), 6),
        }
        return {"by_prompt": by_prompt, "by_day": by_day, "totals": totals}


# ---------- Scripted LLM ----------

@dataclass
class ScriptedLLM:
    """Replaces ``app.llm_client.chat`` / ``chat_json`` with a queue.

    Pop responses from `responses` in order — strings for chat, dicts/lists
    for chat_json. Captures every call into `calls` for assertions. Use
    via the install_llm() helper below to monkey-patch the module-level
    functions for the duration of a test.
    """
    responses: list = field(default_factory=list)
    calls: list = field(default_factory=list)

    def chat(self, system_prompt: str, user_prompt: str, **kwargs) -> str:
        self.calls.append({
            "kind": "chat",
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            **{k: v for k, v in kwargs.items() if k in ("temperature", "prompt_id", "caller", "pool_id")},
        })
        if not self.responses:
            return ""
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return str(nxt)

    def chat_json(self, system_prompt: str, user_prompt: str, *, expect: str = "object", **kwargs) -> Any:
        self.calls.append({
            "kind": "chat_json",
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "expect": expect,
            **{k: v for k, v in kwargs.items() if k in ("temperature", "prompt_id", "caller", "pool_id")},
        })
        if not self.responses:
            return {} if expect == "object" else []
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def install_llm(monkeypatch, scripted: ScriptedLLM, *modules: str):
    """Patch ``chat`` / ``chat_json`` on every module that imported them
    by name (``from app.llm_client import chat, chat_json``)."""
    import app.llm_client as llm_client
    monkeypatch.setattr(llm_client, "chat", scripted.chat)
    monkeypatch.setattr(llm_client, "chat_json", scripted.chat_json)
    for mod_name in modules:
        import importlib
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "chat"):
            monkeypatch.setattr(mod, "chat", scripted.chat, raising=False)
        if hasattr(mod, "chat_json"):
            monkeypatch.setattr(mod, "chat_json", scripted.chat_json, raising=False)


# ---------- Webhook capture ----------

@dataclass
class WebhookCapture:
    """Drop-in for `httpx.post` so notification dispatch is observable
    without leaving the process."""
    posts: list = field(default_factory=list)
    response_status: int = 200
    response_text: str = ""

    def post(self, url, json=None, timeout=None, **kwargs):
        self.posts.append({"url": url, "json": json, "timeout": timeout, **kwargs})

        class _Resp:
            def __init__(_self, status_code, text):
                _self.status_code = status_code
                _self.text = text

        return _Resp(self.response_status, self.response_text)


# ---------- Helpers ----------

def make_store(custom_fields: list | None = None) -> "tuple":
    """Convenience builder used by unit tests that exercise ResourceStore
    directly. Returns (store, embedder, vector_db, data_backend)."""
    from app.config import AppConfig
    from app.store import ResourceStore
    embedder = FakeEmbedder()
    vec = InMemoryVectorDB(dim=embedder.get_dimension())
    backend = InMemoryDataBackend()
    store = ResourceStore(AppConfig(), embedder, vec, backend)
    store.custom_fields = list(custom_fields or [])
    store.load()
    return store, embedder, vec, backend
