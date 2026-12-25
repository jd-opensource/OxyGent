"""Resources API: CRUD, list, batch, sample import, batch_tags, health."""
from __future__ import annotations


def _payload(name="search_flights", **overrides):
    base = {
        "name": name,
        "content": "Search flights between airports.",
        "notes": "",
        "tags": ["travel"],
        "descriptors": ["book a flight", "search for flights"],
        "candidates": [],
        "test_queries": ["I need to fly to NYC"],
        "custom": {},
    }
    base.update(overrides)
    return base


def test_create_get_delete_resource(client, pool_id):
    r = client.post(f"/api/resources?pool_id={pool_id}", json=_payload())
    assert r.status_code == 200
    rid = r.json()["id"]

    r2 = client.get(f"/api/resources/{rid}?pool_id={pool_id}")
    assert r2.status_code == 200
    assert r2.json()["name"] == "search_flights"

    r3 = client.delete(f"/api/resources/{rid}?pool_id={pool_id}")
    assert r3.status_code in (200, 204)

    r4 = client.get(f"/api/resources/{rid}?pool_id={pool_id}")
    assert r4.status_code == 404


def test_update_resource_descriptors(client, pool_id):
    r = client.post(f"/api/resources?pool_id={pool_id}", json=_payload())
    rid = r.json()["id"]
    r2 = client.put(f"/api/resources/{rid}?pool_id={pool_id}",
                     json={"descriptors": ["one", "two"]})
    assert r2.status_code == 200
    assert r2.json()["descriptors"] == ["one", "two"]


def test_list_resources_with_search_and_tag(client, pool_id):
    client.post(f"/api/resources?pool_id={pool_id}", json=_payload())
    client.post(f"/api/resources?pool_id={pool_id}",
                  json=_payload(name="get_weather", tags=["weather"],
                                 descriptors=["check the weather"]))
    r = client.get(f"/api/resources?pool_id={pool_id}&tag=travel")
    names = {x["name"] for x in r.json()["items"]}
    assert names == {"search_flights"}

    r = client.get(f"/api/resources?pool_id={pool_id}&search=weather")
    names = {x["name"] for x in r.json()["items"]}
    assert names == {"get_weather"}


def test_batch_create(client, pool_id):
    payload = [_payload(name=f"r{i}") for i in range(3)]
    r = client.post(f"/api/resources/batch?pool_id={pool_id}", json=payload)
    assert r.status_code == 200
    body = r.json()
    # batch_create returns a list of resources or a status object.
    assert isinstance(body, (list, dict))
    page = client.get(f"/api/resources?pool_id={pool_id}").json()
    assert len(page["items"]) == 3


def test_batch_tags(client, pool_id):
    ids = []
    for i in range(2):
        r = client.post(f"/api/resources?pool_id={pool_id}",
                          json=_payload(name=f"r{i}", tags=["x"]))
        ids.append(r.json()["id"])
    r = client.post(f"/api/resources/batch_tags?pool_id={pool_id}", json={
        "resource_ids": ids,
        "add_tags": ["new"],
        "remove_tags": ["x"],
    })
    assert r.status_code == 200
    for rid in ids:
        body = client.get(f"/api/resources/{rid}?pool_id={pool_id}").json()
        assert "new" in body["tags"]
        assert "x" not in body["tags"]


def test_resource_health_endpoint(client, pool_id):
    r = client.post(f"/api/resources?pool_id={pool_id}", json=_payload())
    rid = r.json()["id"]
    r2 = client.get(f"/api/resources/{rid}/health?pool_id={pool_id}")
    assert r2.status_code == 200
    body = r2.json()
    assert "coverage_rate" in body
    assert "hot_descriptors" in body
    assert "cold_descriptors" in body


def test_export_json_and_csv(client, pool_id):
    client.post(f"/api/resources?pool_id={pool_id}", json=_payload())
    r = client.get(f"/api/resources/export?pool_id={pool_id}&format=json")
    assert r.status_code == 200
    assert isinstance(r.json(), list) and len(r.json()) == 1

    r = client.get(f"/api/resources/export?pool_id={pool_id}&format=csv")
    assert r.status_code == 200
    assert "text/csv" in r.headers.get("content-type", "")
    assert "name,content" in r.text.split("\n")[0].lower() or "name" in r.text


def test_404_on_unknown_pool(client):
    r = client.get("/api/resources?pool_id=does-not-exist")
    assert r.status_code == 404
