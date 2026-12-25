"""PromptStore — versioning, rollback, mustache-like rendering."""
from __future__ import annotations

import pytest

from app.prompts import PromptStore, DEFAULT_PROMPTS


def test_load_seeds_default_prompts(in_memory_global_backend):
    ps = PromptStore(in_memory_global_backend)
    listed = {p["id"] for p in ps.list_prompts()}
    # Every default key must be present after init.
    assert set(DEFAULT_PROMPTS.keys()) <= listed


def test_save_prompt_increments_version(in_memory_global_backend):
    ps = PromptStore(in_memory_global_backend)
    pid = next(iter(DEFAULT_PROMPTS.keys()))
    before = ps.get_prompt(pid)["current_version"]
    ps.save_prompt(pid, "new-system", "new-user", 0.3, note="tweak")
    after = ps.get_prompt(pid)
    assert after["current_version"] == before + 1
    assert after["system_prompt"] == "new-system"
    assert after["user_prompt"] == "new-user"
    assert any(v["note"] == "tweak" for v in after["versions"])


def test_rollback_creates_new_version_with_old_text(in_memory_global_backend):
    ps = PromptStore(in_memory_global_backend)
    pid = next(iter(DEFAULT_PROMPTS.keys()))
    original_system = ps.get_prompt(pid)["system_prompt"]
    ps.save_prompt(pid, "different-system", "different-user", 0.5)
    ps.rollback(pid, version=1)
    p = ps.get_prompt(pid)
    assert p["system_prompt"] == original_system
    # Rollback adds a new version, doesn't replace.
    assert p["current_version"] == 3
    assert any("Rollback" in v["note"] for v in p["versions"])


def test_save_prompt_rejects_unknown_id(in_memory_global_backend):
    ps = PromptStore(in_memory_global_backend)
    with pytest.raises(ValueError):
        ps.save_prompt("does-not-exist", "s", "u", 0.5)


def test_render_substitutes_variables(in_memory_global_backend):
    ps = PromptStore(in_memory_global_backend)
    pid = next(iter(DEFAULT_PROMPTS.keys()))
    ps.save_prompt(pid, "Hi {{name}}", "Query: {{query}}", 0.5)
    sys, user, temp = ps.render(pid, {"name": "Alice", "query": "weather"})
    assert sys == "Hi Alice"
    assert user == "Query: weather"
    assert temp == 0.5


def test_render_conditional_block(in_memory_global_backend):
    ps = PromptStore(in_memory_global_backend)
    pid = next(iter(DEFAULT_PROMPTS.keys()))
    template = "Base.{{#extra}} extras: {{extra_text}}{{/extra}}"
    ps.save_prompt(pid, template, "ignore", 0.5)
    s_yes, *_ = ps.render(pid, {"extra": True, "extra_text": "WOO"})
    s_no, *_ = ps.render(pid, {"extra": False, "extra_text": "WOO"})
    assert s_yes == "Base. extras: WOO"
    assert s_no == "Base."


def test_render_unknown_prompt_raises(in_memory_global_backend):
    ps = PromptStore(in_memory_global_backend)
    with pytest.raises(ValueError):
        ps.render("nope", {})
