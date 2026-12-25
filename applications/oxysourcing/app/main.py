# OxySourcing main application — FastAPI routes and lifecycle.
# See README.md (API) for the route reference,
# and README.md (Architecture) for the system architecture overview.
from __future__ import annotations

import json as json_module
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles


# Initialize application logging before anything else imports logger objects.
# This runs in every process that imports this module — including uvicorn's
# reload child process, which would otherwise inherit Python's default
# WARNING-only root logger and silently drop our INFO-level lifespan logs.
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
logging.getLogger("oxysourcing").setLevel(logging.INFO)

from app.config import get_config
from app.models import (
    ABTestRequest,
    BatchTagsRequest,
    ConvertIndex,
    DescriptorsAdd,
    EvalRequest,
    EvalResponse,
    GenerateCandidatesRequest,
    NearestKeysResponse,
    PaginatedResources,
    Pool,
    PoolCreate,
    RecallEndpoint,
    RecallEndpointCreate,
    RecallEndpointUpdate,
    RecallRequest,
    RecallResponse,
    Resource,
    ResourceCreate,
    ResourceUpdate,
    TestQueriesAdd,
    VisualizationResponse,
)
from app.pool import PoolManager
from app.prompts import PromptStore
from app.store import ResourceStore


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio
    import logging
    import os
    import time
    from app.llm_client import set_telemetry_sink
    log = logging.getLogger("oxysourcing.lifespan")
    config = get_config()
    pm = PoolManager(config)
    app.state.pool_manager = pm
    app.state.prompt_store = PromptStore(pm._global_backend)
    # Wire LLM telemetry → global backend so every chat/chat_json call
    # gets logged for the Prompts page Token-usage dashboard + Replay.
    set_telemetry_sink(lambda rec: pm._global_backend.save_llm_call(rec))
    pools = pm.list_pools()
    viz_task: asyncio.Task | None = None
    if pools:
        log.info(f"warming up {len(pools)} pool(s)...")
        # Phase 1 (synchronous, blocking startup): touch each pool so
        # Triton dim probe, Vearch space describe, and ES scrolls finish
        # before any request lands. This is fast — usually 100–500ms per
        # pool — and it eliminates the 13-second list_resources delay.
        for pool in pools:
            try:
                pm.get_store(pool.id)
                log.info(f"  pool {pool.id} ({pool.name}) ready")
            except Exception as e:
                log.warning(f"  pool {pool.id} warmup failed: {e}")

        # Phase 2 (background, non-blocking): also pre-compute the heavy
        # parts that the visualization page needs — fetching all vectors
        # back from Vearch into the in-process cache and running t-SNE.
        # We do this in a background task so the service is immediately
        # available for everything except the visualization page; if a user
        # opens visualization before the warmup finishes, they pay the
        # remaining cost. This can be disabled with OXYSOURCING_WARMUP_VIZ=0.
        warm_viz = os.environ.get("OXYSOURCING_WARMUP_VIZ", "1") != "0"
        if warm_viz:
            async def _warm_viz_bg():
                # Yield once so FastAPI startup completes first.
                try:
                    await asyncio.sleep(0)
                except asyncio.CancelledError:
                    return
                for pool in pools:
                    try:
                        store = pm.get_store(pool.id)
                        if store is None:
                            continue
                        t0 = time.perf_counter()
                        # Run the CPU-heavy t-SNE off the event loop so the
                        # main thread stays responsive to incoming requests.
                        await asyncio.to_thread(store.get_visualization_data, 2)
                        log.info(f"  pool {pool.id} viz cached ({(time.perf_counter()-t0)*1000:.0f}ms)")
                    except asyncio.CancelledError:
                        return
                    except Exception as e:
                        log.warning(f"  pool {pool.id} viz warmup failed: {e}")
            # Save the reference so (a) Python's GC doesn't collect the task
            # mid-run and (b) we can cancel it cleanly during shutdown.
            viz_task = asyncio.create_task(_warm_viz_bg())
            log.info("  visualization warmup running in background")

    # Autopilot scheduler — wakes up every minute, iterates pools, runs
    # tick() for any pool whose autopilot is enabled. tick() itself is
    # rate-limited (snapshot interval, pipeline gap), so calling it every
    # minute is safe and cheap. Disabled with OXYSOURCING_AUTOPILOT=0.
    autopilot_enabled = os.environ.get("OXYSOURCING_AUTOPILOT", "1") != "0"
    autopilot_task: asyncio.Task | None = None
    if autopilot_enabled:
        async def _autopilot_loop():
            from app.autopilot import tick
            log_ap = logging.getLogger("oxysourcing.autopilot")
            # Hold off the first tick by 30s so warmup finishes first.
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                return
            while True:
                try:
                    pools_now = pm.list_pools()
                    for pool in pools_now:
                        try:
                            store = pm.get_store(pool.id)
                            if store is None:
                                continue
                            backend = pm._global_backend
                            ps = app.state.prompt_store

                            def _audit_for(pid):
                                def fn(*, action, target_id="", target_name="", detail=""):
                                    _audit(pool_id=pid, action=action,
                                           target_id=target_id, target_name=target_name, detail=detail)
                                return fn

                            # Run tick off the event loop — KPI snapshot runs
                            # eval which can be CPU-heavy; we don't want to
                            # block other requests.
                            await asyncio.to_thread(
                                tick,
                                store=store,
                                global_backend=backend,
                                prompt_store=ps,
                                audit_fn=_audit_for(pool.id),
                                pool_id=pool.id,
                            )
                        except Exception as e:
                            log_ap.warning(f"autopilot tick failed for pool {pool.id}: {e}")
                except asyncio.CancelledError:
                    return
                except Exception as e:
                    log_ap.warning(f"autopilot loop iteration error: {e}")
                # 60s heartbeat. Granularity is fine — per-pool gating
                # ensures we don't actually do work every minute.
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    return
        autopilot_task = asyncio.create_task(_autopilot_loop())
        log.info("  autopilot scheduler started (60s tick)")
    yield
    # Shutdown: cancel autopilot + viz warmup cleanly so the asyncio loop
    # doesn't log warnings about pending tasks.
    if autopilot_task is not None:
        autopilot_task.cancel()
        try:
            await autopilot_task
        except (asyncio.CancelledError, Exception):
            pass
    if viz_task is not None and not viz_task.done():
        viz_task.cancel()
        try:
            await viz_task
        except (asyncio.CancelledError, Exception):
            pass


