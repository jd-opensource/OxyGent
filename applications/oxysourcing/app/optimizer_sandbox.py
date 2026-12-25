"""Sandbox simulator for the L3 optimizer.
See README.md (AI-assisted optimization) for the overlay mechanism and simulation accuracy tradeoffs.

The optimizer cannot mutate the production vector DB. Instead it builds an
**in-memory overlay** of proposed adds/removes and replays evaluation
against the live store, applying the overlay at scoring time.

Key tradeoff vs real re-eval:

  - We only see the top-K results that were already returned by the live
    search call. K is over-fetched (e.g. 50) so removes have headroom to
    promote a previously-hidden result, but a "remove" can still
    occasionally show artificially-empty top-N when the next-best result
    sits beyond K.
  - Adds use freshly-encoded vectors; cosine vs cached query vectors is
    exact within float-precision noise.
  - The simulation is *directionally correct* — recall trends move the
    right way — but absolute numbers can drift ±1-3 percentage points vs
    a real eval. The optimizer uses sim deltas as decision signal only;
    final ground truth comes from the post-approve real eval.

The overlay is per-run, ephemeral. Patches it produces are persisted to
the Patch Tray; they don't change the store until the user approves.
"""
from __future__ import annotations

import logging
import numpy as np
from dataclasses import dataclass, field

from app.models import EvalCaseResult, EvalResponse, RecallResult, Resource

logger = logging.getLogger("oxysourcing.optimizer.sandbox")


# Each "add" patch stages a (resource_id, descriptor_text) -> embedding pair.
# Each "remove" patch stages the (resource_id, descriptor_text) to skip when
# scoring. The promote action is treated as add for sandbox purposes (the
# test query becomes a descriptor) but recorded separately so the patch
# tray knows the original action type.
@dataclass
class Overlay:
    """In-memory adds/removes layered on top of the live store at scoring time."""
    # (resource_id, descriptor_text) -> 1D float32 vector
    add_vecs: dict[tuple[str, str], np.ndarray] = field(default_factory=dict)
    # set of (resource_id, descriptor_text) to filter out at scoring time
    remove_set: set[tuple[str, str]] = field(default_factory=set)

    def stage_add(self, rid: str, desc: str, vec: np.ndarray):
        self.add_vecs[(rid, desc)] = vec

    def stage_remove(self, rid: str, desc: str):
        self.remove_set.add((rid, desc))


