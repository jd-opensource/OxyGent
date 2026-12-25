"""L4 — Auto-pilot watcher + pipeline orchestrator.
See README.md (AI-assisted optimization) for the autopilot tick flow, breach rules, and safety boundaries.

Designed around three primitives:

    snapshot_kpis(pool)        ← takes a measurement, persists it, returns dict
    check_breaches(config, kpi_history)   ← rule engine, returns list of breached rules
    run_pipeline(pool, trigger)           ← Mine → Optimizer dry-run → Tray; full state machine

A scheduler in app/main.py calls `tick(pool_id)` every N minutes for every
pool that has autopilot enabled. tick() decides whether to take a fresh
KPI snapshot and whether to launch a pipeline.

Safety boundaries (preserved from L0–L3):
  - Pipelines are ALWAYS dry-run. Patches enter the Patch Tray. Humans
    approve before any descriptor / test_query is actually written.
  - Reflection cache: if a pipeline ran in the last `min_pipeline_gap_min`
    we don't run another regardless of breach severity.
  - Circuit breaker: N consecutive errored runs → autopilot pauses for
    `circuit_cooldown_min` minutes and surfaces an alert to the user.
  - Token / iteration budgets are honored (we lean on Optimizer's existing
    max_iterations + targets_per_iter caps).
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any

logger = logging.getLogger("oxysourcing.autopilot")

# Default config when the user has never touched autopilot for a pool.
# `enabled = False` is the bedrock safety: nothing happens until a human
# explicitly opts in on the Pools page.
DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    # Watcher cadence, minutes between ticks. The scheduler may run more
    # often globally; this is the per-pool "I won't snapshot more often
    # than this" cap.
    "snapshot_interval_min": 60,
    # KPI breach thresholds. Pipeline triggers when ANY rule fires.
    "rules": {
        "weighted_recall_at_n_below": 0.85,   # recall lower bound
        "weighted_fp_rate_above": 0.15,        # FP rate upper bound (0.0..1.0)
        "drift_weighted_coverage_below": 0.6,  # test set drift floor
        # All-of-N consecutive snapshots must breach before triggering —
        # avoids one-shot noise causing pipeline storms.
        "breach_consecutive_n": 2,
    },
    # Pipeline pacing.
    "min_pipeline_gap_min": 360,    # don't run another pipeline within 6h
    "circuit_cooldown_min": 720,    # 12h pause after N consecutive failures
    "circuit_consecutive_failures": 3,
    # What the pipeline does — currently fixed (mining + optimizer dry-run);
    # config knobs let users disable individual stages.
    "stages": {
        "mining": {"enabled": True, "window_days": 7, "limit": 5000, "use_llm": False},
        "optimizer_dry_run": {"enabled": True, "top_n": 5, "max_iterations": 2,
                                "targets_per_iter": 3, "goal_recall": 0.9},
    },
    "eval_top_n": 5,
    "eval_fp_threshold": 0.65,
    # Outbound notifications. Each entry shape:
    #   {"name": str, "url": str, "format": "slack"|"lark"|"dingtalk"|"generic",
    #    "events": ["breach", "pipeline_succeeded", "circuit_broken"]}
    # See app/notifications.py for the dispatch / formatting layer.
    "notifications": {
        "webhooks": [],
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utcnow():
    return datetime.now(timezone.utc)


def get_or_default_config(global_backend, pool_id: str) -> dict:
    """Read config from ES, merging in defaults for any missing keys."""
    persisted = global_backend.load_autopilot_config(pool_id) or {}
    return _merge_defaults(persisted, DEFAULT_CONFIG)


def _merge_defaults(stored: dict, defaults: dict) -> dict:
    """Deep-merge: stored overrides defaults, missing keys come from defaults."""
    out = dict(defaults)
    for k, v in (stored or {}).items():
        if k in defaults and isinstance(defaults[k], dict) and isinstance(v, dict):
            out[k] = _merge_defaults(v, defaults[k])
        else:
            out[k] = v
    return out


# ------------- KPI snapshot -------------

def snapshot_kpis(*, store, global_backend, pool_id: str, config: dict) -> dict:
    """Take one fresh measurement of recall / fp / drift and persist it.

    Returns the snapshot dict. Errors are caught per-metric so a transient
    failure on one signal doesn't lose the others.
    """
    eval_top_n = int(config.get("eval_top_n", 5))
    fp_threshold = float(config.get("eval_fp_threshold", 0.65))

    # 1. Eval — load weights + negatives from test_metadata.
    weighted_recall = None
    weighted_fp = None
    total_queries = 0
    total_negatives = 0
    try:
        test_meta = global_backend.load_test_metadata(pool_id)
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
        result = store.run_evaluation(
            top_n=eval_top_n,
            weights=weights,
            negative_queries=negatives,
            fp_threshold=fp_threshold,
        )
        weighted_recall = result.weighted_recall_at_n
        weighted_fp = result.weighted_fp_rate
        total_queries = result.total_queries
        total_negatives = len(result.negative_cases or [])
    except Exception as e:
        logger.exception("autopilot eval snapshot failed for %s: %s", pool_id, e)

    # 2. Drift — only meaningful if there's both production traffic and a test set.
    drift_weighted_coverage = None
    drift_gaps = 0
    try:
        from app.mine import detect_drift
        drift = detect_drift(
            store=store,
            global_backend=global_backend,
            pool_id=pool_id,
            window_days=int(config.get("stages", {}).get("mining", {}).get("window_days", 7)),
            limit=2000,
        )
        drift_weighted_coverage = drift.get("weighted_coverage")
        drift_gaps = len(drift.get("gap_clusters") or [])
    except Exception as e:
        logger.exception("autopilot drift snapshot failed for %s: %s", pool_id, e)

    snapshot = {
        "timestamp": _now_iso(),
        "weighted_recall_at_n": weighted_recall,
        "weighted_fp_rate": weighted_fp,
        "drift_weighted_coverage": drift_weighted_coverage,
        "total_queries": total_queries,
        "total_negatives": total_negatives,
        "drift_gap_count": drift_gaps,
        "eval_top_n": eval_top_n,
    }
    try:
        global_backend.save_kpi_snapshot(pool_id, snapshot)
    except Exception as e:
        logger.exception("autopilot snapshot save failed for %s: %s", pool_id, e)
    return snapshot


# ------------- Breach detection -------------

def check_breaches(config: dict, snapshots: list[dict]) -> list[dict]:
    """Return the list of breached rules.

    A rule fires when the latest `breach_consecutive_n` snapshots ALL
    breach the threshold. Avoids triggering on one-off noise.
    """
    rules = config.get("rules") or {}
    n = int(rules.get("breach_consecutive_n", 2))
    if not snapshots or n < 1:
        return []
    # snapshots are oldest-first when loaded; we want the most recent N.
    recent = snapshots[-n:]
    if len(recent) < n:
        return []

    breached: list[dict] = []

    def _all(field: str, predicate) -> bool:
        for s in recent:
            v = s.get(field)
            if v is None or not predicate(v):
                return False
        return True

    # Recall lower bound
    threshold = rules.get("weighted_recall_at_n_below")
    if threshold is not None and _all("weighted_recall_at_n", lambda v: v < float(threshold)):
        latest = recent[-1].get("weighted_recall_at_n")
        breached.append({
            "rule": "weighted_recall_at_n_below",
            "threshold": float(threshold),
            "latest": latest,
            "consecutive": n,
        })

    # FP rate upper bound
    threshold = rules.get("weighted_fp_rate_above")
    if threshold is not None and _all("weighted_fp_rate", lambda v: v > float(threshold)):
        latest = recent[-1].get("weighted_fp_rate")
        breached.append({
            "rule": "weighted_fp_rate_above",
            "threshold": float(threshold),
            "latest": latest,
            "consecutive": n,
        })

    # Drift coverage floor
    threshold = rules.get("drift_weighted_coverage_below")
    if threshold is not None and _all("drift_weighted_coverage", lambda v: v < float(threshold)):
        latest = recent[-1].get("drift_weighted_coverage")
        breached.append({
            "rule": "drift_weighted_coverage_below",
            "threshold": float(threshold),
            "latest": latest,
            "consecutive": n,
        })

    return breached


# ------------- Pipeline execution -------------

def run_pipeline(*, store, global_backend, prompt_store, audit_fn,
                  pool_id: str, config: dict, trigger: str,
                  trigger_detail: dict | None = None) -> dict:
    """Run the autopilot pipeline once: mining → optimizer dry-run.

    Pipeline ALWAYS leaves descriptors untouched. Mining outputs go to
    the mine_candidates tray; optimizer outputs go to the patch_tray.
    The user reviews both before anything hits production.

    Returns the run record (also persisted to autopilot_runs index).
    """
    run_id = uuid.uuid4().hex
    started = _now_iso()
    run_record: dict[str, Any] = {
        "id": run_id,
        "status": "running",
        "trigger": trigger,
        "trigger_detail": trigger_detail or {},
        "started_at": started,
        "stages": [],
    }
    global_backend.save_autopilot_run(pool_id, run_record)
    audit_fn(action="autopilot_pipeline_started", target_id=run_id,
             detail=f"trigger={trigger}")

    stages = config.get("stages") or {}
    error: str | None = None

    # ----- Stage 1: Mining -----
    mining_cfg = stages.get("mining") or {}
    if mining_cfg.get("enabled", True):
        from app.mine import run_mining
        try:
            mining_result = run_mining(
                store=store,
                global_backend=global_backend,
                pool_id=pool_id,
                window_days=int(mining_cfg.get("window_days", 7)),
                limit=int(mining_cfg.get("limit", 5000)),
                redact_pii=bool(mining_cfg.get("redact_pii", True)),
                cluster_threshold=float(mining_cfg.get("cluster_threshold", 0.92)),
                use_llm=bool(mining_cfg.get("use_llm", False)),
                prompt_store=prompt_store,
            )
            run_record["stages"].append({
                "name": "mining",
                "ok": True,
                "summary": mining_result,
            })
        except Exception as e:
            logger.exception("autopilot mining failed for %s", pool_id)
            run_record["stages"].append({
                "name": "mining",
                "ok": False,
                "error": str(e),
            })
            error = f"mining: {e}"

    # ----- Stage 2: Optimizer dry-run -----
    # We DON'T run real optimizer (which would write to patch tray with
    # status=pending). Instead we run the existing optimizer in dry_run
    # mode to surface the diagnoses without queueing patches. The user
    # can rerun manually if they want patches in the tray.
    #
    # Rationale: a fully unattended L4 dropping 50 patches into the tray
    # every night creates a notification flood. Dry-run is the safer
    # default; user toggles it off if they want auto-queued patches.
    optimizer_cfg = stages.get("optimizer_dry_run") or {}
    if error is None and optimizer_cfg.get("enabled", True):
        try:
            opt_summary = _run_optimizer_dry_in_autopilot(
                store=store,
                global_backend=global_backend,
                prompt_store=prompt_store,
                audit_fn=audit_fn,
                pool_id=pool_id,
                opt_cfg=optimizer_cfg,
            )
            run_record["stages"].append({
                "name": "optimizer_dry_run",
                "ok": True,
                "summary": opt_summary,
            })
        except Exception as e:
            logger.exception("autopilot optimizer failed for %s", pool_id)
            run_record["stages"].append({
                "name": "optimizer_dry_run",
                "ok": False,
                "error": str(e),
            })
            error = f"optimizer: {e}"

    # ----- Finalize -----
    run_record["status"] = "failed" if error else "completed"
    run_record["error"] = error
    run_record["ended_at"] = _now_iso()
    global_backend.save_autopilot_run(pool_id, run_record)
    audit_fn(action="autopilot_pipeline_finished", target_id=run_id,
             detail=f"status={run_record['status']}"
                    + (f" error={error}" if error else ""))
    return run_record


def _run_optimizer_dry_in_autopilot(*, store, global_backend, prompt_store, audit_fn,
                                       pool_id: str, opt_cfg: dict) -> dict:
    """Drive the optimizer's generator to completion, capturing only the
    summary event. We bypass SSE — autopilot doesn't need a live stream.
    """
    from app.optimizer import run_optimizer
    gen = run_optimizer(
        store=store,
        prompt_store=prompt_store,
        global_backend=global_backend,
        pool_id=pool_id,
        audit_fn=audit_fn,
        is_disconnected=lambda: False,
        goal_recall=opt_cfg.get("goal_recall"),
        goal_mrr=opt_cfg.get("goal_mrr"),
        top_n=int(opt_cfg.get("top_n", 5)),
        max_iterations=int(opt_cfg.get("max_iterations", 2)),
        targets_per_iter=int(opt_cfg.get("targets_per_iter", 3)),
        allow_remove=bool(opt_cfg.get("allow_remove", True)),
        allow_promote=bool(opt_cfg.get("allow_promote", True)),
        dry_run=True,   # NEVER auto-apply
    )
    final = None
    diagnosed = 0
    proposed = 0
    for ev in gen:
        et = ev.get("type")
        if et == "case_diagnosed":
            diagnosed += 1
            proposed += int(ev.get("patches_n", 0))
        elif et == "run_finished":
            final = ev
    return {
        "diagnosed": diagnosed,
        "proposed": proposed,
        "final": final or {},
    }


# ------------- Single tick (top-level entry point) -------------

def _is_in_circuit_cooldown(runs: list[dict], cooldown_min: int) -> bool:
    """Look at recent autopilot_runs and decide if we're still cooling down."""
    if not runs:
        return False
    # Runs are most-recent-first.
    most_recent = runs[0]
    if most_recent.get("status") == "circuit_broken":
        ended = most_recent.get("ended_at") or most_recent.get("started_at")
        if not ended:
            return False
        try:
            ended_dt = datetime.fromisoformat(ended)
        except Exception:
            return False
        if (_utcnow() - ended_dt).total_seconds() < cooldown_min * 60:
            return True
    return False


