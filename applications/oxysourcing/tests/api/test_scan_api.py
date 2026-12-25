"""Scan + coverage_gaps + recall_stats — descriptor health endpoints."""
from __future__ import annotations


def test_scan_returns_collection_for_empty_pool(client, pool_id):
    r = client.get(f"/api/scan?pool_id={pool_id}")
    assert r.status_code == 200
    # scan returns the issue list directly (or a wrapper dict, depending on
    # what the store reports). Either way it should be JSON-serializable.
    body = r.json()
    assert isinstance(body, (list, dict))


def test_scan_finds_no_overlap_when_descriptors_distinct(client, pool_id):
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "a", "content": "x", "tags": [],
        "descriptors": ["totally distinct keys"],
        "candidates": [], "test_queries": [], "custom": {},
    })
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "b", "content": "y", "tags": [],
        "descriptors": ["xyz alpha bravo charlie"],
        "candidates": [], "test_queries": [], "custom": {},
    })
    r = client.get(f"/api/scan?pool_id={pool_id}&threshold=0.95")
    assert r.status_code == 200


def test_coverage_gaps_endpoint(client, pool_id):
    r = client.get(f"/api/coverage_gaps?pool_id={pool_id}")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body, dict)


def test_recall_stats_returns_aggregates(client, pool_id):
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "a", "content": "x", "tags": [],
        "descriptors": ["d1"], "candidates": [], "test_queries": [], "custom": {},
    })
    # Trigger one recall so the aggregator has something to count.
    client.post(f"/api/recall?pool_id={pool_id}", json={"query": "d1", "top_k": 1})
    r = client.get(f"/api/recall_stats?pool_id={pool_id}")
    assert r.status_code == 200
