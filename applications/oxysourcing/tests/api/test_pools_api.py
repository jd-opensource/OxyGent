"""Pools API: CRUD, stats, health, storage info."""
from __future__ import annotations


def test_create_and_list_pools(client):
    assert client.get("/api/pools").json() == []
    r = client.post("/api/pools", json={"name": "p1"})
    assert r.status_code == 200
    pid = r.json()["id"]
    pools = client.get("/api/pools").json()
    assert len(pools) == 1 and pools[0]["id"] == pid


def test_create_pool_with_custom_fields(client):
    r = client.post("/api/pools", json={
        "name": "p2",
        "custom_fields": [
            {"key": "region", "type": "string", "default": "us"},
            {"key": "priority", "type": "number", "default": 0},
        ],
    })
    assert r.status_code == 200
    body = r.json()
    keys = {f["key"] for f in body["custom_fields"]}
    assert keys == {"region", "priority"}


def test_create_pool_rejects_invalid_custom_field_type(client):
    r = client.post("/api/pools", json={
        "name": "p2",
        "custom_fields": [{"key": "x", "type": "WAT"}],
    })
    assert r.status_code == 400
    # Failed creation must not leak a partial pool.
    assert client.get("/api/pools").json() == []


def test_pool_stats_empty(client, pool_id):
    r = client.get(f"/api/pools/{pool_id}/stats")
    assert r.status_code == 200
    body = r.json()
    assert body["resource_count"] == 0
    assert body["descriptor_count"] == 0


def test_delete_pool(client, pool_id):
    r = client.delete(f"/api/pools/{pool_id}")
    assert r.status_code == 204
    assert client.get("/api/pools").json() == []


def test_delete_unknown_pool_404(client):
    r = client.delete("/api/pools/no-such-pool")
    assert r.status_code == 404
