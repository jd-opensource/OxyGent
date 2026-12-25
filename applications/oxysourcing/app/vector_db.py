# Vector database abstraction — Vearch 3.3 implementation.
# See README.md (Architecture) for the vector backend overview.
from __future__ import annotations

import json
from abc import ABC, abstractmethod

import numpy as np


class BaseVectorDB(ABC):
    @abstractmethod
    def add(self, vectors: np.ndarray, ids: np.ndarray, metadata: list[dict] | None = None) -> None:
        ...

    @abstractmethod
    def remove(self, ids: np.ndarray) -> None:
        ...

    @abstractmethod
    def search(self, query: np.ndarray, top_k: int, filter_clauses: list | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Returns (distances, indices) arrays. query shape: (1, dim).

        `filter_clauses` is an optional list of backend-native filter clauses
        (e.g. Vearch 3.3 filter DSL). Pass None for unfiltered search.
        """

    def batch_search(self, queries: np.ndarray, top_k: int) -> tuple[np.ndarray, np.ndarray]:
        """Returns (distances, indices) for multiple queries. queries shape: (n, dim).
        Default: sequential search. Override for batch-optimized backends."""
        all_d, all_i = [], []
        for i in range(queries.shape[0]):
            d, idx = self.search(queries[i:i+1], top_k)
            all_d.append(d[0])
            all_i.append(idx[0])
        return np.array(all_d, dtype="float32"), np.array(all_i, dtype="int64")

    @abstractmethod
    def reconstruct_all(self) -> tuple[list[int], np.ndarray]:
        """Returns (id_list, vectors_matrix)."""

    @property
    @abstractmethod
    def total(self) -> int:
        ...

    @abstractmethod
    def save(self) -> None:
        ...

    @abstractmethod
    def load(self) -> None:
        ...

    def storage_info(self) -> dict:
        """Backend-specific storage / sizing info for the Storage page.

        Default implementation reports just the type and total. Subclasses
        override to add backend-specific metadata (file size, partition info,
        Vearch space describe payload, etc).
        """
        try:
            total = self.total
        except Exception:
            total = None
        return {
            "backend": type(self).__name__.replace("VectorDB", "").lower(),
            "total_vectors": total,
        }


class FaissVectorDB(BaseVectorDB):
    """Removed.

    The FAISS local backend was deprecated and removed; Vearch is the only
    supported vector backend. Kept as a stub so any leftover import / config
    pointing here fails fast with a clear message.
    """

    def __init__(self, *args, **kwargs):
        raise RuntimeError(
            "FaissVectorDB has been removed. Set `vector_backend: \"vearch\"` on the pool."
        )

    # Stub abstract methods so `FaissVectorDB(...)` would have raised before
    # reaching here, but Python's ABC machinery is satisfied even when the
    # class is never instantiated.
    def add(self, *a, **kw): raise RuntimeError("FaissVectorDB removed")
    def remove(self, *a, **kw): raise RuntimeError("FaissVectorDB removed")
    def search(self, *a, **kw): raise RuntimeError("FaissVectorDB removed")
    def reconstruct_all(self): raise RuntimeError("FaissVectorDB removed")
    @property
    def total(self) -> int: raise RuntimeError("FaissVectorDB removed")
    def save(self): raise RuntimeError("FaissVectorDB removed")
    def load(self): raise RuntimeError("FaissVectorDB removed")


class VearchVectorDB(BaseVectorDB):
    """Vearch 3.3 backend.

    The space schema includes the custom fields declared on the pool, so that
    filter pushdown at recall time is real (no Python-side rescue). Field
    typing follows this map:
        PoolField.type   →  Vearch property
        ----------------------------------------------------------
        string           →  {"type": "string", "index": True}
        number           →  {"type": "float",  "index": True}
        bool             →  {"type": "string", "index": True}     # stored as "true"/"false"
        tags             →  {"type": "string", "index": True, "array": True}
    """
    def __init__(
        self,
        dim: int,
        master_url: str,
        router_url: str,
        db_name: str,
        space_name: str,
        max_concurrent: int = 8,
        custom_fields: list | None = None,
    ):
        self._dim = dim
        self._master_url = master_url
        self._router_url = router_url
        self._db_name = db_name
        self._space_name = space_name
        self._docs: dict[str, np.ndarray] = {}
        self._max_concurrent = max_concurrent
        # Each entry: object with .key and .type, as supplied by PoolManager.
        self._custom_fields = list(custom_fields or [])

    @staticmethod
    def _custom_property(field) -> dict:
        t = getattr(field, "type", "string")
        if t == "number":
            return {"type": "float", "index": True}
        if t == "bool":
            return {"type": "string", "index": True}
        if t == "tags":
            return {"type": "string", "index": True, "array": True}
        return {"type": "string", "index": True}

    @staticmethod
    def _coerce_for_vearch(field, value):
        """Coerce a Resource.custom value into the wire-form Vearch expects.

        Bool → "true"/"false" string. Tags → list[str]. Number → float.
        Returns None when the value is missing — caller should skip the field.
        """
        if value is None:
            return None
        t = getattr(field, "type", "string")
        if t == "bool":
            if isinstance(value, bool):
                return "true" if value else "false"
            if isinstance(value, str):
                lo = value.strip().lower()
                if lo in ("true", "1", "yes"):
                    return "true"
                if lo in ("false", "0", "no", ""):
                    return "false"
            if isinstance(value, (int, float)):
                return "true" if value else "false"
            return "false"
        if t == "number":
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
        if t == "tags":
            if isinstance(value, list):
                return [str(x) for x in value if str(x).strip()]
            if isinstance(value, str):
                return [s.strip() for s in value.split(",") if s.strip()]
            return [str(value)]
        # string fallback
        return str(value)

    def _ensure_space(self):
        import httpx
        try:
            resp = httpx.get(f"{self._master_url}/space/{self._db_name}/{self._space_name}", timeout=10)
            if resp.json().get("msg") == "success":
                return
        except Exception:
            pass
        # Create DB (ignore if exists)
        try:
            httpx.put(f"{self._master_url}/db/_create", json={"name": self._db_name}, timeout=10)
        except Exception:
            pass
        # Build schema: built-in fields + each custom field declared on the pool.
        properties = {
            "vec_type": {"type": "string", "index": True},
            "resource_id": {"type": "string", "index": True},
            "vector": {"dimension": self._dim, "type": "vector"},
        }
        for f in self._custom_fields:
            key = getattr(f, "key", None)
            if not key or key in properties:
                continue
            properties[key] = self._custom_property(f)
        space_config = {
            "name": self._space_name,
            "partition_num": 1,
            "replica_num": 1,
            "engine": {
                "index_size": 70000,
                "id_type": "String",
                "retrieval_type": "FLAT",
                "retrieval_param": {"metric_type": "InnerProduct"},
            },
            "properties": properties,
        }
        httpx.put(f"{self._master_url}/space/{self._db_name}/_create", json=space_config, timeout=10)

    def add(self, vectors: np.ndarray, ids: np.ndarray, metadata: list[dict] | None = None) -> None:
        import httpx
        self._ensure_space()
        items = ""
        for i, (vec, vid) in enumerate(zip(vectors, ids)):
            doc = {"vector": {"feature": [float(x) for x in vec]}}
            if metadata and i < len(metadata):
                doc.update(metadata[i])
            items += json.dumps({"index": {"_id": str(int(vid))}}) + "\n" + json.dumps(doc) + "\n"
            self._docs[str(int(vid))] = vec
        # `refresh=true`: block until the new docs are searchable. Without it
        # there's a 1-second-ish delay before a freshly-imported resource
        # shows up in recall, which is confusing during interactive use
        # (e.g. "import 50 sample tools → run Recall → no hits"). The cost
        # is small for OxySourcing's write volume.
        httpx.post(
            f"{self._router_url}/{self._db_name}/{self._space_name}/_bulk?refresh=true",
            content=items,
            timeout=30,
        )

    def remove(self, ids: np.ndarray) -> None:
        import httpx
        for vid in ids:
            doc_id = str(int(vid))
            try:
                # refresh=true so the deleted doc disappears from search
                # immediately, matching the behaviour of `add`.
                httpx.delete(
                    f"{self._router_url}/{self._db_name}/{self._space_name}/{doc_id}?refresh=true",
                    timeout=10,
                )
            except Exception:
                pass
            self._docs.pop(doc_id, None)

    def search(self, query: np.ndarray, top_k: int, filter_clauses: list | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Vector search, optionally with a Vearch 3.3 `filter` clause list pushed down.

        `filter_clauses` is a list of dicts in Vearch's filter DSL, e.g.:
            [{"term": {"region": "cn"}},
             {"terms": {"recall_type": ["q_q", "q_a"]}}]
        Pass None / [] for unfiltered search (the historical behaviour).
        """
        import httpx
        search_query: dict = {
            "query": {
                "sum": [{"field": "vector", "feature": [float(x) for x in query[0]]}],
            },
            "is_brute_search": 1,
            "size": top_k,
        }
        if filter_clauses:
            # Vearch 3.3 puts an "and"-joined filter list under query.filter.
            # We always emit a list — multiple clauses combine as logical AND.
            search_query["query"]["filter"] = list(filter_clauses)
        try:
            resp = httpx.post(f"{self._router_url}/{self._db_name}/{self._space_name}/_search", json=search_query, timeout=30)
            data = resp.json()
            if data.get("hits", {}).get("total", 0) == 0:
                return np.zeros((1, top_k), dtype="float32"), np.full((1, top_k), -1, dtype="int64")
            hits = data["hits"]["hits"]
            scores = [h.get("_score", 0) for h in hits]
            hit_ids = [int(h["_id"]) for h in hits]
            while len(scores) < top_k:
                scores.append(0)
                hit_ids.append(-1)
            return np.array([scores[:top_k]], dtype="float32"), np.array([hit_ids[:top_k]], dtype="int64")
        except Exception:
            return np.zeros((1, top_k), dtype="float32"), np.full((1, top_k), -1, dtype="int64")

    def batch_search(self, queries: np.ndarray, top_k: int) -> tuple[np.ndarray, np.ndarray]:
        """Batch search using Vearch 3.3 _msearch (concatenated feature)."""
        import httpx
        from concurrent.futures import ThreadPoolExecutor

        n = queries.shape[0]
        if n == 0:
            return np.zeros((0, top_k), dtype="float32"), np.full((0, top_k), -1, dtype="int64")

        # _msearch: concatenate n vectors of dim d into feature array of n*d
        concat_feature = queries.flatten().tolist()
        search_query = {
            "query": {
                "sum": [{"field": "vector", "feature": concat_feature}]
            },
            "is_brute_search": 1,
            "size": top_k,
        }
        try:
            resp = httpx.post(
                f"{self._router_url}/{self._db_name}/{self._space_name}/_msearch",
                json=search_query, timeout=120,
            )
            data = resp.json()
            # _msearch returns array of result sets
            result_sets = data.get("results", [])

            all_scores = np.zeros((n, top_k), dtype="float32")
            all_ids = np.full((n, top_k), -1, dtype="int64")

            for i, rs in enumerate(result_sets):
                hits = rs.get("hits", {}).get("hits", [])
                for j, h in enumerate(hits[:top_k]):
                    all_scores[i][j] = h.get("_score", 0)
                    all_ids[i][j] = int(h["_id"])
            return all_scores, all_ids
        except Exception:
            # Fallback: concurrent individual searches
            def _single(q):
                return self.search(q.reshape(1, -1), top_k)

            with ThreadPoolExecutor(max_workers=self._max_concurrent) as pool:
                results = list(pool.map(_single, [queries[i] for i in range(n)]))
            all_scores = np.vstack([r[0] for r in results])
            all_ids = np.vstack([r[1] for r in results])
            return all_scores, all_ids

    def reconstruct_all(self) -> tuple[list[int], np.ndarray]:
        """Reconstruct all vectors. Uses in-memory cache, falling back to
        querying Vearch for vector data when cache is empty (e.g. after restart)."""
        if not self._docs:
            self._reload_docs_from_vearch()
        if not self._docs:
            return [], np.zeros((0, self._dim), dtype="float32")
        ids = [int(k) for k in self._docs.keys()]
        vecs = np.array([self._docs[str(i)] for i in ids], dtype="float32")
        return ids, vecs

    def _reload_docs_from_vearch(self, page_size: int = 5000, max_total: int = 1_000_000):
        """Reload all vectors from Vearch into the in-process `_docs` cache.

        Pages through `_search` rather than asking for everything in one call
        — a single Vearch `size` request is bounded (10k by default in 3.3)
        and previously this method silently truncated the cache for any pool
        with > 50k vectors. We page until either:
          * a page returns fewer than `page_size` hits (pool exhausted), or
          * we've collected `max_total` (safety cap to prevent runaway loads).

        `vector_value: True` is set on each request so each hit includes the
        raw float vector — that's the whole point of this method.
        """
        import httpx
        offset = 0
        loaded = 0
        zero_query = [0.0] * self._dim  # dummy query — we just want a stable scan
        try:
            while loaded < max_total:
                search_query = {
                    "query": {
                        "sum": [{"field": "vector", "feature": zero_query}]
                    },
                    "is_brute_search": 1,
                    "size": page_size,
                    "from": offset,
                    "vector_value": True,
                }
                resp = httpx.post(
                    f"{self._router_url}/{self._db_name}/{self._space_name}/_search",
                    json=search_query, timeout=60,
                )
                data = resp.json()
                hits = data.get("hits", {}).get("hits", []) or []
                if not hits:
                    break
                for h in hits:
                    doc_id = str(h["_id"])
                    source = h.get("_source", {})
                    vec_data = source.get("vector", {})
                    if isinstance(vec_data, dict):
                        feature = vec_data.get("feature", [])
                    elif isinstance(vec_data, list):
                        feature = vec_data
                    else:
                        continue
                    if feature:
                        self._docs[doc_id] = np.array(feature, dtype="float32")
                        loaded += 1
                # If the page came back smaller than requested, we've reached
                # the tail — no need to ask for the next page.
                if len(hits) < page_size:
                    break
                offset += page_size
        except Exception:
            # Don't propagate — callers expect best-effort population of the
            # cache. If a partial fetch succeeded, what we got is still useful.
            pass

    @property
    def total(self) -> int:
        if self._docs:
            return len(self._docs)
        # Try to get count from Vearch space info
        import httpx
        try:
            resp = httpx.get(f"{self._master_url}/space/{self._db_name}/{self._space_name}", timeout=10)
            data = resp.json()
            if data.get("msg") == "success":
                # 3.3 format: look for doc_num in various locations.
                # `.get("doc_num", 0)` returns None when the key exists with a
                # null value (Vearch does this on a freshly-created space) — so
                # coalesce explicitly via `or 0`.
                if "data" in data:
                    num = data["data"].get("doc_num") or 0
                    if num:
                        return num
                    # Try partitions
                    for p in data["data"].get("partitions", []):
                        num += (p.get("doc_num") or 0)
                    if num:
                        return num
        except Exception:
            pass
        # Fallback: do a dummy search to check if anything exists. We do NOT
        # eagerly _reload_docs_from_vearch here — that triggered a multi-second
        # full-pool fetch on the first .total access, surprising callers like
        # `pool_stats` and `recall` that just need a count. Return 1 as a
        # "non-empty" sentinel; if the caller actually needs the docs they'll
        # call search() / reconstruct_all() and that path will populate the
        # cache properly.
        try:
            _, ids = self.search(np.zeros((1, self._dim), dtype="float32"), 1)
            if ids[0][0] != -1:
                return 1
        except Exception:
            pass
        return 0

    def save(self) -> None:
        pass

    def load(self) -> None:
        pass

    def storage_info(self) -> dict:
        """Describe the Vearch space: counts per partition, replicas, raw payload."""
        import httpx
        info = {
            "backend": "vearch",
            "dim": self._dim,
            "db_name": self._db_name,
            "space_name": self._space_name,
            "master_url": self._master_url,
            "router_url": self._router_url,
            "total_vectors": None,
            "partitions": [],
            "partition_num": None,
            "replica_num": None,
            "engine": None,
            "properties": None,
            "raw": None,
            "errors": [],
        }
        try:
            resp = httpx.get(
                f"{self._master_url}/space/{self._db_name}/{self._space_name}",
                timeout=10,
            )
            payload = resp.json()
            info["raw"] = payload
            data = payload.get("data") if isinstance(payload, dict) else None
            if not data:
                if isinstance(payload, dict) and payload.get("msg"):
                    info["errors"].append(f"Vearch describe: {payload.get('msg')}")
                return info
            info["partition_num"] = data.get("partition_num")
            info["replica_num"] = data.get("replica_num")
            info["engine"] = data.get("engine")
            info["properties"] = data.get("properties")
            partitions = data.get("partitions") or []
            total = data.get("doc_num", 0) or 0
            for p in partitions:
                info["partitions"].append({
                    "partition_id": p.get("pid") or p.get("id"),
                    "doc_num": p.get("doc_num"),
                    "size": p.get("size"),
                    "status": p.get("status"),
                    "replicas": p.get("replicas"),
                    "leader": p.get("leader") or p.get("leader_id"),
                })
                # Sum partition counts in case the top-level doc_num is missing.
                if not total:
                    total += p.get("doc_num", 0) or 0
            info["total_vectors"] = total
        except Exception as e:
            info["errors"].append(f"master describe failed: {str(e)[:200]}")
        return info


def create_vector_db(backend: str, dim: int, config, pool_id: str = "", custom_fields: list | None = None) -> BaseVectorDB:
    """Always return a Vearch-backed vector DB.

    The legacy FAISS local backend has been removed. The `backend` argument
    is retained for backward compatibility but ignored — anything other than
    "vearch" used to mean FAISS, which is no longer supported.
    """
    space_name = f"oxysourcing_{pool_id}" if pool_id else "oxysourcing_default"
    return VearchVectorDB(
        dim,
        config.vearch.master_url,
        config.vearch.router_url,
        config.vearch.db_name,
        space_name,
        config.vearch.max_concurrent,
        custom_fields=custom_fields,
    )
