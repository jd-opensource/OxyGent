# Data persistence layer — per-pool ES and global ES backends.
# See README.md (Architecture) for the data backend overview.
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.models import Resource

logger = logging.getLogger(__name__)


@dataclass
class VectorMeta:
    resource_id: str
    text: str
    vec_type: str  # "descriptor" or "test_query"


class DataBackend(ABC):
    @abstractmethod
    def load_resources(self) -> dict[str, Resource]:
        ...

    @abstractmethod
    def load_vector_mapping(self) -> tuple[dict[int, VectorMeta], int]:
        ...

    @abstractmethod
    def save_resources(self, resources: dict[str, Resource]):
        ...

    @abstractmethod
    def save_vector_mapping(self, mapping: dict[int, VectorMeta], next_vector_id: int):
        ...

    def save_resource(self, resource_id: str, resource: Resource):
        """Incremental: save a single resource."""
        pass

    def save_vector_entries(self, entries: dict[int, VectorMeta], next_vector_id: int):
        """Incremental: save specific vector entries."""
        pass

    def delete_resource_data(self, resource_id: str, vector_ids: list[int]):
        """Incremental: delete a resource and its vectors."""
        pass


class JsonDataBackend(DataBackend):
    """Removed.

    The JSON-on-disk backend was deprecated and removed in favor of
    Elasticsearch (see DataBackend abstract class). This stub raises a
    descriptive error if anything still references the class — the only
    supported `data.backend` is `"es"`.
    """

    def __init__(self, *args, **kwargs):
        raise RuntimeError(
            "JsonDataBackend has been removed. Set `data.backend: \"es\"` in config.json."
        )


class EsDataBackend(DataBackend):
    def __init__(self, hosts, user: str, password: str, index_prefix: str, pool_id: str, timeout: int = 60, bulk_size: int = 500, max_retries: int = 3):
        from elasticsearch import Elasticsearch
        from elasticsearch.helpers import bulk
        self._bulk_fn = bulk
        self._bulk_size = bulk_size
        self._max_retries = max_retries
        self._client = Elasticsearch(
            hosts,
            http_auth=(user, password),
            timeout=timeout,
            max_retries=max_retries,
            retry_on_timeout=True,
        )
        self._res_index = f"{index_prefix}_{pool_id}_resources"
        self._vec_index = f"{index_prefix}_{pool_id}_vectors"
        self._meta_index = f"{index_prefix}_{pool_id}_meta"
        self._ensure_indices()

    def _ensure_indices(self):
        for idx in [self._res_index, self._vec_index, self._meta_index]:
            if not self._client.indices.exists(index=idx):
                # ignore=(400,) tolerates "resource_already_exists_exception"
                # that can occur when two requests race, or when a stale
                # index lingers after an incomplete pool deletion.
                self._client.indices.create(index=idx, body={
                    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                }, ignore=(400,))

    def _scroll_all(self, index: str, source: bool = True) -> list[dict]:
        results = []
        body = {"query": {"match_all": {}}, "size": 1000}
        if not source:
            body["_source"] = False
        resp = self._client.search(index=index, body=body, scroll="2m")
        scroll_id = resp.get("_scroll_id")
        hits = resp["hits"]["hits"]
        results.extend(hits)
        try:
            while hits:
                resp = self._client.scroll(scroll_id=scroll_id, scroll="2m")
                scroll_id = resp.get("_scroll_id")
                hits = resp["hits"]["hits"]
                results.extend(hits)
        finally:
            # Always clear the scroll context so a mid-loop ES failure doesn't
            # leak it server-side until the auto-timeout fires.
            if scroll_id:
                try:
                    self._client.clear_scroll(scroll_id=scroll_id, ignore=(404,))
                except Exception:
                    pass
        return results

    def load_resources(self) -> dict[str, Resource]:
        resources = {}
        for hit in self._scroll_all(self._res_index):
            resources[hit["_id"]] = Resource(**hit["_source"])
        return resources

    def load_vector_mapping(self) -> tuple[dict[int, VectorMeta], int]:
        mapping = {}
        next_vector_id = 0

        try:
            meta = self._client.get(index=self._meta_index, id="state")
            next_vector_id = meta["_source"].get("next_vector_id", 0)
        except Exception:
            pass

        for hit in self._scroll_all(self._vec_index):
            vid = int(hit["_id"])
            src = hit["_source"]
            mapping[vid] = VectorMeta(resource_id=src["resource_id"], text=src["text"], vec_type=src["vec_type"])
        return mapping, next_vector_id

    def save_resources(self, resources: dict[str, Resource]):
        existing = set()
        for hit in self._scroll_all(self._res_index, source=False):
            existing.add(hit["_id"])

        actions = []
        current_ids = set(resources.keys())
        for rid in existing - current_ids:
            actions.append({"_op_type": "delete", "_index": self._res_index, "_id": rid})
        for rid, resource in resources.items():
            actions.append({"_op_type": "index", "_index": self._res_index, "_id": rid, "_source": resource.model_dump()})
        if actions:
            self._bulk_fn(self._client, actions, chunk_size=self._bulk_size, max_retries=self._max_retries, raise_on_error=False)
        self._client.indices.refresh(index=self._res_index)

    def save_vector_mapping(self, mapping: dict[int, VectorMeta], next_vector_id: int):
        self._client.index(index=self._meta_index, id="state", body={"next_vector_id": next_vector_id})

        existing = set()
        for hit in self._scroll_all(self._vec_index, source=False):
            existing.add(hit["_id"])

        actions = []
        current_ids = {str(vid) for vid in mapping.keys()}
        for vid_str in existing - current_ids:
            actions.append({"_op_type": "delete", "_index": self._vec_index, "_id": vid_str})
        for vid, meta in mapping.items():
            actions.append({"_op_type": "index", "_index": self._vec_index, "_id": str(vid), "_source": {
                "resource_id": meta.resource_id,
                "text": meta.text,
                "vec_type": meta.vec_type,
            }})
        if actions:
            self._bulk_fn(self._client, actions, chunk_size=self._bulk_size, max_retries=self._max_retries, raise_on_error=False)
        self._client.indices.refresh(index=self._vec_index)
        self._client.indices.refresh(index=self._meta_index)

    def save_resource(self, resource_id: str, resource: Resource):
        # `refresh="true"` so a list/get immediately after this write sees the
        # change. Without it the new doc is invisible to `_scroll_all` for ~1s
        # (ES default refresh interval), which surfaces as "I just imported
        # but it's not in the list yet."
        self._client.index(index=self._res_index, id=resource_id, body=resource.model_dump(), refresh="true")

    def save_vector_entries(self, entries: dict[int, VectorMeta], next_vector_id: int):
        actions = [{"_op_type": "index", "_index": self._meta_index, "_id": "state", "_source": {"next_vector_id": next_vector_id}}]
        for vid, meta in entries.items():
            actions.append({"_op_type": "index", "_index": self._vec_index, "_id": str(vid), "_source": {
                "resource_id": meta.resource_id,
                "text": meta.text,
                "vec_type": meta.vec_type,
            }})
        self._bulk_fn(self._client, actions, chunk_size=self._bulk_size, max_retries=self._max_retries, raise_on_error=False, refresh="true")

    def delete_resource_data(self, resource_id: str, vector_ids: list[int]):
        actions = [{"_op_type": "delete", "_index": self._res_index, "_id": resource_id}]
        for vid in vector_ids:
            actions.append({"_op_type": "delete", "_index": self._vec_index, "_id": str(vid)})
        self._bulk_fn(self._client, actions, chunk_size=self._bulk_size, max_retries=self._max_retries, raise_on_error=False, refresh="true")


