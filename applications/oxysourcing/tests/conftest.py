"""Cross-cutting fixtures.

Most tests want either:
  * a bare ResourceStore wired with fakes (unit tests) — see `store_factory`
  * a FastAPI TestClient with the lifespan booted against fakes (api tests)
    — see the `client` fixture in tests/api/conftest.py.
"""
from __future__ import annotations

import pytest

from tests.fakes import (
    FakeEmbedder,
    InMemoryDataBackend,
    InMemoryGlobalBackend,
    InMemoryVectorDB,
    ScriptedLLM,
    make_store,
)


@pytest.fixture
def fake_embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def empty_store():
    """Bare ResourceStore + fakes with no resources loaded."""
    return make_store()


@pytest.fixture
def store_factory():
    """Factory so tests can spin multiple stores in one test."""
    return lambda **kw: make_store(**kw)


@pytest.fixture
def scripted_llm() -> ScriptedLLM:
    return ScriptedLLM()


@pytest.fixture
def in_memory_global_backend() -> InMemoryGlobalBackend:
    return InMemoryGlobalBackend()
