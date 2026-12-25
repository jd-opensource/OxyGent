"""ResourceStore: get_resource_health + ab_test_descriptors."""
from __future__ import annotations

from app.models import ResourceCreate


def _seed_resource(store):
    return store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["d1", "d2", "d3"],
        candidates=["d1-better", "d2-better"],
        test_queries=["q1", "q2"], custom={},
    ))


def test_health_for_unknown_resource_is_none(empty_store):
    store, *_ = empty_store
    assert store.get_resource_health("does-not-exist") is None


def test_health_zero_hits_marks_all_descriptors_cold(empty_store):
    store, *_ = empty_store
    r = _seed_resource(store)
    h = store.get_resource_health(r.id)
    assert h["coverage_rate"] == 0.0
    assert h["active_descriptors"] == 0
    assert {c["descriptor"] for c in h["cold_descriptors"]} == set(r.descriptors)


def test_health_hot_descriptors_after_recall(empty_store):
    store, *_ = empty_store
    r = _seed_resource(store)
    # Run recalls — the matched descriptor's per-descriptor count increments.
    store.recall("d1", top_k=3)
    store.recall("d1", top_k=3)
    h = store.get_resource_health(r.id)
    # At least one descriptor became hot.
    assert h["active_descriptors"] >= 1
    assert h["coverage_rate"] > 0
    assert any(c["count"] >= 1 for c in h["hot_descriptors"])


def test_ab_test_no_test_queries_errors(empty_store):
    store, *_ = empty_store
    r = store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["d1"], candidates=["c1"], test_queries=[], custom={},
    ))
    out = store.ab_test_descriptors(r.id, candidate_descriptors=None, top_n=5)
    assert out and "error" in out


def test_ab_test_no_candidates_errors(empty_store):
    store, *_ = empty_store
    r = store.add_resource(ResourceCreate(
        name="x", content="x", notes="", tags=[],
        descriptors=["d1"], candidates=[], test_queries=["q1"], custom={},
    ))
    out = store.ab_test_descriptors(r.id, candidate_descriptors=None, top_n=5)
    assert out and "error" in out


def test_ab_test_returns_per_group_metrics(empty_store):
    store, *_ = empty_store
    # Group A (current descriptors) is weak vs the test query;
    # Group B (candidates) shares tokens with the queries.
    r = store.add_resource(ResourceCreate(
        name="email", content="Send email.", notes="", tags=[],
        descriptors=["xyz"],
        candidates=["send email to colleague"],
        test_queries=["send email to colleague"], custom={},
    ))
    # Add a noise resource so the pool isn't empty for "OTHERS".
    store.add_resource(ResourceCreate(
        name="flights", content="Book flights.", notes="", tags=[],
        descriptors=["book a flight"], candidates=[], test_queries=[],
        custom={},
    ))
    out = store.ab_test_descriptors(r.id, candidate_descriptors=None, top_n=5)
    assert "group_a" in out and "group_b" in out
    # Both groups produce a recall@N and an MRR@N.
    for grp in ("group_a", "group_b"):
        assert "recall_at_n" in out[grp]
        assert "mrr_at_n" in out[grp]
        assert 0.0 <= out[grp]["recall_at_n"] <= 1.0
