"""M2 of the Query Mining pipeline.
See README.md (AI-assisted optimization) for the mining architecture, triage rules, and approval flow.

Builds on M1 (filter, dedup, frequency) by adding:

  - **Semantic clustering** — group queries that mean the same thing
    even when surface forms differ ("搜机票" / "我想订机票" / "buy flight"
    when user is bilingual). Replaces M1's exact-string dedup.

  - **Triage** — every cluster is classified into one of:
      confident   top1_score >= 0.80 AND gap(top1,top2) >= 0.10
                  → auto-labelled with the historical top-1 (no LLM needed)
      uncertain   moderate score; LLM decides which resource (or none)
      uncovered   weak top score → LLM checks if it's a new-intent gap
      ambiguous   2+ resources tied at the top → LLM tells us which is right

  - **LLM labelling** — for non-confident clusters we consult an LLM
    via the `mine_label_query` prompt and store its judgement on the
    candidate record. The user still has final say in the tray.

  - **Coverage gap** — clusters labeled `is_new_intent=true` surface a
    `suggested_new_resource` that the user can hand off to AI Resource
    Drafter with one click.

The pipeline is **opt-in to LLM**: callers can ask for clustering only,
or clustering + LLM. Both modes stay descriptor-immutable — every
output still flows through the human-approved `test_queries` path.
"""
from __future__ import annotations

import logging
import re
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from typing import Any

import numpy as np

logger = logging.getLogger("oxysourcing.mine")

MIN_QUERY_LEN = 3
MAX_CANDIDATES_PER_RUN = 500

# Semantic-clustering parameters. Cosine threshold; higher = require
# closer paraphrases. 0.92 is conservative — "搜机票" vs "我要找航班"
# typically lands at 0.88-0.94 with multilingual sentence embedders.
DEFAULT_CLUSTER_THRESHOLD = 0.92

# Triage thresholds. Tunable per-pool eventually; for now globals.
CONFIDENT_TOP1 = 0.80
CONFIDENT_GAP = 0.10
UNCOVERED_TOP1 = 0.50

# How many cluster members the LLM is allowed to see (frequency-weighted
# token economy — the same intent rephrased 50 times is rarely worth more
# than 5 examples for the LLM).
LLM_MAX_MEMBERS = 5
# How many resources to feed into the LLM catalog (most relevant first
# by frequency of being in top-K).
LLM_CATALOG_SIZE = 60