class Sandbox:
    """Cached top-K search + overlay-aware simulated eval.

    Lifecycle:
      sb = Sandbox(store)
      sb.prepare()                       # one-time: encode test queries, do one
                                         # over-fetched batch search, cache top-K.
      sim_eval = sb.simulated_eval(top_n)
      sb.overlay.stage_add(...)
      sb.overlay.stage_remove(...)
      sim_eval = sb.simulated_eval(top_n)  # delta visible without any DB write
    """

    # Over-fetch factor: pull this many * top_n results per query so removes
    # have headroom and we don't immediately fall off the cached cliff.
    OVERFETCH_K = 50

    def __init__(self, store):
        self.store = store
        self.overlay = Overlay()
        # Filled by prepare()
        self._eval_pairs: list[tuple[Resource, str]] = []  # (expected_resource, query_text)
        self._query_vecs: np.ndarray | None = None         # (N, dim) float32
        self._cached_top_k: list[list[dict]] = []           # parallel to _eval_pairs

    def prepare(self) -> None:
        """One-time precompute: gather test queries, encode, batch-search top-K."""
        # Snapshot the store's in-memory dicts under its lock so concurrent
        # CRUD can't trigger `dictionary changed size during iteration`. Same
        # pattern used by ResourceStore.run_evaluation.
        with self.store._lock:
            resources_snapshot = dict(self.store.resources)
            r2v_snapshot = {rid: list(vids) for rid, vids in self.store._resource_to_vectors.items()}
            mapping_snapshot = dict(self.store.vector_mapping)

        eval_pairs: list[tuple[Resource, str]] = []
        query_vecs_list: list[np.ndarray] = []

        # Same logic the production eval uses, but we read the test_query
        # vectors back from the store's vector_db so we don't re-encode
        # (and so simulated scores match what real eval would produce).
        for resource in resources_snapshot.values():
            for vid in r2v_snapshot.get(resource.id, []):
                meta = mapping_snapshot.get(vid)
                if meta and meta.vec_type == "test_query":
                    eval_pairs.append((resource, meta.text))

        if not eval_pairs:
            self._eval_pairs = []
            self._query_vecs = np.zeros((0, 1), dtype="float32")
            self._cached_top_k = []
            return

        # Pull all vectors once, look up by vid for the test queries we collected.
        id_list, all_vecs_mat = self.store.vector_db.reconstruct_all()
        vid_to_idx = {v: i for i, v in enumerate(id_list)}
        valid_pairs: list[tuple[Resource, str]] = []
        for resource in resources_snapshot.values():
            for vid in r2v_snapshot.get(resource.id, []):
                meta = mapping_snapshot.get(vid)
                if meta and meta.vec_type == "test_query":
                    idx = vid_to_idx.get(vid)
                    if idx is None:
                        continue
                    valid_pairs.append((resource, meta.text))
                    query_vecs_list.append(all_vecs_mat[idx])

        if not valid_pairs:
            self._eval_pairs = []
            self._query_vecs = np.zeros((0, 1), dtype="float32")
            self._cached_top_k = []
            return

        query_mat = np.array(query_vecs_list, dtype="float32")

        # Over-fetch so simulated removes have headroom. Cap by total count.
        fetch_k = min(self.OVERFETCH_K, max(self.store.vector_db.total, 1))
        all_distances, all_indices = self.store.vector_db.batch_search(query_mat, fetch_k)

        # Cache only the descriptor-typed hits with their source descriptor
        # text and resource id. We keep raw scores so we can mix in overlay
        # adds at scoring time and re-rank.
        cached: list[list[dict]] = []
        for q_idx in range(len(valid_pairs)):
            distances = all_distances[q_idx]
            indices = all_indices[q_idx]
            entries: list[dict] = []
            for score, vid in zip(distances, indices):
                if vid == -1:
                    continue
                meta = mapping_snapshot.get(int(vid))
                if meta is None or meta.vec_type != "descriptor":
                    continue
                if meta.resource_id not in resources_snapshot:
                    continue
                entries.append({
                    "score": float(score),
                    "rid": meta.resource_id,
                    "descriptor": meta.text,
                })
            cached.append(entries)

        self._eval_pairs = valid_pairs
        self._query_vecs = query_mat
        self._cached_top_k = cached
        logger.info(
            "Sandbox prepared: %d test queries, top_k=%d cached, total store vectors=%d",
            len(valid_pairs), fetch_k, self.store.vector_db.total,
        )

    @property
    def total_queries(self) -> int:
        return len(self._eval_pairs)

    def simulated_eval(self, top_n: int) -> EvalResponse:
        """Replay the cached top-K + overlay; produce an EvalResponse at top_n.

        For each query:
          1. Start from cached top-K descriptor hits.
          2. Drop any (rid, descriptor) in overlay.remove_set.
          3. For each overlay.add_vecs entry, compute cosine vs query_vec
             and splice it into the candidate list.
          4. Dedup by resource (keep best score), sort, take top_n.
          5. Compute hit/rank like real eval.
        """
        if not self._eval_pairs:
            return EvalResponse(top_n=top_n, total_queries=0, recall_at_n=0.0,
                                mrr_at_n=0.0, failed_cases=[], passed_cases=[])

        passed: list[EvalCaseResult] = []
        failed: list[EvalCaseResult] = []

        # Pre-stack overlay adds for vectorized cosine.
        if self.overlay.add_vecs:
            add_keys = list(self.overlay.add_vecs.keys())   # [(rid, desc), ...]
            add_mat = np.stack([self.overlay.add_vecs[k] for k in add_keys]).astype("float32")
            add_norms = np.linalg.norm(add_mat, axis=1) + 1e-12
        else:
            add_keys = []
            add_mat = None
            add_norms = None

        for q_idx, (expected_resource, query_text) in enumerate(self._eval_pairs):
            cached = self._cached_top_k[q_idx]

            # Filter: drop removed (rid, desc) pairs.
            remaining: list[dict] = [e for e in cached
                                     if (e["rid"], e["descriptor"]) not in self.overlay.remove_set]

            # Score overlay adds against this query and merge in.
            if add_mat is not None and self._query_vecs is not None:
                q_vec = self._query_vecs[q_idx]
                # The vector_db stored vectors and reconstruct returns them
                # already-normalized (vearch / faiss inner-product convention),
                # so cosine == dot for the cached side. For the overlay adds
                # we re-normalize to match.
                q_norm = float(np.linalg.norm(q_vec) + 1e-12)
                scores = (add_mat @ q_vec) / (add_norms * q_norm)
                for (rid, desc), s in zip(add_keys, scores.tolist()):
                    # Skip overlay-add entries that were also marked for
                    # removal (shouldn't happen in practice, defensive).
                    if (rid, desc) in self.overlay.remove_set:
                        continue
                    if rid not in self.store.resources:
                        continue
                    remaining.append({"score": float(s), "rid": rid, "descriptor": desc})

            # Dedup by resource (best score), sort, take top_n.
            best: dict[str, dict] = {}
            for e in remaining:
                cur = best.get(e["rid"])
                if cur is None or e["score"] > cur["score"]:
                    best[e["rid"]] = e
            ranked = sorted(best.values(), key=lambda e: e["score"], reverse=True)[:top_n]

            results: list[RecallResult] = []
            for e in ranked:
                r = self.store.resources.get(e["rid"])
                if r is None:
                    continue
                results.append(RecallResult(resource=r, score=e["score"], matched_descriptor=e["descriptor"]))

            rank, hit = None, False
            for i, r in enumerate(results):
                if r.resource.id == expected_resource.id:
                    rank, hit = i + 1, True
                    break
            case = EvalCaseResult(
                resource_id=expected_resource.id,
                resource_descriptors=expected_resource.descriptors,
                test_query=query_text,
                hit=hit,
                rank=rank,
                top_results=results,
            )
            (passed if hit else failed).append(case)

        total = len(passed) + len(failed)
        recall_at_n = len(passed) / total if total > 0 else 0.0
        mrr = sum(1.0 / c.rank for c in passed if c.rank) / total if total > 0 else 0.0
        return EvalResponse(
            top_n=top_n, total_queries=total,
            recall_at_n=recall_at_n, mrr_at_n=mrr,
            failed_cases=failed, passed_cases=passed,
        )

    # ----- patch staging helpers -----

    def stage_add_descriptor(self, rid: str, desc: str) -> None:
        """Encode and stage a new descriptor in the overlay."""
        if not desc:
            return
        if (rid, desc) in self.overlay.add_vecs:
            return
        vec = self.store.embedder.encode([desc])
        if vec is None or len(vec) == 0:
            return
        self.overlay.stage_add(rid, desc, np.asarray(vec[0], dtype="float32"))

    def stage_remove_descriptor(self, rid: str, desc: str) -> None:
        if rid and desc:
            self.overlay.stage_remove(rid, desc)
