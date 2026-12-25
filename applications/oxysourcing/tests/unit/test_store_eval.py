"""ResourceStore.run_evaluation — recall@N, MRR@N, weighted, FP rate, empty pool."""
from __future__ import annotations

from app.models import ResourceCreate


def _seed_with_test_queries(store):
    store.add_resource(ResourceCreate(
        name="search_flights", content="Search flights.", notes="",
        tags=[], descriptors=["book a flight", "find airline tickets"],
        candidates=[], test_queries=["I need to fly to NYC", "buy plane tickets"], custom={},
    ))
    store.add_resource(ResourceCreate(
        name="get_weather", content="Check weather.", notes="",
        tags=[], descriptors=["weather forecast", "is it raining"],
        candidates=[], test_queries=["will it rain tomorrow"], custom={},
    ))


def test_eval_empty_pool_returns_zero(empty_store):
    store, *_ = empty_store
    resp = store.run_evaluation(top_n=5)
    assert resp.total_queries == 0
    assert resp.recall_at_n == 0
    assert resp.mrr_at_n == 0
    assert resp.passed_cases == [] and resp.failed_cases == []


def test_eval_basic_run_returns_metrics(empty_store):
    store, *_ = empty_store
    _seed_with_test_queries(store)
    resp = store.run_evaluation(top_n=5)
    assert resp.total_queries == 3
    assert 0 <= resp.recall_at_n <= 1
    assert 0 <= resp.mrr_at_n <= 1
    assert len(resp.passed_cases) + len(resp.failed_cases) == 3


def test_eval_weighted_metrics_match_unweighted_when_no_weights(empty_store):
    store, *_ = empty_store
    _seed_with_test_queries(store)
    resp = store.run_evaluation(top_n=5)
    # When every query has weight=1 the weighted recall equals the unweighted one.
    assert resp.weighted_recall_at_n is None or abs(resp.weighted_recall_at_n - resp.recall_at_n) < 1e-6


def test_eval_weighted_metrics_with_explicit_weights(empty_store):
    store, *_ = empty_store
    _seed_with_test_queries(store)
    weights = {"I need to fly to NYC": 10, "buy plane tickets": 1, "will it rain tomorrow": 1}
    resp = store.run_evaluation(top_n=5, weights=weights)
    assert resp.total_weighted == 12
    # Both metrics should be in [0, 1].
    assert 0 <= (resp.weighted_recall_at_n or 0) <= 1


def test_eval_negative_queries_compute_fp_rate(empty_store):
    store, *_ = empty_store
    _seed_with_test_queries(store)
    # A negative query: human said this should not match anything.
    negs = [{"query": "what is the meaning of life", "weight": 1}]
    resp = store.run_evaluation(top_n=5, negative_queries=negs, fp_threshold=0.99)
    assert resp.fp_threshold == 0.99
    # 0 or 1 negatives, fp_rate must be a float in [0, 1].
    assert resp.fp_rate is not None
    assert 0 <= resp.fp_rate <= 1


def test_eval_passed_failed_split_matches_total(empty_store):
    store, *_ = empty_store
    _seed_with_test_queries(store)
    resp = store.run_evaluation(top_n=2)
    assert len(resp.passed_cases) + len(resp.failed_cases) == resp.total_queries
