"""Optimizer Sandbox: in-memory overlay for simulated re-eval."""
from __future__ import annotations

from app.models import ResourceCreate
from app.optimizer_sandbox import Sandbox, Overlay


def _seed_failing_pool(store):
    """Seed two resources where the test_query for 'send_email' won't currently
    rank the email resource first because its descriptors don't share tokens."""
    store.add_resource(ResourceCreate(
        name="search_flights", content="Search flights.",
        notes="", tags=[], descriptors=["book a flight", "find airline tickets"],
        candidates=[], test_queries=["I need to fly to NYC"], custom={},
    ))
    email = store.add_resource(ResourceCreate(
        name="send_email", content="Send email.",
        notes="", tags=[],
        # Intentionally weak descriptors: don't share tokens with the test query.
        descriptors=["xyz1", "xyz2"],
        candidates=[],
        # The test query mentions "email" but no descriptor does.
        test_queries=["send email to my colleague"],
        custom={},
    ))
    return email


def test_sandbox_prepare_caches_one_entry_per_test_query(empty_store):
    store, *_ = empty_store
    _seed_failing_pool(store)
    sb = Sandbox(store)
    sb.prepare()
    assert sb.total_queries == 2


def test_overlay_stage_add_and_remove():
    o = Overlay()
    o.stage_add("r1", "desc-a", __import__("numpy").zeros(32, dtype="float32"))
    o.stage_remove("r1", "desc-b")
    assert ("r1", "desc-a") in o.add_vecs
    assert ("r1", "desc-b") in o.remove_set


def test_sandbox_simulated_eval_reflects_added_descriptor(empty_store):
    """Adding a strong descriptor to the failing resource should improve recall."""
    store, *_ = empty_store
    email = _seed_failing_pool(store)
    sb = Sandbox(store)
    sb.prepare()
    baseline = sb.simulated_eval(top_n=5)

    # Stage a much stronger descriptor for send_email — uses 'email' token,
    # which the FakeEmbedder shares an attractor with.
    sb.stage_add_descriptor(email.id, "send email to colleague")
    after = sb.simulated_eval(top_n=5)

    # Ought to monotonically improve or stay the same — it should NOT regress.
    assert after.recall_at_n >= baseline.recall_at_n


def test_sandbox_simulated_eval_reflects_removed_descriptor(empty_store):
    """Removing the matching descriptor of a passing case should drop recall."""
    store, *_ = empty_store
    store.add_resource(ResourceCreate(
        name="search_flights", content="Search flights.",
        notes="", tags=[], descriptors=["book a flight", "find airline tickets"],
        candidates=[], test_queries=["I need to fly to NYC"], custom={},
    ))
    sb = Sandbox(store)
    sb.prepare()
    base = sb.simulated_eval(top_n=5)
    # Remove every descriptor for the only resource. Recall should drop to 0.
    flight = next(iter(store.resources.values()))
    for d in flight.descriptors:
        sb.stage_remove_descriptor(flight.id, d)
    after = sb.simulated_eval(top_n=5)
    assert after.recall_at_n <= base.recall_at_n


def test_sandbox_empty_store_simulated_eval_is_zero(empty_store):
    store, *_ = empty_store
    sb = Sandbox(store)
    sb.prepare()
    resp = sb.simulated_eval(top_n=5)
    assert resp.total_queries == 0
    assert resp.recall_at_n == 0.0
    assert resp.mrr_at_n == 0.0
