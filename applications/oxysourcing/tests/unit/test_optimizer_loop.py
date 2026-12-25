"""Optimizer end-to-end with ScriptedLLM driving diagnose_failure.

This is closer to a small integration test for one module — `run_optimizer`
orchestrates Sandbox + prompt rendering + LLM call + audit + tray persistence.
We seed a deliberately failing test query, queue an LLM response that proposes
a fix, and assert the proposal flows through to the patch tray.
"""
from __future__ import annotations

from app.models import ResourceCreate
from app.optimizer import run_optimizer
from app.prompts import PromptStore
from tests.fakes import ScriptedLLM, install_llm


def _seed_failing(store):
    # Seed enough resources so the wrong one outranks send_email.
    store.add_resource(ResourceCreate(
        name="search_flights", content="Search flights.",
        notes="", tags=[], descriptors=["book a flight", "send email plane tickets"],
        candidates=[], test_queries=["I need to fly to NYC"], custom={},
    ))
    return store.add_resource(ResourceCreate(
        name="send_email", content="Send email.",
        notes="", tags=[],
        descriptors=["xyz1", "xyz2"],   # weak — won't match the email query
        candidates=[],
        test_queries=["send email to colleague"],
        custom={},
    ))


def _consume_events(generator):
    """Drain the SSE-shaped generator into a list."""
    return list(generator)


def test_optimizer_yields_run_finished_with_no_test_queries(empty_store, in_memory_global_backend):
    store, *_ = empty_store
    ps = PromptStore(in_memory_global_backend)
    audited: list[dict] = []
    events = _consume_events(run_optimizer(
        store=store, prompt_store=ps, global_backend=in_memory_global_backend,
        pool_id="p1", audit_fn=lambda e: audited.append(e),
        is_disconnected=lambda: False,
        top_n=5, max_iterations=2, targets_per_iter=2, dry_run=True,
    ))
    finished = [e for e in events if e.get("type") == "run_finished"]
    assert finished and finished[0]["stop_reason"] == "no_test_queries"


def test_optimizer_proposes_patches_from_llm_diagnosis(empty_store, in_memory_global_backend, monkeypatch):
    store, *_ = empty_store
    email = _seed_failing(store)
    ps = PromptStore(in_memory_global_backend)

    scripted = ScriptedLLM(responses=[
        # First diagnose: propose adding a strong descriptor to send_email.
        {
            "verdict": "expected_descriptors_too_weak",
            "summary": "send_email has no descriptors mentioning email/message.",
            "patches": {
                "add_descriptors_to_expected": ["send email to colleague"],
                "remove_descriptors_from_intercepting": [],
                "promote_test_query": False,
            },
        },
        # Second LLM call (run summary) — optimizer asks for a short narrative.
        "All proposed patches improve recall in the sandbox.",
    ])
    install_llm(monkeypatch, scripted, "app.optimizer")

    audited: list[dict] = []
    events = _consume_events(run_optimizer(
        store=store, prompt_store=ps, global_backend=in_memory_global_backend,
        pool_id="p1", audit_fn=lambda e: audited.append(e),
        is_disconnected=lambda: False,
        top_n=1, max_iterations=1, targets_per_iter=2,
        dry_run=False,
    ))

    # The optimizer always emits run_started → patches → run_finished events.
    types = [e.get("type") for e in events]
    assert "run_started" in types
    assert any(t == "run_finished" for t in types)

    # The proposed action should land in the patch tray since dry_run=False.
    tray = in_memory_global_backend.load_patches(pool_id="p1", status=None)
    assert any(p.get("action_type") == "add_descriptors" for p in tray), \
        "expected at least one add_descriptors patch in the tray"

    # The store itself must NOT have been mutated — descriptors are immutable
    # outside the approval flow.
    email_after = store.get_resource(email.id)
    assert "send email to colleague" not in email_after.descriptors


def test_optimizer_skips_persist_in_dry_run(empty_store, in_memory_global_backend, monkeypatch):
    store, *_ = empty_store
    _seed_failing(store)
    ps = PromptStore(in_memory_global_backend)

    scripted = ScriptedLLM(responses=[
        {
            "verdict": "weak_expected",
            "summary": "...",
            "patches": {
                "add_descriptors_to_expected": ["send email to a colleague"],
                "remove_descriptors_from_intercepting": [],
                "promote_test_query": False,
            },
        },
        "summary text",
    ])
    install_llm(monkeypatch, scripted, "app.optimizer")

    _consume_events(run_optimizer(
        store=store, prompt_store=ps, global_backend=in_memory_global_backend,
        pool_id="p1", audit_fn=lambda e: None,
        is_disconnected=lambda: False,
        top_n=5, max_iterations=1, targets_per_iter=2, dry_run=True,
    ))
    # dry_run prevents tray persistence.
    tray = in_memory_global_backend.load_patches(pool_id="p1", status=None)
    assert tray == [] or all(p.get("status") not in ("pending",) for p in tray)
