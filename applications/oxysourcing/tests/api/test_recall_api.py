"""Recall API: top-k results, endpoints with filters, explain, debug compare."""
from __future__ import annotations


def _seed(client, pool_id):
    for payload in (
        {"name": "search_flights", "content": "x", "tags": ["travel"],
         "descriptors": ["book a flight", "search for flights"],
         "candidates": [], "test_queries": [], "custom": {}},
        {"name": "get_weather", "content": "x", "tags": ["weather"],
         "descriptors": ["weather forecast", "is it raining"],
         "candidates": [], "test_queries": [], "custom": {}},
        {"name": "send_email", "content": "x", "tags": ["comm"],
         "descriptors": ["send an email", "compose a message"],
         "candidates": [], "test_queries": [], "custom": {}},
    ):
        client.post(f"/api/resources?pool_id={pool_id}", json=payload)


def test_recall_returns_topical_resource(client, pool_id):
    _seed(client, pool_id)
    r = client.post(f"/api/resources?pool_id={pool_id}",
                      json={"name": "extra", "content": "x", "tags": [],
                            "descriptors": ["xyz"], "candidates": [],
                            "test_queries": [], "custom": {}})
    r = client.post(f"/api/recall?pool_id={pool_id}",
                      json={"query": "book a flight to NYC", "top_k": 3})
    assert r.status_code == 200
    body = r.json()
    assert body["results"]
    assert body["results"][0]["resource"]["name"] == "search_flights"


def test_recall_top_k_caps(client, pool_id):
    _seed(client, pool_id)
    r = client.post(f"/api/recall?pool_id={pool_id}",
                      json={"query": "anything", "top_k": 2})
    assert len(r.json()["results"]) <= 2


def test_recall_endpoint_with_filter(client, pool_id):
    _seed(client, pool_id)
    # Create a custom endpoint that only matches resources with `travel` tag.
    r = client.post(f"/api/pools/{pool_id}/endpoints", json={
        "name": "travel-only",
        "filter_expression": "'travel' in tags",
        "default_top_k": 5,
    })
    assert r.status_code == 200
    eid = r.json()["id"]

    r = client.post(f"/api/recall?pool_id={pool_id}&endpoint_id={eid}",
                      json={"query": "weather forecast", "top_k": 5})
    body = r.json()
    # The filter is endpoint-side: weather/comm resources should be excluded
    # even though they better match the query.
    names = [x["resource"]["name"] for x in body["results"]]
    assert all(n == "search_flights" for n in names) or len(names) == 0


def test_recall_explain_returns_components(client, pool_id):
    _seed(client, pool_id)
    r = client.post(f"/api/recall/explain?pool_id={pool_id}",
                      json={"queries": ["book a flight"], "top_k": 3})
    assert r.status_code == 200
    body = r.json()
    # Each query in the body has its own per-resource breakdown.
    assert "queries" in body
    assert body["queries"][0]["query"] == "book a flight"


def test_nearest_descriptors(client, pool_id):
    _seed(client, pool_id)
    r = client.get(f"/api/nearest_descriptors?pool_id={pool_id}&query=fly to NYC&top_k=3")
    assert r.status_code == 200
    body = r.json()
    assert "results" in body
    assert all("score" in x for x in body["results"])
