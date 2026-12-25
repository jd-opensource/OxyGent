"""filter_eval — expression compile/eval, placeholder substitution, Vearch DSL pushdown."""
from __future__ import annotations

import pytest

from app.filter_eval import (
    FilterExpressionError,
    CompileNotPushable,
    compile_filter,
    compile_filter_to_vearch,
    extract_placeholders,
    substitute_placeholders,
    validate_expression,
    build_resource_context,
)
from app.models import PoolField, Resource


def _ctx(**kwargs):
    base = {"name": "x", "content": "x", "notes": "", "tags": [], "descriptors": [],
            "test_queries": [], "candidates": [], "recall_count": 0}
    base.update(kwargs)
    return base


# ---------- compile_filter ----------

def test_blank_expression_passes_everything():
    f = compile_filter("")
    assert f(_ctx()) is True
    f2 = compile_filter(None)
    assert f2(_ctx()) is True


def test_eq_and_in_operators():
    f = compile_filter("region == 'cn' and 'public' in tags")
    assert f(_ctx(region="cn", tags=["public"])) is True
    assert f(_ctx(region="us", tags=["public"])) is False
    assert f(_ctx(region="cn", tags=["private"])) is False


def test_helpers_are_whitelisted():
    f = compile_filter("contains(content, 'flight') and len(descriptors) >= 2")
    assert f(_ctx(content="book a flight", descriptors=["a", "b", "c"])) is True
    assert f(_ctx(content="weather", descriptors=["a", "b"])) is False


def test_disallowed_call_raises():
    # Anything outside the helper whitelist is rejected.
    for bad in ("__import__('os')", "open('x')", "exec('1')"):
        with pytest.raises(FilterExpressionError):
            compile_filter(bad)


def test_dunder_names_rejected():
    with pytest.raises(FilterExpressionError):
        compile_filter("__class__ == 1")


def test_validate_expression_with_placeholders():
    ok, err = validate_expression("region == {{value}}")
    assert ok and err is None
    ok, err = validate_expression("region == ")
    assert not ok and err


# ---------- substitution ----------

def test_extract_and_substitute_string_placeholder():
    expr = "region == {{value}} and 'public' in tags"
    assert extract_placeholders(expr) == ["value"]
    out = substitute_placeholders(expr, {"value": "cn"})
    assert out == "region == 'cn' and 'public' in tags"


def test_substitute_list_placeholder():
    expr = "region in {{regions}}"
    out = substitute_placeholders(expr, {"regions": ["cn", "us"]})
    assert "['cn', 'us']" in out
    f = compile_filter(out)
    assert f(_ctx(region="cn")) is True
    assert f(_ctx(region="jp")) is False


def test_missing_placeholder_raises():
    with pytest.raises(FilterExpressionError):
        substitute_placeholders("x == {{missing}}", {})


# ---------- pushdown ----------

def test_pushdown_term_clause():
    cf = [PoolField(key="region", type="string")]
    clauses = compile_filter_to_vearch("region == 'cn'", custom_fields=cf)
    assert clauses == [{"term": {"region": "cn"}}]


def test_pushdown_in_clause():
    cf = [PoolField(key="region", type="string")]
    clauses = compile_filter_to_vearch("region in ['cn', 'us']", custom_fields=cf)
    assert clauses == [{"terms": {"region": ["cn", "us"]}}]


def test_pushdown_range():
    cf = [PoolField(key="priority", type="number")]
    clauses = compile_filter_to_vearch("priority >= 5", custom_fields=cf)
    # Compiler coerces numeric values via float().
    assert clauses == [{"range": {"priority": {"gte": 5.0}}}]


def test_pushdown_and_combines_clauses():
    cf = [PoolField(key="region", type="string"), PoolField(key="priority", type="number")]
    clauses = compile_filter_to_vearch("region == 'cn' and priority >= 5", custom_fields=cf)
    assert {"term": {"region": "cn"}} in clauses
    assert {"range": {"priority": {"gte": 5.0}}} in clauses


def test_pushdown_rejects_or():
    cf = [PoolField(key="region", type="string")]
    with pytest.raises(CompileNotPushable):
        compile_filter_to_vearch("region == 'cn' or region == 'us'", custom_fields=cf)


def test_pushdown_rejects_helper_calls():
    with pytest.raises(CompileNotPushable):
        compile_filter_to_vearch("contains(content, 'flight')")


# ---------- build_resource_context ----------

def test_resource_context_carries_custom_fields():
    cf = [PoolField(key="region", type="string", default="us")]
    r = Resource(
        id="r1", name="x", content="x", notes="", tags=[],
        descriptors=["d"], test_queries=[], candidates=[],
        custom={"region": "cn"},
        created_at="t", updated_at="t",
    )
    ctx = build_resource_context(r, custom_fields=cf)
    assert ctx["region"] == "cn"


def test_resource_context_uses_default_when_absent():
    cf = [PoolField(key="region", type="string", default="us")]
    r = Resource(
        id="r1", name="x", content="x", notes="", tags=[],
        descriptors=["d"], test_queries=[], candidates=[], custom={},
        created_at="t", updated_at="t",
    )
    ctx = build_resource_context(r, custom_fields=cf)
    assert ctx["region"] == "us"
