"""ResourceStore CRUD: add / update / delete / list / batch_tags.

These exercise the Store directly with the in-memory fakes — no FastAPI,
no Triton, no Vearch, no Elasticsearch. The fakes implement the same
contracts as the real backends, so anything that breaks here would
break at the API level too.
"""
from __future__ import annotations

import pytest

from app.models import ResourceCreate, ResourceUpdate


def _make(store, name="search_flights", **overrides):
    payload = {
        "name": name,
        "content": "Search flights between airports.",
        "notes": "",
        "tags": ["travel"],
        "descriptors": ["book a flight", "search for flights"],
        "candidates": [],
        "test_queries": ["I need to fly to NYC"],
        "custom": {},
    }
    payload.update(overrides)
    return store.add_resource(ResourceCreate(**payload))


def test_add_resource_persists_metadata_and_vectors(empty_store):
    store, _, vec, _ = empty_store
    r = _make(store)
    assert r.name == "search_flights"
    assert r.id and len(r.id) >= 8
    # Each descriptor + each test_query gets exactly one vector.
    assert vec.total == len(r.descriptors) + len(r.test_queries)
    # The reverse index reflects the resource's vector ids.
    assert len(store._resource_to_vectors[r.id]) == vec.total


def test_add_resource_explicit_id_collision(empty_store):
    store, *_ = empty_store
    _make(store)
    custom = ResourceCreate(
        id=list(store.resources.keys())[0],
        name="dup",
        content="x",
        descriptors=["x"],
        test_queries=[],
        candidates=[],
        tags=[],
    )
    with pytest.raises(ValueError):
        store.add_resource(custom)


def test_update_resource_replaces_descriptors_and_revectors(empty_store):
    store, _, vec, _ = empty_store
    r = _make(store)
    initial_total = vec.total
    updated = store.update_resource(r.id, ResourceUpdate(descriptors=["new descriptor"]))
    assert updated is not None
    assert updated.descriptors == ["new descriptor"]
    # Old descriptor vectors gone, one new one in place; test_query vectors untouched.
    assert vec.total == 1 + len(r.test_queries)
    assert vec.total != initial_total or len(r.descriptors) == 1


def test_delete_resource_removes_vectors(empty_store):
    store, _, vec, _ = empty_store
    r1 = _make(store, name="a")
    r2 = _make(store, name="b")
    total_before = vec.total
    assert store.delete_resource(r1.id) is True
    assert vec.total == total_before - (len(r1.descriptors) + len(r1.test_queries))
    assert r1.id not in store.resources
    assert r2.id in store.resources


def test_list_resources_search_and_tag_filter(empty_store):
    store, *_ = empty_store
    _make(store, name="search_flights", tags=["travel"], descriptors=["book a flight"])
    _make(store, name="get_weather", tags=["weather"], descriptors=["check the weather"])
    page = store.list_resources(tag="travel", page=1, page_size=10)
    assert {r.name for r in page.items} == {"search_flights"}

    page = store.list_resources(search="weather", page=1, page_size=10)
    assert {r.name for r in page.items} == {"get_weather"}

    # Search hits descriptors.
    page = store.list_resources(search="book", page=1, page_size=10)
    assert {r.name for r in page.items} == {"search_flights"}


def test_dedup_within_each_list(empty_store):
    store, *_ = empty_store
    r = _make(store, descriptors=["a", "a", "B", "b "])  # 'b' repeats only after lowercasing
    # The dedup is case-aware: store keeps unique surface forms.
    assert len(set(r.descriptors)) == len(r.descriptors)


def test_batch_update_tags_adds_and_removes(empty_store):
    store, *_ = empty_store
    r1 = _make(store, name="a", tags=["x"])
    r2 = _make(store, name="b", tags=["x", "y"])
    n = store.batch_update_tags([r1.id, r2.id], add_tags=["new"], remove_tags=["x"])
    assert n == 2
    assert "new" in store.get_resource(r1.id).tags
    assert "x" not in store.get_resource(r1.id).tags
    assert "y" in store.get_resource(r2.id).tags


def test_custom_fields_coerced_to_schema(store_factory):
    from app.models import PoolField
    fields = [
        PoolField(key="region", type="string", default="us"),
        PoolField(key="priority", type="number", default=0),
        PoolField(key="enabled", type="bool", default=False),
    ]
    store, *_ = store_factory(custom_fields=fields)
    r = store.add_resource(ResourceCreate(
        name="x", content="x",
        descriptors=["x"], test_queries=[], candidates=[],
        tags=[], custom={"region": "cn", "priority": "5", "enabled": "true"},
    ))
    # number was coerced from string, bool from "true".
    assert r.custom["region"] == "cn"
    assert r.custom["priority"] == 5
    assert r.custom["enabled"] is True


def test_get_resource_health_reports_coverage(empty_store):
    store, *_ = empty_store
    r = _make(store)
    h = store.get_resource_health(r.id)
    assert h is not None
    assert "coverage_rate" in h
    assert "hot_descriptors" in h
    assert "cold_descriptors" in h
    # Brand-new resource: 0 hits → all descriptors are cold.
    assert len(h["hot_descriptors"]) == 0
    assert len(h["cold_descriptors"]) == len(r.descriptors)


def test_list_all_tags_dedup_and_sort(empty_store):
    store, *_ = empty_store
    _make(store, name="a", tags=["zeta", "alpha"])
    _make(store, name="b", tags=["beta", "alpha"])
    assert store.list_all_tags() == ["alpha", "beta", "zeta"]
