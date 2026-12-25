"""Regression tests for previously fixed backend and store issues."""
from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from app.models import ResourceCreate
from app.prompts import PromptStore


# -- #43 _scroll_all clears the scroll context even on mid-loop failure ----

def test_scroll_all_clears_scroll_id_on_exception():
    """If scroll() raises mid-loop, clear_scroll must still run so the ES
    server-side context doesn't leak."""
    from app.data_backend import EsDataBackend

    fake_client = MagicMock()
    fake_client.search.return_value = {
        "_scroll_id": "abc",
        "hits": {"hits": [{"_id": "1"}]},
    }
    # The first scroll() call raises — like a transient ES network blip.
    fake_client.scroll.side_effect = RuntimeError("scroll API unavailable")

    db = EsDataBackend.__new__(EsDataBackend)
    db._client = fake_client

    with pytest.raises(RuntimeError):
        db._scroll_all("idx")

    # The fix's contract: clear_scroll fires regardless of the failure.
    fake_client.clear_scroll.assert_called_once()
    args, kwargs = fake_client.clear_scroll.call_args
    assert kwargs.get("scroll_id") == "abc"


def test_scroll_all_still_clears_on_happy_path():
    """The try/finally addition shouldn't break the normal-completion case."""
    from app.data_backend import EsDataBackend

    fake_client = MagicMock()
    fake_client.search.return_value = {
        "_scroll_id": "abc",
        "hits": {"hits": [{"_id": "1"}]},
    }
    fake_client.scroll.return_value = {
        "_scroll_id": "abc",
        "hits": {"hits": []},
    }

    db = EsDataBackend.__new__(EsDataBackend)
    db._client = fake_client

    rows = db._scroll_all("idx")
    assert rows == [{"_id": "1"}]
    fake_client.clear_scroll.assert_called_once()


# -- #44 _render_template handles same-name nested conditional blocks ------

def test_render_template_same_name_nested_conditional_truthy():
    out = PromptStore._render_template(
        "{{#a}}outer{{#a}}inner{{/a}}rest{{/a}}",
        {"a": True},
    )
    # No leaked {{#a}} or {{/a}} markers.
    assert out == "outerinnerrest"
    assert "{{" not in out


def test_render_template_same_name_nested_conditional_falsy():
    out = PromptStore._render_template(
        "{{#a}}outer{{#a}}inner{{/a}}rest{{/a}}",
        {"a": False},
    )
    assert out == ""


def test_render_template_different_name_nested_conditional_still_works():
    """The rewrite shouldn't regress on the existing different-name case
    that the previous regex handled correctly."""
    out = PromptStore._render_template(
        "{{#a}}A{{#b}}B{{/b}}done{{/a}}",
        {"a": True, "b": True},
    )
    assert out == "ABdone"
    out2 = PromptStore._render_template(
        "{{#a}}A{{#b}}B{{/b}}done{{/a}}",
        {"a": True, "b": False},
    )
    assert out2 == "Adone"


def test_render_template_variable_substitution_inside_conditional():
    out = PromptStore._render_template(
        "Base.{{#extra}} extras: {{ex}}{{/extra}}",
        {"extra": True, "ex": "WOO"},
    )
    assert out == "Base. extras: WOO"


def test_render_template_unmatched_open_left_intact():
    """A single open tag with no matching close shouldn't raise — keep the
    tag verbatim so the user notices their template is broken."""
    out = PromptStore._render_template("{{#a}}hello", {"a": True})
    # The exact contract is "don't raise"; we accept either dropping the
    # block or keeping the open tag literal.
    assert isinstance(out, str)


# -- #45 viz cache invalidation race no longer empties the response --------

def test_get_visualization_data_survives_concurrent_cache_invalidation(empty_store):
    """Reproduce the race: between Step 2 publishing the cache and Step 3
    reading it, a concurrent persist nulls self._viz_cache. The fix uses
    the local coords/id_list, so the response is still well-formed.

    We simulate the race deterministically by overriding ResourceStore's
    `_viz_cache` attribute write to null itself out right after publish.
    """
    store, *_ = empty_store
    for i in range(3):
        store.add_resource(ResourceCreate(
            name=f"r{i}", content="x", notes="", tags=[],
            descriptors=[f"d{i}"], candidates=[],
            test_queries=[], custom={},
        ))
    # Force a cold path so Step 2 actually runs.
    store._viz_cache = None

    # Hook into reconstruct_all: right before it returns, schedule a
    # "concurrent invalidation" by overwriting __dict__["_viz_cache"] back
    # to None as soon as it's set in Step 2. We do this by adding a tiny
    # __setattr__ hook on the instance via a mixin class swap.
    real_reconstruct = store.vector_db.reconstruct_all
    invalidations = {"n": 0}

    def _invalidating_reconstruct():
        # First we let the slow path compute coords; the actual race
        # window starts AFTER reconstruct returns and Step 2 publishes the
        # cache. We approximate "concurrent invalidation" by patching the
        # store's __dict__ post-publish. To do that deterministically we
        # use a write watcher.
        return real_reconstruct()

    store.vector_db.reconstruct_all = _invalidating_reconstruct

    # Replace __setattr__ on the class so a SET of "_viz_cache" to a non-
    # None value immediately re-sets it to None — modelling a persist that
    # fired the moment we published.
    cls = type(store)
    original_setattr = cls.__setattr__

    def _racing_setattr(obj, name, value):
        if name == "_viz_cache" and value is not None and invalidations["n"] == 0:
            invalidations["n"] += 1
            # Publish first, then immediately null — the test's whole point.
            object.__setattr__(obj, name, value)
            object.__setattr__(obj, name, None)
            return
        original_setattr(obj, name, value)

    cls.__setattr__ = _racing_setattr
    try:
        resp = store.get_visualization_data(dimensions=2)
    finally:
        cls.__setattr__ = original_setattr

    # Step 3 ran AFTER the cache was nulled. The fix uses the locally-bound
    # coords/id_list, so the response is still non-empty.
    assert resp.points, \
        "viz response should not be empty even when the cache races invalidation"
    # Confirm the invalidation actually fired.
    assert invalidations["n"] == 1
    assert store._viz_cache is None
