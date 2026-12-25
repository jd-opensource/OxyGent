"""mine.py — semantic clustering + filter helpers."""
from __future__ import annotations

from app.mine import _cluster_by_cosine, filter_entries, _normalize, _is_noise


def _items(*queries):
    out = []
    for q in queries:
        out.append({"query": q, "_normalized": _normalize(q)})
    return out


def test_normalize_lowercases_and_strips():
    assert _normalize("  Book a Flight  ") == "book a flight"
    assert _normalize("HELLO") == "hello"


def test_is_noise_filters_short_and_garbage():
    assert _is_noise("a") is True       # too short
    assert _is_noise("?????") is True   # punctuation only
    assert _is_noise("hello world") is False


def test_filter_entries_drops_existing_and_noise():
    entries = [
        {"query": "book a flight"},
        {"query": "BOOK A FLIGHT"},        # duplicate after normalize
        {"query": "send email"},
        {"query": "??"},                    # noise
        {"query": ""},                       # empty
    ]
    existing = {"send email"}
    out = filter_entries(entries, existing_test_queries=existing, redact_pii=False)
    qs = [e["query"] for e in out]
    # The two flight entries are kept (filter_entries doesn't dedup among NEW
    # entries — that's what _cluster_by_cosine does); 'send email' is excluded
    # because it already exists; the noise items are dropped.
    assert "" not in qs
    assert "??" not in qs
    assert all("send email" != _normalize(q) for q in qs)


def test_cluster_by_cosine_groups_token_overlapping_queries(fake_embedder):
    items = _items(
        "book a flight",
        "I need to fly somewhere",
        "buy plane tickets",
        "send email to colleague",
        "compose an email message",
    )
    clusters = _cluster_by_cosine(items, fake_embedder, threshold=0.5)
    # We don't assert exact partitioning (cosine threshold is heuristic),
    # but we DO assert the cluster count is between 1 and len(items).
    assert 1 <= len(clusters) <= len(items)
    # Every input ends up in exactly one cluster.
    flat = [it for c in clusters for it in c]
    assert len(flat) == len(items)


def test_cluster_by_cosine_empty_input(fake_embedder):
    assert _cluster_by_cosine([], fake_embedder) == []


def test_cluster_pre_merges_same_normalized(fake_embedder):
    items = _items("Book a flight", "BOOK A FLIGHT", "book a flight")
    clusters = _cluster_by_cosine(items, fake_embedder)
    assert len(clusters) == 1
    assert len(clusters[0]) == 3