def _consecutive_failures(runs: list[dict], n: int) -> bool:
    if len(runs) < n:
        return False
    return all((r.get("status") == "failed") for r in runs[:n])


def _has_recent_pipeline(runs: list[dict], gap_min: int) -> bool:
    """True if a pipeline run started within the last gap_min minutes.

    Scans all recent runs (not just top) because a 'circuit_broken' marker
    can shadow the actual last real run.
    """
    if not runs:
        return False
    cutoff = _utcnow() - timedelta(minutes=gap_min)
    for r in runs:
        # Look at real pipeline runs (mining/optimizer) — i.e. those with
        # at least one "stage". Synthetic markers like circuit_broken won't
        # have stages.
        if not r.get("stages"):
            continue
        started = r.get("started_at")
        if not started:
            continue
        try:
            started_dt = datetime.fromisoformat(started)
        except Exception:
            continue
        if started_dt >= cutoff:
            return True
    return False


def tick(*, store, global_backend, prompt_store, audit_fn, pool_id: str) -> dict:
    """One watchdog cycle for one pool.

    Decides whether to:
      1. snapshot KPIs (rate-limited by snapshot_interval_min)
      2. trigger pipeline (when breaches exist + reflection allows)

    Returns a dict describing what happened — useful for tests and the
    "Run Now" diagnostic endpoint.
    """
    config = get_or_default_config(global_backend, pool_id)
    out: dict[str, Any] = {
        "pool_id": pool_id,
        "enabled": bool(config.get("enabled")),
        "snapshot_taken": False,
        "snapshot": None,
        "breaches": [],
        "pipeline_run": None,
        "skip_reason": None,
    }
    if not config.get("enabled"):
        out["skip_reason"] = "autopilot disabled"
        return out

    # 0. Circuit breaker check.
    runs = global_backend.load_autopilot_runs(pool_id, limit=10)
    if _is_in_circuit_cooldown(runs, int(config.get("circuit_cooldown_min", 720))):
        out["skip_reason"] = "circuit cooldown active"
        return out
    if _consecutive_failures(runs, int(config.get("circuit_consecutive_failures", 3))):
        # Insert a circuit_broken marker so future ticks see the cooldown
        # window starting now.
        marker_id = uuid.uuid4().hex
        global_backend.save_autopilot_run(pool_id, {
            "id": marker_id,
            "status": "circuit_broken",
            "trigger": "auto_circuit_breaker",
            "started_at": _now_iso(),
            "ended_at": _now_iso(),
            "stages": [],
            "error": "Tripped circuit breaker after consecutive failures.",
        })
        audit_fn(action="autopilot_circuit_broken", target_id=marker_id,
                 detail=f"After {config.get('circuit_consecutive_failures')} consecutive failures, autopilot paused.")
        # Notify subscribers — this is the most-actionable event the autopilot
        # emits, so it should fire before we early-return.
        try:
            from app.notifications import dispatch_event
            webhooks = ((config.get("notifications") or {}).get("webhooks") or [])
            if webhooks:
                pool_name = ""
                try:
                    pools = global_backend.load_pools() or {}
                    pool_obj = pools.get(pool_id) or {}
                    pool_name = (pool_obj.get("name") if isinstance(pool_obj, dict) else "") or ""
                except Exception:
                    pass
                dispatch_event(
                    event_kind="circuit_broken",
                    payload={
                        "pool_id": pool_id,
                        "error": "Tripped circuit breaker after consecutive failures.",
                        "consecutive_failures": int(config.get("circuit_consecutive_failures", 3)),
                    },
                    webhooks=webhooks,
                    pool_name=pool_name,
                )
        except Exception:
            pass
        out["skip_reason"] = "circuit breaker tripped just now"
        return out

    # 1. Take a snapshot if it's time.
    snap_interval = int(config.get("snapshot_interval_min", 60))
    snapshots = global_backend.load_kpi_snapshots(pool_id, limit=20)
    last_ts = snapshots[-1].get("timestamp") if snapshots else None
    take_snapshot = True
    if last_ts:
        try:
            last_dt = datetime.fromisoformat(last_ts)
            if (_utcnow() - last_dt).total_seconds() < snap_interval * 60:
                take_snapshot = False
        except Exception:
            take_snapshot = True
    if take_snapshot:
        snap = snapshot_kpis(store=store, global_backend=global_backend,
                              pool_id=pool_id, config=config)
        out["snapshot_taken"] = True
        out["snapshot"] = snap
        # Refresh local list with the new snapshot at the end.
        snapshots = snapshots + [snap]

    # 2. Check for breaches.
    breaches = check_breaches(config, snapshots)
    out["breaches"] = breaches
    if not breaches:
        out["skip_reason"] = "no breach"
        return out

    # 3. Reflection: don't run if we just ran.
    pipeline_will_run = not _has_recent_pipeline(runs, int(config.get("min_pipeline_gap_min", 360)))

    # 3a. Outbound webhook notifications. Best-effort — never blocks the
    # autopilot loop. Dispatch BEFORE the pipeline so chat receivers see
    # the breach even if the pipeline itself errors out a few seconds in.
    try:
        from app.notifications import dispatch_event
        webhooks = ((config.get("notifications") or {}).get("webhooks") or [])
        if webhooks:
            pool_obj = None
            try:
                from app.pool import PoolManager  # only for type hint
                # The pool_name is nice-to-have for chat formatting; pull
                # it from the global backend without blocking.
                pools = global_backend.load_pools() or {}
                pool_obj = pools.get(pool_id) or {}
            except Exception:
                pool_obj = {}
            results = dispatch_event(
                event_kind="breach",
                payload={
                    "pool_id": pool_id,
                    "breaches": breaches,
                    "pipeline_will_run": pipeline_will_run,
                    "snapshot": snapshots[-1] if snapshots else None,
                },
                webhooks=webhooks,
                pool_name=(pool_obj.get("name") if isinstance(pool_obj, dict) else "") or "",
            )
            out["webhook_results"] = results
            for r in results:
                audit_fn(action="autopilot_webhook" + ("_ok" if r.get("ok") else "_fail"),
                         target_id="", target_name=r.get("name", ""),
                         detail=r.get("error") or f"HTTP {r.get('status_code', '?')}")
    except Exception:
        logger.exception("notification dispatch failed")

    if not pipeline_will_run:
        out["skip_reason"] = "recent pipeline within min gap"
        return out

    # 4. Run pipeline.
    run = run_pipeline(
        store=store,
        global_backend=global_backend,
        prompt_store=prompt_store,
        audit_fn=audit_fn,
        pool_id=pool_id,
        config=config,
        trigger="kpi_breach",
        trigger_detail={"breaches": breaches},
    )
    out["pipeline_run"] = {
        "id": run.get("id"),
        "status": run.get("status"),
        "stages": run.get("stages"),
    }
    # 5. Pipeline-finished webhook (best-effort, same pattern as breach).
    try:
        from app.notifications import dispatch_event
        webhooks = ((config.get("notifications") or {}).get("webhooks") or [])
        kind = "pipeline_succeeded" if run.get("status") == "completed" else "pipeline_finished"
        if webhooks:
            pool_obj = {}
            try:
                pools = global_backend.load_pools() or {}
                pool_obj = pools.get(pool_id) or {}
            except Exception:
                pool_obj = {}
            patches_queued = 0
            for stage in (run.get("stages") or []):
                if stage.get("name") == "optimizer_dry_run":
                    # The stage stores its result under "summary" (see
                    # run_pipeline below), and the optimizer summary's
                    # "proposed" field is the patch count we want.
                    summary = stage.get("summary") or {}
                    patches_queued = int(summary.get("proposed") or 0)
            dispatch_event(
                event_kind=kind,
                payload={
                    "pool_id": pool_id,
                    "trigger": run.get("trigger"),
                    "stages": run.get("stages") or [],
                    "patches_queued": patches_queued,
                    "status": run.get("status"),
                },
                webhooks=webhooks,
                pool_name=(pool_obj.get("name") if isinstance(pool_obj, dict) else "") or "",
            )
    except Exception:
        logger.exception("post-pipeline notification failed")
    return out


