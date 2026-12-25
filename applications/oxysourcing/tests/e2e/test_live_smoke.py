"""End-to-end smoke against a *live* OxySourcing server.

Run this when you have a real instance booted with real Triton/Vearch/ES/LLM:

    OXYSOURCING_BASE_URL=http://localhost:8080 pytest tests/e2e -m e2e

The smoke is otherwise SKIPPED, so it doesn't slow down the unit/api suite.
The smoke is intentionally small: it verifies the wiring (network →
embedder → vector DB → LLM) end-to-end on the golden path. It's NOT meant
to replace the API integration suite, which exercises every endpoint
against fakes for sub-second feedback.
"""
from __future__ import annotations

import os

import httpx
import pytest

BASE_URL = os.environ.get("OXYSOURCING_BASE_URL") or os.environ.get("OXYSOURCING_BASE_URL")

pytestmark = pytest.mark.skipif(
    not BASE_URL,
    reason="Set OXYSOURCING_BASE_URL to a running server (e.g. http://localhost:8080) to enable",
)
e2e = pytest.mark.e2e


@pytest.fixture(scope="module")
def live_client():
    return httpx.Client(base_url=BASE_URL, timeout=60.0)


@e2e
def test_server_is_up(live_client):
    r = live_client.get("/api/pools")
    assert r.status_code == 200, r.text


@e2e
def test_create_pool_seed_resources_recall(live_client):
    """Smoke: pool create → import sample → recall returns hits."""
    pool = live_client.post("/api/pools", json={
        "name": "e2e-smoke",
        "vector_backend": "vearch",
        "embedding_backend": "triton",
    }).json()
    try:
        # Import the bundled sample resources.
        live_client.post(f"/api/resources/import_sample?pool_id={pool['id']}")
        r = live_client.post(f"/api/recall?pool_id={pool['id']}",
                              json={"query": "book a flight to NYC", "top_k": 3})
        assert r.status_code == 200
        body = r.json()
        assert body["results"], "live server returned no recall results — wiring broken"
    finally:
        live_client.delete(f"/api/pools/{pool['id']}")


@e2e
def test_eval_runs_against_live_pool(live_client):
    pool = live_client.post("/api/pools", json={"name": "e2e-eval"}).json()
    try:
        live_client.post(f"/api/resources/import_sample?pool_id={pool['id']}")
        r = live_client.post(f"/api/eval?pool_id={pool['id']}",
                              json={"top_n": 5, "note": "smoke"})
        assert r.status_code == 200
        body = r.json()
        assert body["total_queries"] >= 0
    finally:
        live_client.delete(f"/api/pools/{pool['id']}")
