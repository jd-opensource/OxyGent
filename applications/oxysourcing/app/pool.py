# PoolManager — multi-pool namespace management and store factory.
# See README.md (Architecture) for the PoolManager role in the system.
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from app.config import AppConfig
from app.data_backend import create_data_backend, create_global_backend, GlobalDataBackend
from app.embedder import Embedder, create_embedder
from app.models import Pool, PoolCreate, RecallEndpoint, RecallEndpointCreate, RecallEndpointUpdate
from app.store import ResourceStore
from app.vector_db import create_vector_db


class PoolManager:
    def __init__(self, config: AppConfig):
        self.config = config
        self._pools: dict[str, Pool] = {}
        self._stores: dict[str, ResourceStore] = {}
        self._global_backend: GlobalDataBackend = create_global_backend(config)
        self._load_pools()

    def _load_pools(self):
        raw = self._global_backend.load_pools()
        self._pools = {k: Pool(**v) for k, v in raw.items()}

    def _save_pools(self):
        self._global_backend.save_pools({k: v.model_dump() for k, v in self._pools.items()})

    def list_pools(self) -> list[Pool]:
        return list(self._pools.values())

    def get_pool(self, pool_id: str) -> Pool | None:
        return self._pools.get(pool_id)

    def create_pool(self, data: PoolCreate) -> Pool:
        pool_id = str(uuid.uuid4())[:8]
        now = datetime.now(timezone.utc).isoformat()
        model = data.embedding_model
        if not model:
            if data.embedding_backend == "openai":
                model = self.config.openai.model
            else:
                # Triton is the default. The model name is fixed by the Triton
                # service URL itself, so we just record a sentinel here.
                model = "triton"
        # Validate custom_fields: unique non-empty keys, valid types.
        seen_keys = set()
        valid_types = {"string", "number", "bool", "tags"}
        for f in (data.custom_fields or []):
            k = (f.key or "").strip()
            if not k:
                raise ValueError("custom_fields: key cannot be empty")
            if not k.isidentifier():
                raise ValueError(f"custom_fields: key '{k}' is not a valid identifier")
            if k in seen_keys:
                raise ValueError(f"custom_fields: duplicate key '{k}'")
            if not f.type:
                f.type = "string"
            if f.type not in valid_types:
                raise ValueError(f"custom_fields: invalid type '{f.type}' (allowed: {sorted(valid_types)})")
            seen_keys.add(k)
        pool = Pool(
            id=pool_id,
            name=data.name,
            vector_backend=data.vector_backend,
            embedding_backend=data.embedding_backend,
            embedding_model=model,
            custom_fields=list(data.custom_fields or []),
            created_at=now,
        )
        self._pools[pool_id] = pool
        self._save_pools()
        return pool

    def delete_pool(self, pool_id: str) -> bool:
        if pool_id not in self._pools:
            return False
        pool = self._pools[pool_id]
        self._stores.pop(pool_id, None)
        del self._pools[pool_id]

        # Drop recall endpoints
        try:
            self._global_backend.save_recall_endpoints(pool_id, {})
        except Exception:
            pass

        # Clean up data the pool owns in the GLOBAL (cross-pool) ES indices.
        # Without this the orphan rows accumulate forever as pools come and go.
        # Each helper is best-effort — failing to clean one index shouldn't
        # block the rest of the deletion.
        for cleanup in (
            lambda: self._global_backend.clear_recall_history(pool_id),
            lambda: self._global_backend.delete_patches(pool_id),
            lambda: self._global_backend.delete_mine_candidates(pool_id),
            lambda: self._global_backend.delete_test_metadata(pool_id),
            lambda: self._global_backend.delete_eval_history_pool(pool_id),
            lambda: self._global_backend.delete_audit_logs_pool(pool_id),
            lambda: self._global_backend.delete_autopilot_data(pool_id),
        ):
            try:
                cleanup()
            except AttributeError:
                # Backend doesn't expose this helper — skip silently.
                pass
            except Exception:
                pass

        # Clean up ES indices if configured (ES is the only metadata backend)
        if self.config.es.delete_on_pool_remove:
            from app.data_backend import EsGlobalBackend
            if isinstance(self._global_backend, EsGlobalBackend):
                self._global_backend.delete_pool_indices(self.config.es.index_prefix, pool_id)

        # Clean up Vearch space if configured
        if pool.vector_backend == "vearch" and self.config.vearch.delete_on_pool_remove:
            self._delete_vearch_space(pool_id)

        self._save_pools()
        return True

    def _delete_vearch_space(self, pool_id: str):
        import httpx
        space_name = f"oxysourcing_{pool_id}"
        try:
            httpx.delete(
                f"{self.config.vearch.master_url}/space/{self.config.vearch.db_name}/{space_name}",
                timeout=10,
            )
        except Exception:
            pass

    def get_store(self, pool_id: str) -> ResourceStore | None:
        if pool_id not in self._pools:
            return None
        if pool_id in self._stores:
            return self._stores[pool_id]

        pool = self._pools[pool_id]
        embedder = create_embedder(pool.embedding_backend, pool.embedding_model, self.config)
        dim = embedder.get_dimension()
        vector_db = create_vector_db(pool.vector_backend, dim, self.config, pool_id, custom_fields=list(pool.custom_fields or []))
        data_backend = create_data_backend(self.config, pool_id)

        store = ResourceStore(self.config, embedder, vector_db, data_backend)
        store.custom_fields = list(pool.custom_fields or [])
        store.load()
        self._stores[pool_id] = store
        return store

    # ---- Recall endpoints ----------------------------------------------------

    def list_endpoints(self, pool_id: str) -> list[RecallEndpoint]:
        if pool_id not in self._pools:
            return []
        raw = self._global_backend.load_recall_endpoints(pool_id)
        return [RecallEndpoint(**v) for v in raw.values()]

    def get_endpoint(self, pool_id: str, endpoint_id: str) -> RecallEndpoint | None:
        if pool_id not in self._pools:
            return None
        raw = self._global_backend.load_recall_endpoints(pool_id)
        if endpoint_id in raw:
            return RecallEndpoint(**raw[endpoint_id])
        return None

    def create_endpoint(self, pool_id: str, data: RecallEndpointCreate) -> RecallEndpoint:
        if pool_id not in self._pools:
            raise ValueError("Pool not found")
        from app.filter_eval import validate_expression
        ok, err = validate_expression(data.filter_expression or "")
        if not ok:
            raise ValueError(f"Invalid filter expression: {err}")
        now = datetime.now(timezone.utc).isoformat()
        ep_id = str(uuid.uuid4())[:8]
        endpoint = RecallEndpoint(
            id=ep_id,
            pool_id=pool_id,
            name=data.name.strip() or "Untitled endpoint",
            description=data.description or "",
            filter_expression=(data.filter_expression or "").strip(),
            default_top_k=max(1, int(data.default_top_k or 5)),
            created_at=now,
            updated_at=now,
        )
        raw = self._global_backend.load_recall_endpoints(pool_id)
        raw[ep_id] = endpoint.model_dump()
        self._global_backend.save_recall_endpoints(pool_id, raw)
        return endpoint

    def update_endpoint(self, pool_id: str, endpoint_id: str, data: RecallEndpointUpdate) -> RecallEndpoint | None:
        if pool_id not in self._pools:
            return None
        raw = self._global_backend.load_recall_endpoints(pool_id)
        if endpoint_id not in raw:
            return None
        ep = RecallEndpoint(**raw[endpoint_id])
        if data.filter_expression is not None:
            from app.filter_eval import validate_expression
            ok, err = validate_expression(data.filter_expression)
            if not ok:
                raise ValueError(f"Invalid filter expression: {err}")
            ep.filter_expression = data.filter_expression.strip()
        if data.name is not None:
            ep.name = data.name.strip() or ep.name
        if data.description is not None:
            ep.description = data.description
        if data.default_top_k is not None:
            ep.default_top_k = max(1, int(data.default_top_k))
        ep.updated_at = datetime.now(timezone.utc).isoformat()
        raw[endpoint_id] = ep.model_dump()
        self._global_backend.save_recall_endpoints(pool_id, raw)
        return ep

    def delete_endpoint(self, pool_id: str, endpoint_id: str) -> bool:
        if pool_id not in self._pools:
            return False
        raw = self._global_backend.load_recall_endpoints(pool_id)
        if endpoint_id not in raw:
            return False
        del raw[endpoint_id]
        self._global_backend.save_recall_endpoints(pool_id, raw)
        return True
