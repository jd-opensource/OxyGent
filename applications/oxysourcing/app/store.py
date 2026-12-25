# ResourceStore — core business engine for resource CRUD, vector recall, and evaluation.
# See README.md (Architecture) for state management and concurrency design.
from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np

from app.config import AppConfig
from app.data_backend import DataBackend, VectorMeta
from app.embedder import Embedder
from app.models import (
    EvalCaseResult,
    EvalResponse,
    NearestKeyResult,
    NegativeEvalCase,
    PaginatedResources,
    RecallResult,
    Resource,
    ResourceCreate,
    ResourceUpdate,
    VectorPoint,
    VisualizationResponse,
)
from app.vector_db import BaseVectorDB


# Shared thread pool for fire-and-forget ES writes (recall count persist).
# A small pool (2 workers) is enough — these writes are independent and
# low-priority; we don't want to saturate ES connections from a burst of
# concurrent recall requests.
_bg_persist_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="oxysourcing-persist")
_persist_logger = logging.getLogger("oxysourcing.store.persist")


class ResourceStore:
    def __init__(self, config: AppConfig, embedder: Embedder, vector_db: BaseVectorDB, data_backend: DataBackend):
        self.config = config
        self.embedder = embedder
        self.vector_db = vector_db
        self.data_backend = data_backend
        self.resources: dict[str, Resource] = {}
        self.vector_mapping: dict[int, VectorMeta] = {}
        self._resource_to_vectors: dict[str, list[int]] = {}
        self._next_vector_id: int = 0
        self._lock = threading.Lock()
        self._viz_cache: dict | None = None
        # Custom fields schema for this pool (set by PoolManager.get_store).
        self.custom_fields: list = []

    def load(self):
        self.resources = self.data_backend.load_resources()
        self.vector_mapping, self._next_vector_id = self.data_backend.load_vector_mapping()
        self._rebuild_reverse_index()
        self.vector_db.load()

    def _rebuild_reverse_index(self):
        self._resource_to_vectors = {}
        for vid, meta in self.vector_mapping.items():
            self._resource_to_vectors.setdefault(meta.resource_id, []).append(vid)

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _alloc_vector_ids(self, count: int) -> list[int]:
        ids = list(range(self._next_vector_id, self._next_vector_id + count))
        self._next_vector_id += count
        return ids

    def _persist(self):
        # ES is the only data backend now and supports incremental writes via
        # save_resource / save_vector_entries / delete_resource_data — there's
        # no whole-collection rewrite path anymore. Vearch's `save()` is a
        # no-op (engine persists itself), but we keep the call for interface
        # parity with future backends.
        self._viz_cache = None
        self.vector_db.save()

    def _persist_resource(self, resource_id: str):
        """Incremental persist for a single resource add/update."""
        self._viz_cache = None
        self.data_backend.save_resource(resource_id, self.resources[resource_id])
        vids = self._resource_to_vectors.get(resource_id, [])
        entries = {vid: self.vector_mapping[vid] for vid in vids if vid in self.vector_mapping}
        self.data_backend.save_vector_entries(entries, self._next_vector_id)
        self.vector_db.save()

    def _persist_delete(self, resource_id: str, vector_ids: list[int]):
        """Incremental persist for a resource deletion."""
        self._viz_cache = None
        self.data_backend.delete_resource_data(resource_id, vector_ids)
        self.vector_db.save()

    def _add_vectors(self, resource_id: str, texts: list[str], vec_type: str):
        if not texts:
            return
        vecs = self.embedder.encode(texts)
        ids = self._alloc_vector_ids(len(texts))
        # Build per-doc metadata. Includes the indexable fields the Vearch
        # space schema knows about (vec_type, resource_id, every custom field).
        # Vearch writes it as document properties so filters can be pushed
        # down at search time.
        base_meta = self._vector_metadata_for(resource_id, vec_type)
        metadata = [dict(base_meta) for _ in texts]
        for vid, text in zip(ids, texts):
            self.vector_mapping[vid] = VectorMeta(resource_id=resource_id, text=text, vec_type=vec_type)
            self._resource_to_vectors.setdefault(resource_id, []).append(vid)
        self.vector_db.add(vecs, np.array(ids, dtype="int64"), metadata)

    def _retype_vector(self, resource_id: str, old_vid: int, new_vec_type: str) -> int | None:
        """Change a vector's vec_type on BOTH sides (memory + Vearch).

        Vearch 3.3 doesn't support partial-doc update of indexed fields, so
        we remove the old doc and add a fresh one. Returns the new vid (None
        if the source vector is missing, which means the caller already lost
        track of it).
        """
        meta = self.vector_mapping.get(old_vid)
        if meta is None:
            return None
        text = meta.text
        # Drop the old Vearch doc and its mapping bookkeeping.
        self.vector_db.remove(np.array([old_vid], dtype="int64"))
        self.vector_mapping.pop(old_vid, None)
        if old_vid in self._resource_to_vectors.get(resource_id, []):
            self._resource_to_vectors[resource_id].remove(old_vid)
        # Re-encode and add fresh under the new vec_type.
        new_vec = self.embedder.encode([text])
        new_vid = self._alloc_vector_ids(1)[0]
        new_meta = self._vector_metadata_for(resource_id, new_vec_type)
        self.vector_mapping[new_vid] = VectorMeta(resource_id=resource_id, text=text, vec_type=new_vec_type)
        self._resource_to_vectors.setdefault(resource_id, []).append(new_vid)
        self.vector_db.add(new_vec, np.array([new_vid], dtype="int64"), [new_meta])
        return new_vid

    def _vector_metadata_for(self, resource_id: str, vec_type: str) -> dict:
        """Per-document fields that mirror the Vearch space schema."""
        meta = {"vec_type": vec_type, "resource_id": resource_id}
        resource = self.resources.get(resource_id)
        if resource is None or not self.custom_fields:
            return meta
        # Coerce each custom value into Vearch's wire form (string/float/
        # array depending on the schema declaration).
        from app.vector_db import VearchVectorDB
        custom = resource.custom or {}
        for f in self.custom_fields:
            v = custom.get(f.key)
            if v is None or v == "":
                continue
            wire = VearchVectorDB._coerce_for_vearch(f, v)
            if wire is None:
                continue
            meta[f.key] = wire
        return meta

    def _remove_vectors_for_resource(self, resource_id: str):
        vids = self._resource_to_vectors.get(resource_id, [])
        if not vids:
            return
        self.vector_db.remove(np.array(vids, dtype="int64"))
        for vid in vids:
            self.vector_mapping.pop(vid, None)
        self._resource_to_vectors.pop(resource_id, None)

    def _find_vid(self, resource_id: str, text: str, vec_type: str) -> int | None:
        for vid in self._resource_to_vectors.get(resource_id, []):
            meta = self.vector_mapping.get(vid)
            if meta and meta.text == text and meta.vec_type == vec_type:
                return vid
        return None

    @staticmethod
    def _dedup_texts(*lists: list[str]) -> tuple:
        """Dedup WITHIN each list, preserving order. Cross-list duplicates are allowed
        (the same item may appear in descriptors, candidates, and test_queries)."""
        results = []
        for lst in lists:
            seen = set()
            unique = []
            for text in lst:
                key = text.strip().lower()
                if key not in seen:
                    seen.add(key)
                    unique.append(text)
            results.append(unique)
        return tuple(results)

    def _coerce_custom(self, custom: dict | None) -> dict:
        """Validate `custom` against the pool's custom_fields schema and coerce types.

        Unknown keys are dropped. Required-but-missing keys raise ValueError.
        Type mismatches raise ValueError. Missing-but-not-required keys take the
        field's `default` (or are omitted if no default).
        """
        custom = custom or {}
        if not self.custom_fields:
            return {}  # pool has no schema -> ignore any custom payload
        out: dict = {}
        schema_keys = {f.key for f in self.custom_fields}
        for f in self.custom_fields:
            if f.key in custom:
                v = custom[f.key]
                if v is None or v == "":
                    if f.required:
                        raise ValueError(f"custom field '{f.key}' is required")
                    if f.default is not None:
                        out[f.key] = f.default
                    continue
                if f.type == "string":
                    out[f.key] = str(v)
                elif f.type == "number":
                    try:
                        out[f.key] = float(v) if not isinstance(v, bool) else float(int(v))
                    except (TypeError, ValueError):
                        raise ValueError(f"custom field '{f.key}' must be a number, got {v!r}")
                elif f.type == "bool":
                    if isinstance(v, bool):
                        out[f.key] = v
                    elif isinstance(v, (int, float)):
                        out[f.key] = bool(v)
                    elif isinstance(v, str):
                        s = v.strip().lower()
                        if s in ("true", "1", "yes", "y"):
                            out[f.key] = True
                        elif s in ("false", "0", "no", "n", ""):
                            out[f.key] = False
                        else:
                            raise ValueError(f"custom field '{f.key}' must be a bool")
                    else:
                        raise ValueError(f"custom field '{f.key}' must be a bool")
                elif f.type == "tags":
                    if isinstance(v, list):
                        out[f.key] = [str(x).strip() for x in v if str(x).strip()]
                    elif isinstance(v, str):
                        out[f.key] = [t.strip() for t in v.split(",") if t.strip()]
                    else:
                        raise ValueError(f"custom field '{f.key}' must be a list of strings")
                else:
                    out[f.key] = v
            else:
                if f.required:
                    raise ValueError(f"custom field '{f.key}' is required")
                if f.default is not None:
                    out[f.key] = f.default
        # Drop keys not in schema (silent — useful when reusing CSVs across pools).
        for k in list(custom.keys()):
            if k not in schema_keys:
                pass
        return out

    def add_resource(self, data: ResourceCreate) -> Resource:
        with self._lock:
            requested_id = (data.id or "").strip() if getattr(data, "id", None) else ""
            if requested_id:
                if requested_id in self.resources:
                    raise ValueError(f"Resource id '{requested_id}' already exists in this pool")
                rid = requested_id
            else:
                rid = str(uuid.uuid4())
            now = self._now_iso()
            descriptors, candidates, test_queries = self._dedup_texts(data.descriptors, data.candidates, data.test_queries)
            custom = self._coerce_custom(getattr(data, "custom", None))
            resource = Resource(id=rid, name=data.name, descriptors=descriptors, test_queries=test_queries, candidates=candidates, content=data.content, notes=data.notes, tags=data.tags, custom=custom, created_at=now, updated_at=now)
            self.resources[rid] = resource
            self._add_vectors(rid, descriptors, "descriptor")
            self._add_vectors(rid, test_queries, "test_query")
            self._persist_resource(rid)
            return resource

    def get_resource(self, resource_id: str) -> Resource | None:
        return self.resources.get(resource_id)

    def list_resources(self, tag: str | None = None, search: str | None = None, page: int = 1, page_size: int = 20) -> PaginatedResources:
        # Snapshot under lock so concurrent in-place mutations (extend/pop on
        # descriptors/test_queries/candidates) can't trip iteration mid-search.
        with self._lock:
            snapshot = [
                (r, list(r.descriptors), list(r.candidates or []), list(r.test_queries))
                for r in self.resources.values()
            ]
        items = [t[0] for t in snapshot]
        if tag:
            items = [r for r in items if tag in r.tags]
        if search:
            kw = search.strip().lower()
            if kw:
                idx_by_id = {id(t[0]): t for t in snapshot}
                def match(r):
                    if id(r) not in idx_by_id:
                        return False
                    _, descs, cands, tqs = idx_by_id[id(r)]
                    return (kw in r.name.lower()
                            or kw in r.content.lower()
                            or kw in (r.notes or "").lower()
                            or any(kw in d.lower() for d in descs)
                            or any(kw in c.lower() for c in cands)
                            or any(kw in q.lower() for q in tqs))
                items = [r for r in items if match(r)]
        total = len(items)
        start = (page - 1) * page_size
        return PaginatedResources(items=items[start:start + page_size], total=total, page=page, page_size=page_size)

    def list_all_tags(self) -> list[str]:
        with self._lock:
            tags = set()
            for r in self.resources.values():
                tags.update(r.tags)
            return sorted(tags)

    def batch_update_tags(self, resource_ids: list[str], add_tags: list[str], remove_tags: list[str]) -> int:
        # In-memory mutation under the lock; ES persistence outside, so a slow
        # ES doesn't block concurrent recall() (which uses fine-grained locking
        # on the same self._lock).
        add_set = {t.strip() for t in add_tags if t.strip()}
        remove_set = {t.strip() for t in remove_tags if t.strip()}
        with self._lock:
            updated_ids: list[str] = []
            now = self._now_iso()
            for rid in resource_ids:
                resource = self.resources.get(rid)
                if resource is None:
                    continue
                tags = list(resource.tags)
                changed = False
                for t in add_set:
                    if t not in tags:
                        tags.append(t)
                        changed = True
                if remove_set:
                    new_tags = [t for t in tags if t not in remove_set]
                    if len(new_tags) != len(tags):
                        tags = new_tags
                        changed = True
                if changed:
                    resource.tags = tags
                    resource.updated_at = now
                    updated_ids.append(rid)
        # Persist outside the lock — but re-fetch each resource through
        # self.resources.get() at write time. A concurrent delete_resource
        # may have removed the resource (and its ES doc) in the gap between
        # the lock release and this loop; writing the captured reference
        # would resurrect it as a ghost on the next load().
        persisted = 0
        for rid in updated_ids:
            r = self.resources.get(rid)
            if r is None:
                continue
            self.data_backend.save_resource(rid, r)
            persisted += 1
        return persisted

    def get_resource_health(self, resource_id: str) -> dict | None:
        resource = self.resources.get(resource_id)
        if resource is None:
            return None
        counts = resource.descriptor_recall_counts or {}
        total = len(resource.descriptors)
        descriptor_stats = [(d, counts.get(d, 0)) for d in resource.descriptors]
        active = sum(1 for _, c in descriptor_stats if c > 0)
        total_hits = sum(c for _, c in descriptor_stats)
        sorted_desc = sorted(descriptor_stats, key=lambda x: -x[1])
        hot = [{"descriptor": d, "count": c} for d, c in sorted_desc[:5] if c > 0]
        cold = [{"descriptor": d, "count": 0} for d, c in descriptor_stats if c == 0]
        return {
            "resource_id": resource_id,
            "resource_name": resource.name,
            "recall_count": resource.recall_count,
            "total_descriptors": total,
            "active_descriptors": active,
            "coverage_rate": (active / total) if total else 0.0,
            "avg_recall_per_descriptor": (total_hits / total) if total else 0.0,
            "total_hits": total_hits,
            "hot_descriptors": hot,
            "cold_descriptors": cold,
            "descriptor_counts": dict(descriptor_stats),
        }

    def ab_test_descriptors(self, resource_id: str, candidate_descriptors: list[str] | None, top_n: int = 5) -> dict | None:
        """Compare current descriptors vs candidate descriptors against this resource's test_queries.

        Both groups compete against the SAME global pool (all OTHER resources' descriptors), only
        swapping in the variant under test for this resource. Recall@N = "did one of this resource's
        descriptors land in the top-N of the full pool for each test query?"

        Concurrency: heavy I/O (Vearch reconstruct + 3× embedder.encode) runs
        OUTSIDE self._lock. We grab the lock briefly to snapshot the inputs
        (resource fields + vector_mapping + total) and again only if we need
        to re-read state — never during network calls.
        """
        # Snapshot what we need under the lock — fast in-memory copy.
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None:
                return None
            test_queries = list(resource.test_queries)
            if not test_queries:
                return {"error": "No test queries available for this resource"}
            if candidate_descriptors is None:
                cands = list(resource.candidates or [])
            else:
                cands = list(candidate_descriptors)
            if not cands:
                return {"error": "No candidate descriptors available"}
            descs = list(resource.descriptors)
            if not descs:
                return {"error": "Resource has no descriptors"}
            mapping_snapshot = dict(self.vector_mapping)
            resource_name = resource.name
            has_any = self.vector_db.total > 0

        # Heavy network I/O outside the lock.
        id_arr, all_vecs = self.vector_db.reconstruct_all() if has_any else ([], np.zeros((0, 1), dtype="float32"))
        id_to_idx = {int(vid): i for i, vid in enumerate(id_arr)}

        # Build OTHER pool: all descriptor vectors NOT belonging to this resource,
        # using the snapshot so the result is consistent with the test_queries
        # we just read.
        other_vecs_list: list[np.ndarray] = []
        for vid, meta in mapping_snapshot.items():
            if meta.vec_type != "descriptor":
                continue
            if meta.resource_id == resource_id:
                continue
            idx = id_to_idx.get(int(vid))
            if idx is None:
                continue
            other_vecs_list.append(all_vecs[idx])
        other_vecs = np.array(other_vecs_list, dtype="float32") if other_vecs_list else np.zeros((0, all_vecs.shape[1] if len(all_vecs) else 1), dtype="float32")

        # Batch-encode queries + both variants ONCE (also outside the lock).
        query_vecs = self.embedder.encode(test_queries)
        desc_vecs = self.embedder.encode(descs)
        cand_vecs = self.embedder.encode(cands)

        def _norm(m):
            if m.size == 0:
                return m
            return m / (np.linalg.norm(m, axis=1, keepdims=True) + 1e-9)

        qn = _norm(query_vecs)
        on = _norm(other_vecs)

        def _eval(variant_vecs: np.ndarray, variant_texts: list[str]) -> dict:
            vn = _norm(variant_vecs)
            # Stack: rows [0..len(variant)-1] are MINE, rows [len(variant)..] are OTHERS.
            stacked = np.vstack([vn, on]) if on.shape[0] else vn
            sims = qn @ stacked.T  # (Q, M+O)
            n_mine = vn.shape[0]
            details = []
            hits = 0
            rr_sum = 0.0
            k = min(top_n, sims.shape[1])
            for i, q in enumerate(test_queries):
                order = np.argsort(-sims[i])[:k]
                rank = None
                matched_text = None
                for pos, idx in enumerate(order):
                    if int(idx) < n_mine:
                        rank = pos + 1
                        matched_text = variant_texts[int(idx)]
                        break
                if rank is not None:
                    hits += 1
                    rr_sum += 1.0 / rank
                details.append({"query": q, "hit": rank is not None, "rank": rank, "matched": matched_text})
            n = len(test_queries)
            return {
                "recall_at_n": hits / n if n else 0.0,
                "mrr_at_n": rr_sum / n if n else 0.0,
                "details": details,
            }

        group_a = _eval(desc_vecs, descs)
        group_a["descriptors"] = descs
        group_b = _eval(cand_vecs, cands)
        group_b["descriptors"] = cands

        return {
            "resource_id": resource_id,
            "resource_name": resource_name,
            "top_n": top_n,
            "test_queries": test_queries,
            "group_a": group_a,
            "group_b": group_b,
        }

    def update_resource(self, resource_id: str, data: ResourceUpdate) -> Resource | None:
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None:
                return None
            new_descriptors = data.descriptors
            new_test_queries = data.test_queries
            new_candidates = data.candidates
            if new_descriptors is not None or new_test_queries is not None or new_candidates is not None:
                d_in = new_descriptors if new_descriptors is not None else resource.descriptors
                c_in = new_candidates if new_candidates is not None else (resource.candidates or [])
                t_in = new_test_queries if new_test_queries is not None else resource.test_queries
                d_out, c_out, t_out = self._dedup_texts(d_in, c_in, t_in)
                if new_descriptors is not None:
                    new_descriptors = d_out
                if new_candidates is not None:
                    new_candidates = c_out
                if new_test_queries is not None:
                    new_test_queries = t_out
            desc_changed = new_descriptors is not None and new_descriptors != resource.descriptors
            tq_changed = new_test_queries is not None and new_test_queries != resource.test_queries

            if data.name is not None:
                resource.name = data.name
            if new_descriptors is not None:
                resource.descriptors = new_descriptors
            if new_test_queries is not None:
                resource.test_queries = new_test_queries
            if new_candidates is not None:
                resource.candidates = new_candidates
            if data.content is not None:
                resource.content = data.content
            if data.notes is not None:
                resource.notes = data.notes
            if data.tags is not None:
                resource.tags = data.tags
            custom_changed = False
            if getattr(data, "custom", None) is not None:
                # Merge: only the supplied keys are updated; other custom values
                # stay as-is. Then re-coerce against the schema so types stay clean.
                merged = dict(resource.custom or {})
                merged.update(data.custom)
                new_custom = self._coerce_custom(merged)
                if new_custom != (resource.custom or {}):
                    custom_changed = True
                resource.custom = new_custom
            resource.updated_at = self._now_iso()

            # Re-write vectors when descriptors/queries change OR when custom
            # field values change (so Vearch documents reflect the new
            # filterable values).
            if desc_changed or tq_changed or custom_changed:
                self._remove_vectors_for_resource(resource_id)
                self._add_vectors(resource_id, resource.descriptors, "descriptor")
                self._add_vectors(resource_id, resource.test_queries, "test_query")

            self._persist_resource(resource_id)
            return resource

    def delete_resource(self, resource_id: str) -> bool:
        with self._lock:
            if resource_id not in self.resources:
                return False
            vector_ids = list(self._resource_to_vectors.get(resource_id, []))
            self._remove_vectors_for_resource(resource_id)
            del self.resources[resource_id]
            self._persist_delete(resource_id, vector_ids)
            return True

    def batch_delete_resources(self, resource_ids: list[str]) -> int:
        deleted = 0
        for rid in resource_ids:
            if self.delete_resource(rid):
                deleted += 1
        return deleted

    def add_descriptors(self, resource_id: str, descriptors: list[str]) -> Resource | None:
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None:
                return None
            existing = {t.strip().lower() for t in resource.descriptors}
            fresh = []
            seen_new = set()
            for t in descriptors:
                key = t.strip().lower()
                # Skip blank/whitespace-only entries: they'd embed to a
                # meaningless vector and pollute recall.
                if not key:
                    continue
                if key in existing or key in seen_new:
                    continue
                seen_new.add(key)
                fresh.append(t)
            if not fresh:
                return resource
            self._add_vectors(resource_id, fresh, "descriptor")
            resource.descriptors.extend(fresh)
            resource.updated_at = self._now_iso()
            self._persist_resource(resource_id)
            return resource

    def remove_descriptor(self, resource_id: str, index: int) -> Resource | None:
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None:
                return None
            if index < 0 or index >= len(resource.descriptors) or len(resource.descriptors) <= 1:
                return None
            text = resource.descriptors[index]
            vid = self._find_vid(resource_id, text, "descriptor")
            if vid is not None:
                self.vector_db.remove(np.array([vid], dtype="int64"))
                self.vector_mapping.pop(vid, None)
                self._resource_to_vectors[resource_id].remove(vid)
            resource.descriptors.pop(index)
            resource.updated_at = self._now_iso()
            self._persist_resource(resource_id)
            return resource

    def add_test_queries(self, resource_id: str, test_queries: list[str]) -> Resource | None:
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None:
                return None
            existing = {t.strip().lower() for t in resource.test_queries}
            fresh = []
            seen_new = set()
            for t in test_queries:
                key = t.strip().lower()
                # Skip blank/whitespace-only entries.
                if not key:
                    continue
                if key in existing or key in seen_new:
                    continue
                seen_new.add(key)
                fresh.append(t)
            if not fresh:
                return resource
            self._add_vectors(resource_id, fresh, "test_query")
            resource.test_queries.extend(fresh)
            resource.updated_at = self._now_iso()
            self._persist_resource(resource_id)
            return resource

    def remove_test_query(self, resource_id: str, index: int) -> Resource | None:
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None:
                return None
            if index < 0 or index >= len(resource.test_queries):
                return None
            text = resource.test_queries[index]
            vid = self._find_vid(resource_id, text, "test_query")
            if vid is not None:
                self.vector_db.remove(np.array([vid], dtype="int64"))
                self.vector_mapping.pop(vid, None)
                self._resource_to_vectors[resource_id].remove(vid)
            resource.test_queries.pop(index)
            resource.updated_at = self._now_iso()
            self._persist_resource(resource_id)
            return resource

    def convert_test_query_to_descriptor(self, resource_id: str, index: int) -> Resource | None:
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None or index < 0 or index >= len(resource.test_queries):
                return None
            text = resource.test_queries.pop(index)
            key = text.strip().lower()
            existing_desc_keys = {d.strip().lower() for d in resource.descriptors}
            vid = self._find_vid(resource_id, text, "test_query")
            if key in existing_desc_keys:
                # Destination already has this text. Drop the source vector instead of duplicating.
                if vid is not None:
                    self.vector_db.remove(np.array([vid], dtype="int64"))
                    self.vector_mapping.pop(vid, None)
                    if vid in self._resource_to_vectors.get(resource_id, []):
                        self._resource_to_vectors[resource_id].remove(vid)
            else:
                resource.descriptors.append(text)
                if vid is not None:
                    # Vearch can't update vec_type in place — remove + re-add.
                    self._retype_vector(resource_id, vid, "descriptor")
            resource.updated_at = self._now_iso()
            self._persist_resource(resource_id)
            return resource

    def resolve_descriptor_issue(self, resource_id: str, descriptor: str, action: str) -> tuple[Resource | None, str | None]:
        """Atomic 'remove' / 'move_to_candidates' / 'move_to_test_queries' on a
        descriptor. The whole read-check-write sequence happens under one lock
        so concurrent callers can't see a torn state.

        Returns (resource, error). On success error is None.
        """
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None:
                return None, "Resource not found"
            if descriptor not in resource.descriptors:
                return None, "Descriptor not found in resource"
            if len(resource.descriptors) <= 1 and action != "move_to_candidates":
                # remove + move_to_test_queries each delete from descriptors;
                # we keep the same last-descriptor guard the lower-level helpers
                # apply, but raise it explicitly here so the caller sees why.
                if action in ("remove", "move_to_test_queries"):
                    return None, "Cannot remove last descriptor"
            idx = resource.descriptors.index(descriptor)

            if action == "remove":
                text = resource.descriptors[idx]
                vid = self._find_vid(resource_id, text, "descriptor")
                if vid is not None:
                    self.vector_db.remove(np.array([vid], dtype="int64"))
                    self.vector_mapping.pop(vid, None)
                    self._resource_to_vectors[resource_id].remove(vid)
                resource.descriptors.pop(idx)
                resource.updated_at = self._now_iso()
                self._persist_resource(resource_id)
                return resource, None

            if action == "move_to_candidates":
                if len(resource.descriptors) <= 1:
                    return None, "Cannot remove last descriptor"
                text = resource.descriptors[idx]
                vid = self._find_vid(resource_id, text, "descriptor")
                if vid is not None:
                    self.vector_db.remove(np.array([vid], dtype="int64"))
                    self.vector_mapping.pop(vid, None)
                    self._resource_to_vectors[resource_id].remove(vid)
                resource.descriptors.pop(idx)
                if text not in resource.candidates:
                    resource.candidates.append(text)
                resource.updated_at = self._now_iso()
                self._persist_resource(resource_id)
                return resource, None

            if action == "move_to_test_queries":
                text = resource.descriptors.pop(idx)
                key = text.strip().lower()
                existing_tq_keys = {q.strip().lower() for q in resource.test_queries}
                vid = self._find_vid(resource_id, text, "descriptor")
                if key in existing_tq_keys:
                    if vid is not None:
                        self.vector_db.remove(np.array([vid], dtype="int64"))
                        self.vector_mapping.pop(vid, None)
                        if vid in self._resource_to_vectors.get(resource_id, []):
                            self._resource_to_vectors[resource_id].remove(vid)
                else:
                    resource.test_queries.append(text)
                    if vid is not None:
                        # Vearch can't update vec_type in place — remove + re-add.
                        self._retype_vector(resource_id, vid, "test_query")
                resource.updated_at = self._now_iso()
                self._persist_resource(resource_id)
                return resource, None

            return None, "Invalid action"

    def convert_descriptor_to_test_query(self, resource_id: str, index: int) -> Resource | None:
        with self._lock:
            resource = self.resources.get(resource_id)
            if resource is None or index < 0 or index >= len(resource.descriptors) or len(resource.descriptors) <= 1:
                return None
            text = resource.descriptors.pop(index)
            key = text.strip().lower()
            existing_tq_keys = {q.strip().lower() for q in resource.test_queries}
            vid = self._find_vid(resource_id, text, "descriptor")
            if key in existing_tq_keys:
                if vid is not None:
                    self.vector_db.remove(np.array([vid], dtype="int64"))
                    self.vector_mapping.pop(vid, None)
                    if vid in self._resource_to_vectors.get(resource_id, []):
                        self._resource_to_vectors[resource_id].remove(vid)
            else:
                resource.test_queries.append(text)
                if vid is not None:
                    # Vearch can't update vec_type in place — remove + re-add.
                    self._retype_vector(resource_id, vid, "test_query")
            resource.updated_at = self._now_iso()
            self._persist_resource(resource_id)
            return resource

    def run_evaluation(self, top_n: int = 5,
                        weights: dict[str, int] | None = None,
                        negative_queries: list[dict] | None = None,
                        fp_threshold: float = 0.65) -> EvalResponse:
        import time
        import logging
        logger = logging.getLogger("oxysourcing.eval")

        # Snapshot the resource graph under the lock so concurrent CRUD can't
        # mutate self.resources / vector_mapping mid-iteration. The snapshot
        # is shallow (the same Resource references) — eval reads but never
        # writes, so that's enough.
        with self._lock:
            resources_snapshot = dict(self.resources)
            r2v_snapshot = {rid: list(vids) for rid, vids in self._resource_to_vectors.items()}
            mapping_snapshot = dict(self.vector_mapping)

        # Collect test_query vector IDs grouped by resource
        eval_pairs = []  # (resource, query_text, vector_id)
        for resource in resources_snapshot.values():
            for vid in r2v_snapshot.get(resource.id, []):
                meta = mapping_snapshot.get(vid)
                if meta and meta.vec_type == "test_query":
                    eval_pairs.append((resource, meta.text, vid))

        if not eval_pairs:
            # No positive eval pairs, but negative queries can still produce
            # a meaningful response (FP-rate) on their own.
            empty = EvalResponse(top_n=top_n, total_queries=0, recall_at_n=0.0,
                                  mrr_at_n=0.0, failed_cases=[], passed_cases=[],
                                  weighted_recall_at_n=0.0, weighted_mrr_at_n=0.0,
                                  total_weighted=0)
            if negative_queries:
                neg_cases = self._evaluate_negatives(negative_queries, fp_threshold,
                                                       resources_snapshot=resources_snapshot,
                                                       mapping_snapshot=mapping_snapshot)
                empty.negative_cases = neg_cases
                empty.fp_threshold = fp_threshold
                empty.fp_rate, empty.weighted_fp_rate = self._compute_fp_rates(neg_cases)
            return empty

        t0 = time.time()

        # Step 1: Reconstruct test_query vectors from vector DB (no embedding needed)
        vids = [ep[2] for ep in eval_pairs]
        id_list, all_vecs_mat = self.vector_db.reconstruct_all()
        vid_to_idx = {v: i for i, v in enumerate(id_list)}
        query_vecs = []
        valid_pairs = []
        for resource, text, vid in eval_pairs:
            idx = vid_to_idx.get(vid)
            if idx is not None:
                query_vecs.append(all_vecs_mat[idx])
                valid_pairs.append((resource, text))
        t1 = time.time()
        logger.warning(f"[Eval] Reconstructed {len(query_vecs)} test_query vectors: {t1 - t0:.2f}s")

        if not query_vecs:
            return EvalResponse(top_n=top_n, total_queries=0, recall_at_n=0.0,
                                mrr_at_n=0.0, failed_cases=[], passed_cases=[],
                                weighted_recall_at_n=0.0, weighted_mrr_at_n=0.0,
                                total_weighted=0)

        query_mat = np.array(query_vecs, dtype="float32")

        # Step 2: Batch search (over-fetch to allow filtering out test_query hits)
        total_vectors = self.vector_db.total
        if total_vectors == 0:
            # vector_db.total can return 0 when the Vearch master API times out
            # right after a fresh deploy. In that case we'd otherwise issue a
            # `size: 0` search that returns nothing, silently flagging every
            # test query as a miss and tripping autopilot KPI breaches.
            return EvalResponse(top_n=top_n, total_queries=0, recall_at_n=0,
                                  mrr_at_n=0, failed_cases=[], passed_cases=[])
        fetch_k = min(top_n * 5, total_vectors)
        t2 = time.time()
        all_distances, all_indices = self.vector_db.batch_search(query_mat, fetch_k)
        t3 = time.time()
        logger.warning(f"[Eval] Batch search {len(valid_pairs)} queries (fetch_k={fetch_k}): {t3 - t2:.2f}s")

        # Step 3: Build results (only consider descriptor-type vectors).
        # Use the snapshot taken at function entry so concurrent CRUD doesn't
        # invalidate vid → resource lookups mid-eval.
        resources_by_id = resources_snapshot
        passed, failed = [], []
        for idx, (resource, q_text) in enumerate(valid_pairs):
            distances = all_distances[idx]
            indices = all_indices[idx]

            seen: dict[str, RecallResult] = {}
            for score, vid in zip(distances, indices):
                if vid == -1:
                    continue
                meta = mapping_snapshot.get(int(vid))
                if meta is None or meta.vec_type != "descriptor":
                    continue
                rid = meta.resource_id
                if rid not in resources_by_id:
                    continue
                if rid not in seen or score > seen[rid].score:
                    seen[rid] = RecallResult(resource=resources_by_id[rid], score=float(score), matched_descriptor=meta.text)
            results = sorted(seen.values(), key=lambda r: r.score, reverse=True)[:top_n]

            rank, hit = None, False
            for i, r in enumerate(results):
                if r.resource.id == resource.id:
                    rank, hit = i + 1, True
                    break
            w = int((weights or {}).get(q_text, 1))
            case = EvalCaseResult(resource_id=resource.id, resource_descriptors=resource.descriptors,
                                   test_query=q_text, hit=hit, rank=rank, top_results=results,
                                   weight=w)
            (passed if hit else failed).append(case)

        t4 = time.time()
        logger.warning(f"[Eval] Result processing: {t4 - t3:.2f}s, Total: {t4 - t0:.2f}s")

        total = len(passed) + len(failed)
        recall_at_n = len(passed) / total if total > 0 else 0.0
        mrr = sum(1.0 / c.rank for c in passed if c.rank) / total if total > 0 else 0.0

        # Weighted metrics — each case contributes `weight` instead of 1.
        # When no weights stamped (all default to 1), weighted == unweighted.
        total_w = sum(c.weight for c in passed) + sum(c.weight for c in failed)
        passed_w = sum(c.weight for c in passed)
        weighted_recall = (passed_w / total_w) if total_w > 0 else 0.0
        weighted_mrr_num = sum((c.weight * (1.0 / c.rank)) for c in passed if c.rank)
        weighted_mrr = (weighted_mrr_num / total_w) if total_w > 0 else 0.0

        # Negative-query evaluation (FP rate) is independent of positives.
        neg_cases: list[NegativeEvalCase] = []
        fp_rate = None
        weighted_fp_rate = None
        if negative_queries:
            neg_cases = self._evaluate_negatives(negative_queries, fp_threshold,
                                                   resources_snapshot=resources_snapshot,
                                                   mapping_snapshot=mapping_snapshot)
            fp_rate, weighted_fp_rate = self._compute_fp_rates(neg_cases)

        return EvalResponse(
            top_n=top_n, total_queries=total,
            recall_at_n=recall_at_n, mrr_at_n=mrr,
            failed_cases=failed, passed_cases=passed,
            weighted_recall_at_n=weighted_recall,
            weighted_mrr_at_n=weighted_mrr,
            total_weighted=total_w,
            negative_cases=neg_cases,
            fp_threshold=fp_threshold,
            fp_rate=fp_rate,
            weighted_fp_rate=weighted_fp_rate,
        )

    def _evaluate_negatives(self, negative_queries: list[dict],
                             fp_threshold: float,
                             *,
                             resources_snapshot: dict | None = None,
                             mapping_snapshot: dict | None = None) -> list:
        """Run negative queries through descriptor recall and flag those
        that the system would still confidently route.

        `negative_queries` is a list of {query: str, weight: int}.

        When called from run_evaluation() the caller passes its already-taken
        snapshot so positive and negative results reflect the same point in
        time. Standalone callers fall back to a fresh snapshot taken here.
        """
        if not negative_queries:
            return []
        # Snapshot live state if the caller didn't hand us one. Without this
        # the negative path would race against concurrent CRUD and could
        # produce FP rates inconsistent with the positive eval that ran in
        # the same call.
        if resources_snapshot is None or mapping_snapshot is None:
            with self._lock:
                resources_snapshot = dict(self.resources)
                mapping_snapshot = dict(self.vector_mapping)
        texts = [q.get("query", "") for q in negative_queries if q.get("query")]
        weights = [int(q.get("weight", 1)) for q in negative_queries if q.get("query")]
        if not texts:
            return []
        # Encode all at once.
        try:
            qvecs = self.embedder.encode(texts)
        except Exception:
            import logging
            logging.getLogger("oxysourcing.eval").exception("negative-query encode failed")
            return []
        qmat = np.asarray(qvecs, dtype="float32")
        if qmat.ndim != 2 or qmat.shape[0] != len(texts):
            return []
        # Same fetch_k as positives so the comparison is apples-to-apples.
        fetch_k = min(5 * 5, max(self.vector_db.total, 1))
        try:
            all_distances, all_indices = self.vector_db.batch_search(qmat, fetch_k)
        except Exception:
            return []
        cases: list[NegativeEvalCase] = []
        for i, q in enumerate(texts):
            distances = all_distances[i]
            indices = all_indices[i]
            best_score = None
            best_rid = None
            best_name = None
            # Walk the top descriptors and pick the highest-scoring one,
            # ignoring test_query vectors and unknown resources.
            for score, vid in zip(distances, indices):
                if vid == -1:
                    continue
                meta = mapping_snapshot.get(int(vid))
                if meta is None or meta.vec_type != "descriptor":
                    continue
                if meta.resource_id not in resources_snapshot:
                    continue
                fscore = float(score)
                if best_score is None or fscore > best_score:
                    best_score = fscore
                    best_rid = meta.resource_id
                    best_name = resources_snapshot[meta.resource_id].name
            is_fp = (best_score is not None) and (best_score >= fp_threshold)
            cases.append(NegativeEvalCase(
                test_query=q,
                top1_score=best_score,
                top1_resource_id=best_rid,
                top1_resource_name=best_name,
                is_false_positive=is_fp,
                weight=weights[i] if i < len(weights) else 1,
            ))
        return cases

    @staticmethod
    def _compute_fp_rates(neg_cases: list) -> tuple[float | None, float | None]:
        if not neg_cases:
            return None, None
        n = len(neg_cases)
        fp_count = sum(1 for c in neg_cases if c.is_false_positive)
        total_w = sum(c.weight for c in neg_cases)
        fp_w = sum(c.weight for c in neg_cases if c.is_false_positive)
        return (fp_count / n if n > 0 else None,
                fp_w / total_w if total_w > 0 else None)

    def recall(self, query: str, top_k: int = 5, filter_fn=None, vearch_filter: list | None = None) -> list[RecallResult]:
        """Vector recall.

        Two filter mechanisms compose:
          * `vearch_filter`: a list of Vearch 3.3 filter clauses pushed down at
            the search RPC. Free, applied by the engine.
          * `filter_fn(resource_context) -> bool`: Python-side post-filter that
            runs after `search()` returns. Slower; used for things the Vearch
            DSL can't express (helpers, `or`, `not`).

        Both can be supplied together — pushdown narrows the candidate set,
        the Python predicate handles the residual.

        Concurrency: the heavy network calls (embedder.encode + vector_db.search)
        run OUTSIDE self._lock so concurrent recalls on the same pool aren't
        serialized behind each other. We take the lock only for the brief
        snapshot read of vector_mapping / resources and for the recall-count
        bump + persist at the end.
        """
        # Snapshot total under the lock — a quick read, fine to lock for.
        with self._lock:
            if self.vector_db.total == 0:
                return []
            total = self.vector_db.total
            custom_fields = self.custom_fields
        # Heavy I/O outside the lock.
        query_vec = self.embedder.encode([query])
        need_post = filter_fn is not None
        need_pushdown = bool(vearch_filter)
        multiplier = 20 if (need_post and not need_pushdown) else 5
        fetch_k = min(top_k * multiplier, total)
        distances, indices = self.vector_db.search(
            query_vec, fetch_k, filter_clauses=vearch_filter or None,
        )
        # Re-enter the lock to read in-memory mapping / resources atomically
        # and apply the post-filter against a stable snapshot.
        with self._lock:
            seen: dict[str, RecallResult] = {}
            from app.filter_eval import build_resource_context
            for score, vid in zip(distances[0], indices[0]):
                if vid == -1:
                    continue
                meta = self.vector_mapping.get(int(vid))
                if meta is None or meta.vec_type != "descriptor":
                    continue
                rid = meta.resource_id
                if rid not in self.resources:
                    continue
                resource = self.resources[rid]
                if filter_fn is not None:
                    ctx = build_resource_context(resource, custom_fields)
                    try:
                        if not filter_fn(ctx):
                            continue
                    except Exception:
                        continue
                if rid not in seen or score > seen[rid].score:
                    seen[rid] = RecallResult(resource=resource, score=float(score), matched_descriptor=meta.text)
            results = sorted(seen.values(), key=lambda r: r.score, reverse=True)[:top_k]
            # Increment recall counts in-memory under the lock.
            changed_rids = set()
            for r in results:
                resource = self.resources[r.resource.id]
                resource.recall_count += 1
                resource.descriptor_recall_counts[r.matched_descriptor] = resource.descriptor_recall_counts.get(r.matched_descriptor, 0) + 1
                changed_rids.add(r.resource.id)
        # Persist OUTSIDE the lock — _persist_recall_counts goes to ES over
        # the network and would otherwise re-introduce the bottleneck.
        if changed_rids:
            self._persist_recall_counts(changed_rids)
        return results

    def nearest_descriptors(self, query: str, top_k: int = 5) -> list[NearestKeyResult]:
        # Same concurrency pattern as recall(): heavy I/O outside the lock.
        with self._lock:
            if self.vector_db.total == 0:
                return []
            total = self.vector_db.total
        query_vec = self.embedder.encode([query])
        fetch_k = min(top_k * 5, total)
        distances, indices = self.vector_db.search(query_vec, fetch_k)
        with self._lock:
            results = []
            for score, vid in zip(distances[0], indices[0]):
                if vid == -1:
                    continue
                meta = self.vector_mapping.get(int(vid))
                if meta is None or meta.vec_type != "descriptor":
                    continue
                resource_name = self.resources[meta.resource_id].name if meta.resource_id in self.resources else ""
                results.append(NearestKeyResult(resource_id=meta.resource_id, resource_name=resource_name, descriptor=meta.text, score=float(score)))
                if len(results) >= top_k:
                    break
            changed_rids = set()
            # Bump recall_count once per resource (matching recall()'s
            # semantics) — even when multiple descriptors of the same resource
            # appear in the top-k. The per-descriptor counter still gets one
            # bump per matching descriptor.
            for r in results:
                if r.resource_id not in self.resources:
                    continue
                resource = self.resources[r.resource_id]
                if r.resource_id not in changed_rids:
                    resource.recall_count += 1
                    changed_rids.add(r.resource_id)
                resource.descriptor_recall_counts[r.descriptor] = resource.descriptor_recall_counts.get(r.descriptor, 0) + 1
        if changed_rids:
            self._persist_recall_counts(changed_rids)
        return results

    def _persist_recall_counts(self, resource_ids: set[str]):
        """Persist recall count updates asynchronously via a background thread.

        The recall results are already computed and the in-memory counts are
        already bumped — the ES write is purely for durability. Submitting
        it to a thread pool means the caller (recall / nearest_descriptors)
        returns immediately without waiting for ES round-trip latency.

        If ES is slow or unreachable the counts stay correct in memory and
        will be flushed on the next successful write (any resource update
        calls save_resource which includes the latest counts).
        """
        # Snapshot the data we need so the background thread doesn't read
        # from self.resources at an unpredictable time.
        snapshots: list[tuple[str, object]] = []
        for rid in resource_ids:
            r = self.resources.get(rid)
            if r is None:
                continue
            snapshots.append((rid, r))

        if not snapshots:
            return

        backend = self.data_backend

        def _do_persist():
            for rid, r in snapshots:
                try:
                    backend.save_resource(rid, r)
                except Exception:
                    _persist_logger.warning(
                        "Failed to persist recall counts for resource %s (will retry on next write)",
                        rid, exc_info=True,
                    )

        _bg_persist_pool.submit(_do_persist)

    def scan_cross_resource_issues(self, similarity_threshold: float = 0.85, top_k: int = 5) -> list[dict]:
        """Find duplicate/similar/conflicting descriptors across different resources.

        Concurrency: same pattern as recall() / ab_test_descriptors() — short
        snapshot under the lock, heavy Vearch I/O outside.
        """
        with self._lock:
            if self.vector_db.total < 2:
                return []
            descriptor_vids = [(vid, meta) for vid, meta in self.vector_mapping.items() if meta.vec_type == "descriptor"]
            if not descriptor_vids:
                return []
            mapping_snapshot = dict(self.vector_mapping)
            resources_snapshot = dict(self.resources)
            total_vectors = self.vector_db.total

        # Heavy Vearch calls outside the lock.
        ids_arr, vectors = self.vector_db.reconstruct_all()
        id_to_idx = {vid: i for i, vid in enumerate(ids_arr)}

        desc_vids_only = [vid for vid, _ in descriptor_vids if vid in id_to_idx]
        if not desc_vids_only:
            return []

        desc_vectors = np.array([vectors[id_to_idx[vid]] for vid in desc_vids_only], dtype="float32")
        distances, indices = self.vector_db.batch_search(desc_vectors, min(top_k + 1, total_vectors))

        issues = []
        seen_pairs = set()

        for i, vid in enumerate(desc_vids_only):
            meta = mapping_snapshot.get(vid)
            if meta is None:
                continue
            rid = meta.resource_id
            if rid not in resources_snapshot:
                continue

            for score, neighbor_vid in zip(distances[i], indices[i]):
                if neighbor_vid == -1 or int(neighbor_vid) == vid:
                    continue
                if float(score) < similarity_threshold:
                    continue
                neighbor_meta = mapping_snapshot.get(int(neighbor_vid))
                if neighbor_meta is None or neighbor_meta.vec_type != "descriptor":
                    continue
                neighbor_rid = neighbor_meta.resource_id
                if neighbor_rid == rid or neighbor_rid not in resources_snapshot:
                    continue

                pair_key = tuple(sorted([f"{rid}:{meta.text}", f"{neighbor_rid}:{neighbor_meta.text}"]))
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)

                is_exact = meta.text.strip().lower() == neighbor_meta.text.strip().lower()
                issue_type = "duplicate" if is_exact else ("conflict" if float(score) > 0.95 else "similar")

                issues.append({
                    "type": issue_type,
                    "score": round(float(score), 4),
                    "resource_a": {"id": rid, "name": resources_snapshot[rid].name, "descriptor": meta.text},
                    "resource_b": {"id": neighbor_rid, "name": resources_snapshot[neighbor_rid].name, "descriptor": neighbor_meta.text},
                })

        issues.sort(key=lambda x: (-x["score"], x["type"]))
        return issues

    def get_visualization_data(self, dimensions: int = 2, query: str | None = None) -> VisualizationResponse:
        """Project the pool's vectors to 2D/3D for the visualization page.

        Concurrency: heavy work (Vearch reconstruct_all, TSNE, embedder.encode,
        vector_db.search) runs OUTSIDE self._lock so a slow projection can't
        block concurrent recall() requests on the same pool. The lock is held
        only for cache reads/writes and the in-memory mapping/resource lookups
        used to assemble the final point list.
        """
        import warnings
        # Step 1 — cache check + total under the lock. This is the cheap
        # in-memory test; if a fresh-enough cache exists we never touch the
        # network. We pull (coords, id_list) into LOCAL variables so a
        # concurrent _persist_resource that nulls self._viz_cache between
        # here and Step 3 can't make us return an empty response.
        coords = None
        id_list: list[int] = []
        with self._lock:
            if self.vector_db.total == 0:
                return VisualizationResponse(points=[], dimensions=dimensions)
            cached = self._viz_cache
            cache_hit = cached is not None and cached.get("dimensions") == dimensions
            if cache_hit:
                coords = cached.get("coords")
                id_list = list(cached.get("id_list") or [])

        # Step 2 — slow path: rebuild the cache outside the lock.
        if not cache_hit:
            id_list, mat = self.vector_db.reconstruct_all()

            # ---- Sanitize the input matrix --------------------------------
            # sklearn's randomized SVD (used inside TSNE.fit) is sensitive to
            # rows that are all-zero, NaN, Inf, or that have huge magnitudes.
            if mat.size:
                finite_rows = np.isfinite(mat).all(axis=1)
                norms = np.linalg.norm(mat, axis=1)
                nonzero_rows = norms > 1e-12
                sane_rows = norms < 1e6
                keep = finite_rows & nonzero_rows & sane_rows
                if not keep.all():
                    mat = mat[keep]
                    id_list = [vid for vid, k in zip(id_list, keep) if k]
                if mat.size:
                    norms = np.linalg.norm(mat, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    mat = (mat / norms).astype("float32", copy=False)

            n = len(id_list)
            if n == 0:
                return VisualizationResponse(points=[], dimensions=dimensions)
            if n == 1:
                coords = np.zeros((1, dimensions), dtype="float32")
            else:
                with warnings.catch_warnings(), np.errstate(all="ignore"):
                    warnings.filterwarnings("ignore", category=RuntimeWarning)
                    if n < 5:
                        from sklearn.decomposition import PCA
                        nd = min(dimensions, n, mat.shape[1])
                        pca = PCA(n_components=nd)
                        coords = pca.fit_transform(mat)
                        if nd < dimensions:
                            coords = np.hstack([coords, np.zeros((n, dimensions - nd), dtype="float32")])
                    else:
                        from sklearn.manifold import TSNE
                        import inspect
                        perp = min(self.config.visualization.perplexity, n - 1)
                        tsne_kwargs = {
                            "n_components": dimensions,
                            "perplexity": perp,
                            "init": "pca",
                            "learning_rate": "auto",
                            "random_state": 42,
                            "n_jobs": -1,
                        }
                        sig = inspect.signature(TSNE.__init__).parameters
                        if "max_iter" in sig:
                            tsne_kwargs["max_iter"] = 500
                        else:
                            tsne_kwargs["n_iter"] = 500
                        coords = TSNE(**tsne_kwargs).fit_transform(mat)
            coords = np.nan_to_num(coords, nan=0.0, posinf=0.0, neginf=0.0)
            # Take the lock just long enough to publish the cache. If two
            # callers raced both rebuilds, the last writer wins — that's fine.
            # We intentionally use the LOCAL `coords`/`id_list` for assembly
            # below rather than re-reading self._viz_cache: a concurrent
            # _persist_resource may null the cache between this write and the
            # assembly step, and we shouldn't return empty for work we just
            # finished.
            with self._lock:
                self._viz_cache = {"dimensions": dimensions, "coords": coords, "id_list": id_list}

        # Step 3 — assemble points using the local coords/id_list (immune to
        # cache invalidation) + a brief lock snapshot of mapping/resources.
        if coords is None or not len(id_list):
            return VisualizationResponse(points=[], dimensions=dimensions)
        with self._lock:
            mapping_snapshot = dict(self.vector_mapping)
            resources_snapshot = dict(self.resources)
        n = len(id_list)
        points = []
        for i in range(n):
            meta = mapping_snapshot.get(id_list[i])
            if meta is None:
                continue
            resource = resources_snapshot.get(meta.resource_id)
            if resource is None:
                continue
            points.append(VectorPoint(x=float(coords[i][0]), y=float(coords[i][1]),
                                       z=float(coords[i][2]) if dimensions == 3 else None,
                                       resource_id=meta.resource_id, descriptor=meta.text,
                                       vec_type=meta.vec_type, tags=resource.tags))

        # Optional query overlay — embedder.encode + Vearch search both run
        # outside the lock.
        if query:
            qvec = self.embedder.encode([query])
            id_to_idx = {id_list[i]: i for i in range(n)}
            with self._lock:
                k = min(5, self.vector_db.total)
            distances, indices = self.vector_db.search(qvec, k)
            weights, neighbor_coords = [], []
            for score, vid in zip(distances[0], indices[0]):
                if vid == -1:
                    continue
                idx = id_to_idx.get(int(vid))
                if idx is not None:
                    weights.append(max(float(score), 0.01))
                    neighbor_coords.append(coords[idx])
            if neighbor_coords:
                w = np.array(weights, dtype="float32")
                w /= w.sum()
                qpos = (w[:, None] * np.array(neighbor_coords, dtype="float32")).sum(axis=0)
            else:
                qpos = np.zeros(dimensions, dtype="float32")
            points.append(VectorPoint(x=float(qpos[0]), y=float(qpos[1]),
                                       z=float(qpos[2]) if dimensions == 3 else None,
                                       resource_id="__query__", descriptor=query,
                                       vec_type="query", tags=[]))

        return VisualizationResponse(points=points, dimensions=dimensions)
