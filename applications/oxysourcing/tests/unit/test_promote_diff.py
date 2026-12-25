"""Pools promote diff helper — set-style vs value-style field diffs."""
from __future__ import annotations

from app.main import _diff_resource_field


def test_equal_returns_none():
    assert _diff_resource_field("hello", "hello") is None
    assert _diff_resource_field(["a", "b"], ["a", "b"]) is None
    assert _diff_resource_field({"k": 1}, {"k": 1}) is None


def test_string_field_returns_value_diff():
    d = _diff_resource_field("old content", "new content")
    assert d == {"kind": "value", "a": "old content", "b": "new content"}


def test_list_of_strings_returns_set_diff():
    d = _diff_resource_field(["a", "b", "c"], ["b", "c", "d"])
    assert d["kind"] == "set"
    assert d["added_in_b"] == ["d"]
    assert d["removed_in_b"] == ["a"]


def test_set_diff_reorder_reports_no_added_or_removed():
    # Different order is detected as a diff because `a == b` runs first;
    # but the set-style reporting flags zero net added/removed items.
    d = _diff_resource_field(["a", "b"], ["b", "a"])
    assert d["kind"] == "set"
    assert d["added_in_b"] == []
    assert d["removed_in_b"] == []


def test_dict_field_returns_value_diff():
    d = _diff_resource_field({"region": "cn"}, {"region": "us"})
    assert d == {"kind": "value", "a": {"region": "cn"}, "b": {"region": "us"}}


def test_mixed_list_falls_back_to_value_diff():
    # If the list contains non-strings, set diff doesn't apply.
    d = _diff_resource_field(["a", 1], ["a", 2])
    assert d["kind"] == "value"