app = FastAPI(title="OxySourcing - Agent Resource Recall Platform", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# Per-request actor (the username the browser declared via X-OxySourcing-User).
# Stored in a ContextVar so the audit / patch-tray helpers — which don't
# carry a request through their entire stack — can pick it up implicitly.
# This is *attribution only*, not auth: anyone can set the header to any
# string. Treat it like git's user.name. Real auth can be layered in later
# without changing the call sites.
import contextvars as _ctxvars
_current_actor: _ctxvars.ContextVar[str] = _ctxvars.ContextVar("oxysourcing_actor", default="")


@app.middleware("http")
async def _capture_actor_middleware(request: Request, call_next):
    raw = (request.headers.get("X-OxySourcing-User") or "").strip()
    # The browser percent-encodes non-ASCII characters before putting
    # the username on the wire (HTTP header values can't carry raw
    # UTF-8). Decode here so audit / patch tray rows store the original
    # name. Plain ASCII names round-trip unchanged.
    if raw:
        try:
            from urllib.parse import unquote
            raw = unquote(raw)
        except Exception:
            pass
    actor = raw[:64]
    token = _current_actor.set(actor)
    try:
        return await call_next(request)
    finally:
        _current_actor.reset(token)


def _actor() -> str:
    """Return the username the current request declared, or '' if unknown."""
    return _current_actor.get()


def _pm() -> PoolManager:
    return app.state.pool_manager


def _store(pool_id: str) -> ResourceStore:
    store = _pm().get_store(pool_id)
    if store is None:
        raise HTTPException(404, "Pool not found")
    return store


# --- Pool endpoints ---

@app.post("/api/pools", response_model=Pool)
def create_pool(data: PoolCreate):
    try:
        pool = _pm().create_pool(data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _audit(pool_id=pool.id, action="create_pool", target_id=pool.id, target_name=pool.name, detail=f"Created pool ({pool.vector_backend}/{pool.embedding_backend})")
    return pool


@app.get("/api/pools", response_model=list[Pool])
def list_pools():
    return _pm().list_pools()


@app.get("/api/pools/{pool_id}/stats")
def pool_stats(pool_id: str):
    store = _pm().get_store(pool_id)
    if store is None:
        raise HTTPException(404, "Pool not found")
    resource_count = len(store.resources)
    vector_total = store.vector_db.total
    descriptor_count = sum(len(r.descriptors) for r in store.resources.values())
    test_query_count = sum(len(r.test_queries) for r in store.resources.values())
    candidate_count = sum(len(r.candidates) for r in store.resources.values())
    return {
        "resource_count": resource_count,
        "vector_total": vector_total,
        "descriptor_count": descriptor_count,
        "test_query_count": test_query_count,
        "candidate_count": candidate_count,
    }


@app.get("/api/pools/{pool_id}/health")
def pool_health(pool_id: str):
    """Check that the pool's embedding + vector backends are reachable.

    Performs a tiny round-trip: encode("ping") and confirm the vector DB is
    addressable. Returns dimension, backend names, and any error message so
    the UI can surface a configuration problem before the user creates resources.
    """
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    result = {
        "pool_id": pool_id,
        "vector_backend": pool.vector_backend,
        "embedding_backend": pool.embedding_backend,
        "embedding_model": pool.embedding_model,
        "embedding_ok": False,
        "embedding_dim": None,
        "embedding_error": None,
        "vector_ok": False,
        "vector_total": None,
        "vector_error": None,
    }
    try:
        store = _pm().get_store(pool_id)
        if store is None:
            raise RuntimeError("Failed to initialize pool store")
        # Probe the embedder with a tiny payload.
        try:
            vec = store.embedder.encode(["ping"])
            result["embedding_ok"] = True
            result["embedding_dim"] = int(vec.shape[1]) if hasattr(vec, "shape") else None
        except Exception as e:
            result["embedding_error"] = str(e)[:300]
        # Probe the vector DB by reading its current total.
        try:
            result["vector_total"] = int(store.vector_db.total)
            result["vector_ok"] = True
        except Exception as e:
            result["vector_error"] = str(e)[:300]
    except Exception as e:
        result["embedding_error"] = str(e)[:300]
    return result


@app.get("/api/pools/{pool_id}/storage")
def pool_storage(pool_id: str):
    """Storage / sizing details for a single pool's Vearch space.

    Returns the raw `master/space/{db}/{space}` describe payload plus a
    normalized partition list. Used by the Storage page to visualize what's
    physically backing the pool.
    """
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    store = _pm().get_store(pool_id)
    if store is None:
        raise HTTPException(500, "Failed to initialize pool store")

    # Pool-level resource counts (cheap — just iterate the in-memory store).
    resource_count = len(store.resources)
    descriptor_count = sum(len(r.descriptors) for r in store.resources.values())
    test_query_count = sum(len(r.test_queries) for r in store.resources.values())
    candidate_count = sum(len(r.candidates) for r in store.resources.values())

    # Backend-specific storage info.
    try:
        vector_storage = store.vector_db.storage_info()
    except Exception as e:
        vector_storage = {"backend": pool.vector_backend, "error": str(e)[:200]}

    # Data backend (per-pool resource/metadata storage). Always Elasticsearch.
    data_storage: dict = {"backend": "es"}
    try:
        cfg = _pm().config
        prefix = cfg.es.index_prefix
        data_storage["index_prefix"] = prefix
        data_storage["indices"] = {
            "resources": f"{prefix}_{pool_id}_resources",
            "vectors": f"{prefix}_{pool_id}_vectors",
            "meta": f"{prefix}_{pool_id}_meta",
        }
    except Exception as e:
        data_storage["error"] = str(e)[:200]

    return {
        "pool": {
            "id": pool.id,
            "name": pool.name,
            "vector_backend": pool.vector_backend,
            "embedding_backend": pool.embedding_backend,
            "embedding_model": pool.embedding_model,
            "custom_fields": [f.model_dump() for f in (pool.custom_fields or [])],
            "created_at": pool.created_at,
        },
        "counts": {
            "resources": resource_count,
            "descriptors": descriptor_count,
            "test_queries": test_query_count,
            "candidates": candidate_count,
        },
        "vector_storage": vector_storage,
        "data_storage": data_storage,
    }


@app.get("/api/pools/{pool_id}/vectors")
def pool_vectors(
    pool_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    search: str | None = Query(None, description="Substring match on text or resource name"),
    vec_type: str | None = Query(None, description="Filter by vec_type (descriptor / test_query)"),
    resource_id: str | None = Query(None, description="Filter by resource id"),
    include_vector: bool = Query(False, description="If true, include a slice of the raw vector"),
    vector_preview_dims: int = Query(8, ge=1, le=64, description="How many dims to include when include_vector=true"),
):
    """Browse the in-memory vector_mapping table for a pool.

    Returns one row per stored vector. Filters are applied first, then the
    page slice is taken. Vector values are NOT included by default — pass
    `include_vector=true` to get a small leading slice for inspection.
    """
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    store = _pm().get_store(pool_id)
    if store is None:
        raise HTTPException(500, "Failed to initialize pool store")

    kw = (search or "").strip().lower()
    custom_keys = [f.key for f in (store.custom_fields or [])]
    rows: list[dict] = []
    for vid, meta in store.vector_mapping.items():
        if vec_type and meta.vec_type != vec_type:
            continue
        if resource_id and meta.resource_id != resource_id:
            continue
        resource = store.resources.get(meta.resource_id)
        rname = resource.name if resource else ""
        if kw and kw not in (meta.text or "").lower() and kw not in (rname or "").lower():
            continue
        # Pull custom field values from the resource (the same values we wrote
        # into the Vearch document). Always present (possibly empty) so the
        # frontend can render a stable column set.
        custom_values = {}
        if resource and custom_keys:
            rc = resource.custom or {}
            for k in custom_keys:
                if k in rc:
                    custom_values[k] = rc[k]
        rows.append({
            "vector_id": int(vid),
            "resource_id": meta.resource_id,
            "resource_name": rname,
            "vec_type": meta.vec_type,
            "text": meta.text,
            "custom": custom_values,
        })

    rows.sort(key=lambda r: (r["resource_name"] or "", r["vec_type"], r["vector_id"]))
    total = len(rows)
    start = (page - 1) * page_size
    end = start + page_size
    page_rows = rows[start:end]

    # Optionally hydrate vectors for the page slice. Bounded by the cached
    # vectors in `_docs` on the Vearch backend.
    if include_vector and page_rows:
        try:
            id_list, mat = store.vector_db.reconstruct_all()
            id_to_idx = {int(i): k for k, i in enumerate(id_list)}
            for r in page_rows:
                idx = id_to_idx.get(r["vector_id"])
                if idx is not None:
                    vec = mat[idx]
                    # Truncate to a leading slice. Convert to plain Python floats.
                    r["vector_preview"] = [float(v) for v in vec[:vector_preview_dims]]
                    r["vector_dim"] = int(len(vec))
        except Exception as e:
            # Don't 500 the whole call — surface the error per-row.
            for r in page_rows:
                r["vector_error"] = str(e)[:200]

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": page_rows,
        "custom_fields": [f.model_dump() for f in (store.custom_fields or [])],
        "filters": {
            "search": search,
            "vec_type": vec_type,
            "resource_id": resource_id,
        },
    }


@app.delete("/api/pools/{pool_id}", status_code=204)
def delete_pool(pool_id: str):
    pool = _pm().get_pool(pool_id) if hasattr(_pm(), 'get_pool') else None
    pool_name = pool.name if pool else pool_id
    if not _pm().delete_pool(pool_id):
        raise HTTPException(404, "Pool not found")
    _audit(pool_id=pool_id, action="delete_pool", target_id=pool_id, target_name=pool_name, detail="Pool deleted")


# --- Recall endpoints (per-pool, with optional filter expression) ---

@app.get("/api/pools/{pool_id}/endpoints", response_model=list[RecallEndpoint])
def list_recall_endpoints(pool_id: str):
    if _pm().get_pool(pool_id) is None:
        raise HTTPException(404, "Pool not found")
    return _pm().list_endpoints(pool_id)


@app.post("/api/pools/{pool_id}/endpoints", response_model=RecallEndpoint)
def create_recall_endpoint(pool_id: str, data: RecallEndpointCreate):
    try:
        ep = _pm().create_endpoint(pool_id, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _audit(pool_id=pool_id, action="create_endpoint", target_id=ep.id, target_name=ep.name,
           detail=f"Created endpoint with filter: {ep.filter_expression[:120] if ep.filter_expression else '(none)'}")
    return ep


@app.put("/api/pools/{pool_id}/endpoints/{endpoint_id}", response_model=RecallEndpoint)
def update_recall_endpoint(pool_id: str, endpoint_id: str, data: RecallEndpointUpdate):
    try:
        ep = _pm().update_endpoint(pool_id, endpoint_id, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if ep is None:
        raise HTTPException(404, "Endpoint not found")
    _audit(pool_id=pool_id, action="update_endpoint", target_id=ep.id, target_name=ep.name,
           detail=f"Updated endpoint")
    return ep


@app.delete("/api/pools/{pool_id}/endpoints/{endpoint_id}", status_code=204)
def delete_recall_endpoint(pool_id: str, endpoint_id: str):
    if not _pm().delete_endpoint(pool_id, endpoint_id):
        raise HTTPException(404, "Endpoint not found")
    _audit(pool_id=pool_id, action="delete_endpoint", target_id=endpoint_id, target_name=endpoint_id,
           detail="Deleted endpoint")


@app.post("/api/pools/{pool_id}/endpoints/validate")
def validate_recall_filter(pool_id: str, body: dict):
    """Live feedback for the endpoint editor: syntax check, placeholder list, pushdown report."""
    from app.filter_eval import (
        validate_expression, extract_placeholders, compile_filter_to_vearch,
        substitute_placeholders, CompileNotPushable, FilterExpressionError,
    )
    pool = _pm().get_pool(pool_id)
    expr = body.get("filter_expression") or ""
    ok, err = validate_expression(expr)
    placeholders = extract_placeholders(expr)
    pushdown_ok = False
    pushdown_reason = None
    if ok and pool is not None:
        # Stub all placeholders with sentinel values just for the pushdown
        # check, so the user gets early feedback that their expression
        # *shape* is pushable even before they pick the actual params.
        #
        # Different placeholders need different shapes — `field == {{x}}`
        # wants a scalar, `field in {{ys}}` wants a list. Probe each
        # placeholder independently to find a shape that compiles, building
        # up a working stub greedily.
        candidate_values = ["__s__", 0, ["__a__", "__b__"]]

        def _try_compile(stub):
            try:
                stubbed = substitute_placeholders(expr, stub) if placeholders else expr
                compile_filter_to_vearch(stubbed, list(pool.custom_fields or []))
                return True, None
            except CompileNotPushable as e:
                return False, str(e)
            except FilterExpressionError as e:
                return False, str(e)

        stub = {p: "__s__" for p in placeholders}
        last_reason = None
        ok2, last_reason = _try_compile(stub)
        if not ok2 and placeholders:
            # Greedily flip each placeholder to whichever sentinel lets the
            # whole expression compile. Order doesn't matter — each
            # placeholder appears in exactly one syntactic role.
            for p in placeholders:
                for v in candidate_values:
                    if stub[p] == v:
                        continue
                    saved = stub[p]
                    stub[p] = v
                    ok2, last_reason = _try_compile(stub)
                    if ok2:
                        break
                    stub[p] = saved
                if not ok2:
                    # Unable to find a shape for this placeholder that fits;
                    # leave the last_reason and break out — user gets the
                    # honest "not pushable" feedback for the residual issue.
                    pass
        if ok2:
            pushdown_ok = True
        else:
            pushdown_reason = last_reason
    return {
        "ok": ok,
        "error": err,
        "placeholders": placeholders,
        "pushdown_ok": pushdown_ok,
        "pushdown_reason": pushdown_reason,
    }


# --- Resource endpoints (require pool_id) ---

@app.post("/api/resources", response_model=Resource)
def create_resource(data: ResourceCreate, pool_id: str = Query(...)):
    try:
        r = _store(pool_id).add_resource(data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _audit(pool_id=pool_id, action="create_resource", target_id=r.id, target_name=r.name, detail=f"Created resource with {len(r.descriptors)} descriptors")
    return r


@app.post("/api/resources/batch", response_model=dict)
def batch_create_resources(data: list[ResourceCreate], pool_id: str = Query(...)):
    store = _store(pool_id)
    created = 0
    errors = []
    for i, item in enumerate(data):
        try:
            store.add_resource(item)
            created += 1
        except Exception as e:
            errors.append({"row": i + 1, "name": item.name, "reason": str(e)[:200]})
    return {"created": created, "failed": len(errors), "errors": errors[:50]}


@app.post("/api/resources/import_sample")
def import_sample_resources(pool_id: str = Query(...)):
    """One-click import of the built-in sample tool set (used by the Getting Started flow)."""
    from app.sample_data import SAMPLE_RESOURCES
    store = _store(pool_id)
    created = 0
    for item in SAMPLE_RESOURCES:
        try:
            store.add_resource(ResourceCreate(**item))
            created += 1
        except Exception:
            pass
    _audit(pool_id=pool_id, action="import", target_id=None, target_name=None,
           detail=f"Imported {created} sample resources")
    return {"created": created, "total": len(SAMPLE_RESOURCES)}


@app.post("/api/resources/batch_stream")
async def batch_create_resources_stream(request: Request, pool_id: str = Query(...)):
    store = _store(pool_id)
    body = await request.json()
    if not isinstance(body, list):
        raise HTTPException(400, "Body must be a JSON array")
    total = len(body)

    def dedup_resource(item_data: dict) -> dict:
        # Per-field dedup: cross-list duplicates are allowed (a string may
        # legitimately appear as both a descriptor AND a test_query).
        # Mirrors ResourceStore._dedup_texts() in store.py.
        for field in ['descriptors', 'candidates', 'test_queries']:
            if field in item_data and isinstance(item_data[field], list):
                seen = set()
                unique = []
                for text in item_data[field]:
                    key = text.strip().lower()
                    if key not in seen:
                        seen.add(key)
                        unique.append(text)
                item_data[field] = unique
        return item_data

    def generate():
        created = 0
        errors = []
        for i, item_data in enumerate(body):
            try:
                item_data = dedup_resource(item_data)
                item = ResourceCreate(**item_data)
                store.add_resource(item)
                created += 1
            except Exception as e:
                errors.append({"row": i + 1, "reason": str(e)[:200]})
            yield f"data: {json_module.dumps({'current': i + 1, 'total': total, 'created': created, 'failed': len(errors)})}\n\n"
        yield f"data: {json_module.dumps({'done': True, 'created': created, 'total': total, 'errors': errors[:50]})}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


@app.get("/api/resources/export")
def export_resources(pool_id: str = Query(...), tag: str | None = Query(None), format: str = Query("json")):
    store = _store(pool_id)
    resp = store.list_resources(tag=tag, page=1, page_size=999999)
    custom_keys = [f.key for f in (store.custom_fields or [])]
    if format == "csv":
        import csv
        import io
        from fastapi.responses import Response

        def _csv_safe(s):
            # CSV formula-injection guard. Cells starting with =, +, -, @, or
            # the tab/CR characters are interpreted as formulas by Excel /
            # Google Sheets. Prepend a single quote so the value renders as
            # text. Round-trip through Python csv import: Pandas / `csv` reads
            # the literal leading quote, while Excel hides it.
            if isinstance(s, str) and s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
                return "'" + s
            return s

        buf = io.StringIO()
        # Custom field columns are prefixed with "custom_" in the CSV header so
        # they don't collide with built-in fields and stay visually grouped.
        custom_cols = [f"custom_{k}" for k in custom_keys]
        fieldnames = ["id", "name", "content", "notes", "tags", "descriptors", "candidates", "test_queries", *custom_cols]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for r in resp.items:
            row = {
                "id": r.id,
                "name": _csv_safe(r.name),
                "content": _csv_safe(r.content),
                "notes": _csv_safe(r.notes),
                "tags": _csv_safe(";".join(r.tags)),
                "descriptors": _csv_safe(";".join(r.descriptors)),
                "candidates": _csv_safe(";".join(r.candidates or [])),
                "test_queries": _csv_safe(";".join(r.test_queries)),
            }
            for k in custom_keys:
                v = (r.custom or {}).get(k)
                if isinstance(v, list):
                    row[f"custom_{k}"] = _csv_safe(";".join(str(x) for x in v))
                elif v is None:
                    row[f"custom_{k}"] = ""
                else:
                    row[f"custom_{k}"] = _csv_safe(str(v))
            writer.writerow(row)
        _audit(pool_id=pool_id, action="export", detail=f"Exported {len(resp.items)} resources to CSV")
        return Response(content=buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=resources.csv"})
    _audit(pool_id=pool_id, action="export", detail=f"Exported {len(resp.items)} resources to JSON")
    return [
        {
            "id": r.id,
            "name": r.name,
            "descriptors": r.descriptors,
            "test_queries": r.test_queries,
            "candidates": r.candidates,
            "content": r.content,
            "notes": r.notes,
            "tags": r.tags,
            "custom": r.custom,
        }
        for r in resp.items
    ]


@app.get("/api/resources", response_model=PaginatedResources)
def list_resources(
    pool_id: str = Query(...),
    tag: str | None = Query(None),
    search: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
):
    return _store(pool_id).list_resources(tag, search, page, page_size)


@app.get("/api/resources/{resource_id}", response_model=Resource)
def get_resource(resource_id: str, pool_id: str = Query(...)):
    r = _store(pool_id).get_resource(resource_id)
    if r is None:
        raise HTTPException(404, "Resource not found")
    return r


@app.put("/api/resources/{resource_id}", response_model=Resource)
def update_resource(resource_id: str, data: ResourceUpdate, pool_id: str = Query(...)):
    r = _store(pool_id).update_resource(resource_id, data)
    if r is None:
        raise HTTPException(404, "Resource not found")
    _audit(pool_id=pool_id, action="update_resource", target_id=r.id, target_name=r.name, detail="Updated resource")
    return r


@app.delete("/api/resources/{resource_id}", status_code=204)
def delete_resource(resource_id: str, pool_id: str = Query(...)):
    store = _store(pool_id)
    resource = store.get_resource(resource_id)
    target_name = resource.name if resource else resource_id
    if not store.delete_resource(resource_id):
        raise HTTPException(404, "Resource not found")
    _audit(pool_id=pool_id, action="delete_resource", target_id=resource_id, target_name=target_name, detail="Deleted resource")


@app.post("/api/resources/{resource_id}/descriptors", response_model=Resource)
def add_descriptors(resource_id: str, data: DescriptorsAdd, pool_id: str = Query(...)):
    r = _store(pool_id).add_descriptors(resource_id, data.descriptors)
    if r is None:
        raise HTTPException(404, "Resource not found")
    return r


@app.delete("/api/resources/{resource_id}/descriptors/{index}", response_model=Resource)
def remove_descriptor(resource_id: str, index: int, pool_id: str = Query(...)):
    r = _store(pool_id).remove_descriptor(resource_id, index)
    if r is None:
        raise HTTPException(404, "Resource not found or cannot remove last descriptor")
    return r


@app.post("/api/resources/{resource_id}/test_queries", response_model=Resource)
def add_test_queries(resource_id: str, data: TestQueriesAdd, pool_id: str = Query(...)):
    r = _store(pool_id).add_test_queries(resource_id, data.test_queries)
    if r is None:
        raise HTTPException(404, "Resource not found")
    return r


@app.delete("/api/resources/{resource_id}/test_queries/{index}", response_model=Resource)
def remove_test_query(resource_id: str, index: int, pool_id: str = Query(...)):
    r = _store(pool_id).remove_test_query(resource_id, index)
    if r is None:
        raise HTTPException(404, "Resource not found or invalid index")
    return r


@app.post("/api/resources/{resource_id}/convert_test_query_to_descriptor", response_model=Resource)
def convert_test_query_to_descriptor(resource_id: str, data: ConvertIndex, pool_id: str = Query(...)):
    r = _store(pool_id).convert_test_query_to_descriptor(resource_id, data.index)
    if r is None:
        raise HTTPException(404, "Resource not found or invalid index")
    return r


@app.post("/api/resources/{resource_id}/convert_descriptor_to_test_query", response_model=Resource)
def convert_descriptor_to_test_query(resource_id: str, data: ConvertIndex, pool_id: str = Query(...)):
    r = _store(pool_id).convert_descriptor_to_test_query(resource_id, data.index)
    if r is None:
        raise HTTPException(404, "Resource not found or invalid index")
    return r


@app.post("/api/recall", response_model=RecallResponse)
def recall(data: RecallRequest, pool_id: str = Query(...), endpoint_id: str = Query("default")):
    """Recall against a pool, with optional saved or ad-hoc filter.

    Filter resolution order:
      1. `filter_expression` in the body  → ad-hoc (overrides everything)
      2. `endpoint_id` query param        → use that endpoint's saved filter
      3. else                             → no filter

    If the filter contains `{{name}}` placeholders, the corresponding values
    must be supplied in `params`. The filter is then compiled to a Vearch
    pushdown when possible; otherwise it falls back to a Python post-filter.
    """
    import time
    from app.filter_eval import (
        compile_filter, compile_filter_to_vearch, substitute_placeholders,
        extract_placeholders, FilterExpressionError, CompileNotPushable,
    )
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    store = _store(pool_id)

    # Resolve which filter expression applies (ad-hoc beats endpoint).
    filter_expr = data.filter_expression
    endpoint_name = "default"
    if filter_expr is None and endpoint_id and endpoint_id != "default":
        ep = _pm().get_endpoint(pool_id, endpoint_id)
        if ep is None:
            raise HTTPException(404, f"Endpoint {endpoint_id} not found")
        filter_expr = ep.filter_expression
        endpoint_name = ep.name

    # Substitute `{{name}}` placeholders from `params` before any compilation.
    raw_expr = filter_expr or ""
    placeholders = extract_placeholders(raw_expr)
    if placeholders:
        try:
            substituted = substitute_placeholders(raw_expr, data.params or {})
        except FilterExpressionError as e:
            raise HTTPException(400, str(e))
    else:
        substituted = raw_expr

    # Try Vearch pushdown first; fall back to Python predicate when the
    # expression includes constructs Vearch can't represent.
    vearch_filter: list | None = None
    filter_fn = None
    if substituted.strip():
        try:
            vearch_filter = compile_filter_to_vearch(substituted, list(pool.custom_fields or []))
        except CompileNotPushable:
            vearch_filter = None
            try:
                filter_fn = compile_filter(substituted)
            except FilterExpressionError as e:
                raise HTTPException(400, f"Invalid filter expression: {e}")
        except FilterExpressionError as e:
            raise HTTPException(400, f"Invalid filter expression: {e}")

    t0 = time.perf_counter()
    results = store.recall(
        data.query, data.top_k, filter_fn=filter_fn, vearch_filter=vearch_filter,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    resp = RecallResponse(query=data.query, results=results)
    # Save to history (latency_ms enables the Production / low-confidence views).
    from datetime import datetime, timezone
    top_score = float(results[0].score) if results else None
    entry = {
        "id": str(uuid.uuid4())[:8],
        "query": data.query,
        "top_k": data.top_k,
        "mode": "resources",
        "endpoint_id": endpoint_id or "default",
        "endpoint_name": endpoint_name,
        "filter_expression": raw_expr,
        "filter_substituted": substituted,
        "params": data.params or {},
        "filter_pushdown": vearch_filter or None,
        "result_count": len(results),
        "latency_ms": round(elapsed_ms, 2),
        "top_score": top_score,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "results": [{"resource_id": r.resource.id, "name": r.resource.name, "score": r.score, "matched": r.matched_descriptor} for r in results],
    }
    _pm()._global_backend.save_recall_entry(pool_id, entry)
    return resp


@app.get("/api/nearest_descriptors", response_model=NearestKeysResponse)
def nearest_descriptors(query: str = Query(...), top_k: int = Query(5, ge=1, le=100), pool_id: str = Query(...)):
    import time
    t0 = time.perf_counter()
    results = _store(pool_id).nearest_descriptors(query, top_k)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    resp = NearestKeysResponse(query=query, results=results)
    # Save to history
    from datetime import datetime, timezone
    top_score = float(results[0].score) if results else None
    entry = {
        "id": str(uuid.uuid4())[:8],
        "query": query,
        "top_k": top_k,
        "mode": "vectors",
        "endpoint_id": "default",
        "endpoint_name": "default",
        "filter_expression": "",
        "result_count": len(results),
        "latency_ms": round(elapsed_ms, 2),
        "top_score": top_score,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "results": [{"descriptor": r.descriptor, "score": r.score, "resource_id": r.resource_id, "resource_name": r.resource_name} for r in results],
    }
    _pm()._global_backend.save_recall_entry(pool_id, entry)
    return resp


@app.post("/api/recall/explain")
def recall_explain(body: dict, pool_id: str = Query(...)):
    """Score-level breakdown of why a query landed where it did.

    Powers two debugging UIs:
      - Recall page "Why this rank?" expand on each result card:
        callers pass `{queries: [q], resource_ids: [rid]}` to get every
        descriptor of that one resource scored against that one query,
        sorted desc.
      - Recall page "Compare queries" side-by-side: callers pass
        `{queries: [q1, q2]}` (no resource_ids) to get the top-K hits
        for each query plus their per-descriptor breakdowns, so reviewers
        can see exactly which descriptor moved between the two queries.

    Body:
      {
        "queries":      list[str],     # 1 or 2 queries (longer also works)
        "resource_ids": list[str]?,    # if omitted, the union of each
                                       #   query's top-K resources is used
        "top_k":        int = 5,
      }
    """
    import numpy as np
    queries = (body or {}).get("queries") or []
    if not queries or not isinstance(queries, list):
        raise HTTPException(400, "`queries` must be a non-empty list")
    queries = [str(q).strip() for q in queries if str(q).strip()]
    if not queries:
        raise HTTPException(400, "`queries` cannot be all-empty")
    if len(queries) > 5:
        raise HTTPException(400, "Too many queries (max 5)")
    top_k = int((body or {}).get("top_k", 5))
    requested_rids = (body or {}).get("resource_ids") or None

    store = _store(pool_id)
    if not store.resources:
        raise HTTPException(400, "Pool has no resources")

    query_vecs = np.asarray(store.embedder.encode(queries), dtype="float32")

    per_query_top: list[list[dict]] = []
    if requested_rids is None:
        union_rids: set[str] = set()
        for q in queries:
            top_results: list[dict] = []
            try:
                results = store.recall(query=q, top_k=top_k)
            except Exception:
                results = []
            for r in (results or []):
                union_rids.add(r.resource.id)
                top_results.append({
                    "resource_id": r.resource.id,
                    "resource_name": r.resource.name,
                    "score": float(r.score),
                    "matched_descriptor": r.matched_descriptor,
                })
            per_query_top.append(top_results)
        target_rids = sorted(union_rids)
    else:
        target_rids = [rid for rid in requested_rids if rid in store.resources]
        per_query_top = [[] for _ in queries]
        if not target_rids:
            raise HTTPException(404, "None of the requested resource_ids exist in this pool")

    out_queries = []
    for _ in queries:
        out_queries.append({"query": "", "top_results": [], "by_resource": {}})

    def _normalize(m: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(m, axis=1, keepdims=True) + 1e-12
        return m / norms

    nq = _normalize(query_vecs)

    for rid in target_rids:
        r = store.resources.get(rid)
        if r is None:
            continue
        descs = list(r.descriptors or [])
        if not descs:
            for qi in range(len(queries)):
                out_queries[qi]["by_resource"][rid] = {
                    "name": r.name,
                    "matched_descriptor": "",
                    "max_score": 0.0,
                    "descriptors": [],
                }
            continue
        try:
            desc_vecs = np.asarray(store.embedder.encode(descs), dtype="float32")
        except Exception:
            for qi in range(len(queries)):
                out_queries[qi]["by_resource"][rid] = {
                    "name": r.name,
                    "matched_descriptor": "",
                    "max_score": 0.0,
                    "descriptors": [],
                    "error": "embedder failed",
                }
            continue
        nd = _normalize(desc_vecs)
        sims = nq @ nd.T
        for qi in range(len(queries)):
            row = sims[qi]
            paired = [{"text": descs[j], "score": float(row[j])} for j in range(len(descs))]
            paired.sort(key=lambda x: x["score"], reverse=True)
            matched = paired[0]["text"] if paired else ""
            for p in paired:
                p["is_matched"] = (p["text"] == matched)
            out_queries[qi]["by_resource"][rid] = {
                "name": r.name,
                "matched_descriptor": matched,
                "max_score": paired[0]["score"] if paired else 0.0,
                "descriptors": paired,
            }

    for qi, q in enumerate(queries):
        out_queries[qi]["query"] = q
        out_queries[qi]["top_results"] = per_query_top[qi]

    return {"queries": out_queries}


@app.get("/api/scan")
def scan_issues(pool_id: str = Query(...), threshold: float = Query(0.85, ge=0.5, le=1.0)):
    store = _store(pool_id)
    return store.scan_cross_resource_issues(similarity_threshold=threshold)


@app.post("/api/scan/resolve")
def resolve_issue(body: dict, pool_id: str = Query(...)):
    """Resolve an issue by removing a descriptor from a resource."""
    store = _store(pool_id)
    resource_id = body.get("resource_id")
    descriptor = body.get("descriptor")
    action = body.get("action")  # "remove" | "move_to_candidates" | "move_to_test_queries"

    resource, err = store.resolve_descriptor_issue(resource_id, descriptor, action)
    if err is not None:
        # 404 for missing resource, 400 for everything else.
        status = 404 if err == "Resource not found" else 400
        raise HTTPException(status, err)
    return resource


@app.post("/api/resources/batch_tags")
def batch_update_tags(data: BatchTagsRequest, pool_id: str = Query(...)):
    store = _store(pool_id)
    updated = store.batch_update_tags(data.resource_ids, data.add_tags, data.remove_tags)
    _audit(pool_id=pool_id, action="batch_tags", detail=f"Updated {updated} resources (+{len(data.add_tags)}/-{len(data.remove_tags)} tags)")
    return {"updated": updated}


@app.post("/api/resources/batch_delete")
def batch_delete_resources(body: dict, pool_id: str = Query(...)):
    resource_ids = body.get("resource_ids", [])
    if not resource_ids:
        return {"deleted": 0}
    store = _store(pool_id)
    deleted = store.batch_delete_resources(resource_ids)
    _audit(pool_id=pool_id, action="batch_delete", detail=f"Deleted {deleted}/{len(resource_ids)} resources")
    return {"deleted": deleted}


@app.get("/api/resources/{resource_id}/health")
def get_resource_health(resource_id: str, pool_id: str = Query(...)):
    h = _store(pool_id).get_resource_health(resource_id)
    if h is None:
        raise HTTPException(404, "Resource not found")
    return h


@app.get("/api/resources/stale")
def list_stale_resources(pool_id: str = Query(...),
                          days: int = Query(30, ge=1, le=365)):
    """Resources that haven't been recalled in the last `days` days.

    A resource is "stale" if it appears as a top-K hit in zero recall
    history entries within the window. We scan the recall history once
    (capped at 10000 rows for perf) and bucket the latest hit per
    resource id.

    Returns:
      {
        "window_days": int,
        "since_ts": iso,
        "history_scanned": int,
        "stale": [
          {
            "id": str, "name": str, "tags": [str],
            "descriptor_count": int, "test_query_count": int,
            "lifetime_recall_count": int,    # Resource.recall_count
            "last_recall_ts": iso | null,    # latest hit anywhere in history
                                              # (may be older than the window)
          }
        ]
      }

    The frontend can sort by `last_recall_ts` (oldest first) to surface
    deletion candidates.
    """
    from datetime import datetime, timezone, timedelta
    store = _store(pool_id)
    backend = _pm()._global_backend

    # Window cutoff for "stale"; we still want last-seen timestamps for
    # display so we don't bound the second history fetch by it.
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff_iso = cutoff.isoformat()

    # Resources active within the window — pull a generous slice of
    # in-window recall entries and union the resource_ids that appear.
    in_window = backend.load_recall_history(pool_id, limit=10000, since_ts=cutoff_iso)
    active_ids: set[str] = set()
    for entry in in_window:
        for r in (entry.get("results") or []):
            rid = r.get("resource_id")
            if rid:
                active_ids.add(rid)

    # Last-seen timestamps over the FULL history — we'll show "last hit:
    # 47 days ago" rather than "never" for the common case of a resource
    # that fell off the radar a couple of months ago.
    full_history = backend.load_recall_history(pool_id, limit=10000)
    last_seen: dict[str, str] = {}
    for entry in full_history:
        ts = entry.get("timestamp")
        if not ts:
            continue
        for r in (entry.get("results") or []):
            rid = r.get("resource_id")
            if rid and ts > last_seen.get(rid, ""):
                last_seen[rid] = ts

    stale = []
    for r in store.resources.values():
        if r.id in active_ids:
            continue
        stale.append({
            "id": r.id,
            "name": r.name,
            "tags": list(r.tags or []),
            "descriptor_count": len(r.descriptors or []),
            "test_query_count": len(r.test_queries or []),
            "lifetime_recall_count": r.recall_count or 0,
            "last_recall_ts": last_seen.get(r.id),
            "created_at": r.created_at,
            "updated_at": r.updated_at,
        })

    # Oldest-or-never first — that's "most likely abandoned".
    stale.sort(key=lambda x: (x["last_recall_ts"] or "", x["created_at"] or ""))
    return {
        "window_days": days,
        "since_ts": cutoff_iso,
        "history_scanned": len(full_history),
        "stale": stale,
    }


@app.get("/api/coverage_gaps")
def coverage_gaps(pool_id: str = Query(...),
                   window_days: int = Query(7, ge=1, le=90),
                   limit: int = Query(20, ge=1, le=100),
                   refresh: bool = Query(False)):
    """High-frequency production query clusters with no matching resource.

    Surfaces the same `gap_clusters` field the Mine page's "Check drift"
    button computes, but as a standalone endpoint so the Insights page
    can show coverage gaps without forcing the user to run mining first.

    Computation is expensive (it embeds + clusters the recent traffic),
    so the result is cached in-process for `_GAP_CACHE_TTL` seconds.
    `refresh=true` bypasses the cache.
    """
    import time
    from app.mine import detect_drift
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    cache_key = (pool_id, window_days, limit)
    if not refresh:
        cached = _GAP_CACHE.get(cache_key)
        if cached and (time.time() - cached["ts"]) < _GAP_CACHE_TTL:
            out = dict(cached["data"])
            out["from_cache"] = True
            return out
    try:
        drift = detect_drift(
            store=_store(pool_id),
            global_backend=_pm()._global_backend,
            pool_id=pool_id,
            window_days=window_days,
            limit=2000,
        )
    except Exception as e:
        raise HTTPException(500, f"Coverage gap detection failed: {e}")

    gaps = (drift.get("gap_clusters") or [])[:limit]
    data = {
        "pool_id": pool_id,
        "window_days": window_days,
        "computed_at": _now_iso_utc(),
        "total_production_queries": drift.get("total_queries"),
        "weighted_coverage": drift.get("weighted_coverage"),
        "gap_clusters": gaps,
        "from_cache": False,
    }
    _GAP_CACHE[cache_key] = {"ts": time.time(), "data": data}
    return data


_GAP_CACHE: dict = {}
_GAP_CACHE_TTL = 300  # 5 minutes


def _now_iso_utc() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


@app.get("/api/recall_stats/lowconf_clusters")
def lowconf_clusters(
    pool_id: str = Query(...),
    window_hours: int = Query(24, ge=1, le=720),
    low_confidence_threshold: float = Query(0.5, ge=0.0, le=1.0),
    cluster_threshold: float = Query(0.85, ge=0.5, le=0.99),
    endpoint_id: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
):
    """Cluster the low-confidence query queue so reviewers can fix N
    related queries in one shot instead of replaying each individually.

    Returns:
      {
        "total_queries": int,                 # before filtering
        "lowconf_count": int,                  # raw queries below threshold
        "clusters": [
          {
            "rep_query": str,                  # most-frequent surface form
            "size": int,                       # # raw queries in cluster
            "members": [{ "query": str, "top_score": float, "top_resource_id": str|null,
                          "top_resource_name": str|null, "timestamp": iso }],
            "suggested_resource": {            # most-common top-1 hit across the cluster,
              "id": str, "name": str,         # IF it appears for >= 60% of members.
              "share": float                   # fraction of members where it was top-1
            } | null,
            "avg_top_score": float,
          }
        ]
      }
    """
    from datetime import datetime, timezone, timedelta
    from collections import Counter
    from app.mine import _cluster_by_cosine, _normalize

    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    store = _store(pool_id)
    history = _pm()._global_backend.load_recall_history(pool_id, 200)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)

    # Same in-window filtering as /api/recall_stats — no point re-deriving.
    in_window: list[dict] = []
    for e in history:
        ts_raw = e.get("timestamp")
        if not ts_raw:
            continue
        try:
            ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        except Exception:
            continue
        if ts >= cutoff:
            if endpoint_id and (e.get("endpoint_id") or "default") != endpoint_id:
                continue
            in_window.append(e)

    # Low-confidence: top score below the user's threshold. Empty top score
    # (no matches at all) is also low-confidence.
    lowconf: list[dict] = []
    for e in in_window:
        ts = e.get("top_score")
        if ts is None or float(ts) < low_confidence_threshold:
            lowconf.append(e)

    # Build cluster items in the shape `_cluster_by_cosine` expects.
    items: list[dict] = []
    for e in lowconf:
        q = (e.get("query") or "").strip()
        if not q:
            continue
        items.append({
            "query": q,
            "_normalized": _normalize(q),
            "_top_score": float(e.get("top_score") or 0.0),
            "_timestamp": e.get("timestamp"),
            "_results": e.get("results") or [],
        })

    if not items:
        return {
            "total_queries": len(in_window),
            "lowconf_count": len(lowconf),
            "clusters": [],
        }

    try:
        groups = _cluster_by_cosine(items, store.embedder, threshold=cluster_threshold)
    except Exception as exc:
        # Fall back to exact-normalized buckets so the endpoint still
        # returns *something* even when the embedder is misbehaving.
        from collections import defaultdict
        buckets: dict[str, list[dict]] = defaultdict(list)
        for it in items:
            buckets[it["_normalized"]].append(it)
        groups = list(buckets.values())

    clusters_out: list[dict] = []
    for grp in groups:
        if not grp:
            continue
        # Most-frequent surface form within the cluster wins.
        surface_counts: Counter = Counter(it["query"] for it in grp)
        rep_query = surface_counts.most_common(1)[0][0]
        # Suggested resource = most-common top-1 hit ID across members,
        # but only when the supermajority lines up so we don't surface
        # a false signal on noisy clusters.
        rid_counter: Counter = Counter()
        for it in grp:
            top = (it["_results"] or [None])[0]
            if isinstance(top, dict):
                rid = top.get("resource_id")
                if rid:
                    rid_counter[rid] += 1
        suggested = None
        if rid_counter:
            top_rid, top_count = rid_counter.most_common(1)[0]
            share = top_count / len(grp)
            if share >= 0.6:
                rr = store.get_resource(top_rid)
                suggested = {
                    "id": top_rid,
                    "name": rr.name if rr else top_rid,
                    "share": round(share, 3),
                }
        avg_top = sum(it["_top_score"] for it in grp) / len(grp)
        # Sort members newest-first so the example list reads chronologically.
        sorted_members = sorted(grp, key=lambda it: it.get("_timestamp") or "", reverse=True)
        clusters_out.append({
            "rep_query": rep_query,
            "size": len(grp),
            "avg_top_score": round(avg_top, 4),
            "suggested_resource": suggested,
            "members": [
                {
                    "query": it["query"],
                    "top_score": round(it["_top_score"], 4),
                    "top_resource_id": (((it["_results"] or [{}])[0]).get("resource_id") if it["_results"] else None),
                    "top_resource_name": (((it["_results"] or [{}])[0]).get("name") if it["_results"] else None),
                    "timestamp": it.get("_timestamp"),
                }
                for it in sorted_members[:8]   # cap members for payload size
            ],
            "members_truncated": len(grp) > 8,
        })

    # Largest clusters first — that's "biggest wins from a single fix".
    clusters_out.sort(key=lambda c: c["size"], reverse=True)
    clusters_out = clusters_out[:limit]
    return {
        "total_queries": len(in_window),
        "lowconf_count": len(lowconf),
        "clusters": clusters_out,
    }


@app.post("/api/resources/{resource_id}/ab_test")
def ab_test_descriptors(resource_id: str, data: ABTestRequest, pool_id: str = Query(...)):
    result = _store(pool_id).ab_test_descriptors(resource_id, data.candidate_descriptors, data.top_n)
    if result is None:
        raise HTTPException(404, "Resource not found")
    return result


@app.post("/api/resources/import_csv")
async def import_resources_csv(request: Request, pool_id: str = Query(...)):
    """Import resources from CSV (text/csv body or multipart). SSE progress."""
    import csv
    import io
    store = _store(pool_id)
    body = await request.body()
    text = body.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    total = len(rows)

    def split_multi(val: str) -> list[str]:
        if not val:
            return []
        return [x.strip() for x in val.split(";") if x.strip()]

    custom_keys = [f.key for f in (store.custom_fields or [])]

    def generate():
        created = 0
        errors = []
        for i, row in enumerate(rows):
            try:
                csv_id = (row.get("id") or "").strip() or None
                # Pull custom field columns: prefer "custom_<key>", fall back to "<key>".
                custom_payload: dict = {}
                for k in custom_keys:
                    if f"custom_{k}" in row and (row.get(f"custom_{k}") or "").strip():
                        custom_payload[k] = row[f"custom_{k}"].strip()
                    elif k in row and (row.get(k) or "").strip():
                        custom_payload[k] = row[k].strip()
                data = ResourceCreate(
                    id=csv_id,
                    name=row.get("name", "").strip(),
                    content=row.get("content", "").strip(),
                    notes=row.get("notes", "").strip(),
                    tags=split_multi(row.get("tags", "")),
                    descriptors=split_multi(row.get("descriptors", "")),
                    candidates=split_multi(row.get("candidates", "")),
                    test_queries=split_multi(row.get("test_queries", "")),
                    custom=custom_payload,
                )
                if not data.name or not data.descriptors or not data.content:
                    raise ValueError("Missing required fields (name/descriptors/content)")
                store.add_resource(data)
                created += 1
            except Exception as e:
                errors.append({"row": i + 2, "reason": str(e)[:200]})  # +2: 1-based + header row
            yield f"data: {json_module.dumps({'current': i + 1, 'total': total, 'created': created, 'failed': len(errors)})}\n\n"
        _audit(pool_id=pool_id, action="import", detail=f"Imported {created}/{total} resources from CSV ({len(errors)} failed)")
        yield f"data: {json_module.dumps({'done': True, 'created': created, 'total': total, 'errors': errors[:50]})}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")


@app.get("/api/eval_history")
def get_eval_history(pool_id: str = Query(...), limit: int = Query(50, ge=1, le=200)):
    return _pm()._global_backend.load_eval_history(pool_id, limit)


@app.delete("/api/eval_history/{eval_id}", status_code=204)
def delete_eval_result(eval_id: str, pool_id: str = Query(...)):
    deleted = _pm()._global_backend.delete_eval_result(pool_id, eval_id)
    if not deleted:
        raise HTTPException(404, "Eval result not found")
    _audit(pool_id=pool_id, action="delete_eval", target_id=eval_id, detail="Deleted eval result")


def _eval_entry_by_id(pool_id: str, eval_id: str) -> dict | None:
    """Walk the eval history index for a single record.

    The history endpoint already caps at 200; we scan it locally rather
    than adding a get-by-id store method since this is rare-path code
    (only the breakdown / cluster endpoints below).
    """
    history = _pm()._global_backend.load_eval_history(pool_id, 200)
    for h in history:
        if h.get("id") == eval_id:
            return h
    return None


def _resource_segment_value(r, key: str):
    """Pull the segmenting field off a resource for the breakdown endpoint.

    Supports the built-in 'tag' / 'tags' / 'resource_id' / 'name' keys,
    plus 'custom.<field>' for pool-level custom fields. Returns either a
    single scalar (or None) or a list — lists fan out so a resource
    tagged ['cn', 'priority'] counts toward both 'cn' and 'priority'
    buckets. Frontends present that as the natural "tag distribution"
    view.
    """
    if not r:
        return None
    if key in ("tag", "tags"):
        return list(r.tags or []) or [None]
    if key == "resource_id":
        return r.id
    if key == "name":
        return r.name
    if key.startswith("custom."):
        cf_key = key.split(".", 1)[1]
        v = (r.custom or {}).get(cf_key)
        if isinstance(v, list):
            return list(v) or [None]
        return v
    return None


@app.get("/api/eval_history/{eval_id}/breakdown")
def eval_breakdown(eval_id: str, pool_id: str = Query(...),
                    group_by: str = Query("tag")):
    """Group an eval run's cases by `group_by` and report per-segment metrics.

    Why: an overall recall@N of 87% can hide a 40% segment ("CN region",
    or every resource tagged `flight`). The Eval page renders the result
    of this endpoint as a sortable table so reviewers see the gap.

    `group_by`:
      * "tag" / "tags"        — fan out by Resource.tags (default)
      * "resource_id"          — one row per expected resource
      * "name"                 — same as resource_id but labeled
      * "custom.<field_key>"   — by a pool custom field

    Returns:
      {
        "eval_id", "group_by",
        "segments": [
          {
            "key": str,                 # "(none)" when the resource has no value
            "total": int, "passed": int, "failed": int,
            "recall_at_n": float,        # passed / total
            "weighted_recall_at_n": float,
            "weighted_total": int,
            "worst_case": {              # the lowest-rank failure in the segment
                "test_query", "expected_resource_id",
                "expected_resource_name", "intercepted_by_name", "rank"
            } | null,
          }
        ]
      }
    """
    entry = _eval_entry_by_id(pool_id, eval_id)
    if entry is None:
        raise HTTPException(404, "Eval result not found")
    store = _store(pool_id)

    # Combine passed + failed so the segment buckets see the universe.
    cases: list[tuple[dict, bool]] = []
    for c in (entry.get("passed_cases") or []):
        cases.append((c, True))
    for c in (entry.get("failed_cases") or []):
        cases.append((c, False))

    buckets: dict[str, dict] = {}
    for case, passed in cases:
        rid = case.get("resource_id")
        r = store.resources.get(rid) if rid else None
        seg_val = _resource_segment_value(r, group_by)
        # Normalize to a list of bucket keys; a None means "(none)".
        if isinstance(seg_val, list):
            keys = [str(k) if k is not None else "(none)" for k in seg_val] or ["(none)"]
        else:
            keys = [str(seg_val) if seg_val is not None else "(none)"]
        for k in keys:
            b = buckets.setdefault(k, {
                "key": k, "total": 0, "passed": 0, "failed": 0,
                "weighted_total": 0, "weighted_passed": 0,
                "worst_rank": -1, "worst_case": None,
            })
            w = int(case.get("weight") or 1)
            b["total"] += 1
            b["weighted_total"] += w
            if passed:
                b["passed"] += 1
                b["weighted_passed"] += w
            else:
                b["failed"] += 1
                # "Worst" = highest rank (further from 1) or rank=None
                # (entirely missed). A None outranks any number for
                # debugging priority, so we treat it as +inf.
                rank = case.get("rank")
                effective = float("inf") if rank is None else float(rank)
                if effective > b["worst_rank"]:
                    intercepted = ""
                    top = (case.get("top_results") or [])[:1]
                    if top:
                        ((res := top[0].get("resource") or {}))
                        intercepted = res.get("name", "")
                    b["worst_rank"] = effective
                    b["worst_case"] = {
                        "test_query": case.get("test_query"),
                        "expected_resource_id": rid,
                        "expected_resource_name": (r.name if r else ""),
                        "intercepted_by_name": intercepted,
                        "rank": rank,
                    }

    segments = []
    for b in buckets.values():
        recall = (b["passed"] / b["total"]) if b["total"] else 0.0
        wrecall = (b["weighted_passed"] / b["weighted_total"]) if b["weighted_total"] else 0.0
        # Drop the internal sort key from the wire payload.
        b.pop("worst_rank", None)
        b["recall_at_n"] = round(recall, 4)
        b["weighted_recall_at_n"] = round(wrecall, 4)
        segments.append(b)
    # Worst recall first so reviewers see hot spots up top.
    segments.sort(key=lambda s: (s["recall_at_n"], -s["total"]))
    return {
        "eval_id": eval_id,
        "group_by": group_by,
        "segments": segments,
    }


@app.get("/api/eval_history/regression_check")
def eval_regression_check(pool_id: str = Query(...),
                            recall_drop_threshold: float = Query(0.03, ge=0.0, le=0.5)):
    """Compare the two most-recent eval snapshots for the active pool.

    Returns a regression payload only when the latest run dropped by
    > `recall_drop_threshold` on weighted recall@N OR FP-rate jumped by
    the same threshold. Frontends call this on Eval page mount and
    show a banner when something fired.
    """
    history = _pm()._global_backend.load_eval_history(pool_id, 5) or []
    if len(history) < 2:
        return {"regressed": False}
    latest, prev = history[-1], history[-2]

    def _f(d, k):
        v = d.get(k)
        return float(v) if isinstance(v, (int, float)) else None

    def _pick(d, primary, fallback):
        # Use the primary metric when present (even if it's 0.0); fall back
        # to the legacy field only when the primary is missing/non-numeric.
        # `a or b` would treat 0.0 as missing — bug #25.
        v = _f(d, primary)
        return v if v is not None else _f(d, fallback)

    rec_a = _pick(prev, "weighted_recall_at_n", "recall_at_n")
    rec_b = _pick(latest, "weighted_recall_at_n", "recall_at_n")
    fp_a = _pick(prev, "weighted_fp_rate", "fp_rate")
    fp_b = _pick(latest, "weighted_fp_rate", "fp_rate")
    rec_drop = (rec_a - rec_b) if (rec_a is not None and rec_b is not None) else 0.0
    fp_jump = (fp_b - fp_a) if (fp_a is not None and fp_b is not None) else 0.0

    regressed_recall = rec_drop > recall_drop_threshold
    regressed_fp = fp_jump > recall_drop_threshold
    if not (regressed_recall or regressed_fp):
        return {
            "regressed": False,
            "latest_id": latest.get("id"),
            "prev_id": prev.get("id"),
        }
    return {
        "regressed": True,
        "latest_id": latest.get("id"),
        "latest_ts": latest.get("timestamp"),
        "latest_note": latest.get("note", ""),
        "prev_id": prev.get("id"),
        "prev_ts": prev.get("timestamp"),
        "recall_drop": round(rec_drop, 4),
        "fp_jump": round(fp_jump, 4),
        "regressed_recall": regressed_recall,
        "regressed_fp": regressed_fp,
        "threshold": recall_drop_threshold,
    }


@app.post("/api/eval_history/{eval_id}/cluster_failures")
def cluster_eval_failures(eval_id: str, pool_id: str = Query(...),
                            mode: str = Query("intercepting_resource",
                                              description="'intercepting_resource' | 'query_similarity'"),
                            cluster_threshold: float = Query(0.85, ge=0.5, le=0.99)):
    """Group an eval run's failed cases so reviewers can fix many at once.

    Two grouping strategies — pick the one that matches your debugging
    intuition:

    * `intercepting_resource` (default): bucket failures by the resource
      that beat the expected one for top-1. "All cases stolen by
      `search_hotels`" reads as one batch — usually means a single
      descriptor on `search_hotels` is too greedy. Cheap (no embedder
      calls).

    * `query_similarity`: cluster the failing test queries by cosine
      similarity (reuses `mine._cluster_by_cosine`). "All these queries
      are paraphrases of 'cancel my booking'" — usually means the
      expected resource is missing one phrasing. More expensive.

    Returns:
      {
        "eval_id", "mode",
        "clusters": [
          {
            "key": str,                  # resource id OR cluster rep_query
            "label": str,                # human-readable header
            "size": int,
            "expected_resources": [{"id", "name", "share"}],   # who SHOULD have won
            "members": [{"test_query", "expected_resource_id", "expected_resource_name", "rank"}],
          }
        ]
      }
    """
    entry = _eval_entry_by_id(pool_id, eval_id)
    if entry is None:
        raise HTTPException(404, "Eval result not found")
    failed = entry.get("failed_cases") or []
    if not failed:
        return {"eval_id": eval_id, "mode": mode, "clusters": []}

    store = _store(pool_id)

    if mode == "intercepting_resource":
        # Group by the resource that won top-1 (the "thief"). Cases where
        # nothing made it to the top-K go into a single "(missed entirely)"
        # bucket so the user notices them.
        from collections import Counter, defaultdict
        groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for c in failed:
            top = (c.get("top_results") or [])[:1]
            if top:
                res = top[0].get("resource") or {}
                key = (res.get("id") or "(none)", res.get("name") or "(unknown)")
            else:
                key = ("(none)", "(missed entirely)")
            groups[key].append(c)
        clusters = []
        for (rid, rname), cases in groups.items():
            expected_counts: Counter = Counter(
                (c.get("resource_id") or "", "") for c in cases
            )
            # Tally expected resources by frequency for the "who should have won" hint.
            exp_full: list[dict] = []
            exp_counter: Counter = Counter()
            for c in cases:
                erid = c.get("resource_id") or ""
                exp_counter[erid] += 1
            for erid, cnt in exp_counter.most_common(5):
                er = store.resources.get(erid)
                exp_full.append({
                    "id": erid,
                    "name": er.name if er else erid,
                    "share": round(cnt / len(cases), 3),
                })
            clusters.append({
                "key": rid,
                "label": rname,
                "size": len(cases),
                "expected_resources": exp_full,
                "members": [
                    {
                        "test_query": c.get("test_query"),
                        "expected_resource_id": c.get("resource_id"),
                        "expected_resource_name": (
                            store.resources.get(c.get("resource_id")).name
                            if c.get("resource_id") in store.resources else ""
                        ),
                        "rank": c.get("rank"),
                    }
                    for c in cases[:30]    # cap the wire payload
                ],
                "members_truncated": len(cases) > 30,
            })
        clusters.sort(key=lambda c: c["size"], reverse=True)
        return {"eval_id": eval_id, "mode": mode, "clusters": clusters}

    if mode == "query_similarity":
        from app.mine import _cluster_by_cosine, _normalize
        from collections import Counter
        items = []
        for c in failed:
            q = (c.get("test_query") or "").strip()
            if not q:
                continue
            items.append({
                "query": q,
                "_normalized": _normalize(q),
                "_case": c,
            })
        if not items:
            return {"eval_id": eval_id, "mode": mode, "clusters": []}
        try:
            groups = _cluster_by_cosine(items, store.embedder, threshold=cluster_threshold)
        except Exception:
            from collections import defaultdict
            buckets: dict[str, list] = defaultdict(list)
            for it in items:
                buckets[it["_normalized"]].append(it)
            groups = list(buckets.values())
        clusters = []
        for grp in groups:
            if not grp:
                continue
            rep = Counter(it["query"] for it in grp).most_common(1)[0][0]
            exp_counter: Counter = Counter(
                (it["_case"].get("resource_id") or "") for it in grp
            )
            exp_full: list[dict] = []
            for erid, cnt in exp_counter.most_common(5):
                er = store.resources.get(erid)
                exp_full.append({
                    "id": erid,
                    "name": er.name if er else erid,
                    "share": round(cnt / len(grp), 3),
                })
            clusters.append({
                "key": rep,
                "label": rep,
                "size": len(grp),
                "expected_resources": exp_full,
                "members": [
                    {
                        "test_query": it["query"],
                        "expected_resource_id": it["_case"].get("resource_id"),
                        "expected_resource_name": (
                            store.resources.get(it["_case"].get("resource_id")).name
                            if it["_case"].get("resource_id") in store.resources else ""
                        ),
                        "rank": it["_case"].get("rank"),
                    }
                    for it in grp[:30]
                ],
                "members_truncated": len(grp) > 30,
            })
        clusters.sort(key=lambda c: c["size"], reverse=True)
        return {"eval_id": eval_id, "mode": mode, "clusters": clusters}

    raise HTTPException(400, f"Unknown mode '{mode}'")


@app.get("/api/audit_logs")
def list_audit_logs(
    pool_id: str | None = Query(None),
    action: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    return _pm()._global_backend.load_audit_logs(pool_id, limit, offset, action)


def _audit(pool_id: str | None = None, action: str = "", target_id: str | None = None, target_name: str | None = None, detail: str = "", actor: str | None = None):
    """Record an audit entry. Silently ignore errors so audit never blocks operations.

    `actor` defaults to the request-scoped ContextVar value, but callers
    running off-request (background threads — `threading.Thread` doesn't
    propagate ContextVars) must pass it explicitly.
    """
    try:
        from datetime import datetime, timezone
        entry = {
            "id": str(uuid.uuid4())[:8],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "pool_id": pool_id,
            "action": action,
            "target_id": target_id,
            "target_name": target_name,
            "detail": detail,
            "actor": actor if actor is not None else _actor(),
        }
        _pm()._global_backend.save_audit_log(entry)
    except Exception:
        pass


@app.get("/api/recall_history")
def get_recall_history(pool_id: str = Query(...), limit: int = Query(50, ge=1, le=200)):
    return _pm()._global_backend.load_recall_history(pool_id, limit)


@app.get("/api/recall_stats")
def recall_stats(
    pool_id: str = Query(...),
    window_hours: int = Query(24, ge=1, le=720),
    bucket_minutes: int = Query(60, ge=5, le=240),
    low_confidence_threshold: float = Query(0.5, ge=0.0, le=1.0),
    low_confidence_limit: int = Query(50, ge=1, le=200),
    endpoint_id: str | None = Query(None, description="Filter stats to a single recall endpoint id"),
):
    """Aggregate the recent recall history for the Production / observability tab.

    Reads from the per-pool recall_history (capped at ~200 by the backend) and
    derives:
      * total / qps_avg
      * latency p50 / p95 / p99
      * top_score histogram + low-confidence (top_score < threshold) queries
      * a simple time-bucketed series of recall counts (for the "QPS over time" chart)
      * by_endpoint breakdown so users can see which named endpoint serves which traffic
    """
    from datetime import datetime, timezone, timedelta
    history = _pm()._global_backend.load_recall_history(pool_id, 200)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)

    in_window: list[dict] = []
    for e in history:
        ts_raw = e.get("timestamp")
        if not ts_raw:
            continue
        try:
            ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        except Exception:
            continue
        if ts >= cutoff:
            e2 = dict(e)
            e2["_ts"] = ts
            in_window.append(e2)

    # by_endpoint breakdown is computed against the unfiltered window so the
    # picker shows real proportions, then we narrow if the user passed endpoint_id.
    endpoint_counts: dict[str, dict] = {}
    for e in in_window:
        eid = e.get("endpoint_id") or "default"
        ename = e.get("endpoint_name") or eid
        if eid not in endpoint_counts:
            endpoint_counts[eid] = {"id": eid, "name": ename, "count": 0}
        endpoint_counts[eid]["count"] += 1
    by_endpoint = sorted(endpoint_counts.values(), key=lambda x: x["count"], reverse=True)

    if endpoint_id:
        in_window = [e for e in in_window if (e.get("endpoint_id") or "default") == endpoint_id]

    total = len(in_window)
    latencies = sorted([float(e["latency_ms"]) for e in in_window if isinstance(e.get("latency_ms"), (int, float))])
    top_scores = [float(e["top_score"]) for e in in_window if isinstance(e.get("top_score"), (int, float))]

    def percentile(sorted_vals, p):
        if not sorted_vals:
            return None
        if len(sorted_vals) == 1:
            return sorted_vals[0]
        k = (len(sorted_vals) - 1) * p
        lo = int(k)
        hi = min(lo + 1, len(sorted_vals) - 1)
        frac = k - lo
        return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac

    p50 = percentile(latencies, 0.5)
    p95 = percentile(latencies, 0.95)
    p99 = percentile(latencies, 0.99)
    avg_latency = (sum(latencies) / len(latencies)) if latencies else None

    # Score histogram (10 bins from 0.0 to 1.0).
    bins = [0] * 10
    for s in top_scores:
        idx = min(int(max(s, 0.0) * 10), 9)
        bins[idx] += 1

    # Low-confidence queue.
    low_conf = [
        {
            "id": e.get("id"),
            "query": e.get("query"),
            "top_score": e.get("top_score"),
            "result_count": e.get("result_count"),
            "endpoint_id": e.get("endpoint_id") or "default",
            "endpoint_name": e.get("endpoint_name") or "default",
            "timestamp": e.get("timestamp"),
            "top_result_name": (e.get("results") or [{}])[0].get("name") if e.get("results") else None,
        }
        for e in in_window
        if isinstance(e.get("top_score"), (int, float)) and e["top_score"] < low_confidence_threshold
    ]
    low_conf.sort(key=lambda x: (x["top_score"] if x["top_score"] is not None else 1.0))
    low_conf = low_conf[:low_confidence_limit]

    # Time series — bucket counts by `bucket_minutes` aligned to the cutoff.
    series: list[dict] = []
    if in_window:
        bucket_secs = bucket_minutes * 60
        start = cutoff
        end = datetime.now(timezone.utc)
        cursor = start
        while cursor < end:
            nxt = cursor + timedelta(seconds=bucket_secs)
            count = sum(1 for e in in_window if cursor <= e["_ts"] < nxt)
            series.append({"start": cursor.isoformat(), "count": count})
            cursor = nxt

    qps_avg = total / max(window_hours * 3600, 1) if total else 0.0

    return {
        "window_hours": window_hours,
        "bucket_minutes": bucket_minutes,
        "low_confidence_threshold": low_confidence_threshold,
        "endpoint_id": endpoint_id,
        "total": total,
        "qps_avg": qps_avg,
        "latency": {"avg": avg_latency, "p50": p50, "p95": p95, "p99": p99},
        "score_histogram": bins,
        "low_confidence": low_conf,
        "series": series,
        "by_endpoint": by_endpoint,
    }


@app.delete("/api/recall_history", status_code=204)
def clear_recall_history(pool_id: str = Query(...)):
    _pm()._global_backend.clear_recall_history(pool_id)


@app.delete("/api/recall_history/{entry_id}", status_code=204)
def delete_recall_entry(entry_id: str, pool_id: str = Query(...)):
    deleted = _pm()._global_backend.delete_recall_entry(pool_id, entry_id)
    if not deleted:
        raise HTTPException(404, "Recall entry not found")


@app.post("/api/eval", response_model=EvalResponse)
def run_eval(data: EvalRequest, pool_id: str = Query(...)):
    from datetime import datetime, timezone
    # M5: pull per-query weights and negatives from the side-table.
    # Empty/missing weights default to 1, so existing pools without any
    # mining data behave exactly like before.
    test_meta = _pm()._global_backend.load_test_metadata(pool_id)
    weights: dict[str, int] = {}
    negatives: list[dict] = []
    for m in test_meta:
        q = (m.get("query") or "").strip()
        if not q:
            continue
        w = int(m.get("weight") or 1)
        if m.get("is_negative"):
            negatives.append({"query": q, "weight": w})
        else:
            weights[q] = w
    result = _store(pool_id).run_evaluation(
        data.top_n,
        weights=weights,
        negative_queries=negatives,
        fp_threshold=float(getattr(data, "fp_threshold", 0.65) or 0.65),
    )
    eval_id = str(uuid.uuid4())[:8]
    entry = {
        "id": eval_id,
        "pool_id": pool_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "note": data.note,
        "top_n": result.top_n,
        "total_queries": result.total_queries,
        "recall_at_n": result.recall_at_n,
        "mrr_at_n": result.mrr_at_n,
        "passed_count": len(result.passed_cases),
        "failed_count": len(result.failed_cases),
        "failed_cases": [c.model_dump() for c in result.failed_cases],
        "passed_cases": [c.model_dump() for c in result.passed_cases],
        # M5 fields — saved to history so compare-mode can show drift over time.
        "weighted_recall_at_n": result.weighted_recall_at_n,
        "weighted_mrr_at_n": result.weighted_mrr_at_n,
        "total_weighted": result.total_weighted,
        "negative_count": len(result.negative_cases),
        "fp_threshold": result.fp_threshold,
        "fp_rate": result.fp_rate,
        "weighted_fp_rate": result.weighted_fp_rate,
        "negative_cases": [c.model_dump() for c in result.negative_cases],
    }
    try:
        _pm()._global_backend.save_eval_result(pool_id, entry)
    except Exception:
        pass
    _audit(pool_id=pool_id, action="run_eval", target_id=eval_id,
           detail=f"recall@{result.top_n}={result.recall_at_n:.3f} "
                  f"(weighted={result.weighted_recall_at_n:.3f} over {result.total_queries} queries"
                  + (f"; fp@{result.fp_threshold}={result.fp_rate:.3f}" if result.fp_rate is not None else "")
                  + ")")
    return result


@app.get("/api/tags", response_model=list[str])
def list_tags(pool_id: str = Query(...)):
    return _store(pool_id).list_all_tags()


@app.get("/api/vectors/visualization", response_model=VisualizationResponse)
def get_visualization(
    pool_id: str = Query(...),
    dimensions: int = Query(2, ge=2, le=3),
    query: str | None = Query(None),
):
    return _store(pool_id).get_visualization_data(dimensions, query)


@app.post("/api/ai/draft_resource")
def ai_draft_resource(body: dict, pool_id: str = Query(...)):
    """L2: from a one-line user idea, draft a complete Resource.

    LLM reads the existing pool's resource names (to avoid collisions) and
    custom-fields schema (so the draft populates required fields with
    sensible values), and returns a JSON shaped like ResourceCreate ready
    for the user to review and submit.
    """
    from app.llm_client import chat_json, LLMError

    idea = (body or {}).get("idea", "").strip()
    if not idea:
        raise HTTPException(400, "`idea` is required")

    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")

    # Up to ~80 names — enough context for the LLM to avoid collisions
    # without bloating the prompt for huge pools.
    existing_names = [r.name for r in _store(pool_id).resources.values()][:80]

    fields = list(pool.custom_fields or [])
    schema_block = ""
    if fields:
        lines = []
        for f in fields:
            tag = f"{f.key} ({f.type})"
            if f.required:
                tag += " [required]"
            if f.description:
                tag += f" — {f.description}"
            lines.append(f"- {tag}")
        schema_block = "\n".join(lines)

    ps: PromptStore = app.state.prompt_store
    system_msg, user_msg, temperature = ps.render(
        "draft_resource",
        {
            "idea": idea,
            "existing_names": "\n".join(f"- {n}" for n in existing_names) if existing_names else "",
            "custom_fields_schema": schema_block,
        },
    )
    try:
        draft = chat_json(system_msg, user_msg, temperature=temperature, expect="object",
                          prompt_id="draft_resource", caller="ai_draft_resource", pool_id=pool_id)
    except LLMError as e:
        raise HTTPException(502, str(e))

    # Sanitize the LLM output into a strict shape the frontend can drop into
    # the create-resource form. Don't trust list lengths / types.
    def _str_list(v):
        if not isinstance(v, list):
            return []
        return [str(x).strip() for x in v if isinstance(x, (str, int, float)) and str(x).strip()]

    def _dedup(seq):
        seen, out = set(), []
        for s in seq:
            k = s.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(s)
        return out

    cleaned = {
        "name": str(draft.get("name", "")).strip()[:120],
        "content": str(draft.get("content", "")).strip(),
        "notes": str(draft.get("notes", "")).strip(),
        "descriptors": _dedup(_str_list(draft.get("descriptors")))[:12],
        "candidates": _dedup(_str_list(draft.get("candidates")))[:12],
        "test_queries": _dedup(_str_list(draft.get("test_queries")))[:8],
        "tags": _dedup(_str_list(draft.get("tags")))[:6],
        "custom": draft.get("custom") if isinstance(draft.get("custom"), dict) else {},
    }
    return cleaned


@app.post("/api/ai/diagnose_failure")
def ai_diagnose_failure(body: dict, pool_id: str = Query(...)):
    """L2: structured diagnosis + applyable patches for a failing eval case.

    Body shape:
      {
        "query": str,
        "expected_resource_id": str,
        "top_n": int,
        "top_results": [
          {"resource_id": str, "resource_name": str, "matched_descriptor": str, "score": float, "rank": int},
          ...
        ],
        "expected_rank": int  # 0 if missing from top-N
      }
    """
    from app.llm_client import chat_json, LLMError

    query = (body or {}).get("query", "").strip()
    expected_id = (body or {}).get("expected_resource_id", "")
    top_results = (body or {}).get("top_results", []) or []
    top_n = int((body or {}).get("top_n", len(top_results) or 5))
    expected_rank = int((body or {}).get("expected_rank", 0) or 0)

    if not query or not expected_id:
        raise HTTPException(400, "`query` and `expected_resource_id` are required")

    store = _store(pool_id)
    expected = store.get_resource(expected_id)
    if expected is None:
        raise HTTPException(404, "Expected resource not found")

    # Render the Top-K block as a stable, parseable list. Restrict to the
    # FIELDS the LLM needs — we don't want to flood the prompt with content.
    block_lines = []
    for r in top_results[:top_n]:
        rid = str(r.get("resource_id", ""))
        rname = str(r.get("resource_name", ""))
        matched = str(r.get("matched_descriptor", ""))
        score = float(r.get("score", 0.0))
        rank = int(r.get("rank", 0))
        # Pull this resource's full descriptor list so the LLM can suggest
        # which one to remove.
        rr = store.get_resource(rid) if rid else None
        descs = rr.descriptors if rr is not None else []
        block_lines.append(
            f"#{rank} score={score:.3f} resource_id={rid} name=\"{rname}\"\n"
            f"   matched_descriptor: {matched!r}\n"
            f"   all descriptors: {descs}"
        )
    top_block = "\n".join(block_lines) if block_lines else "(empty)"

    ps: PromptStore = app.state.prompt_store
    system_msg, user_msg, temperature = ps.render(
        "diagnose_failure",
        {
            "query": query,
            "expected_id": expected.id,
            "expected_name": expected.name,
            "expected_content": (expected.content or "")[:600],
            "expected_descriptors": str(expected.descriptors),
            "top_n": str(top_n),
            "top_results_block": top_block,
            "expected_rank": str(expected_rank) if expected_rank > 0 else "not in top-K",
        },
    )
    try:
        diagnosis = chat_json(system_msg, user_msg, temperature=temperature, expect="object",
                              prompt_id="diagnose_failure", caller="ai_diagnose_failure", pool_id=pool_id)
    except LLMError as e:
        raise HTTPException(502, str(e))

    # Validate / coerce. Drop any "remove_descriptors_from_intercepting"
    # entry whose resource_id isn't in the top_results we showed the LLM,
    # or whose descriptor text doesn't actually exist on that resource.
    seen_rids = {str(r.get("resource_id", "")) for r in top_results}
    patches = diagnosis.get("patches") or {}
    raw_removes = patches.get("remove_descriptors_from_intercepting") or []
    safe_removes = []
    for entry in raw_removes:
        if not isinstance(entry, dict):
            continue
        rid = str(entry.get("resource_id", ""))
        desc = str(entry.get("descriptor", ""))
        if not rid or not desc or rid not in seen_rids:
            continue
        rr = store.get_resource(rid)
        if rr is None or desc not in rr.descriptors:
            continue
        safe_removes.append({
            "resource_id": rid,
            "resource_name": rr.name,
            "descriptor": desc,
            "reason": str(entry.get("reason", "")),
        })

    add_descs = [str(x).strip() for x in (patches.get("add_descriptors_to_expected") or []) if str(x).strip()]
    # Drop additions already in the expected resource
    add_descs = [d for d in add_descs if d not in expected.descriptors]

    return {
        "verdict": str(diagnosis.get("verdict", "")),
        "summary": str(diagnosis.get("summary", "")),
        "root_cause": str(diagnosis.get("root_cause", "")),
        "confidence": float(diagnosis.get("confidence", 0.0) or 0.0),
        "patches": {
            "expected_resource_id": expected.id,
            "expected_resource_name": expected.name,
            "add_descriptors_to_expected": add_descs,
            "remove_descriptors_from_intercepting": safe_removes,
            "promote_test_query": bool(patches.get("promote_test_query", False)),
            "promote_test_query_text": query if patches.get("promote_test_query") else "",
        },
    }


@app.post("/api/ai/apply_patch")
def ai_apply_patch(body: dict, pool_id: str = Query(...)):
    """Apply a (subset of) a diagnosis patch returned by /api/ai/diagnose_failure.

    Each action is applied independently and individually audit-logged.
    Body shape:
      {
        "actions": [
          {"type": "add_descriptors", "resource_id": str, "descriptors": [str]},
          {"type": "remove_descriptor", "resource_id": str, "descriptor": str},
          {"type": "promote_test_query", "resource_id": str, "text": str}
        ]
      }
    """
    actions = (body or {}).get("actions") or []
    store = _store(pool_id)
    applied = []
    skipped = []
    for a in actions:
        if not isinstance(a, dict):
            continue
        atype = a.get("type")
        rid = str(a.get("resource_id", ""))
        r = store.get_resource(rid) if rid else None
        if r is None:
            skipped.append({"action": a, "reason": "resource not found"})
            continue
        try:
            if atype == "add_descriptors":
                phrases = [str(x).strip() for x in (a.get("descriptors") or []) if str(x).strip()]
                phrases = [p for p in phrases if p not in r.descriptors]
                if not phrases:
                    skipped.append({"action": a, "reason": "all already present"})
                    continue
                new_descs = list(r.descriptors) + phrases
                store.update_resource(rid, ResourceUpdate(descriptors=new_descs))
                _audit(pool_id=pool_id, action="ai_apply_patch", target_id=rid, target_name=r.name,
                       detail=f"AI patch: added {len(phrases)} descriptor(s)")
                applied.append({"action": a, "added": phrases})
            elif atype == "remove_descriptor":
                desc = str(a.get("descriptor", ""))
                if desc not in r.descriptors or len(r.descriptors) <= 1:
                    skipped.append({"action": a, "reason": "not present or last descriptor"})
                    continue
                new_descs = [d for d in r.descriptors if d != desc]
                store.update_resource(rid, ResourceUpdate(descriptors=new_descs))
                _audit(pool_id=pool_id, action="ai_apply_patch", target_id=rid, target_name=r.name,
                       detail=f"AI patch: removed descriptor {desc!r}")
                applied.append({"action": a})
            elif atype == "promote_test_query":
                text = str(a.get("text", "")).strip()
                if not text:
                    skipped.append({"action": a, "reason": "empty text"})
                    continue
                if text in r.descriptors:
                    skipped.append({"action": a, "reason": "already a descriptor"})
                    continue
                new_descs = list(r.descriptors) + [text]
                # Also remove from test_queries if present.
                new_tqs = [q for q in r.test_queries if q != text]
                store.update_resource(rid, ResourceUpdate(descriptors=new_descs, test_queries=new_tqs))
                _audit(pool_id=pool_id, action="ai_apply_patch", target_id=rid, target_name=r.name,
                       detail=f"AI patch: promoted test query {text!r} → descriptor")
                applied.append({"action": a})
            else:
                skipped.append({"action": a, "reason": f"unknown action type {atype!r}"})
        except Exception as e:
            skipped.append({"action": a, "reason": f"error: {e}"})
    return {"applied": applied, "skipped": skipped}


@app.post("/api/ai/optimize_recall")
async def ai_optimize_recall(body: dict, request: Request, pool_id: str = Query(...)):
    """L3 — Recall Optimizer Agent.

    Goal-driven autonomous loop:
      diagnose worst failures → apply patches → re-eval → repeat until goal/budget.

    Streams SSE events; each event line is `data: <json>\\n\\n`. The client
    can disconnect to cancel — the loop checks at iteration boundaries.

    Body shape:
      {
        "goal_recall": float | null,    # e.g. 0.9 for recall@N >= 90%
        "goal_mrr": float | null,
        "top_n": int = 5,
        "max_iterations": int = 5,
        "targets_per_iter": int = 5,
        "allow_remove": bool = true,
        "allow_promote": bool = true,
        "dry_run": bool = false         # if true: diagnose+propose only, no applies, no re-eval
      }
    """
    import json as json_mod
    from app.optimizer import run_optimizer

    body = body or {}
    store = _store(pool_id)
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    ps: PromptStore = app.state.prompt_store

    # Bind audit context (pool_id captured) so the optimizer doesn't have to know about it.
    def audit_fn(*, action: str, target_id: str = "", target_name: str = "", detail: str = ""):
        _audit(pool_id=pool_id, action=action, target_id=target_id, target_name=target_name, detail=detail)

    async def is_disconnected_async():
        return await request.is_disconnected()

    # The optimizer is a sync generator (it does blocking httpx LLM calls).
    # Run each .send()/next() inside the FastAPI streamer, calling
    # is_disconnected via run_in_executor would be overkill; we just check
    # before each iteration via a sync wrapper that polls the async state.
    cancel_state = {"cancelled": False}

    async def watcher():
        # Poll for client disconnect concurrently. As soon as it disconnects,
        # flip the flag — the optimizer checks it at iteration boundaries.
        try:
            while not cancel_state["cancelled"]:
                if await request.is_disconnected():
                    cancel_state["cancelled"] = True
                    return
                import asyncio as _asyncio
                await _asyncio.sleep(0.5)
        except Exception:
            cancel_state["cancelled"] = True

    def sync_is_disconnected() -> bool:
        return cancel_state["cancelled"]

    async def stream():
        import asyncio
        watch_task = asyncio.create_task(watcher())
        try:
            gen = run_optimizer(
                store=store,
                prompt_store=ps,
                global_backend=_pm()._global_backend,
                pool_id=pool_id,
                audit_fn=audit_fn,
                is_disconnected=sync_is_disconnected,
                goal_recall=body.get("goal_recall"),
                goal_mrr=body.get("goal_mrr"),
                top_n=int(body.get("top_n", 5)),
                max_iterations=int(body.get("max_iterations", 5)),
                targets_per_iter=int(body.get("targets_per_iter", 5)),
                allow_remove=bool(body.get("allow_remove", True)),
                allow_promote=bool(body.get("allow_promote", True)),
                dry_run=bool(body.get("dry_run", False)),
                requested_by=_actor(),
            )
            # Drive the sync generator from the event loop, releasing control
            # between events so the watcher can detect disconnects.
            loop = asyncio.get_event_loop()
            while True:
                try:
                    event = await loop.run_in_executor(None, lambda: next(gen, None))
                except Exception as e:
                    yield f"data: {json_mod.dumps({'type': 'error', 'error': str(e)})}\n\n"
                    break
                if event is None:
                    break
                yield f"data: {json_mod.dumps(event)}\n\n"
                if event.get("type") == "run_finished":
                    break
        finally:
            cancel_state["cancelled"] = True
            try:
                await watch_task
            except Exception:
                pass

    return StreamingResponse(stream(), media_type="text/event-stream")



# ===== Patch Tray =====

@app.get("/api/patch_tray")
def list_patches(pool_id: str = Query(...), status: str | None = Query(None)):
    """List proposed-but-unapplied patches for a pool. Newest first.

    `status` filter: pending | approved | rejected | stale (default: all).
    """
    backend = _pm()._global_backend
    rows = backend.load_patches(pool_id, status=status)
    runs: dict[str, dict] = {}
    for r in rows:
        run_id = r.get("run_id", "unknown")
        runs.setdefault(run_id, {"run_id": run_id, "patches": [], "created_at": r.get("created_at"),
                                 "pending": 0, "approved": 0, "rejected": 0, "stale": 0})
        runs[run_id]["patches"].append(r)
        st = r.get("status", "pending")
        runs[run_id][st] = runs[run_id].get(st, 0) + 1
        if r.get("created_at") and (not runs[run_id]["created_at"] or r["created_at"] > runs[run_id]["created_at"]):
            runs[run_id]["created_at"] = r["created_at"]
    sorted_runs = sorted(runs.values(), key=lambda r: r["created_at"] or "", reverse=True)
    return {"runs": sorted_runs, "total": len(rows)}


@app.post("/api/patch_tray/approve")
def approve_patches(body: dict, pool_id: str = Query(...)):
    """Approve a list of patch ids — re-validate against current store, then apply."""
    patch_ids = (body or {}).get("patch_ids") or []
    if not isinstance(patch_ids, list) or not patch_ids:
        raise HTTPException(400, "`patch_ids` must be a non-empty list")
    backend = _pm()._global_backend
    store = _store(pool_id)
    all_patches = {p["id"]: p for p in backend.load_patches(pool_id) if p.get("id") in set(patch_ids)}
    applied, skipped = [], []
    for pid in patch_ids:
        rec = all_patches.get(pid)
        if rec is None:
            skipped.append({"patch_id": pid, "reason": "not found"})
            continue
        if rec.get("status") != "pending":
            skipped.append({"patch_id": pid, "reason": f"status={rec.get('status')}"})
            continue
        action = rec.get("action") or {}
        ok, msg = _apply_action_to_store(store, action, pool_id=pool_id,
                                          audit_action="ai_optimize_patch_approved",
                                          audit_extra=f"(run {rec.get('run_id', '')[:8]})")
        new_status = "approved" if ok else "stale"
        backend.update_patch_status(pool_id, pid, new_status, note=msg, actor=_actor())
        if ok:
            applied.append({"patch_id": pid, "detail": msg})
        else:
            skipped.append({"patch_id": pid, "reason": msg, "marked_stale": True})

    if applied:
        _audit(pool_id=pool_id, action="ai_optimize_human_approved",
               detail=f"Human approved {len(applied)} patch(es) (skipped {len(skipped)})")
        # Optional auto-eval: if the user opted in for this pool, kick
        # off a background eval + audit the diff vs the previous run.
        # Prevents the "approved a stack of patches, forgot to retest"
        # failure mode. Synchronous would be wrong — eval can take
        # 10-60s and we don't want to block the approve response.
        try:
            from app.autopilot import get_or_default_config
            cfg = get_or_default_config(_pm()._global_backend, pool_id)
            if (cfg.get("notifications") or {}).get("auto_eval_after_approval"):
                _schedule_post_approval_eval(pool_id, len(applied), _actor())
        except Exception:
            logging.getLogger("oxysourcing").exception("auto-eval scheduling failed")
    return {"applied": applied, "skipped": skipped}


def _schedule_post_approval_eval(pool_id: str, applied_count: int, actor: str):
    """Run an async eval after a successful patch approval batch.

    Audits the resulting diff vs the previous snapshot so reviewers can
    see "you approved 5 patches → recall went 87% → 89%" or "→ 84%
    (regression)" without having to remember to re-run eval.
    """
    import threading
    # Snapshot the autopilot config BEFORE the thread starts so the closure
    # binds a definite value (rather than relying on Python's late-binding
    # which would silently dispatch with cfg={} if the thread observed the
    # variable mid-assignment in a future refactor).
    cfg: dict = {}
    try:
        from app.autopilot import get_or_default_config
        cfg = get_or_default_config(_pm()._global_backend, pool_id) or {}
    except Exception:
        cfg = {}

    def _run(cfg=cfg):
        try:
            from app.models import EvalRequest
            from datetime import datetime, timezone
            backend = _pm()._global_backend
            test_meta = backend.load_test_metadata(pool_id)
            weights: dict[str, int] = {}
            negatives: list[dict] = []
            for m in test_meta:
                q = (m.get("query") or "").strip()
                if not q:
                    continue
                w = int(m.get("weight") or 1)
                if m.get("is_negative"):
                    negatives.append({"query": q, "weight": w})
                else:
                    weights[q] = w
            store = _store(pool_id)
            result = store.run_evaluation(top_n=5, weights=weights,
                                            negative_queries=negatives,
                                            fp_threshold=0.65)
            # Save the run so the regression check picks it up.
            history_before = backend.load_eval_history(pool_id, 5) or []
            entry_id = str(uuid.uuid4())[:8]
            entry = {
                "id": entry_id,
                "pool_id": pool_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "note": f"Auto-eval after {applied_count} approved patch(es) by @{actor}" if actor else f"Auto-eval after {applied_count} approved patch(es)",
                "top_n": result.top_n,
                "total_queries": result.total_queries,
                "recall_at_n": result.recall_at_n,
                "mrr_at_n": result.mrr_at_n,
                "passed_count": len(result.passed_cases),
                "failed_count": len(result.failed_cases),
                "failed_cases": [c.model_dump() for c in result.failed_cases],
                "passed_cases": [c.model_dump() for c in result.passed_cases],
                "weighted_recall_at_n": result.weighted_recall_at_n,
                "weighted_mrr_at_n": result.weighted_mrr_at_n,
                "total_weighted": result.total_weighted,
                "negative_count": len(result.negative_cases),
                "fp_threshold": result.fp_threshold,
                "fp_rate": result.fp_rate,
                "weighted_fp_rate": result.weighted_fp_rate,
                "negative_cases": [c.model_dump() for c in result.negative_cases],
                "auto_eval": True,
            }
            try:
                backend.save_eval_result(pool_id, entry)
            except Exception:
                pass
            # Compare to the previous run for the audit-log diff.
            prev = history_before[-1] if history_before else None
            # `or` falls through on 0.0 (a legitimate value) — pick the
            # primary metric explicitly when it's present.
            prev_d = prev or {}
            _prev_w = prev_d.get("weighted_recall_at_n")
            old_recall = _prev_w if isinstance(_prev_w, (int, float)) else prev_d.get("recall_at_n")
            new_recall = result.weighted_recall_at_n
            delta = ""
            if old_recall is not None and new_recall is not None:
                delta = f" Δrecall={old_recall:.3f} → {new_recall:.3f}"
            new_recall_s = f"{new_recall:.3f}" if new_recall is not None else "n/a"
            # Pass `actor` explicitly — ContextVars don't propagate into
            # threading.Thread, so the request-scoped helper would otherwise
            # write an empty actor field for every auto-eval audit entry.
            _audit(pool_id=pool_id, action="auto_eval_after_approval", target_id=entry_id,
                   detail=f"Auto-eval after {applied_count} approved patch(es); "
                          f"recall@{result.top_n}={new_recall_s}{delta}",
                   actor=actor)
            # Webhook fan-out so chat receivers see the result.
            try:
                from app.notifications import dispatch_event
                webhooks = ((cfg.get("notifications") or {}).get("webhooks") or [])
                if webhooks:
                    dispatch_event(
                        event_kind="auto_eval_completed",
                        payload={
                            "pool_id": pool_id,
                            "applied_count": applied_count,
                            "recall_at_n": new_recall,
                            "delta_recall": (new_recall - old_recall) if (old_recall is not None and new_recall is not None) else None,
                            "actor": actor,
                            "eval_id": entry_id,
                        },
                        webhooks=webhooks,
                        pool_name=(_pm().get_pool(pool_id) or {}).name if _pm().get_pool(pool_id) else "",
                    )
            except Exception:
                pass
        except Exception:
            logging.getLogger("oxysourcing").exception("post-approval auto-eval failed")
    threading.Thread(target=_run, daemon=True, name=f"auto-eval-{pool_id[:8]}").start()


@app.post("/api/patch_tray/reject")
def reject_patches(body: dict, pool_id: str = Query(...)):
    """Mark patches as rejected without applying."""
    patch_ids = (body or {}).get("patch_ids") or []
    note = (body or {}).get("note", "")
    if not isinstance(patch_ids, list) or not patch_ids:
        raise HTTPException(400, "`patch_ids` must be a non-empty list")
    backend = _pm()._global_backend
    rejected = 0
    for pid in patch_ids:
        if backend.update_patch_status(pool_id, pid, "rejected", note=note, actor=_actor()):
            rejected += 1
    if rejected:
        _audit(pool_id=pool_id, action="ai_optimize_human_rejected",
               detail=f"Human rejected {rejected} patch(es)")
    return {"rejected": rejected}


@app.delete("/api/patch_tray")
def delete_patches(pool_id: str = Query(...), run_id: str | None = Query(None)):
    """Permanently remove tray entries. With `run_id`, removes only that run's patches."""
    backend = _pm()._global_backend
    deleted = backend.delete_patches(pool_id, run_id=run_id)
    return {"deleted": deleted}


def _apply_action_to_store(store, action: dict, *, pool_id: str,
                            audit_action: str, audit_extra: str = "") -> tuple[bool, str]:
    """Apply one action dict to the live store. Mirrors /api/ai/apply_patch."""
    if not isinstance(action, dict):
        return False, "invalid action"
    atype = action.get("type")
    rid = str(action.get("resource_id", ""))
    r = store.get_resource(rid) if rid else None
    if r is None:
        return False, "resource not found"
    try:
        if atype == "add_descriptors":
            phrases = [str(x).strip() for x in (action.get("descriptors") or []) if str(x).strip()]
            phrases = [p for p in phrases if p not in r.descriptors]
            if not phrases:
                return False, "all already present"
            new_descs = list(r.descriptors) + phrases
            store.update_resource(rid, ResourceUpdate(descriptors=new_descs))
            _audit(pool_id=pool_id, action=audit_action, target_id=rid, target_name=r.name,
                   detail=f"Added {len(phrases)} descriptor(s) {audit_extra}".strip())
            return True, f"+{len(phrases)} desc"
        if atype == "remove_descriptor":
            desc = str(action.get("descriptor", ""))
            if desc not in r.descriptors or len(r.descriptors) <= 1:
                return False, "not present or last descriptor"
            new_descs = [d for d in r.descriptors if d != desc]
            store.update_resource(rid, ResourceUpdate(descriptors=new_descs))
            _audit(pool_id=pool_id, action=audit_action, target_id=rid, target_name=r.name,
                   detail=f"Removed descriptor {desc!r} {audit_extra}".strip())
            return True, "-1 desc"
        if atype == "promote_test_query":
            text = str(action.get("text", "")).strip()
            if not text:
                return False, "empty text"
            if text in r.descriptors:
                return False, "already a descriptor"
            new_descs = list(r.descriptors) + [text]
            new_tqs = [q for q in r.test_queries if q != text]
            store.update_resource(rid, ResourceUpdate(descriptors=new_descs, test_queries=new_tqs))
            _audit(pool_id=pool_id, action=audit_action, target_id=rid, target_name=r.name,
                   detail=f"Promoted test query {text!r} → descriptor {audit_extra}".strip())
            return True, "↑ promoted"
        return False, f"unknown action type {atype!r}"
    except Exception as e:
        return False, f"error: {e}"


# ===== Query Mining (M1) =====
# Surface high-value queries from production traffic and let humans
# convert them into test_queries on the matching resource. LLM-free in
# M1; M2+ will add LLM triage and clustering.

@app.post("/api/mine/run")
def mine_run(body: dict, pool_id: str = Query(...)):
    """Trigger a mining pass over recent recall_history.

    Body: {
      "window_days": int = 7,
      "limit": int = 5000,
      "redact_pii": bool = true,
      "cluster_threshold": float = 0.92,   # cosine; 0.85=loose, 0.95=strict
      "use_llm": bool = false              # M2: triage non-confident clusters via LLM
    }

    Synchronous. Returns triage breakdown + new-candidate count.
    """
    from app.mine import run_mining
    body = body or {}
    store = _store(pool_id)
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    summary = run_mining(
        store=store,
        global_backend=_pm()._global_backend,
        pool_id=pool_id,
        window_days=int(body.get("window_days", 7)),
        limit=int(body.get("limit", 5000)),
        redact_pii=bool(body.get("redact_pii", True)),
        cluster_threshold=float(body.get("cluster_threshold", 0.92)),
        use_llm=bool(body.get("use_llm", False)),
        prompt_store=app.state.prompt_store,
    )
    triage_str = " ".join(f"{k}={v}" for k, v in (summary.get("triage_counts") or {}).items())
    _audit(pool_id=pool_id, action="mine_run",
           target_id=summary["run_id"],
           detail=f"Mined {summary['raw_count']} raw → "
                  f"{summary['after_filter']} after filter → "
                  f"{summary['groups']} clusters → "
                  f"{summary['new_candidates']} new candidate(s)"
                  + (f" [LLM={summary.get('llm_calls', 0)} calls, new_intent={summary.get('new_intent_count', 0)}]" if summary.get('use_llm') else "")
                  + (f" · {triage_str}" if triage_str else ""))
    return summary


@app.get("/api/mine/candidates")
def mine_list(pool_id: str = Query(...), status: str | None = Query(None),
               limit: int = Query(500)):
    """List mining candidates, newest highest-frequency first.

    `status` filters: pending | applied | rejected | stale (default: all).
    """
    candidates = _pm()._global_backend.load_mine_candidates(pool_id, status=status, limit=limit)
    by_status = {"pending": 0, "applied": 0, "rejected": 0, "stale": 0}
    for c in candidates:
        st = c.get("status") or "pending"
        by_status[st] = by_status.get(st, 0) + 1
    return {"candidates": candidates, "counts": by_status}


@app.post("/api/mine/approve")
def mine_approve(body: dict, pool_id: str = Query(...)):
    """Apply a mining candidate to a chosen resource as a test_query.

    Body: {
      "candidate_id": str,
      "resource_id": str   # empty string = "no GT" → marks rejected/negative
    }
    """
    from app.mine import approve_candidate
    cid = (body or {}).get("candidate_id")
    rid = (body or {}).get("resource_id", "")
    if not cid:
        raise HTTPException(400, "`candidate_id` is required")

    def audit_fn(*, action, target_id="", target_name="", detail=""):
        _audit(pool_id=pool_id, action=action, target_id=target_id, target_name=target_name, detail=detail)

    ok, msg = approve_candidate(
        store=_store(pool_id),
        global_backend=_pm()._global_backend,
        audit_fn=audit_fn,
        pool_id=pool_id,
        candidate_id=cid,
        resource_id=rid,
    )
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True, "detail": msg}


@app.post("/api/mine/reject")
def mine_reject(body: dict, pool_id: str = Query(...)):
    """Reject a mining candidate without applying."""
    from app.mine import reject_candidate
    cid = (body or {}).get("candidate_id")
    note = (body or {}).get("note", "")
    if not cid:
        raise HTTPException(400, "`candidate_id` is required")

    def audit_fn(*, action, target_id="", target_name="", detail=""):
        _audit(pool_id=pool_id, action=action, target_id=target_id, target_name=target_name, detail=detail)

    ok = reject_candidate(
        global_backend=_pm()._global_backend,
        audit_fn=audit_fn,
        pool_id=pool_id,
        candidate_id=cid,
        note=note,
    )
    if not ok:
        raise HTTPException(400, "candidate not found or update failed")
    return {"ok": True}


@app.post("/api/mine/batch_approve")
def mine_batch_approve(body: dict, pool_id: str = Query(...)):
    """Approve many candidates in one shot.

    Body: { "candidate_ids": [str, ...], "use_suggested": bool }

    When `use_suggested` is true (default), each candidate routes to
    its `suggested_resource_id` (LLM label or historical top-1).
    Candidates whose suggestion is empty are skipped — they need an
    explicit choice.

    Returns counts of applied / skipped / failed.
    """
    from app.mine import approve_candidate
    body = body or {}
    cids = body.get("candidate_ids") or []
    use_suggested = bool(body.get("use_suggested", True))
    if not isinstance(cids, list) or not cids:
        raise HTTPException(400, "`candidate_ids` must be a non-empty list")

    backend = _pm()._global_backend
    store = _store(pool_id)
    all_pending = {c["id"]: c for c in backend.load_mine_candidates(pool_id, limit=10000)
                    if c.get("id") in set(cids)}

    def audit_fn(*, action, target_id="", target_name="", detail=""):
        _audit(pool_id=pool_id, action=action, target_id=target_id, target_name=target_name, detail=detail)

    applied, skipped = [], []
    for cid in cids:
        rec = all_pending.get(cid)
        if rec is None:
            skipped.append({"candidate_id": cid, "reason": "not found"})
            continue
        if rec.get("status") != "pending":
            skipped.append({"candidate_id": cid, "reason": f"status={rec.get('status')}"})
            continue
        if use_suggested:
            target = rec.get("suggested_resource_id") or ""
        else:
            # Caller must pass per-id targets; not implemented here. We'll
            # rely on use_suggested=true for the bulk path.
            target = ""
        if not target:
            skipped.append({"candidate_id": cid, "reason": "no suggested target"})
            continue
        ok, msg = approve_candidate(
            store=store,
            global_backend=backend,
            audit_fn=audit_fn,
            pool_id=pool_id,
            candidate_id=cid,
            resource_id=target,
        )
        if ok:
            applied.append({"candidate_id": cid, "resource_id": target, "detail": msg})
        else:
            skipped.append({"candidate_id": cid, "reason": msg})
    if applied:
        _audit(pool_id=pool_id, action="mine_batch_approved",
               detail=f"Bulk-approved {len(applied)} mined candidate(s) (skipped {len(skipped)})")
    return {"applied": applied, "skipped": skipped}


@app.delete("/api/mine/candidates")
def mine_delete(pool_id: str = Query(...),
                 run_id: str | None = Query(None),
                 candidate_id: str | None = Query(None)):
    """Permanently delete tray entries.

    With `run_id`: drop a whole mining run.
    With `candidate_id`: drop one record.
    With neither: drop everything (use with care).
    """
    deleted = _pm()._global_backend.delete_mine_candidates(
        pool_id, run_id=run_id, candidate_id=candidate_id,
    )
    return {"deleted": deleted}


@app.get("/api/mine/drift")
def mine_drift(pool_id: str = Query(...),
                window_days: int = Query(7),
                limit: int = Query(5000),
                cluster_threshold: float = Query(0.92),
                match_threshold: float = Query(0.88)):
    """M5: how well do current test_queries cover production traffic?

    Returns:
      - `coverage` / `weighted_coverage` — fraction of production
        clusters with a near-equivalent test query
      - `gap_clusters` — top-50 production clusters with no matching
        test query (frequency-ranked)
      - `dead_test_queries` — test queries that don't match any
        recent production traffic
    """
    from app.mine import detect_drift
    store = _store(pool_id)
    return detect_drift(
        store=store,
        global_backend=_pm()._global_backend,
        pool_id=pool_id,
        window_days=window_days,
        limit=limit,
        cluster_threshold=cluster_threshold,
        match_threshold=match_threshold,
    )


@app.get("/api/mine/test_metadata")
def mine_test_metadata(pool_id: str = Query(...)):
    """List per-query weights + negative GT entries."""
    rows = _pm()._global_backend.load_test_metadata(pool_id)
    pos = [r for r in rows if not r.get("is_negative")]
    neg = [r for r in rows if r.get("is_negative")]
    return {
        "positives": pos,
        "negatives": neg,
        "total_positive_weight": sum(int(r.get("weight") or 1) for r in pos),
        "total_negative_weight": sum(int(r.get("weight") or 1) for r in neg),
    }


@app.delete("/api/mine/test_metadata")
def mine_delete_test_metadata(pool_id: str = Query(...),
                                query: str | None = Query(None)):
    """Drop a weight/negative entry. With no `query`, drops all (USE CARE)."""
    deleted = _pm()._global_backend.delete_test_metadata(pool_id, query=query)
    return {"deleted": deleted}


# ===== Auto-pilot (L4) =====

@app.get("/api/pools/{pool_id}/autopilot")
def get_autopilot(pool_id: str):
    """Read the per-pool autopilot config (returns merged with defaults)."""
    from app.autopilot import get_or_default_config
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    return get_or_default_config(_pm()._global_backend, pool_id)


@app.put("/api/pools/{pool_id}/autopilot")
def put_autopilot(pool_id: str, body: dict):
    """Save the per-pool autopilot config.

    Body: full or partial config dict; missing keys keep their old values
    (or fall back to defaults). The scheduler picks up changes on its
    next tick — no service restart needed.
    """
    from app.autopilot import get_or_default_config
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    backend = _pm()._global_backend
    # Merge over the existing record so partial updates are easy.
    current = backend.load_autopilot_config(pool_id) or {}
    new_config = {**current, **(body or {})}
    backend.save_autopilot_config(pool_id, new_config)
    _audit(pool_id=pool_id, action="autopilot_config_changed",
           detail=f"enabled={new_config.get('enabled')}")
    return get_or_default_config(backend, pool_id)


@app.get("/api/pools/{pool_id}/autopilot/runs")
def get_autopilot_runs(pool_id: str, limit: int = Query(50)):
    return {"runs": _pm()._global_backend.load_autopilot_runs(pool_id, limit=limit)}


@app.get("/api/pools/{pool_id}/autopilot/kpi_history")
def get_autopilot_kpi_history(pool_id: str, since_hours: int = Query(168), limit: int = Query(500)):
    """KPI time-series for charting on the autopilot panel."""
    from datetime import datetime, timezone, timedelta
    since_ts = (datetime.now(timezone.utc) - timedelta(hours=max(1, since_hours))).isoformat()
    return {"snapshots": _pm()._global_backend.load_kpi_snapshots(pool_id, since_ts=since_ts, limit=limit)}


@app.post("/api/pools/{pool_id}/autopilot/tick")
def autopilot_tick_now(pool_id: str):
    """Force a tick immediately. Honors all reflection / breach rules — i.e.
    won't run a pipeline if there's no breach or one ran recently. Useful
    for testing config changes without waiting for the scheduler.
    """
    from app.autopilot import tick
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    store = _store(pool_id)

    def audit_fn(*, action, target_id="", target_name="", detail=""):
        _audit(pool_id=pool_id, action=action,
               target_id=target_id, target_name=target_name, detail=detail)

    return tick(
        store=store,
        global_backend=_pm()._global_backend,
        prompt_store=app.state.prompt_store,
        audit_fn=audit_fn,
        pool_id=pool_id,
    )


@app.post("/api/pools/{pool_id}/autopilot/run_pipeline")
def autopilot_run_pipeline_now(pool_id: str, body: dict | None = None):
    """Force-run the pipeline NOW without waiting for a breach.

    Bypasses breach detection and the min_pipeline_gap reflection check —
    intended for "kick the tires" operations and one-off manual sweeps.
    Still honors descriptor immutability (mining → tray, optimizer dry-run).
    """
    from app.autopilot import run_pipeline, get_or_default_config
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    store = _store(pool_id)
    backend = _pm()._global_backend
    config = get_or_default_config(backend, pool_id)

    def audit_fn(*, action, target_id="", target_name="", detail=""):
        _audit(pool_id=pool_id, action=action,
               target_id=target_id, target_name=target_name, detail=detail)

    return run_pipeline(
        store=store,
        global_backend=backend,
        prompt_store=app.state.prompt_store,
        audit_fn=audit_fn,
        pool_id=pool_id,
        config=config,
        trigger="manual",
        trigger_detail=body or {},
    )


@app.post("/api/pools/{pool_id}/autopilot/test_webhook")
def autopilot_test_webhook(pool_id: str, body: dict):
    """Send a synthetic 'test' event to ONE webhook so the user can
    verify their URL is correct before relying on it for breach alerts.

    Body: { "name": str, "url": str, "format": "slack"|"lark"|"dingtalk"|"generic" }

    Returns the dispatch result (including the receiving server's status
    code) so the frontend can show success/failure inline.
    """
    from app.notifications import dispatch_event
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    name = (body or {}).get("name") or "(test)"
    url = (body or {}).get("url") or ""
    fmt = (body or {}).get("format") or "generic"
    if not url:
        raise HTTPException(400, "`url` is required")
    results = dispatch_event(
        event_kind="test",
        payload={"pool_id": pool_id, "format": fmt},
        webhooks=[{"name": name, "url": url, "format": fmt, "events": ["test"]}],
        pool_name=pool.name,
    )
    _audit(pool_id=pool_id, action="autopilot_webhook_test",
           target_name=name,
           detail=f"format={fmt}; ok={'yes' if results and results[0].get('ok') else 'no'}")
    return {"results": results}


@app.get("/api/pools/{pool_id}/autopilot/brief")
def get_autopilot_brief(pool_id: str, since_hours: int = Query(24)):
    """Single-screen summary for the user — what did the daemon do since last login."""
    from app.autopilot import build_brief
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    return build_brief(global_backend=_pm()._global_backend, pool_id=pool_id, since_hours=since_hours)


@app.get("/api/pools/{pool_id}/autopilot/status")
def get_autopilot_status(pool_id: str):
    """Lightweight per-pool status for the Pools page card.

    Cheap version of /brief — meant to be called once per visible pool
    on page load. Returns just the bits a status pill needs:
      - enabled: bool
      - last_tick_ts: ISO of latest run (any kind), or None
      - last_run_status: "succeeded" | "failed" | "circuit_broken" | "noop"
      - active_breach_count: int — KPIs currently breaching
      - active_breach_summary: short human string ("recall 0.78 < 0.85")
        or empty if none
      - in_circuit_cooldown: bool
      - pending_patches: int — patch tray waiting on a human
    """
    from app.autopilot import (
        get_or_default_config, check_breaches, _is_in_circuit_cooldown,
    )
    pool = _pm().get_pool(pool_id)
    if pool is None:
        raise HTTPException(404, "Pool not found")
    backend = _pm()._global_backend
    config = get_or_default_config(backend, pool_id)
    enabled = bool(config.get("enabled"))

    runs = backend.load_autopilot_runs(pool_id, limit=10)
    last_run = runs[0] if runs else None
    last_tick_ts = (last_run or {}).get("started_at") or (last_run or {}).get("ended_at")
    last_run_status = (last_run or {}).get("status")

    in_cooldown = False
    try:
        in_cooldown = bool(_is_in_circuit_cooldown(runs, int(config.get("circuit_cooldown_min", 720))))
    except Exception:
        in_cooldown = False

    snapshots = backend.load_kpi_snapshots(pool_id, limit=200)
    active = check_breaches(config, snapshots) if enabled else []
    summary = ""
    if active:
        # Pick the most-recent breach's first rule as a one-line headline.
        rule = (active[0] or {}).get("rule") or ""
        # `latest` is the field name written by autopilot.check_breaches.
        # (Historic key was incorrectly `observed`.)
        observed = (active[0] or {}).get("latest")
        threshold = (active[0] or {}).get("threshold")
        if rule and observed is not None and threshold is not None:
            short_rule = rule.replace("weighted_", "").replace("_at_n", "@N")
            summary = f"{short_rule} {observed:.2f} vs {threshold:.2f}"

    pending_patches = 0
    try:
        pending_patches = len(backend.load_patches(pool_id, status="pending"))
    except Exception:
        pass

    return {
        "pool_id": pool_id,
        "enabled": enabled,
        "last_tick_ts": last_tick_ts,
        "last_run_status": last_run_status,
        "active_breach_count": len(active),
        "active_breach_summary": summary,
        "in_circuit_cooldown": in_cooldown,
        "pending_patches": pending_patches,
    }


@app.get("/api/patch_tray/global_summary")
def patch_tray_global_summary():
    """Cross-pool pending-patch summary for the Approvals page + nav badge.

    Returns:
      {
        "total_pending": int,   # all pools combined
        "by_pool": [
          { "pool_id", "pool_name", "pending": int, "oldest_pending_ts": iso }
        ],
      }

    Sorted by oldest pending first so the Approvals page can default-sort
    "needs attention longest" to the top.
    """
    pm = _pm()
    backend = pm._global_backend
    out = []
    total = 0
    for pool in pm.list_pools():
        try:
            patches = backend.load_patches(pool.id, status="pending") or []
        except Exception:
            patches = []
        if not patches:
            continue
        oldest = min((p.get("created_at") or "" for p in patches), default="")
        out.append({
            "pool_id": pool.id,
            "pool_name": pool.name,
            "pending": len(patches),
            "oldest_pending_ts": oldest,
        })
        total += len(patches)
    out.sort(key=lambda r: r.get("oldest_pending_ts") or "")
    return {"total_pending": total, "by_pool": out}


@app.post("/api/generate_candidates")
def generate_candidates(data: GenerateCandidatesRequest):
    from app.llm_client import chat_json, LLMError
    ps: PromptStore = app.state.prompt_store

    existing = data.existing_descriptors + data.existing_test_queries
    existing_str = "\n".join(f"- {e}" for e in existing) if existing else "(none)"

    variables = {
        "content": data.content,
        "notes": data.notes or "",
        "existing": existing_str,
        "count": str(data.count),
    }

    system_msg, user_msg, temperature = ps.render("generate_candidates", variables)

    try:
        candidates = chat_json(system_msg, user_msg, temperature=temperature, expect="array",
                                prompt_id="generate_candidates", caller="generate_candidates")
        return {"candidates": [str(c) for c in candidates]}
    except LLMError as e:
        raise HTTPException(500, f"LLM generation failed: {e}")
    except Exception as e:
        raise HTTPException(500, f"LLM generation failed: {e}")


@app.post("/api/batch_generate_candidates")
def batch_generate_candidates(body: dict, pool_id: str = Query(...)):
    from app.llm_client import chat_json, LLMError
    ps: PromptStore = app.state.prompt_store
    store = _store(pool_id)

    resource_ids = body.get("resource_ids", [])
    count = body.get("count", 10)
    if not resource_ids:
        raise HTTPException(400, "No resource_ids provided")

    results = {}
    for rid in resource_ids:
        resource = store.get_resource(rid)
        if resource is None:
            results[rid] = {"error": "not found"}
            continue

        existing = resource.descriptors + resource.test_queries
        existing_str = "\n".join(f"- {e}" for e in existing) if existing else "(none)"
        variables = {
            "content": resource.content,
            "notes": resource.notes or "",
            "existing": existing_str,
            "count": str(count),
        }

        system_msg, user_msg, temperature = ps.render("generate_candidates", variables)
        try:
            candidates = chat_json(system_msg, user_msg, temperature=temperature, expect="array",
                                    prompt_id="generate_candidates", caller="batch_generate_candidates",
                                    pool_id=pool_id)
            candidates = [str(c) for c in candidates]
            # Save candidates to resource
            new_candidates = list(resource.candidates or []) + candidates
            store.update_resource(rid, ResourceUpdate(candidates=new_candidates))
            results[rid] = {"candidates": candidates, "total": len(new_candidates)}
        except LLMError as e:
            results[rid] = {"error": str(e)}
        except Exception as e:
            results[rid] = {"error": str(e)}

    return {"results": results}


# --- Prompts endpoints ---

def _ps() -> PromptStore:
    return app.state.prompt_store


@app.get("/api/prompts")
def list_prompts():
    return _ps().list_prompts()


@app.get("/api/prompts/{prompt_id}")
def get_prompt(prompt_id: str):
    p = _ps().get_prompt(prompt_id)
    if p is None:
        raise HTTPException(404, "Prompt not found")
    return p


@app.put("/api/prompts/{prompt_id}")
def update_prompt(prompt_id: str, body: dict):
    body = body or {}
    if "system_prompt" not in body or "user_prompt" not in body:
        raise HTTPException(400, "`system_prompt` and `user_prompt` are required")
    try:
        p = _ps().save_prompt(
            prompt_id,
            system_prompt=body["system_prompt"],
            user_prompt=body["user_prompt"],
            temperature=body.get("temperature", 0.8),
            note=body.get("note", ""),
        )
        return p
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.post("/api/prompts/{prompt_id}/rollback")
def rollback_prompt(prompt_id: str, body: dict):
    body = body or {}
    if "version" not in body:
        raise HTTPException(400, "`version` is required")
    try:
        p = _ps().rollback(prompt_id, body["version"])
        return p
    except ValueError as e:
        raise HTTPException(404, str(e))


# --- LLM usage / replay (Prompts page Token-usage dashboard) ---

@app.get("/api/llm/usage/summary")
def llm_usage_summary(days: int = Query(7, ge=1, le=90)):
    """Token / cost / call-count breakdown for the Prompts dashboard.

    Returns:
      {
        "by_prompt": { prompt_id: { calls, prompt_tokens, completion_tokens,
                                    total_tokens, cost_usd, avg_latency_ms } },
        "by_day":    [ { date, calls, prompt_tokens, completion_tokens,
                         total_tokens, cost_usd } ],
        "totals":    { calls, prompt_tokens, completion_tokens, total_tokens, cost_usd },
        "window_days": int,
        "since_ts": iso8601,
      }
    """
    from datetime import datetime, timezone, timedelta
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    summary = _pm()._global_backend.summarize_llm_usage(since_ts=since)
    summary["window_days"] = days
    summary["since_ts"] = since
    return summary


@app.get("/api/llm/usage/calls")
def llm_usage_calls(prompt_id: str | None = Query(None),
                     limit: int = Query(50, ge=1, le=500),
                     days: int = Query(30, ge=1, le=365)):
    """Recent call rows for the dashboard's drill-down + the replay sampler."""
    from datetime import datetime, timezone, timedelta
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = _pm()._global_backend.load_llm_calls(prompt_id=prompt_id, since_ts=since, limit=limit)
    # Strip large input/output snapshots — the dashboard only needs metadata.
    out = []
    for r in rows:
        out.append({
            "ts": r.get("ts"),
            "model": r.get("model"),
            "prompt_id": r.get("prompt_id"),
            "caller": r.get("caller"),
            "pool_id": r.get("pool_id"),
            "temperature": r.get("temperature"),
            "prompt_tokens": r.get("prompt_tokens"),
            "completion_tokens": r.get("completion_tokens"),
            "total_tokens": r.get("total_tokens"),
            "cost_usd": r.get("cost_usd"),
            "latency_ms": r.get("latency_ms"),
            "ok": r.get("ok"),
            "error": r.get("error"),
        })
    return {"calls": out}


@app.post("/api/prompts/{prompt_id}/replay")
def replay_prompt(prompt_id: str, body: dict):
    """Re-run the last N persisted calls of `prompt_id` against a candidate
    prompt template (typically a draft the user is considering before saving).

    Body:
      {
        "system_prompt": str,         # required — the candidate template
        "user_prompt":   str,         # required — the candidate template
        "temperature":   float,       # optional, defaults to current
        "sample_size":   int,         # optional (default 5, max 20),
        "since_days":    int,         # optional (default 30)
      }

    The candidate templates are still placeholder-bearing (e.g. {{content}});
    we re-render them with the same variable substitutions used historically.
    For each replayed sample we return the OLD (live, persisted) output and
    the NEW (just-generated) output side-by-side for human comparison.

    The replay calls themselves are tagged caller="replay" in telemetry so
    the cost shows up but doesn't pollute the regular dashboard segment for
    that prompt — the dashboard already filters those out on the front end
    when needed.
    """
    from app.llm_client import chat, chat_json, LLMError
    from datetime import datetime, timezone, timedelta
    p = _ps().get_prompt(prompt_id)
    if p is None:
        raise HTTPException(404, f"Prompt '{prompt_id}' not found")
    new_sys = body.get("system_prompt", p["system_prompt"])
    new_usr = body.get("user_prompt", p["user_prompt"])
    new_temp = float(body.get("temperature", p["temperature"]))
    sample_size = max(1, min(int(body.get("sample_size", 5)), 20))
    since_days = max(1, min(int(body.get("since_days", 30)), 365))
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)).isoformat()

    # Load the most recent N OK calls for this prompt. We want full
    # input snapshots (system_prompt / user_prompt / output) — those were
    # persisted with record_io=True at call time.
    all_rows = _pm()._global_backend.load_llm_calls(
        prompt_id=prompt_id, since_ts=since, limit=max(100, sample_size * 5)
    )
    rows = [r for r in all_rows if r.get("ok") and r.get("user_prompt")][:sample_size]
    if not rows:
        return {"prompt_id": prompt_id, "samples": [], "message": "no_history"}

    # We don't know the original variable bindings — only the rendered
    # output. So replay = "send the EXACT same rendered prompt that the
    # old call sent, but with the candidate system + temperature." For
    # the user prompt we replace the OLD template with the NEW template
    # only when we can detect the structural equality is invariant; in
    # practice the cleanest thing is to send the same rendered user msg
    # against the NEW system prompt + new temperature, which is
    # exactly what most prompt-engineering experiments want.
    samples = []
    for r in rows:
        try:
            # If the user prompt template changed, we re-render the user
            # prompt by treating the persisted user_prompt as the rendered
            # output of the OLD template — re-deriving the variables would
            # require parsing the old template's placeholders, which is
            # error-prone. The pragmatic compromise: re-send the same
            # rendered user prompt with the NEW system + temperature. The
            # response should reveal whether the system-side change moves
            # the output meaningfully.
            new_output = chat(
                new_sys,
                r["user_prompt"],
                temperature=new_temp,
                timeout=60,
                prompt_id=prompt_id,
                caller="replay",
                record_io=False,  # don't bloat telemetry with replay snapshots
            )
        except LLMError as e:
            new_output = f"[replay error: {e}]"
        except Exception as e:
            new_output = f"[replay error: {e}]"
        samples.append({
            "ts": r.get("ts"),
            "user_prompt": r.get("user_prompt"),
            "old_system_prompt": r.get("system_prompt"),
            "old_output": r.get("output"),
            "old_temperature": r.get("temperature"),
            "new_output": new_output,
            "new_system_prompt": new_sys,
            "new_temperature": new_temp,
            "old_total_tokens": r.get("total_tokens"),
            "old_latency_ms": r.get("latency_ms"),
        })
    return {
        "prompt_id": prompt_id,
        "sample_size": len(samples),
        "samples": samples,
    }


# --- Pool diff & promote (multi-environment publish workflow) ---

def _diff_resource_field(a, b) -> dict | None:
    """Return None if equal, else a diff dict appropriate to the value's shape."""
    if a == b:
        return None
    # Lists of strings (descriptors / candidates / test_queries / tags) get
    # set-style added/removed reporting since order doesn't carry meaning.
    if isinstance(a, list) and isinstance(b, list) and all(isinstance(x, str) for x in a + b):
        sa, sb = set(a), set(b)
        return {
            "kind": "set",
            "a": a,
            "b": b,
            "added_in_b": sorted(sb - sa),
            "removed_in_b": sorted(sa - sb),
        }
    # Anything else (string content/notes, dict custom) is reported as a
    # full swap; the frontend can render before/after side-by-side.
    return {"kind": "value", "a": a, "b": b}


_DIFF_FIELDS = ["name", "content", "notes", "tags", "descriptors", "candidates", "test_queries", "custom"]


@app.get("/api/pools/diff")
def pools_diff(a: str = Query(..., description="Pool ID treated as the LEFT side"),
                b: str = Query(..., description="Pool ID treated as the RIGHT side")):
    """Compare two pools resource-by-resource.

    Returns:
      {
        "pool_a": {id, name},
        "pool_b": {id, name},
        "only_in_a": [ {id, name} ],
        "only_in_b": [ {id, name} ],
        "changed":   [ {id, name_a, name_b, fields: { fieldname: <diff> }} ],
        "unchanged_count": int,
      }

    Resource matching is by id. The intended workflow is `staging → prod`
    where you've kept ids stable (e.g. via Resource Drafter producing
    snake_case names that survive promotion). If the staging pool has
    auto-generated UUIDs you'd see everything as "only_in_b" — match by
    name fallback is intentionally left out so the diff stays explicit.
    """
    pm = _pm()
    pool_a = pm.get_pool(a)
    pool_b = pm.get_pool(b)
    if pool_a is None or pool_b is None:
        raise HTTPException(404, "One or both pools not found")
    store_a = _store(a)
    store_b = _store(b)
    res_a = store_a.resources
    res_b = store_b.resources
    ids_a = set(res_a.keys())
    ids_b = set(res_b.keys())

    only_in_a = sorted(
        [{"id": rid, "name": res_a[rid].name} for rid in ids_a - ids_b],
        key=lambda x: x["name"].lower(),
    )
    only_in_b = sorted(
        [{"id": rid, "name": res_b[rid].name} for rid in ids_b - ids_a],
        key=lambda x: x["name"].lower(),
    )

    changed = []
    unchanged = 0
    for rid in sorted(ids_a & ids_b):
        ra, rb = res_a[rid], res_b[rid]
        fields: dict[str, dict] = {}
        for f in _DIFF_FIELDS:
            d = _diff_resource_field(getattr(ra, f, None), getattr(rb, f, None))
            if d is not None:
                fields[f] = d
        if fields:
            changed.append({
                "id": rid,
                "name_a": ra.name,
                "name_b": rb.name,
                "fields": fields,
            })
        else:
            unchanged += 1

    return {
        "pool_a": {"id": pool_a.id, "name": pool_a.name},
        "pool_b": {"id": pool_b.id, "name": pool_b.name},
        "only_in_a": only_in_a,
        "only_in_b": only_in_b,
        "changed": changed,
        "unchanged_count": unchanged,
    }


@app.post("/api/pools/promote")
def pools_promote(body: dict):
    """Apply selected items from pool A onto pool B.

    Body:
      {
        "from_pool_id": str,
        "to_pool_id":   str,
        "items": [
          {"resource_id": str, "action": "create" | "update" | "delete"}
        ]
      }

    Each item is processed independently:
      - "create": copy the resource (+ id, name, content, ...) into pool B.
      - "update": overwrite the matching resource in pool B with pool A's fields.
      - "delete": remove the resource from pool B.

    Custom-fields schemas of the two pools may differ — values for keys
    that don't exist in B's schema are dropped. Custom-field type checks
    happen inside the store on add/update, same as a normal POST.

    Audit log gets one row per item with action="promote_*".
    """
    from_id = (body or {}).get("from_pool_id")
    to_id = (body or {}).get("to_pool_id")
    items = (body or {}).get("items") or []
    if not from_id or not to_id:
        raise HTTPException(400, "`from_pool_id` and `to_pool_id` are required")
    if from_id == to_id:
        raise HTTPException(400, "from_pool_id and to_pool_id must differ")
    if not isinstance(items, list) or not items:
        raise HTTPException(400, "`items` must be a non-empty list")
    pm = _pm()
    pool_from = pm.get_pool(from_id)
    pool_to = pm.get_pool(to_id)
    if pool_from is None or pool_to is None:
        raise HTTPException(404, "One or both pools not found")
    store_from = _store(from_id)
    store_to = _store(to_id)

    # Map of which custom-field keys pool_to actually understands.
    to_schema_keys = {f.key for f in (pool_to.custom_fields or [])}

    def _stripped_custom(custom: dict | None) -> dict:
        if not custom:
            return {}
        return {k: v for k, v in custom.items() if k in to_schema_keys}

    applied, skipped = [], []
    for it in items:
        rid = (it or {}).get("resource_id")
        action = (it or {}).get("action")
        if not rid or action not in ("create", "update", "delete"):
            skipped.append({"resource_id": rid, "reason": "invalid item"})
            continue
        try:
            if action == "delete":
                ok = store_to.delete_resource(rid)
                if ok:
                    applied.append({"resource_id": rid, "action": "delete"})
                    _audit(pool_id=to_id, action="promote_delete",
                           target_id=rid, target_name="",
                           detail=f"Promoted delete from pool {pool_from.name}")
                else:
                    skipped.append({"resource_id": rid, "reason": "not found in target"})
                continue
            src = store_from.get_resource(rid)
            if src is None:
                skipped.append({"resource_id": rid, "reason": "not found in source"})
                continue
            if action == "create":
                if store_to.get_resource(rid) is not None:
                    skipped.append({"resource_id": rid, "reason": "already exists in target"})
                    continue
                created = store_to.add_resource(ResourceCreate(
                    id=src.id, name=src.name, content=src.content, notes=src.notes,
                    tags=list(src.tags or []),
                    descriptors=list(src.descriptors or []),
                    candidates=list(src.candidates or []),
                    test_queries=list(src.test_queries or []),
                    custom=_stripped_custom(src.custom),
                ))
                applied.append({"resource_id": created.id, "action": "create",
                                 "name": created.name})
                _audit(pool_id=to_id, action="promote_create",
                       target_id=created.id, target_name=created.name,
                       detail=f"Promoted from pool {pool_from.name}")
            elif action == "update":
                if store_to.get_resource(rid) is None:
                    # Source-of-truth: caller chose update but the row
                    # doesn't exist in target — treat as create. Safer
                    # than rejecting because the diff page may have
                    # mislabelled the action.
                    created = store_to.add_resource(ResourceCreate(
                        id=src.id, name=src.name, content=src.content, notes=src.notes,
                        tags=list(src.tags or []),
                        descriptors=list(src.descriptors or []),
                        candidates=list(src.candidates or []),
                        test_queries=list(src.test_queries or []),
                        custom=_stripped_custom(src.custom),
                    ))
                    applied.append({"resource_id": created.id, "action": "create",
                                     "name": created.name})
                    _audit(pool_id=to_id, action="promote_create",
                           target_id=created.id, target_name=created.name,
                           detail=f"Promoted (auto-create) from pool {pool_from.name}")
                else:
                    updated = store_to.update_resource(rid, ResourceUpdate(
                        name=src.name, content=src.content, notes=src.notes,
                        tags=list(src.tags or []),
                        descriptors=list(src.descriptors or []),
                        candidates=list(src.candidates or []),
                        test_queries=list(src.test_queries or []),
                        custom=_stripped_custom(src.custom),
                    ))
                    if updated is None:
                        skipped.append({"resource_id": rid, "reason": "update failed"})
                        continue
                    applied.append({"resource_id": rid, "action": "update",
                                     "name": updated.name})
                    _audit(pool_id=to_id, action="promote_update",
                           target_id=rid, target_name=updated.name,
                           detail=f"Promoted from pool {pool_from.name}")
        except Exception as e:
            skipped.append({"resource_id": rid, "reason": str(e)})

    return {"applied": applied, "skipped": skipped}


app.mount("/", StaticFiles(directory="static", html=True), name="static")
