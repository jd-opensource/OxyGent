"""Regression tests for previously fixed concurrency and cache issues."""
from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from app.models import ResourceCreate
from app.notifications import _human_summary


# -- #38 batch_update_tags re-checks resource existence at persist time ---

def test_batch_update_tags_skips_persist_for_deleted_resource(empty_store):
    """Reproduce the race: lock-free persist must NOT resurrect a resource
    that was deleted between lock release and save_resource."""
    store, *_ = empty_store
    rid_a = store.add_resource(ResourceCreate(
        name="a", content="x", notes="", tags=["x"],
        descriptors=["d"], candidates=[], test_queries=[], custom={},
    )).id
    rid_b = store.add_resource(ResourceCreate(
        name="b", content="x", notes="", tags=["x"],
        descriptors=["d"], candidates=[], test_queries=[], custom={},
    )).id

    # Simulate the race: between batch_update_tags releasing the lock and
    # the persist loop, one of the two resources is deleted. We achieve
    # this by overriding save_resource on the data backend to delete from
    # the live store before forwarding to the real save.
    real_save = store.data_backend.save_resource
    deleted_target = {"done": False}

    def _racing_save(rid, resource):
        # On the FIRST persist call, delete rid_b from the in-memory store
        # AND from the data backend, mimicking a concurrent delete_resource
        # that has already finished.
        if not deleted_target["done"] and rid != rid_b:
            deleted_target["done"] = True
            store.resources.pop(rid_b, None)
            try:
                store.data_backend._resources.pop(rid_b, None)
            except Exception:
                pass
        return real_save(rid, resource)

    store.data_backend.save_resource = _racing_save

    persisted = store.batch_update_tags([rid_a, rid_b], add_tags=["new"], remove_tags=["x"])
    # rid_a got persisted; rid_b was already deleted by the racing thread,
    # so the fix should skip it instead of resurrecting it.
    assert persisted == 1
    # The live store reflects the deletion — rid_b should still be gone.
    assert rid_b not in store.resources
    # And the data backend doesn't have a ghost rid_b either.
    assert rid_b not in store.data_backend._resources


# -- #39 get_autopilot_status reads `latest`, not `observed` --------------

def test_autopilot_status_uses_latest_field_in_source():
    """Source-level guard: the get_autopilot_status branch must read the
    `latest` key (matching what autopilot.check_breaches writes), not
    the historical `observed` typo. A future refactor that flips this back
    would silently render '?' for every breach headline."""
    import app.main as main
    src = open(main.__file__).read()
    assert 'active[0] or {}).get("latest")' in src
    assert 'active[0] or {}).get("observed")' not in src


# -- #40 viz.js loadLowConfClusters source-level guard --------------------

def test_viz_lowconf_clusters_includes_pool_id():
    """The fix must include pool_id in the URLSearchParams. A future refactor
    that drops it would re-trigger 422s on the Production page."""
    src = open("static/js/viz.js").read()
    # Confirm pool_id is sent on the request.
    assert "params.set('pool_id', pid);" in src


# -- #41 get_visualization_data releases the lock during heavy work -------

def test_get_visualization_data_releases_lock_during_reconstruct(empty_store):
    """The fix moves Vearch reconstruct_all + sklearn fit OUTSIDE self._lock.
    Verify reconstruct_all is called with the lock free."""
    store, *_ = empty_store
    for i in range(3):
        store.add_resource(ResourceCreate(
            name=f"r{i}", content="x", notes="", tags=[],
            descriptors=[f"d{i}"], candidates=[], test_queries=[], custom={},
        ))
    original = store.vector_db.reconstruct_all
    lock_states = []

    def _spy():
        lock_states.append(store._lock.locked())
        return original()

    store.vector_db.reconstruct_all = _spy
    resp = store.get_visualization_data(dimensions=2)
    assert resp.points
    assert lock_states and not any(lock_states), \
        "reconstruct_all should be called with self._lock free"


def test_get_visualization_data_releases_lock_during_query_overlay(empty_store):
    """When a query overlay is requested, the embedder.encode + vector_db.search
    must run outside the lock too."""
    store, embedder, *_ = empty_store
    for i in range(3):
        store.add_resource(ResourceCreate(
            name=f"r{i}", content="x", notes="", tags=[],
            descriptors=[f"d{i}"], candidates=[], test_queries=[], custom={},
        ))
    # Prime the cache so the slow path is skipped.
    store.get_visualization_data(dimensions=2)

    original_encode = embedder.encode
    encode_lock = []

    def _spy_encode(texts):
        encode_lock.append(store._lock.locked())
        return original_encode(texts)

    embedder.encode = _spy_encode
    resp = store.get_visualization_data(dimensions=2, query="d0")
    assert resp.points
    assert encode_lock == [False]