_PII_PATTERNS = [
    (re.compile(r"\b\d{11,13}\b"), "<NUM>"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<EMAIL>"),
    (re.compile(r"\b\d{15}(\d{3}[\dXx])?\b"), "<ID>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    (re.compile(r"\b[a-fA-F0-9]{32,}\b"), "<TOKEN>"),
]
TEST_TRAFFIC_MARKERS = ("__test__", "<<test>>")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact_pii(text: str) -> str:
    out = text
    for pat, repl in _PII_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _normalize(text: str) -> str:
    """Cheap canonical surface form for fast pre-bucketing."""
    return re.sub(r"\s+", " ", text.strip().lower())


def _is_noise(text: str) -> bool:
    if not text:
        return True
    if len(text) < MIN_QUERY_LEN:
        return True
    if re.fullmatch(r"[\s\W\d_]+", text):
        return True
    low = text.lower()
    for m in TEST_TRAFFIC_MARKERS:
        if m in low:
            return True
    return False


def filter_entries(entries: list[dict], *,
                    existing_test_queries: set[str],
                    redact_pii: bool = True) -> list[dict]:
    out: list[dict] = []
    existing_norm = {_normalize(q) for q in existing_test_queries}
    for e in entries:
        q = (e.get("query") or "").strip()
        if not q or _is_noise(q):
            continue
        if redact_pii:
            q = _redact_pii(q)
        norm = _normalize(q)
        if norm in existing_norm:
            continue
        e2 = dict(e)
        e2["query"] = q
        e2["_normalized"] = norm
        out.append(e2)
    return out


# ----- Semantic clustering -----

def _cluster_by_cosine(items: list[dict], embedder, *,
                        threshold: float = DEFAULT_CLUSTER_THRESHOLD) -> list[list[dict]]:
    """Greedy union-find by cosine similarity.

    For N entries: encode once → for each pair compute cosine; build groups.
    O(N^2) — fine for N up to a few thousand which is the M2 scale. M3
    would switch to ANN for larger pools.

    Same-`_normalized` entries are pre-merged before encoding to save
    embedder calls (often 50% of input collapses here).
    """
    if not items:
        return []

    # Pre-merge by exact normalized form.
    pre_buckets: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        pre_buckets[it["_normalized"]].append(it)
    rep_items: list[dict] = []   # one representative per pre-bucket
    bucket_groups: list[list[dict]] = []
    for norm, group in pre_buckets.items():
        # Pick the highest-frequency surface form as the rep for this pre-bucket.
        rep = max(group, key=lambda it: 1)  # all same; just pick first
        rep_items.append(rep)
        bucket_groups.append(group)

    # Encode the reps in one batch (much cheaper than per-item).
    rep_texts = [r["query"] for r in rep_items]
    try:
        vecs = embedder.encode(rep_texts)
    except Exception:
        logger.exception("embedder.encode failed; falling back to exact dedup only")
        return bucket_groups

    vecs = np.asarray(vecs, dtype="float32")
    if vecs.ndim != 2 or len(vecs) != len(rep_items):
        logger.warning("embedder returned unexpected shape %s for %d reps", vecs.shape, len(rep_items))
        return bucket_groups

    # Normalize for cosine = dot.
    norms = np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-12
    nvecs = vecs / norms

    n = len(rep_items)
    parent = list(range(n))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj

    # Pairwise — for N=2000 this is 4M ops, runs in subseconds.
    sim = nvecs @ nvecs.T
    pairs = np.argwhere(sim >= threshold)
    for i, j in pairs:
        if i < j:
            union(int(i), int(j))

    groups_by_root: dict[int, list[dict]] = defaultdict(list)
    for i in range(n):
        groups_by_root[find(i)].extend(bucket_groups[i])

    return list(groups_by_root.values())


# ----- Aggregation per cluster -----

def _aggregate_cluster(items: list[dict]) -> dict:
    """Summary row for a single cluster (sequence of raw entries)."""
    # Pick the highest-frequency surface form as the rep_query.
    surface_counts = Counter(it["query"] for it in items)
    rep_query = surface_counts.most_common(1)[0][0]

    top1_rids: list[str] = []
    top1_scores: list[float] = []
    top2_scores: list[float] = []
    top1_to_score: dict[str, list[float]] = defaultdict(list)
    top1_name_by_rid: dict[str, str] = {}
    top_score_all: list[float] = []
    top_results_aggregate: dict[str, dict] = {}   # rid → {name, score_sum, count}
    timestamps: list[str] = []
    for it in items:
        ts = it.get("timestamp")
        if ts:
            timestamps.append(ts)
        results = it.get("results") or []
        if not results:
            continue
        top1 = results[0]
        rid = top1.get("resource_id")
        if rid:
            top1_rids.append(rid)
            top1_name_by_rid.setdefault(rid, top1.get("name") or "")
            if top1.get("score") is not None:
                top1_scores.append(float(top1["score"]))
                top1_to_score[rid].append(float(top1["score"]))
        top_score = it.get("top_score")
        if top_score is not None:
            top_score_all.append(float(top_score))
        if len(results) > 1 and results[1].get("score") is not None:
            top2_scores.append(float(results[1]["score"]))
        # Track all top-K resources we've seen for the LLM context.
        for r in results[:5]:
            rrid = r.get("resource_id")
            if not rrid:
                continue
            agg = top_results_aggregate.setdefault(rrid, {
                "name": r.get("name") or "",
                "score_sum": 0.0,
                "count": 0,
            })
            agg["score_sum"] += float(r.get("score") or 0.0)
            agg["count"] += 1

    top1_rid = None
    top1_resource_name = None
    if top1_rids:
        counter = Counter(top1_rids)
        top1_rid, _ = counter.most_common(1)[0]
        top1_resource_name = top1_name_by_rid.get(top1_rid, "")

    avg_top1 = sum(top1_scores) / len(top1_scores) if top1_scores else None
    avg_top2 = sum(top2_scores) / len(top2_scores) if top2_scores else None
    avg_top_score = sum(top_score_all) / len(top_score_all) if top_score_all else None
    score_gap = (avg_top1 - avg_top2) if (avg_top1 is not None and avg_top2 is not None) else None

    # Aggregated top-K for LLM: average score per resource within this cluster.
    top_k_for_llm = sorted(
        [
            {
                "resource_id": rid,
                "resource_name": agg["name"],
                "avg_score": agg["score_sum"] / max(agg["count"], 1),
                "count_in_topk": agg["count"],
            }
            for rid, agg in top_results_aggregate.items()
        ],
        key=lambda r: r["avg_score"], reverse=True,
    )[:5]

    return {
        "rep_query": rep_query,
        "frequency": len(items),
        "members": [s for s, _ in surface_counts.most_common(25)],
        "top1_resource_id": top1_rid,
        "top1_resource_name": top1_resource_name,
        "top1_score_avg": avg_top1,
        "top2_score_avg": avg_top2,
        "score_gap": score_gap,
        "top_score_avg": avg_top_score,
        "first_seen": min(timestamps) if timestamps else None,
        "last_seen": max(timestamps) if timestamps else None,
        "top_k_aggregate": top_k_for_llm,
    }


# ----- Triage -----

def _triage(summary: dict) -> str:
    """Return one of: confident | uncertain | uncovered | ambiguous."""
    top1 = summary.get("top1_score_avg")
    gap = summary.get("score_gap")
    if top1 is None:
        return "uncovered"
    if top1 < UNCOVERED_TOP1:
        return "uncovered"
    if gap is not None and gap < 0.05:
        return "ambiguous"
    if top1 >= CONFIDENT_TOP1 and (gap is None or gap >= CONFIDENT_GAP):
        return "confident"
    return "uncertain"


# ----- LLM labelling -----

def _build_catalog_block(store, *, focus_rids: list[str] | None = None,
                          max_size: int = LLM_CATALOG_SIZE) -> str:
    """Render the pool catalog for the LLM.

    `focus_rids` are the resources the cluster's top-K already pointed to —
    those go first because they're the realistic target candidates. The
    rest fill out the catalog up to `max_size` so the LLM knows the full
    space and can confidently say "none of these fit" when warranted.
    """
    focus = [str(r) for r in (focus_rids or []) if r]
    seen = set(focus)
    ordered = [r for r in focus if store.get_resource(r) is not None]
    for rid in store.resources.keys():
        if len(ordered) >= max_size:
            break
        if rid in seen:
            continue
        ordered.append(rid)
        seen.add(rid)

    lines = []
    for rid in ordered:
        r = store.get_resource(rid)
        if r is None:
            continue
        content_one_line = (r.content or "").replace("\n", " ").strip()
        if len(content_one_line) > 140:
            content_one_line = content_one_line[:137] + "…"
        lines.append(f"- {rid} · {r.name} · {content_one_line}")
    return "\n".join(lines) if lines else "(empty catalog)"


def _label_cluster_via_llm(prompt_store, store, summary: dict, *, top_n: int) -> dict | None:
    """Call mine_label_query. Returns sanitized label dict, or None on failure."""
    from app.llm_client import chat_json, LLMError
    members_block = "\n".join(f"- {m!r}" for m in (summary.get("members") or [])[:LLM_MAX_MEMBERS])
    top_k = summary.get("top_k_aggregate") or []
    if not top_k:
        top_block = "(no historical results — query consistently returned nothing)"
    else:
        top_block = "\n".join(
            f"#{i+1} avg_score={r['avg_score']:.3f} resource_id={r['resource_id']} name=\"{r['resource_name']}\""
            for i, r in enumerate(top_k)
        )
    catalog_block = _build_catalog_block(
        store,
        focus_rids=[r["resource_id"] for r in top_k],
    )

    sys, usr, temp = prompt_store.render("mine_label_query", {
        "rep_query": summary.get("rep_query", ""),
        "frequency": str(summary.get("frequency", 0)),
        "members_block": members_block or "- (no extra paraphrases)",
        "top_n": str(top_n),
        "top_results_block": top_block,
        "catalog_block": catalog_block,
    })
    try:
        result = chat_json(sys, usr, temperature=temp, expect="object", timeout=45,
                            prompt_id="mine_label_query", caller="mine")
    except LLMError as e:
        logger.warning("mine_label_query LLM call failed: %s", e)
        return None

    # Sanitize: target_resource_id must exist in the store, else null.
    target = result.get("target_resource_id")
    if isinstance(target, str) and target:
        if store.get_resource(target) is None:
            target = None
    else:
        target = None

    sng = result.get("suggested_new_resource") or {}
    if not isinstance(sng, dict):
        sng = {}

    return {
        "target_resource_id": target,
        "confidence": float(result.get("confidence") or 0.0),
        "reasoning": str(result.get("reasoning") or "").strip(),
        "is_new_intent": bool(result.get("is_new_intent", False)),
        "is_ambiguous": bool(result.get("is_ambiguous", False)),
        "suggested_new_resource": {
            "name_hint": str(sng.get("name_hint") or "").strip()[:60],
            "what_it_should_do": str(sng.get("what_it_should_do") or "").strip()[:600],
        } if sng.get("name_hint") or sng.get("what_it_should_do") else None,
    }


# ----- Build candidate records -----

def _build_candidates(summaries: list[dict], *,
                       run_id: str,
                       existing_pending_norms: set[str],
                       store=None,
                       prompt_store=None,
                       use_llm: bool = False,
                       top_n: int = 5) -> list[dict]:
    """Each summary → one candidate record (with triage + optional LLM label)."""
    now = _now_iso()
    out: list[dict] = []

    # Sort by frequency desc so we hit cap-budget on the most valuable ones.
    summaries.sort(key=lambda s: (s["frequency"], s.get("last_seen") or ""), reverse=True)

    for s in summaries[:MAX_CANDIDATES_PER_RUN]:
        if s["normalized"] in existing_pending_norms:
            continue
        triage = _triage(s)
        llm_label = None
        if use_llm and store is not None and prompt_store is not None and triage != "confident":
            # Only call LLM for non-confident clusters — confident ones
            # are auto-labelled with their historical top-1, no LLM needed.
            llm_label = _label_cluster_via_llm(prompt_store, store, s, top_n=top_n)

        # Decide the auto-suggested target the UI will pre-select.
        # Priority: LLM label → historical top-1 (when confident).
        suggested_rid = None
        if llm_label and llm_label.get("target_resource_id"):
            suggested_rid = llm_label["target_resource_id"]
        elif triage == "confident":
            suggested_rid = s.get("top1_resource_id")
        is_new_intent = bool(llm_label and llm_label.get("is_new_intent"))

        out.append({
            "id": uuid.uuid4().hex,
            "run_id": run_id,
            "status": "pending",
            "rep_query": s["rep_query"],
            "normalized": s["normalized"],
            "frequency": s["frequency"],
            "members": s["members"],
            "top1_resource_id": s.get("top1_resource_id") or "",
            "top1_resource_name": s.get("top1_resource_name") or "",
            "top1_score_avg": s.get("top1_score_avg"),
            "top2_score_avg": s.get("top2_score_avg"),
            "score_gap": s.get("score_gap"),
            "top_score_avg": s.get("top_score_avg"),
            "first_seen": s.get("first_seen"),
            "last_seen": s.get("last_seen"),
            "decision_resource_id": "",
            "created_at": now,
            # ---- M2 fields ----
            "triage": triage,
            "suggested_resource_id": suggested_rid or "",
            "is_new_intent": is_new_intent,
            "llm_label": llm_label,   # null when LLM was skipped
        })
    return out


def _aggregate_summaries_with_normalized(clusters: list[list[dict]]) -> list[dict]:
    """Aggregate each cluster + attach a stable `normalized` key for tray dedup.

    `normalized` here = the most-frequent member's surface form lowercased
    (cheap deterministic key). Different from M1's exact-string norm
    because two semantically-identical clusters with different surface
    reps would otherwise skip the dedup and double up.
    """
    summaries = []
    for cluster in clusters:
        if not cluster:
            continue
        s = _aggregate_cluster(cluster)
        s["normalized"] = _normalize(s["rep_query"])
        summaries.append(s)
    return summaries


def collect_existing_test_queries(store) -> set[str]:
    out: set[str] = set()
    for r in store.resources.values():
        for q in r.test_queries or []:
            if q:
                out.add(q)
    return out


def run_mining(*, store, global_backend, pool_id: str,
                window_days: int = 7,
                limit: int = 5000,
                redact_pii: bool = True,
                cluster_threshold: float = DEFAULT_CLUSTER_THRESHOLD,
                use_llm: bool = False,
                prompt_store=None) -> dict:
    """Full M2 pipeline.

    `use_llm=False` keeps the M1 behavior: filter → semantic-cluster →
    aggregate → triage (confident gets auto-suggested top-1, others get
    no llm_label). Cheap and instant.

    `use_llm=True` additionally calls `mine_label_query` for every
    non-confident cluster — pricier but turns the gray area into
    actionable labelled candidates and surfaces coverage gaps.
    """
    since_ts = (datetime.now(timezone.utc) - timedelta(days=max(1, window_days))).isoformat()

    raw = global_backend.load_recall_history(pool_id, limit=limit, since_ts=since_ts)
    raw_count = len(raw)
    existing_tqs = collect_existing_test_queries(store)
    filtered = filter_entries(raw, existing_test_queries=existing_tqs, redact_pii=redact_pii)

    # Semantic cluster (falls back to exact-dedup on embedder failure).
    clusters = _cluster_by_cosine(filtered, store.embedder, threshold=cluster_threshold)
    summaries = _aggregate_summaries_with_normalized(clusters)

    pending = global_backend.load_mine_candidates(pool_id, status="pending", limit=10000)
    existing_pending_norms = {p.get("normalized", "") for p in pending}

    run_id = uuid.uuid4().hex
    candidates = _build_candidates(
        summaries,
        run_id=run_id,
        existing_pending_norms=existing_pending_norms,
        store=store,
        prompt_store=prompt_store,
        use_llm=use_llm,
        top_n=5,
    )
    if candidates:
        global_backend.save_mine_candidates(pool_id, candidates)

    triage_counts: dict[str, int] = defaultdict(int)
    new_intent_count = 0
    llm_calls = 0
    for c in candidates:
        triage_counts[c["triage"]] = triage_counts.get(c["triage"], 0) + 1
        if c["is_new_intent"]:
            new_intent_count += 1
        if c["llm_label"] is not None:
            llm_calls += 1

    summary = {
        "run_id": run_id,
        "raw_count": raw_count,
        "after_filter": len(filtered),
        "groups": len(summaries),
        "new_candidates": len(candidates),
        "skipped_already_pending": max(0, len(summaries) - len(candidates)),
        "triage_counts": dict(triage_counts),
        "new_intent_count": new_intent_count,
        "llm_calls": llm_calls,
        "use_llm": use_llm,
        "cluster_threshold": cluster_threshold,
        "window_days": window_days,
        "since_ts": since_ts,
    }
    logger.info("Mining run %s: %s", run_id[:8], summary)
    return summary


# ----- Approve / Reject (unchanged from M1) -----

def approve_candidate(*, store, global_backend, audit_fn,
                       pool_id: str, candidate_id: str,
                       resource_id: str) -> tuple[bool, str]:
    candidates = global_backend.load_mine_candidates(pool_id, limit=10000)
    rec = next((c for c in candidates if c.get("id") == candidate_id), None)
    if rec is None:
        return False, "candidate not found"
    if rec.get("status") not in ("pending",):
        return False, f"candidate is {rec.get('status')}"

    rep = (rec.get("rep_query") or "").strip()
    freq = int(rec.get("frequency") or 1)
    run_id = rec.get("run_id") or ""

    # Negative path: user said "no resource matches this". We don't write
    # a test_query on any resource — instead we stamp a negative entry
    # in the test_metadata side table so eval can use it for FP-rate.
    if not resource_id:
        if rep:
            global_backend.upsert_test_metadata(pool_id, {
                "query": rep,
                "weight": freq,
                "is_negative": True,
                "source_run_id": run_id,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            })
        global_backend.update_mine_candidate(pool_id, candidate_id, {
            "status": "applied",
            "decision_resource_id": "",
            "decided_at": _now_iso(),
            "decision_reason": "negative_no_gt",
            "is_negative": True,
        })
        audit_fn(action="mine_candidate_negative_applied", target_id=candidate_id,
                 detail=f"Mined query {rep!r} stored as negative GT (freq={freq})")
        return True, "stored as negative GT"

    target = store.get_resource(resource_id)
    if target is None:
        return False, "target resource not found"
    if not rep:
        return False, "candidate has no rep_query"

    if rep in target.test_queries:
        # Already there — stamp/update weight without re-writing the resource.
        global_backend.upsert_test_metadata(pool_id, {
            "query": rep,
            "weight": freq,
            "is_negative": False,
            "source_run_id": run_id,
            "updated_at": _now_iso(),
        })
        global_backend.update_mine_candidate(pool_id, candidate_id, {
            "status": "applied",
            "decision_resource_id": resource_id,
            "decided_at": _now_iso(),
            "decision_reason": "already_present",
        })
        return True, "already present in test_queries (weight updated)"

    new_tqs = list(target.test_queries) + [rep]
    from app.models import ResourceUpdate
    store.update_resource(resource_id, ResourceUpdate(test_queries=new_tqs))
    global_backend.upsert_test_metadata(pool_id, {
        "query": rep,
        "weight": freq,
        "is_negative": False,
        "source_run_id": run_id,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    })
    global_backend.update_mine_candidate(pool_id, candidate_id, {
        "status": "applied",
        "decision_resource_id": resource_id,
        "decided_at": _now_iso(),
    })
    audit_fn(action="mine_candidate_applied", target_id=resource_id, target_name=target.name,
             detail=f"Mined query {rep!r} added to test_queries (freq={freq})")
    return True, "added to test_queries"


def reject_candidate(*, global_backend, audit_fn,
                      pool_id: str, candidate_id: str, note: str = "") -> bool:
    if not global_backend.update_mine_candidate(pool_id, candidate_id, {
        "status": "rejected",
        "decided_at": _now_iso(),
        "decision_reason": note or "user_rejected",
    }):
        return False
    audit_fn(action="mine_candidate_rejected", target_id=candidate_id, detail=note or "rejected")
    return True


# ----- M5: drift detection -----

def detect_drift(*, store, global_backend, pool_id: str,
                  window_days: int = 7,
                  limit: int = 5000,
                  cluster_threshold: float = DEFAULT_CLUSTER_THRESHOLD,
                  match_threshold: float = 0.88) -> dict:
    """Compare production query distribution to current test_queries.

    Returns three numbers + two example lists:

      `coverage`             frequency-weighted fraction of production
                              clusters whose rep_query has any test
                              query within cosine `match_threshold`.
                              1.0 = your test set perfectly mirrors what
                              users actually ask. Low = drift.

      `gap_clusters`         production clusters with NO matching test
                              query, sorted by frequency desc. Top of
                              this list = highest-impact missing test
                              coverage.

      `dead_test_queries`    test queries with NO matching production
                              cluster. Either the test set is testing
                              edge cases that don't actually happen,
                              or those user intents have shifted away.

    All thresholds are tunable. Costs ~one embed batch + N×M cosine.
    """
    since_ts = (datetime.now(timezone.utc) - timedelta(days=max(1, window_days))).isoformat()
    raw = global_backend.load_recall_history(pool_id, limit=limit, since_ts=since_ts)
    filtered = filter_entries(raw, existing_test_queries=set(), redact_pii=True)
    clusters = _cluster_by_cosine(filtered, store.embedder, threshold=cluster_threshold)
    summaries = _aggregate_summaries_with_normalized(clusters)

    # Existing test_queries (positives only — negatives are tested
    # separately via FP rate).
    existing_tqs = collect_existing_test_queries(store)
    test_queries = sorted(existing_tqs)

    if not summaries and not test_queries:
        return {
            "coverage": None,
            "weighted_coverage": None,
            "production_clusters": 0,
            "test_queries": 0,
            "matched_clusters": 0,
            "gap_clusters": [],
            "dead_test_queries": [],
            "match_threshold": match_threshold,
            "window_days": window_days,
            "since_ts": since_ts,
        }

    # Embed test_queries and production rep_queries together — same model
    # so cosine is meaningful. Reuse cached test_query vectors when we can.
    prod_texts = [s["rep_query"] for s in summaries]
    prod_freqs = [int(s["frequency"]) for s in summaries]

    # For test_queries: we could read their cached vectors from vector_db
    # via reconstruct_all, but the cleanest correctness path is to encode
    # them all (they're a small set vs production). M3 can optimize.
    try:
        prod_vecs = store.embedder.encode(prod_texts) if prod_texts else None
        test_vecs = store.embedder.encode(test_queries) if test_queries else None
    except Exception:
        logger.exception("drift: encode failed")
        return {
            "coverage": None, "weighted_coverage": None,
            "production_clusters": len(summaries),
            "test_queries": len(test_queries),
            "matched_clusters": 0,
            "gap_clusters": [], "dead_test_queries": [],
            "match_threshold": match_threshold,
            "window_days": window_days, "since_ts": since_ts,
            "error": "embed failed",
        }

    def _normalize_mat(v):
        if v is None or len(v) == 0:
            return None
        m = np.asarray(v, dtype="float32")
        n = np.linalg.norm(m, axis=1, keepdims=True) + 1e-12
        return m / n

    P = _normalize_mat(prod_vecs)
    T = _normalize_mat(test_vecs)

    matched_clusters = 0
    matched_weight = 0
    total_weight = sum(prod_freqs) if prod_freqs else 0
    gap_clusters: list[dict] = []
    if P is not None and T is not None and len(T) > 0:
        # For each prod cluster, the closest test query.
        sim_pt = P @ T.T   # (n_prod, n_test)
        best_idx = sim_pt.argmax(axis=1)
        best_sim = sim_pt.max(axis=1)
        for i, s in enumerate(summaries):
            if best_sim[i] >= match_threshold:
                matched_clusters += 1
                matched_weight += prod_freqs[i]
            else:
                gap_clusters.append({
                    "rep_query": s["rep_query"],
                    "frequency": prod_freqs[i],
                    "best_test_sim": float(best_sim[i]),
                    "best_test_query": test_queries[int(best_idx[i])],
                    "top1_resource_id": s.get("top1_resource_id"),
                    "top1_resource_name": s.get("top1_resource_name"),
                    "top_score_avg": s.get("top_score_avg"),
                })
    elif P is not None:
        # No test queries at all — every cluster is a gap.
        for i, s in enumerate(summaries):
            gap_clusters.append({
                "rep_query": s["rep_query"],
                "frequency": prod_freqs[i],
                "best_test_sim": 0.0,
                "best_test_query": None,
                "top1_resource_id": s.get("top1_resource_id"),
                "top1_resource_name": s.get("top1_resource_name"),
                "top_score_avg": s.get("top_score_avg"),
            })

    # Dead test queries: those whose best matching prod cluster is below
    # threshold (you're testing things nobody asks).
    dead_test_queries: list[dict] = []
    if P is not None and T is not None and len(P) > 0:
        sim_tp = T @ P.T   # (n_test, n_prod)
        best_idx_t = sim_tp.argmax(axis=1)
        best_sim_t = sim_tp.max(axis=1)
        for j, tq in enumerate(test_queries):
            if best_sim_t[j] < match_threshold:
                dead_test_queries.append({
                    "test_query": tq,
                    "best_prod_sim": float(best_sim_t[j]),
                    "best_prod_query": prod_texts[int(best_idx_t[j])],
                })
    elif T is not None and len(T) > 0:
        # No production traffic — every test query is "dead" relative to
        # this window. Surface that diagnostically.
        for tq in test_queries:
            dead_test_queries.append({
                "test_query": tq,
                "best_prod_sim": 0.0,
                "best_prod_query": None,
            })

    # Sort gap clusters by frequency desc (most impactful first), keep top 50.
    gap_clusters.sort(key=lambda g: g["frequency"], reverse=True)
    gap_clusters = gap_clusters[:50]
    # Sort dead test queries by sim asc (most stale first).
    dead_test_queries.sort(key=lambda d: d["best_prod_sim"])
    dead_test_queries = dead_test_queries[:50]

    coverage = (matched_clusters / len(summaries)) if summaries else None
    weighted_coverage = (matched_weight / total_weight) if total_weight else None

    return {
        "coverage": coverage,
        "weighted_coverage": weighted_coverage,
        "production_clusters": len(summaries),
        "test_queries": len(test_queries),
        "matched_clusters": matched_clusters,
        "gap_clusters": gap_clusters,
        "dead_test_queries": dead_test_queries,
        "match_threshold": match_threshold,
        "window_days": window_days,
        "since_ts": since_ts,
    }
