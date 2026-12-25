"""Regression tests for previously fixed Python-side bugs."""
from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from app.models import ResourceCreate
from app import notifications
from app.notifications import _human_summary


# -- #13 _persist_recall_counts must tolerate concurrent delete --------------

def test_persist_recall_counts_after_delete_does_not_raise(empty_store):
    """Reproduces the race: recall() drops the lock before persist; if the
    resource is deleted in that window, persist must skip it cleanly rather
    than KeyError."""
    store, *_ = empty_store
    r = store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["d1"], candidates=[], test_queries=[], custom={},
    ))
    # Call recall() — it bumps recall_count and persists. Now we manually
    # invoke the persist helper after deleting the resource — the bug would
    # raise KeyError; the fix returns silently.
    store.recall("d1", top_k=1)
    store.delete_resource(r.id)
    store._persist_recall_counts({r.id})  # must NOT raise


# -- #14 run_evaluation iterates a snapshot, not the live dict ---------------

def test_run_evaluation_tolerates_concurrent_resource_creation(empty_store):
    """Mutate self.resources mid-iteration and confirm run_evaluation doesn't
    raise `dictionary changed size during iteration`."""
    store, *_ = empty_store
    for i in range(5):
        store.add_resource(ResourceCreate(
            name=f"r{i}", content="x", notes="", tags=[],
            descriptors=[f"d{i}"], candidates=[],
            test_queries=[f"q{i}"], custom={},
        ))

    # Spawn a thread that adds + removes resources concurrently.
    stop = threading.Event()
    def _churn():
        i = 0
        while not stop.is_set():
            try:
                r = store.add_resource(ResourceCreate(
                    name=f"churn_{i}", content="x", notes="", tags=[],
                    descriptors=["x"], candidates=[], test_queries=[], custom={},
                ))
                store.delete_resource(r.id)
                i += 1
            except Exception:
                pass

    t = threading.Thread(target=_churn, daemon=True)
    t.start()
    try:
        for _ in range(20):
            resp = store.run_evaluation(top_n=3)
            assert resp.total_queries >= 0
    finally:
        stop.set()
        t.join(timeout=2)


# -- #15 nearest_descriptors recall_count must dedupe by resource ------------

def test_nearest_descriptors_recall_count_increments_once_per_resource(empty_store):
    store, *_ = empty_store
    r = store.add_resource(ResourceCreate(
        name="email", content="x", notes="", tags=[],
        descriptors=["send email", "compose email", "email someone"],
        candidates=[], test_queries=[], custom={},
    ))
    before = store.get_resource(r.id).recall_count
    store.nearest_descriptors("send email", top_k=5)
    after = store.get_resource(r.id).recall_count
    # Even though multiple descriptors of `email` likely entered top-5,
    # recall_count should bump by exactly 1 (matching recall()'s contract).
    assert after - before == 1


# -- #16 _retype_vector swaps the Vearch doc rather than mutating in place ---

def test_convert_descriptor_to_test_query_replaces_vearch_doc(empty_store):
    store, embedder, vec, _ = empty_store
    r = store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["alpha", "beta"], candidates=[],
        test_queries=[], custom={},
    ))
    desc_vids_before = [vid for vid, m in store.vector_mapping.items()
                          if m.resource_id == r.id and m.vec_type == "descriptor"]
    assert len(desc_vids_before) == 2

    store.convert_descriptor_to_test_query(r.id, 0)

    # The vec_type should be 'test_query' for the surviving text and the
    # mapping should reflect the new vid (i.e. the old vid gone, a new vid
    # present).
    desc_vids_after = [vid for vid, m in store.vector_mapping.items()
                         if m.resource_id == r.id and m.vec_type == "descriptor"]
    tq_vids_after = [vid for vid, m in store.vector_mapping.items()
                       if m.resource_id == r.id and m.vec_type == "test_query"]
    assert len(desc_vids_after) == 1
    assert len(tq_vids_after) == 1
    # The new test_query vid must NOT be one of the original descriptor vids
    # — that would be the "in-place mutation" bug.
    assert tq_vids_after[0] not in desc_vids_before