def create_data_backend(config, pool_id: str) -> DataBackend:
    """Create the per-pool data backend. Only Elasticsearch is supported."""
    return EsDataBackend(
        hosts=config.es.hosts,
        user=config.es.user,
        password=config.es.password,
        index_prefix=config.es.index_prefix,
        pool_id=pool_id,
        timeout=config.es.timeout,
        bulk_size=config.es.bulk_size,
        max_retries=config.es.max_retries,
    )


class GlobalDataBackend(ABC):
    """Backend for global data: pools, prompts, and recall history."""

    @abstractmethod
    def load_pools(self) -> dict:
        ...

    @abstractmethod
    def save_pools(self, pools: dict):
        ...

    @abstractmethod
    def load_prompts(self) -> dict:
        ...

    @abstractmethod
    def save_prompts(self, prompts: dict):
        ...

    @abstractmethod
    def load_recall_history(self, pool_id: str, limit: int = 50,
                             since_ts: str | None = None) -> list[dict]:
        ...

    @abstractmethod
    def save_recall_entry(self, pool_id: str, entry: dict):
        ...

    @abstractmethod
    def clear_recall_history(self, pool_id: str):
        ...

    def delete_recall_entry(self, pool_id: str, entry_id: str) -> bool:
        return False

    def save_eval_result(self, pool_id: str, entry: dict):
        raise NotImplementedError

    def load_eval_history(self, pool_id: str, limit: int = 50) -> list[dict]:
        return []

    def delete_eval_result(self, pool_id: str, eval_id: str) -> bool:
        return False

    def save_audit_log(self, entry: dict):
        raise NotImplementedError

    def load_audit_logs(self, pool_id: str | None, limit: int = 50, offset: int = 0, action: str | None = None) -> list[dict]:
        return []

    # Recall endpoints (per-pool named filters). Optional — backends without
    # support fall through to "no endpoints".
    def load_recall_endpoints(self, pool_id: str) -> dict:
        return {}

    def save_recall_endpoints(self, pool_id: str, endpoints: dict):
        pass

    # Patch tray (per-pool queue of proposed-but-unapplied patches from the
    # AI Optimizer). Backends without support fall through to "no tray".
    def save_patches(self, pool_id: str, entries: list[dict]):
        pass

    def load_patches(self, pool_id: str, status: str | None = None) -> list[dict]:
        return []

    def update_patch_status(self, pool_id: str, patch_id: str, status: str, note: str = "", actor: str = "") -> bool:
        return False

    def delete_patches(self, pool_id: str, run_id: str | None = None, patch_id: str | None = None) -> int:
        return 0

    # Mining candidates (per-pool queue of GT proposals from production traffic).
    def save_mine_candidates(self, pool_id: str, entries: list[dict]):
        pass

    def load_mine_candidates(self, pool_id: str, status: str | None = None,
                              limit: int = 1000) -> list[dict]:
        return []

    def update_mine_candidate(self, pool_id: str, candidate_id: str, fields: dict) -> bool:
        return False

    def delete_mine_candidates(self, pool_id: str, run_id: str | None = None,
                                candidate_id: str | None = None) -> int:
        return 0

    # Test-query metadata (M5): per-pool side table holding production-derived
    # weights and negative-GT examples. Decoupled from the Resource model so
    # resource CRUD stays simple. Each row: { id, pool_id, query (the canonical
    # rep_query text), weight, is_negative, source_run_id, created_at }.
    def save_test_metadata(self, pool_id: str, entries: list[dict]):
        pass

    def load_test_metadata(self, pool_id: str) -> list[dict]:
        return []

    def upsert_test_metadata(self, pool_id: str, entry: dict) -> bool:
        return False

    def delete_test_metadata(self, pool_id: str, query: str | None = None) -> int:
        return 0

    # ----- Auto-pilot (L4): per-pool config, KPI snapshots, run history -----

    def load_autopilot_config(self, pool_id: str) -> dict:
        return {}

    def save_autopilot_config(self, pool_id: str, config: dict):
        pass

    def save_kpi_snapshot(self, pool_id: str, snapshot: dict):
        pass

    def load_kpi_snapshots(self, pool_id: str, since_ts: str | None = None,
                            limit: int = 200) -> list[dict]:
        return []

    def save_autopilot_run(self, pool_id: str, run: dict):
        pass

    def update_autopilot_run(self, pool_id: str, run_id: str, fields: dict) -> bool:
        return False

    def load_autopilot_runs(self, pool_id: str, limit: int = 50) -> list[dict]:
        return []

    # ----- LLM call telemetry (for the Prompts page Token usage dashboard
    # and the Replay-against-history feature). One row per chat completion.
    # Backends without support fall through to "no telemetry" — the API
    # layer treats missing data as zero. -----

    def save_llm_call(self, entry: dict):
        pass

    def load_llm_calls(self, *, prompt_id: str | None = None,
                        since_ts: str | None = None, limit: int = 200) -> list[dict]:
        return []

    def summarize_llm_usage(self, *, since_ts: str | None = None) -> dict:
        """Returns aggregated counters for the dashboard:
            {"by_prompt": {pid: {calls, prompt_tokens, completion_tokens, cost_usd}},
             "by_day":    [{date, calls, prompt_tokens, completion_tokens, cost_usd}, ...],
             "totals":    {calls, prompt_tokens, completion_tokens, cost_usd}}
        """
        return {"by_prompt": {}, "by_day": [], "totals": {
            "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0,
        }}


