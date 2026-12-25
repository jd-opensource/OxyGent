"""API-level regression tests for bugs.md fixes."""
from __future__ import annotations


# -- Bug 1: cross-list dedup in batch_create_resources_stream ----------------

def test_batch_stream_does_not_dedupe_across_lists(client, pool_id):
    """A string can legitimately be both a descriptor AND a test_query.
    The streaming import must not collapse the two."""
    payload = [{
        "name": "x",
        "content": "x",
        "tags": [],
        "descriptors": ["search the web"],
        "candidates": [],
        "test_queries": ["search the web"],
        "custom": {},
    }]
    with client.stream("POST", f"/api/resources/batch_stream?pool_id={pool_id}",
                         json=payload) as r:
        for _line in r.iter_lines():
            pass
    page = client.get(f"/api/resources?pool_id={pool_id}").json()
    assert len(page["items"]) == 1
    rid = page["items"][0]["id"]
    body = client.get(f"/api/resources/{rid}?pool_id={pool_id}").json()
    assert body["descriptors"] == ["search the web"]
    assert body["test_queries"] == ["search the web"]


# -- Bug 8: batch_create reports per-item errors instead of crashing ---------

def test_batch_create_reports_failures_without_crashing(client, pool_id):
    payload = [
        {"name": "first", "content": "x", "tags": [],
         "descriptors": ["d1"], "candidates": [], "test_queries": [], "custom": {}},
        {"name": "second", "content": "x", "tags": [],
         "descriptors": ["d2"], "candidates": [], "test_queries": [], "custom": {}},
    ]
    r = client.post(f"/api/resources/batch?pool_id={pool_id}", json=payload)
    assert r.status_code == 200
    body = r.json()
    assert body["created"] == 2
    assert body["failed"] == 0

    # Poison the next batch with an id collision: the duplicate fails, the
    # other one still gets created.
    existing = client.get(f"/api/resources?pool_id={pool_id}").json()["items"][0]["id"]
    poisoned = [
        {"id": existing, "name": "dup", "content": "x", "tags": [],
         "descriptors": ["d"], "candidates": [], "test_queries": [], "custom": {}},
        {"name": "fresh", "content": "x", "tags": [],
         "descriptors": ["d2"], "candidates": [], "test_queries": [], "custom": {}},
    ]
    r2 = client.post(f"/api/resources/batch?pool_id={pool_id}", json=poisoned)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["created"] == 1
    assert body2["failed"] == 1
    assert body2["errors"]


# -- Bug 9: resolve_issue is atomic ------------------------------------------

def test_resolve_issue_remove(client, pool_id):
    r = client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "x", "content": "x", "tags": [],
        "descriptors": ["keep this", "remove this"],
        "candidates": [], "test_queries": [], "custom": {},
    })
    rid = r.json()["id"]
    r2 = client.post(f"/api/scan/resolve?pool_id={pool_id}", json={
        "resource_id": rid, "descriptor": "remove this", "action": "remove",
    })
    assert r2.status_code == 200
    body = client.get(f"/api/resources/{rid}?pool_id={pool_id}").json()
    assert "remove this" not in body["descriptors"]


def test_resolve_issue_move_to_candidates(client, pool_id):
    r = client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "x", "content": "x", "tags": [],
        "descriptors": ["a", "b"], "candidates": [],
        "test_queries": [], "custom": {},
    })
    rid = r.json()["id"]
    r2 = client.post(f"/api/scan/resolve?pool_id={pool_id}", json={
        "resource_id": rid, "descriptor": "b", "action": "move_to_candidates",
    })
    assert r2.status_code == 200
    body = client.get(f"/api/resources/{rid}?pool_id={pool_id}").json()
    assert "b" not in body["descriptors"]
    assert "b" in body["candidates"]


def test_resolve_issue_unknown_resource_returns_404(client, pool_id):
    r = client.post(f"/api/scan/resolve?pool_id={pool_id}", json={
        "resource_id": "nope", "descriptor": "x", "action": "remove",
    })
    assert r.status_code == 404


def test_resolve_issue_invalid_action_returns_400(client, pool_id):
    r = client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "x", "content": "x", "tags": [],
        "descriptors": ["a", "b"], "candidates": [], "test_queries": [], "custom": {},
    })
    rid = r.json()["id"]
    r2 = client.post(f"/api/scan/resolve?pool_id={pool_id}", json={
        "resource_id": rid, "descriptor": "a", "action": "wat",
    })
    assert r2.status_code == 400
