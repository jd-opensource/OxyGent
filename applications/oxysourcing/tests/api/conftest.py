"""API integration tests bootstrap.

We boot the FastAPI lifespan but redirect every backend factory to fakes —
no Triton, no Vearch, no Elasticsearch, no LLM server. The lifespan still
wires PoolManager + PromptStore + LLM telemetry sink, so endpoint behaviour
under test is identical to production wiring above the fake boundary.

OXYSOURCING_AUTOPILOT=0 is set on the test process to suppress the background
autopilot loop that would otherwise tick every minute.
"""
from __future__ import annotations

import os
os.environ.setdefault("OXYSOURCING_AUTOPILOT", "0")
os.environ.setdefault("OXYSOURCING_WARMUP_VIZ", "0")

import pytest
from fastapi.testclient import TestClient

from tests.fakes import (
    FakeEmbedder,
    InMemoryDataBackend,
    InMemoryGlobalBackend,
    InMemoryVectorDB,
)


@pytest.fixture
def client(monkeypatch):
    """Boot a FastAPI TestClient with all backends replaced by fakes.

    Every test gets a fresh global backend so pools/audit/patches don't
    leak across cases.
    """
    import app.main as main
    import app.pool as pool

    # One global backend per test — patch BOTH the factory AND the existing
    # PoolManager init path. PoolManager calls `create_global_backend(config)`
    # at __init__, which then sticks around for the lifetime of the app.
    global_backend = InMemoryGlobalBackend()

    def _fake_create_global(_cfg):
        return global_backend

    def _fake_create_data(_cfg, pool_id):
        return InMemoryDataBackend()

    def _fake_create_embedder(backend, model, _cfg):
        return FakeEmbedder()

    def _fake_create_vector_db(backend, dim, _cfg, pool_id, custom_fields=None):
        return InMemoryVectorDB(dim=dim)

    monkeypatch.setattr(pool, "create_global_backend", _fake_create_global)
    monkeypatch.setattr(pool, "create_data_backend", _fake_create_data)
    monkeypatch.setattr(pool, "create_embedder", _fake_create_embedder)
    monkeypatch.setattr(pool, "create_vector_db", _fake_create_vector_db)

    with TestClient(main.app) as c:
        # Stash the global backend on the client so tests can inspect it.
        c.global_backend = global_backend
        yield c


@pytest.fixture
def pool_id(client):
    """Create a default pool and return its id. Most API tests need this."""
    r = client.post("/api/pools", json={
        "name": "test-pool",
        "vector_backend": "vearch",
        "embedding_backend": "triton",
        "embedding_model": "",
        "custom_fields": [],
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]