class JsonGlobalBackend(GlobalDataBackend):
    """Removed.

    The JSON-on-disk global backend (pools / prompts / recall history / eval
    history / audit log / recall endpoints, all stored as JSON files under
    `data/`) was deprecated and removed. Use Elasticsearch.
    """

    def __init__(self, *args, **kwargs):
        raise RuntimeError(
            "JsonGlobalBackend has been removed. Set `data.backend: \"es\"` in config.json."
        )

    def load_pools(self) -> dict:
        return {}

    def save_pools(self, pools: dict):
        raise RuntimeError("JsonGlobalBackend has been removed; use Elasticsearch.")

    def load_prompts(self) -> dict:
        return {}

    def save_prompts(self, prompts: dict):
        raise RuntimeError("JsonGlobalBackend has been removed; use Elasticsearch.")

    def load_recall_history(self, pool_id: str, limit: int = 50) -> list[dict]:
        return []

    def save_recall_entry(self, pool_id: str, entry: dict):
        raise RuntimeError("JsonGlobalBackend has been removed; use Elasticsearch.")

    def clear_recall_history(self, pool_id: str):
        pass


class EsGlobalBackend(GlobalDataBackend):
    def __init__(self, hosts, user: str, password: str, index_prefix: str, timeout: int = 60):
        from elasticsearch import Elasticsearch
        self._client = Elasticsearch(
            hosts,
            http_auth=(user, password),
            timeout=timeout,
            max_retries=3,
            retry_on_timeout=True,
        )
        self._index_prefix = index_prefix
        self._pools_index = f"{index_prefix}_pools"
        self._prompts_index = f"{index_prefix}_prompts"
        self._recall_index = f"{index_prefix}_recall_history"
        self._eval_index = f"{index_prefix}_eval_history"
        self._audit_index = f"{index_prefix}_audit_log"
        self._endpoints_index = f"{index_prefix}_recall_endpoints"
        self._patches_index = f"{index_prefix}_patch_tray"
        self._mine_index = f"{index_prefix}_mine_candidates"
        self._test_meta_index = f"{index_prefix}_test_metadata"
        self._autopilot_config_index = f"{index_prefix}_autopilot_config"
        self._kpi_index = f"{index_prefix}_kpi_snapshots"
        self._autopilot_runs_index = f"{index_prefix}_autopilot_runs"
        self._llm_calls_index = f"{index_prefix}_llm_calls"
        for idx in [self._pools_index, self._prompts_index, self._endpoints_index]:
            if not self._client.indices.exists(index=idx):
                self._client.indices.create(index=idx, body={
                    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                }, ignore=(400,))
        self._ensure_recall_index()
        self._ensure_eval_index()
        self._ensure_audit_index()
        self._ensure_patches_index()
        self._ensure_mine_index()
        self._ensure_test_meta_index()
        self._ensure_autopilot_indexes()

    def _ensure_eval_index(self):
        if not self._client.indices.exists(index=self._eval_index):
            self._client.indices.create(index=self._eval_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "pool_id": {"type": "keyword"},
                        "id": {"type": "keyword"},
                        "timestamp": {"type": "date"},
                        "note": {"type": "text"},
                        "recall_at_n": {"type": "float"},
                        "mrr_at_n": {"type": "float"},
                    }
                }
            }, ignore=(400,))

    def _ensure_audit_index(self):
        if not self._client.indices.exists(index=self._audit_index):
            self._client.indices.create(index=self._audit_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "pool_id": {"type": "keyword"},
                        "action": {"type": "keyword"},
                        "timestamp": {"type": "date"},
                        "target_id": {"type": "keyword"},
                    }
                }
            }, ignore=(400,))

    def _ensure_recall_index(self):
        if not self._client.indices.exists(index=self._recall_index):
            self._client.indices.create(index=self._recall_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "pool_id": {"type": "keyword"},
                        "timestamp": {"type": "date"},
                        "query": {"type": "text"},
                        "mode": {"type": "keyword"},
                        "top_k": {"type": "integer"},
                        "result_count": {"type": "integer"},
                    }
                }
            }, ignore=(400,))
        else:
            try:
                self._client.indices.put_mapping(index=self._recall_index, body={
                    "dynamic": True,
                    "properties": {
                        "pool_id": {"type": "keyword"},
                        "timestamp": {"type": "date"},
                        "mode": {"type": "keyword"},
                        "top_k": {"type": "integer"},
                        "result_count": {"type": "integer"},
                    }
                })
            except Exception:
                pass

    def load_pools(self) -> dict:
        try:
            resp = self._client.get(index=self._pools_index, id="data")
            return resp["_source"].get("pools", {})
        except Exception:
            return {}

    def save_pools(self, pools: dict):
        self._client.index(index=self._pools_index, id="data", body={"pools": pools})

    def load_prompts(self) -> dict:
        try:
            resp = self._client.get(index=self._prompts_index, id="data")
            return resp["_source"].get("prompts", {})
        except Exception:
            return {}

    def save_prompts(self, prompts: dict):
        self._client.index(index=self._prompts_index, id="data", body={"prompts": prompts})

    def load_recall_endpoints(self, pool_id: str) -> dict:
        """Per-pool endpoints stored as a single ES doc keyed by pool_id."""
        try:
            resp = self._client.get(index=self._endpoints_index, id=pool_id)
            return resp["_source"].get("endpoints", {})
        except Exception:
            return {}

    def save_recall_endpoints(self, pool_id: str, endpoints: dict):
        # `refresh="true"` so the next list/get reads the new state — endpoint
        # writes are infrequent so the refresh cost is fine.
        self._client.index(
            index=self._endpoints_index,
            id=pool_id,
            body={"pool_id": pool_id, "endpoints": endpoints},
            refresh="true",
        )

    def load_recall_history(self, pool_id: str, limit: int = 50,
                             since_ts: str | None = None) -> list[dict]:
        try:
            must = [{"term": {"pool_id": pool_id}}]
            if since_ts:
                must.append({"range": {"timestamp": {"gte": since_ts}}})
            body = {
                "query": {"bool": {"must": must}},
                "sort": [{"timestamp": {"order": "desc"}}],
                "size": min(limit, 10000),
            }
            resp = self._client.search(index=self._recall_index, body=body)
            results = [hit["_source"] for hit in resp["hits"]["hits"]]
            results.reverse()
            return results
        except Exception:
            return []

    def save_recall_entry(self, pool_id: str, entry: dict):
        entry["pool_id"] = pool_id
        self._client.index(index=self._recall_index, body=entry, refresh="true")

    def clear_recall_history(self, pool_id: str):
        self._client.delete_by_query(index=self._recall_index, body={
            "query": {"term": {"pool_id": pool_id}}
        }, ignore=(404,))

    def delete_recall_entry(self, pool_id: str, entry_id: str) -> bool:
        try:
            resp = self._client.delete_by_query(index=self._recall_index, body={
                "query": {"bool": {"must": [
                    {"term": {"pool_id": pool_id}},
                    {"term": {"id": entry_id}},
                ]}}
            }, refresh="true", ignore=(404,))
            return (resp.get("deleted") or 0) > 0
        except Exception:
            return False

    def delete_pool_indices(self, index_prefix: str, pool_id: str):
        for suffix in ["resources", "vectors", "meta"]:
            idx = f"{index_prefix}_{pool_id}_{suffix}"
            self._client.indices.delete(index=idx, ignore=(404,))

    def save_eval_result(self, pool_id: str, entry: dict):
        entry["pool_id"] = pool_id
        self._client.index(index=self._eval_index, id=entry["id"], body=entry, refresh="true")

    def load_eval_history(self, pool_id: str, limit: int = 50) -> list[dict]:
        try:
            body = {
                "query": {"term": {"pool_id": pool_id}},
                "sort": [{"timestamp": {"order": "desc"}}],
                "size": limit,
            }
            resp = self._client.search(index=self._eval_index, body=body)
            results = [hit["_source"] for hit in resp["hits"]["hits"]]
            results.reverse()
            return results
        except Exception:
            return []

    def delete_eval_result(self, pool_id: str, eval_id: str) -> bool:
        try:
            resp = self._client.delete(index=self._eval_index, id=eval_id, ignore=(404,))
            return resp.get("result") == "deleted"
        except Exception:
            return False

    def delete_eval_history_pool(self, pool_id: str) -> int:
        """Delete every eval-history row for `pool_id`. Used by pool deletion."""
        try:
            resp = self._client.delete_by_query(index=self._eval_index, body={
                "query": {"term": {"pool_id": pool_id}},
            }, refresh=True)
            return int(resp.get("deleted") or 0)
        except Exception:
            return 0

    def delete_audit_logs_pool(self, pool_id: str) -> int:
        """Delete every audit log for `pool_id`. Used by pool deletion."""
        try:
            resp = self._client.delete_by_query(index=self._audit_index, body={
                "query": {"term": {"pool_id": pool_id}},
            }, refresh=True)
            return int(resp.get("deleted") or 0)
        except Exception:
            return 0

    def delete_autopilot_data(self, pool_id: str) -> int:
        """Delete kpi_snapshots + autopilot_runs + autopilot_config for a pool.

        Returns total docs removed. Used by pool deletion.
        """
        total = 0
        for idx in (self._kpi_index, self._autopilot_runs_index):
            try:
                resp = self._client.delete_by_query(index=idx, body={
                    "query": {"term": {"pool_id": pool_id}},
                }, refresh=True)
                total += int(resp.get("deleted") or 0)
            except Exception:
                pass
        # Autopilot config is stored as a single doc keyed by pool_id.
        try:
            self._client.delete(index=self._autopilot_config_index, id=pool_id, ignore=(404,))
        except (Exception, AttributeError):
            pass
        return total

    def save_audit_log(self, entry: dict):
        self._client.index(index=self._audit_index, body=entry, refresh="true")

    def load_audit_logs(self, pool_id: str | None, limit: int = 50, offset: int = 0, action: str | None = None) -> list[dict]:
        try:
            must = []
            if pool_id:
                must.append({"term": {"pool_id": pool_id}})
            if action:
                must.append({"term": {"action": action}})
            body = {
                "query": {"bool": {"must": must}} if must else {"match_all": {}},
                "sort": [{"timestamp": {"order": "desc"}}],
                "size": limit,
                "from": offset,
            }
            resp = self._client.search(index=self._audit_index, body=body)
            return [hit["_source"] for hit in resp["hits"]["hits"]]
        except Exception:
            return []

    # ----- Patch Tray (proposed-but-unapplied AI optimizer patches) -----

    def _ensure_patches_index(self):
        if not self._client.indices.exists(index=self._patches_index):
            self._client.indices.create(index=self._patches_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "id": {"type": "keyword"},
                        "pool_id": {"type": "keyword"},
                        "run_id": {"type": "keyword"},
                        "status": {"type": "keyword"},     # pending | approved | rejected | stale
                        "action_type": {"type": "keyword"},
                        "resource_id": {"type": "keyword"},
                        "iter": {"type": "integer"},
                        "created_at": {"type": "date"},
                        "decided_at": {"type": "date"},
                    },
                },
            }, ignore=(400,))

    def save_patches(self, pool_id: str, entries: list[dict]):
        """Bulk-write patches. Each entry must already include an `id` and `pool_id`."""
        if not entries:
            return
        from elasticsearch.helpers import bulk
        actions = [
            {"_index": self._patches_index, "_id": e["id"], "_source": {**e, "pool_id": pool_id}}
            for e in entries
        ]
        bulk(self._client, actions, refresh="true")

    def load_patches(self, pool_id: str, status: str | None = None) -> list[dict]:
        try:
            must = [{"term": {"pool_id": pool_id}}]
            if status:
                must.append({"term": {"status": status}})
            body = {
                "query": {"bool": {"must": must}},
                "sort": [{"created_at": {"order": "desc"}}],
                "size": 500,
            }
            resp = self._client.search(index=self._patches_index, body=body)
            return [hit["_source"] for hit in resp["hits"]["hits"]]
        except Exception:
            return []

    def update_patch_status(self, pool_id: str, patch_id: str, status: str, note: str = "", actor: str = "") -> bool:
        try:
            doc = {"status": status, "decided_at": _now_iso(), "decision_note": note}
            if actor:
                doc["approved_by"] = actor
            self._client.update(index=self._patches_index, id=patch_id, body={"doc": doc}, refresh="true")
            return True
        except Exception:
            return False

    def delete_patches(self, pool_id: str, run_id: str | None = None, patch_id: str | None = None) -> int:
        try:
            must = [{"term": {"pool_id": pool_id}}]
            if patch_id:
                must.append({"term": {"id": patch_id}})
            if run_id:
                must.append({"term": {"run_id": run_id}})
            resp = self._client.delete_by_query(index=self._patches_index, body={
                "query": {"bool": {"must": must}}
            }, refresh="true", ignore=(404,))
            return int(resp.get("deleted") or 0)
        except Exception:
            return 0

    # ----- Mining candidates (per-pool GT proposals from production traffic) -----

    def _ensure_mine_index(self):
        if not self._client.indices.exists(index=self._mine_index):
            self._client.indices.create(index=self._mine_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "id": {"type": "keyword"},
                        "pool_id": {"type": "keyword"},
                        "run_id": {"type": "keyword"},
                        "rep_query": {"type": "text"},
                        "status": {"type": "keyword"},     # pending|approved|rejected|applied|stale
                        "frequency": {"type": "integer"},
                        "top1_resource_id": {"type": "keyword"},
                        "decision_resource_id": {"type": "keyword"},
                        "first_seen": {"type": "date"},
                        "last_seen": {"type": "date"},
                        "created_at": {"type": "date"},
                        "decided_at": {"type": "date"},
                    },
                },
            }, ignore=(400,))

    def save_mine_candidates(self, pool_id: str, entries: list[dict]):
        if not entries:
            return
        from elasticsearch.helpers import bulk
        actions = [
            {"_index": self._mine_index, "_id": e["id"], "_source": {**e, "pool_id": pool_id}}
            for e in entries
        ]
        bulk(self._client, actions, refresh="true")

    def load_mine_candidates(self, pool_id: str, status: str | None = None,
                              limit: int = 1000) -> list[dict]:
        try:
            must = [{"term": {"pool_id": pool_id}}]
            if status:
                must.append({"term": {"status": status}})
            body = {
                "query": {"bool": {"must": must}},
                # Sort by frequency desc so the highest-impact candidates
                # surface first; secondary key is created_at desc to keep
                # newest-from-the-same-frequency on top.
                "sort": [{"frequency": {"order": "desc"}}, {"created_at": {"order": "desc"}}],
                "size": min(limit, 10000),
            }
            resp = self._client.search(index=self._mine_index, body=body)
            return [hit["_source"] for hit in resp["hits"]["hits"]]
        except Exception:
            return []

    def update_mine_candidate(self, pool_id: str, candidate_id: str, fields: dict) -> bool:
        try:
            body = {"doc": {**fields}}
            self._client.update(index=self._mine_index, id=candidate_id, body=body, refresh="true")
            return True
        except Exception:
            return False

    def delete_mine_candidates(self, pool_id: str, run_id: str | None = None,
                                candidate_id: str | None = None) -> int:
        try:
            must = [{"term": {"pool_id": pool_id}}]
            if candidate_id:
                must.append({"term": {"id": candidate_id}})
            if run_id:
                must.append({"term": {"run_id": run_id}})
            resp = self._client.delete_by_query(index=self._mine_index, body={
                "query": {"bool": {"must": must}}
            }, refresh="true", ignore=(404,))
            return int(resp.get("deleted") or 0)
        except Exception:
            return 0

    # ----- Test-query metadata (M5): weights + negative GT, per-pool -----
    # ID is sha256(pool_id|query) so re-applying the same query just
    # increments weight via upsert (no duplicates).

    def _ensure_test_meta_index(self):
        if not self._client.indices.exists(index=self._test_meta_index):
            self._client.indices.create(index=self._test_meta_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "pool_id": {"type": "keyword"},
                        "query": {"type": "keyword"},   # canonical (rep_query); exact-match dedupe
                        "weight": {"type": "integer"},  # frequency observed in production window
                        "is_negative": {"type": "boolean"},
                        "source_run_id": {"type": "keyword"},
                        "created_at": {"type": "date"},
                        "updated_at": {"type": "date"},
                    },
                },
            }, ignore=(400,))

    @staticmethod
    def _test_meta_id(pool_id: str, query: str) -> str:
        import hashlib
        h = hashlib.sha256(f"{pool_id}|{query}".encode("utf-8")).hexdigest()
        return h[:32]

    def save_test_metadata(self, pool_id: str, entries: list[dict]):
        if not entries:
            return
        from elasticsearch.helpers import bulk
        actions = []
        for e in entries:
            q = e.get("query", "")
            doc_id = self._test_meta_id(pool_id, q)
            doc = {**e, "pool_id": pool_id, "id": doc_id}
            actions.append({"_index": self._test_meta_index, "_id": doc_id, "_source": doc})
        bulk(self._client, actions, refresh="true")

    def load_test_metadata(self, pool_id: str) -> list[dict]:
        try:
            body = {"query": {"term": {"pool_id": pool_id}}, "size": 10000}
            resp = self._client.search(index=self._test_meta_index, body=body)
            return [hit["_source"] for hit in resp["hits"]["hits"]]
        except Exception:
            return []

    def upsert_test_metadata(self, pool_id: str, entry: dict) -> bool:
        try:
            q = entry.get("query", "")
            if not q:
                return False
            doc_id = self._test_meta_id(pool_id, q)
            doc = {**entry, "pool_id": pool_id, "id": doc_id}
            self._client.index(index=self._test_meta_index, id=doc_id,
                                body=doc, refresh="true")
            return True
        except Exception:
            return False

    def delete_test_metadata(self, pool_id: str, query: str | None = None) -> int:
        try:
            must = [{"term": {"pool_id": pool_id}}]
            if query:
                must.append({"term": {"query": query}})
            resp = self._client.delete_by_query(index=self._test_meta_index, body={
                "query": {"bool": {"must": must}}
            }, refresh="true", ignore=(404,))
            return int(resp.get("deleted") or 0)
        except Exception:
            return 0

    # ----- Auto-pilot (L4) -----
    # Three indexes:
    #   _autopilot_config_index: doc_id == pool_id, the per-pool rule set
    #   _kpi_index:              one doc per snapshot, time-series of metrics
    #   _autopilot_runs_index:   one doc per pipeline run (status machine)

    def _ensure_autopilot_indexes(self):
        if not self._client.indices.exists(index=self._autopilot_config_index):
            self._client.indices.create(index=self._autopilot_config_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
            }, ignore=(400,))
        if not self._client.indices.exists(index=self._kpi_index):
            self._client.indices.create(index=self._kpi_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "pool_id": {"type": "keyword"},
                        "timestamp": {"type": "date"},
                        "weighted_recall_at_n": {"type": "float"},
                        "weighted_fp_rate": {"type": "float"},
                        "drift_weighted_coverage": {"type": "float"},
                    },
                },
            }, ignore=(400,))
        if not self._client.indices.exists(index=self._autopilot_runs_index):
            self._client.indices.create(index=self._autopilot_runs_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "id": {"type": "keyword"},
                        "pool_id": {"type": "keyword"},
                        "status": {"type": "keyword"},   # running|completed|failed|circuit_broken
                        "trigger": {"type": "keyword"},  # kpi_breach|manual|scheduled
                        "started_at": {"type": "date"},
                        "ended_at": {"type": "date"},
                    },
                },
            }, ignore=(400,))

    def load_autopilot_config(self, pool_id: str) -> dict:
        try:
            resp = self._client.get(index=self._autopilot_config_index, id=pool_id, ignore=(404,))
            if resp.get("found"):
                return resp["_source"]
            return {}
        except Exception:
            return {}

    def save_autopilot_config(self, pool_id: str, config: dict):
        body = {**config, "pool_id": pool_id, "updated_at": _now_iso()}
        self._client.index(index=self._autopilot_config_index, id=pool_id,
                            body=body, refresh="true")

    def save_kpi_snapshot(self, pool_id: str, snapshot: dict):
        doc = {**snapshot, "pool_id": pool_id}
        # No fixed id — append-only time series.
        self._client.index(index=self._kpi_index, body=doc, refresh="false")

    def load_kpi_snapshots(self, pool_id: str, since_ts: str | None = None,
                            limit: int = 200) -> list[dict]:
        try:
            must = [{"term": {"pool_id": pool_id}}]
            if since_ts:
                must.append({"range": {"timestamp": {"gte": since_ts}}})
            body = {
                "query": {"bool": {"must": must}},
                "sort": [{"timestamp": {"order": "desc"}}],
                "size": min(limit, 1000),
            }
            resp = self._client.search(index=self._kpi_index, body=body)
            results = [hit["_source"] for hit in resp["hits"]["hits"]]
            results.reverse()
            return results
        except Exception:
            return []

    def save_autopilot_run(self, pool_id: str, run: dict):
        doc = {**run, "pool_id": pool_id}
        run_id = run.get("id")
        if not run_id:
            return
        self._client.index(index=self._autopilot_runs_index, id=run_id,
                            body=doc, refresh="true")

    def update_autopilot_run(self, pool_id: str, run_id: str, fields: dict) -> bool:
        try:
            self._client.update(index=self._autopilot_runs_index, id=run_id,
                                 body={"doc": {**fields}}, refresh="true")
            return True
        except Exception:
            return False

    def load_autopilot_runs(self, pool_id: str, limit: int = 50) -> list[dict]:
        try:
            body = {
                "query": {"term": {"pool_id": pool_id}},
                "sort": [{"started_at": {"order": "desc"}}],
                "size": min(limit, 500),
            }
            resp = self._client.search(index=self._autopilot_runs_index, body=body)
            return [hit["_source"] for hit in resp["hits"]["hits"]]
        except Exception:
            return []

    # ----- LLM call telemetry -----

    def _ensure_llm_calls_index(self):
        if not self._client.indices.exists(index=self._llm_calls_index):
            self._client.indices.create(index=self._llm_calls_index, body={
                "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                "mappings": {
                    "dynamic": True,
                    "properties": {
                        "ts": {"type": "date"},
                        "model": {"type": "keyword"},
                        "prompt_id": {"type": "keyword"},
                        "caller": {"type": "keyword"},
                        "pool_id": {"type": "keyword"},
                        "temperature": {"type": "float"},
                        "prompt_tokens": {"type": "integer"},
                        "completion_tokens": {"type": "integer"},
                        "total_tokens": {"type": "integer"},
                        "cost_usd": {"type": "float"},
                        "latency_ms": {"type": "integer"},
                        "ok": {"type": "boolean"},
                        # Snapshots — not indexed for search to keep the index lean.
                        "system_prompt": {"type": "text", "index": False},
                        "user_prompt": {"type": "text", "index": False},
                        "output": {"type": "text", "index": False},
                    },
                },
            }, ignore=(400,))

    def save_llm_call(self, entry: dict):
        try:
            self._ensure_llm_calls_index()
            self._client.index(index=self._llm_calls_index, body=entry, refresh=False)
        except Exception:
            # Telemetry must never break the user-facing call. Swallow.
            pass

    def load_llm_calls(self, *, prompt_id: str | None = None,
                        since_ts: str | None = None, limit: int = 200) -> list[dict]:
        try:
            must = []
            if prompt_id:
                must.append({"term": {"prompt_id": prompt_id}})
            if since_ts:
                must.append({"range": {"ts": {"gte": since_ts}}})
            body = {
                "query": {"bool": {"must": must}} if must else {"match_all": {}},
                "sort": [{"ts": {"order": "desc"}}],
                "size": min(limit, 1000),
            }
            resp = self._client.search(index=self._llm_calls_index, body=body)
            return [hit["_source"] for hit in resp["hits"]["hits"]]
        except Exception:
            return []

    def summarize_llm_usage(self, *, since_ts: str | None = None) -> dict:
        try:
            query = {"range": {"ts": {"gte": since_ts}}} if since_ts else {"match_all": {}}
            body = {
                "size": 0,
                "query": query,
                "aggs": {
                    "by_prompt": {
                        "terms": {"field": "prompt_id", "size": 50, "missing": "(unknown)"},
                        "aggs": {
                            "prompt_tokens": {"sum": {"field": "prompt_tokens"}},
                            "completion_tokens": {"sum": {"field": "completion_tokens"}},
                            "total_tokens": {"sum": {"field": "total_tokens"}},
                            "cost_usd": {"sum": {"field": "cost_usd"}},
                            "latency_ms": {"avg": {"field": "latency_ms"}},
                            "ok_count": {"filter": {"term": {"ok": True}}},
                        },
                    },
                    "by_day": {
                        "date_histogram": {
                            "field": "ts",
                            "calendar_interval": "day",
                            "min_doc_count": 0,
                        },
                        "aggs": {
                            "prompt_tokens": {"sum": {"field": "prompt_tokens"}},
                            "completion_tokens": {"sum": {"field": "completion_tokens"}},
                            "total_tokens": {"sum": {"field": "total_tokens"}},
                            "cost_usd": {"sum": {"field": "cost_usd"}},
                        },
                    },
                    "totals": {
                        "filters": {
                            "filters": {"all": {"match_all": {}}},
                        },
                        "aggs": {
                            "prompt_tokens": {"sum": {"field": "prompt_tokens"}},
                            "completion_tokens": {"sum": {"field": "completion_tokens"}},
                            "total_tokens": {"sum": {"field": "total_tokens"}},
                            "cost_usd": {"sum": {"field": "cost_usd"}},
                        },
                    },
                },
            }
            resp = self._client.search(index=self._llm_calls_index, body=body)
            aggs = resp.get("aggregations") or {}
            by_prompt = {}
            for b in (aggs.get("by_prompt") or {}).get("buckets", []):
                by_prompt[b["key"]] = {
                    "calls": b["doc_count"],
                    "ok_calls": ((b.get("ok_count") or {}).get("doc_count") or 0),
                    "prompt_tokens": int((b.get("prompt_tokens") or {}).get("value") or 0),
                    "completion_tokens": int((b.get("completion_tokens") or {}).get("value") or 0),
                    "total_tokens": int((b.get("total_tokens") or {}).get("value") or 0),
                    "cost_usd": round((b.get("cost_usd") or {}).get("value") or 0.0, 6),
                    "avg_latency_ms": int((b.get("latency_ms") or {}).get("value") or 0),
                }
            by_day = []
            for b in (aggs.get("by_day") or {}).get("buckets", []):
                by_day.append({
                    "date": b.get("key_as_string"),
                    "calls": b["doc_count"],
                    "prompt_tokens": int((b.get("prompt_tokens") or {}).get("value") or 0),
                    "completion_tokens": int((b.get("completion_tokens") or {}).get("value") or 0),
                    "total_tokens": int((b.get("total_tokens") or {}).get("value") or 0),
                    "cost_usd": round((b.get("cost_usd") or {}).get("value") or 0.0, 6),
                })
            totals_buckets = ((aggs.get("totals") or {}).get("buckets") or {}).get("all", {})
            totals = {
                "calls": totals_buckets.get("doc_count", 0),
                "prompt_tokens": int((totals_buckets.get("prompt_tokens") or {}).get("value") or 0),
                "completion_tokens": int((totals_buckets.get("completion_tokens") or {}).get("value") or 0),
                "total_tokens": int((totals_buckets.get("total_tokens") or {}).get("value") or 0),
                "cost_usd": round((totals_buckets.get("cost_usd") or {}).get("value") or 0.0, 6),
            }
            return {"by_prompt": by_prompt, "by_day": by_day, "totals": totals}
        except Exception:
            return {"by_prompt": {}, "by_day": [], "totals": {
                "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0,
            }}


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def create_global_backend(config) -> GlobalDataBackend:
    """Always return the Elasticsearch global backend.

    The legacy JSON-on-disk backend has been removed; ES is the only supported
    storage. The `data.backend` config knob is ignored (kept in the schema
    only for backward compatibility with old config.json files).
    """
    return EsGlobalBackend(
        hosts=config.es.hosts,
        user=config.es.user,
        password=config.es.password,
        index_prefix=config.es.index_prefix,
        timeout=config.es.timeout,
    )