# -- #17 VearchVectorDB.total tolerates null doc_num (pure unit test) --------

def test_vearch_total_handles_null_doc_num(monkeypatch):
    """Reproduce a Vearch response where doc_num is explicitly null — both at
    the data level and per-partition — and confirm we don't TypeError."""
    import httpx
    from app.vector_db import VearchVectorDB

    class _Resp:
        def json(self):
            return {
                "msg": "success",
                "data": {
                    "doc_num": None,
                    "partitions": [{"doc_num": None}, {"doc_num": None}],
                },
            }

    def _fake_get(url, timeout=10):
        return _Resp()

    monkeypatch.setattr(httpx, "get", _fake_get)

    db = VearchVectorDB.__new__(VearchVectorDB)
    db._docs = {}
    db._master_url = "http://x"
    db._db_name = "d"
    db._space_name = "s"
    db._dim = 4
    # search() may also fail; stub it to "no docs".
    import numpy as np
    db.search = lambda q, k, filter_clauses=None: (
        np.zeros((1, k), dtype="float32"),
        np.full((1, k), -1, dtype="int64"),
    )
    # With both data-level and partition-level doc_num=None, total must not
    # raise; it should fall back to 0.
    assert db.total == 0


# -- #18 run_evaluation guards against vector_db.total == 0 -----------------

def test_run_evaluation_returns_empty_when_total_is_zero(empty_store, monkeypatch):
    store, *_ = empty_store
    store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["d"], candidates=[], test_queries=["q"], custom={},
    ))
    # Simulate a Vearch hiccup where total returns 0 transiently.
    original_total = type(store.vector_db).total

    def _zero(self):
        return 0

    monkeypatch.setattr(type(store.vector_db), "total", property(_zero))
    resp = store.run_evaluation(top_n=5)
    # The fix returns an empty EvalResponse instead of querying with size=0.
    assert resp.total_queries == 0
    assert resp.recall_at_n == 0


# -- #20 actor parameter overrides the ContextVar in _audit -----------------

def test_audit_uses_actor_override_when_provided(monkeypatch):
    from app import main as appmain

    captured: list[dict] = []

    class _FakeBackend:
        def save_audit_log(self, entry):
            captured.append(entry)

    class _FakePM:
        _global_backend = _FakeBackend()

    monkeypatch.setattr(appmain, "_pm", lambda: _FakePM())
    appmain._audit(pool_id="p1", action="x", actor="background-bob")
    assert captured and captured[0]["actor"] == "background-bob"


def test_audit_falls_back_to_contextvar_when_no_actor():
    from app import main as appmain

    captured: list[dict] = []

    class _FakeBackend:
        def save_audit_log(self, entry):
            captured.append(entry)

    class _FakePM:
        _global_backend = _FakeBackend()

    import unittest.mock as mock
    with mock.patch.object(appmain, "_pm", lambda: _FakePM()):
        appmain._audit(pool_id="p1", action="x")
    assert captured and captured[0]["actor"] == ""  # default ContextVar


# -- #21 batch_update_tags doesn't hold the lock during ES writes -----------

def test_batch_update_tags_releases_lock_during_persist(empty_store):
    """Verify batch_update_tags returns the count and that recall() can run
    while a slow save_resource is in flight. We can't easily measure lock
    contention in a test, but we CAN confirm the implementation doesn't call
    save_resource while holding self._lock."""
    store, *_ = empty_store
    rs = []
    for i in range(3):
        rs.append(store.add_resource(ResourceCreate(
            name=f"r{i}", content="x", notes="", tags=["x"],
            descriptors=["d"], candidates=[], test_queries=[], custom={},
        )).id)

    # Wrap save_resource: when called, assert the lock is NOT held.
    original_save = store.data_backend.save_resource
    lock_held_during_save = []

    def _wrapped(rid, resource):
        lock_held_during_save.append(store._lock.locked())
        return original_save(rid, resource)

    store.data_backend.save_resource = _wrapped
    n = store.batch_update_tags(rs, add_tags=["new"], remove_tags=["x"])
    assert n == 3
    # All three persist calls saw the lock RELEASED.
    assert lock_held_during_save == [False, False, False]
