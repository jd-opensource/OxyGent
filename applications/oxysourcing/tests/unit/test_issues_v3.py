"""Regression tests for previously fixed edge cases."""
from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from app.models import ResourceCreate


# -- #24 _evaluate_negatives reads the same snapshot as the positive path ---

def test_evaluate_negatives_uses_passed_snapshot(empty_store):
    """When called from run_evaluation the negative path should read the
    snapshot dict, not the live store, so concurrent CRUD doesn't desync the
    two halves."""
    store, *_ = empty_store
    store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["alpha"], candidates=[], test_queries=["q"], custom={},
    ))
    cases = store._evaluate_negatives(
        [{"query": "alpha", "weight": 1}],
        fp_threshold=0.0,
        resources_snapshot={},
        mapping_snapshot={},
    )
    assert len(cases) == 1
    # No FP because the snapshot is empty even though the live store has
    # a matching descriptor.
    assert cases[0].top1_score is None
    assert cases[0].is_false_positive is False


# -- #26 ab_test_descriptors releases the lock during I/O ------------------

def test_ab_test_descriptors_releases_lock_during_encode(empty_store):
    store, embedder, _, _ = empty_store
    r = store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["alpha"], candidates=["beta"],
        test_queries=["alpha query"], custom={},
    ))
    original = embedder.encode
    lock_states = []

    def _spy(texts):
        lock_states.append(store._lock.locked())
        return original(texts)

    embedder.encode = _spy
    out = store.ab_test_descriptors(r.id, candidate_descriptors=None, top_n=5)
    assert out and "group_a" in out
    assert lock_states and not any(lock_states)


# -- #27 scan_cross_resource_issues releases the lock during I/O -----------

def test_scan_releases_lock_during_reconstruct(empty_store):
    store, *_ = empty_store
    for i in range(3):
        store.add_resource(ResourceCreate(
            name=f"r{i}", content="x", notes="", tags=[],
            descriptors=["shared text"], candidates=[],
            test_queries=[], custom={},
        ))

    original = store.vector_db.reconstruct_all
    lock_states = []

    def _spy():
        lock_states.append(store._lock.locked())
        return original()

    store.vector_db.reconstruct_all = _spy
    issues = store.scan_cross_resource_issues(similarity_threshold=0.5)
    assert isinstance(issues, list)
    assert lock_states == [False]


# -- #28 add_descriptors / add_test_queries ignore blank entries -----------

def test_add_descriptors_skips_blank_entries(empty_store):
    store, *_ = empty_store
    r = store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["real"], candidates=[], test_queries=[], custom={},
    ))
    before = len(r.descriptors)
    updated = store.add_descriptors(r.id, ["", "   ", "another"])
    assert len(updated.descriptors) == before + 1
    assert "another" in updated.descriptors
    assert "" not in updated.descriptors
    assert "   " not in updated.descriptors


def test_add_test_queries_skips_blank_entries(empty_store):
    store, *_ = empty_store
    r = store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["d"], candidates=[], test_queries=["existing"], custom={},
    ))
    updated = store.add_test_queries(r.id, ["", "  ", "fresh"])
    assert "fresh" in updated.test_queries
    assert "" not in updated.test_queries


# -- #31 circuit_broken event dispatches a webhook -------------------------

def test_circuit_broken_dispatches_webhook(monkeypatch):
    from app import autopilot as ap
    from app import notifications

    monkeypatch.setattr(notifications, "validate_url_ssrf", lambda url: None)

    fake_runs = [
        {"id": str(i), "status": "failed", "started_at": "2026-06-12T00:00:00Z",
         "ended_at": "2026-06-12T00:01:00Z", "stages": []}
        for i in range(3)
    ]

    class _GB:
        def load_autopilot_runs(self, pool_id, limit=10):
            return fake_runs
        def save_autopilot_run(self, pool_id, run):
            pass
        def load_pools(self):
            return {"p1": {"name": "checkout"}}

    captures: list[dict] = []

    def _fake_post(url, json=None, timeout=None, **kw):
        captures.append({"url": url, "body": json})
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "ok"
        return resp

    monkeypatch.setattr(notifications.httpx, "post", _fake_post)
    monkeypatch.setattr(ap, "_is_in_circuit_cooldown", lambda runs, m: False)
    monkeypatch.setattr(ap, "_consecutive_failures", lambda runs, n: True)

    config = {
        "enabled": True,
        "circuit_consecutive_failures": 3,
        "circuit_cooldown_min": 720,
        "notifications": {
            "webhooks": [{
                "name": "ops", "url": "https://hook/ops",
                "format": "generic", "events": ["circuit_broken"],
            }],
        },
    }
    monkeypatch.setattr(ap, "get_or_default_config", lambda gb, pid: config)

    out = ap.tick(
        store=MagicMock(),
        global_backend=_GB(),
        prompt_store=MagicMock(),
        audit_fn=lambda **kw: None,
        pool_id="p1",
    )
    assert out["skip_reason"] == "circuit breaker tripped just now"
    assert len(captures) == 1
    assert captures[0]["url"] == "https://hook/ops"
    assert captures[0]["body"]["event"] == "circuit_broken"


# -- #32 Sandbox.prepare iterates a snapshot, not the live store -----------

def test_sandbox_prepare_tolerates_concurrent_resource_changes(empty_store):
    from app.optimizer_sandbox import Sandbox

    store, *_ = empty_store
    for i in range(10):
        store.add_resource(ResourceCreate(
            name=f"r{i}", content="x", notes="", tags=[],
            descriptors=[f"d{i}"], candidates=[],
            test_queries=[f"q{i}"], custom={},
        ))

    stop = threading.Event()

    def _churn():
        i = 0
        while not stop.is_set():
            try:
                r = store.add_resource(ResourceCreate(
                    name=f"churn_{i}", content="x", notes="", tags=[],
                    descriptors=["x"], candidates=[],
                    test_queries=["x"], custom={},
                ))
                store.delete_resource(r.id)
                i += 1
            except Exception:
                pass

    t = threading.Thread(target=_churn, daemon=True)
    t.start()
    try:
        for _ in range(10):
            sb = Sandbox(store)
            sb.prepare()
            assert sb.total_queries >= 0
    finally:
        stop.set()
        t.join(timeout=2)


# -- #36 viz warmup task is saved + cancelled (source-level guardrail) ----

def test_viz_warmup_task_is_tracked():
    """The lifespan should keep a reference to the viz warmup task and
    cancel it on shutdown, mirroring the autopilot task pattern."""
    import app.main as main
    src = open(main.__file__).read()
    assert "viz_task = asyncio.create_task(_warm_viz_bg())" in src
    assert "viz_task.cancel()" in src
