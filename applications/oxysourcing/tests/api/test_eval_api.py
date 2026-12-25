"""Eval API: POST /api/eval, history, breakdown, regression_check."""
from __future__ import annotations


def _seed(client, pool_id):
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "search_flights", "content": "x", "tags": [],
        "descriptors": ["book a flight", "find airline tickets"],
        "candidates": [], "test_queries": ["I need to fly to NYC"], "custom": {},
    })
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "get_weather", "content": "x", "tags": [],
        "descriptors": ["weather forecast"],
        "candidates": [], "test_queries": ["will it rain"], "custom": {},
    })


def test_eval_runs_and_persists_history(client, pool_id):
    _seed(client, pool_id)
    r = client.post(f"/api/eval?pool_id={pool_id}",
                     json={"top_n": 5, "note": "first run"})
    assert r.status_code == 200
    body = r.json()
    assert body["total_queries"] == 2
    assert 0 <= body["recall_at_n"] <= 1

    hist = client.get(f"/api/eval_history?pool_id={pool_id}").json()
    assert len(hist) == 1
    assert hist[0]["note"] == "first run"


def test_eval_breakdown_endpoint(client, pool_id):
    _seed(client, pool_id)
    eval_run = client.post(f"/api/eval?pool_id={pool_id}",
                            json={"top_n": 5, "note": "x"}).json()
    # Save the result first.
    hist = client.get(f"/api/eval_history?pool_id={pool_id}").json()
    eid = hist[0]["id"]
    r = client.get(f"/api/eval_history/{eid}/breakdown?pool_id={pool_id}")
    assert r.status_code == 200
    body = r.json()
    # Breakdown returns by_segment / by_tag aggregates.
    assert isinstance(body, dict)


def test_delete_eval_history(client, pool_id):
    _seed(client, pool_id)
    client.post(f"/api/eval?pool_id={pool_id}", json={"top_n": 5, "note": "x"})
    hist = client.get(f"/api/eval_history?pool_id={pool_id}").json()
    eid = hist[0]["id"]
    r = client.delete(f"/api/eval_history/{eid}?pool_id={pool_id}")
    assert r.status_code == 204
    hist2 = client.get(f"/api/eval_history?pool_id={pool_id}").json()
    assert hist2 == []


def test_eval_empty_pool_returns_zero_metrics(client, pool_id):
    r = client.post(f"/api/eval?pool_id={pool_id}", json={"top_n": 5, "note": ""})
    assert r.status_code == 200
    body = r.json()
    assert body["total_queries"] == 0
    assert body["recall_at_n"] == 0
    assert body["mrr_at_n"] == 0
    assert body["weighted_recall_at_n"] == 0
    assert body["weighted_mrr_at_n"] == 0
    assert body["total_weighted"] == 0
