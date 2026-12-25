"""ResourceStore.recall — vector recall, dedup, post-filter, recall counts."""
from __future__ import annotations

from app.models import ResourceCreate


def _seed(store):
    store.add_resource(ResourceCreate(
        name="search_flights", content="Search flights between airports.",
        notes="", tags=["travel"],
        descriptors=["book a flight", "search for flights", "find airline tickets"],
        candidates=[], test_queries=[], custom={},
    ))
    store.add_resource(ResourceCreate(
        name="get_weather", content="Check the weather.",
        notes="", tags=["weather"],
        descriptors=["check the weather", "weather forecast", "is it raining"],
        candidates=[], test_queries=[], custom={},
    ))
    store.add_resource(ResourceCreate(
        name="send_email", content="Send an email.",
        notes="", tags=["comm"],
        descriptors=["send an email", "compose a message", "email someone"],
        candidates=[], test_queries=[], custom={},
    ))


def test_recall_empty_pool_returns_empty(empty_store):
    store, *_ = empty_store
    assert store.recall("any query") == []


def test_recall_routes_to_topical_resource(empty_store):
    store, *_ = empty_store
    _seed(store)
    results = store.recall("book a flight to NYC", top_k=3)
    assert results, "expected at least one hit"
    # Top result should be the flight resource because both share token 'flight'.
    assert results[0].resource.name == "search_flights"
    assert results[0].matched_descriptor in {
        "book a flight", "search for flights", "find airline tickets",
    }


def test_recall_dedupes_by_resource(empty_store):
    """Even when multiple descriptors of one resource match, recall returns
    one row per resource — not one per descriptor."""
    store, *_ = empty_store
    _seed(store)
    results = store.recall("flight tickets airline", top_k=5)
    rids = [r.resource.id for r in results]
    assert len(rids) == len(set(rids)), "recall must dedupe by resource"


def test_recall_post_filter_skips_resources(empty_store):
    store, *_ = empty_store
    _seed(store)
    # Predicate that drops the weather resource by name.
    def pred(ctx):
        return ctx.get("name") != "get_weather"

    weather_query = "is it raining tomorrow"
    unfiltered = store.recall(weather_query, top_k=5)
    filtered = store.recall(weather_query, top_k=5, filter_fn=pred)
    assert any(r.resource.name == "get_weather" for r in unfiltered)
    assert all(r.resource.name != "get_weather" for r in filtered)


def test_recall_counts_increment(empty_store):
    store, *_ = empty_store
    _seed(store)
    flight = next(r for r in store.resources.values() if r.name == "search_flights")
    assert flight.recall_count == 0
    store.recall("book a flight", top_k=3)
    flight = store.resources[flight.id]
    assert flight.recall_count == 1
    # The matched descriptor's per-descriptor count incremented.
    assert sum(flight.descriptor_recall_counts.values()) == 1


def test_recall_top_k_caps_results(empty_store):
    store, *_ = empty_store
    _seed(store)
    results = store.recall("flight ticket weather email", top_k=2)
    assert len(results) <= 2