# ------------- Brief generation -------------

def build_brief(*, global_backend, pool_id: str, since_hours: int = 24) -> dict:
    """Roll up everything autopilot did in the last N hours.

    What the user sees:
      - Newest KPI vs the snapshot from N hours ago (deltas)
      - Most recent pipeline runs (status + key stats)
      - Pending tray counts (mine candidates + patches awaiting review)
      - Active rule breaches if any
    """
    since_ts = (_utcnow() - timedelta(hours=since_hours)).isoformat()
    snapshots = global_backend.load_kpi_snapshots(pool_id, since_ts=since_ts, limit=200)
    full = global_backend.load_kpi_snapshots(pool_id, limit=200)

    latest = snapshots[-1] if snapshots else (full[-1] if full else None)
    earliest_in_window = snapshots[0] if snapshots else None

    def _delta(field: str):
        if not latest or not earliest_in_window:
            return None
        a = earliest_in_window.get(field)
        b = latest.get(field)
        if a is None or b is None:
            return None
        return b - a

    runs = global_backend.load_autopilot_runs(pool_id, limit=10)
    pending_patches = global_backend.load_patches(pool_id, status="pending")
    pending_mine = global_backend.load_mine_candidates(pool_id, status="pending", limit=2000)
    config = get_or_default_config(global_backend, pool_id)
    active_breaches = check_breaches(config, full)

    return {
        "pool_id": pool_id,
        "since_hours": since_hours,
        "config_enabled": bool(config.get("enabled")),
        "latest_kpis": latest,
        "kpi_deltas_in_window": {
            "weighted_recall_at_n": _delta("weighted_recall_at_n"),
            "weighted_fp_rate": _delta("weighted_fp_rate"),
            "drift_weighted_coverage": _delta("drift_weighted_coverage"),
        },
        "active_breaches": active_breaches,
        "recent_runs": runs[:5],
        "pending_patches_count": len(pending_patches),
        "pending_mine_candidates_count": len(pending_mine),
    }
