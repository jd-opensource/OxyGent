"""notifications.dispatch_event — per-format envelope shapers + error swallowing."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app import notifications
from app.notifications import dispatch_event, _shape_payload


@pytest.fixture(autouse=True)
def _disable_ssrf_check(monkeypatch):
    monkeypatch.setattr(notifications, "validate_url_ssrf", lambda url: None)


def _stub_post(captures: list[dict], *, status_code: int = 200):
    def _fake(url, json=None, timeout=None):
        captures.append({"url": url, "body": json})
        resp = MagicMock()
        resp.status_code = status_code
        resp.text = "ok" if status_code < 300 else "fail"
        return resp
    return _fake


def _breach_payload():
    return {
        "pool_id": "pool-1",
        "breaches": [{"rule": "recall_at_5", "observed": 0.6, "threshold": 0.85}],
        "pipeline_will_run": True,
    }


# ---------- format-specific shaping ----------

def test_slack_envelope():
    body = _shape_payload("slack", "breach", _breach_payload(), pool_name="checkout")
    assert "text" in body
    assert "checkout" in body["text"]
    assert "recall_at_5" in body["text"]


def test_lark_envelope():
    body = _shape_payload("lark", "breach", _breach_payload(), pool_name="checkout")
    assert body["msg_type"] == "text"
    assert "content" in body and "text" in body["content"]
    assert "recall_at_5" in body["content"]["text"]


def test_dingtalk_envelope():
    body = _shape_payload("dingtalk", "breach", _breach_payload(), pool_name="checkout")
    assert body["msgtype"] == "text"
    assert "content" in body["text"]


def test_generic_envelope_includes_raw_payload():
    body = _shape_payload("generic", "breach", _breach_payload(), pool_name="checkout")
    assert body["event"] == "breach"
    assert body["pool_name"] == "checkout"
    assert "breaches" in body["payload"]


# ---------- dispatch_event ----------

def test_dispatch_routes_to_each_subscribed_webhook(monkeypatch):
    captures: list[dict] = []
    monkeypatch.setattr(notifications.httpx, "post", _stub_post(captures))
    hooks = [
        {"name": "team-slack", "url": "https://slack/x", "format": "slack", "events": ["breach"]},
        {"name": "team-lark", "url": "https://lark/x", "format": "lark", "events": ["breach"]},
        {"name": "ops-only", "url": "https://ops/x", "format": "generic", "events": ["circuit_broken"]},
    ]
    results = dispatch_event(event_kind="breach", payload=_breach_payload(),
                              webhooks=hooks, pool_name="checkout")
    # ops-only doesn't subscribe to "breach" → only 2 deliveries.
    assert len(results) == 2
    assert all(r["ok"] for r in results)
    assert {c["url"] for c in captures} == {"https://slack/x", "https://lark/x"}


def test_dispatch_skips_blank_url():
    hooks = [{"name": "x", "url": "", "format": "slack", "events": ["breach"]}]
    assert dispatch_event(event_kind="breach", payload={}, webhooks=hooks) == []


def test_dispatch_swallows_one_failure_continues_others(monkeypatch):
    captures: list[dict] = []
    call_count = {"n": 0}

    def _flaky(url, json=None, timeout=None):
        call_count["n"] += 1
        if "broken" in url:
            raise RuntimeError("network down")
        captures.append({"url": url})
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "ok"
        return resp

    monkeypatch.setattr(notifications.httpx, "post", _flaky)
    hooks = [
        {"name": "good", "url": "https://good", "format": "slack", "events": ["breach"]},
        {"name": "bad", "url": "https://broken", "format": "slack", "events": ["breach"]},
    ]
    results = dispatch_event(event_kind="breach", payload=_breach_payload(),
                              webhooks=hooks, pool_name="x")
    # Both deliveries attempted, and the broken one is recorded as not-ok.
    assert len(results) == 2
    by_name = {r["name"]: r for r in results}
    assert by_name["good"]["ok"] is True
    assert by_name["bad"]["ok"] is False
    assert "network down" in by_name["bad"]["error"]


def test_dispatch_records_non_2xx_as_failure(monkeypatch):
    captures: list[dict] = []
    monkeypatch.setattr(notifications.httpx, "post", _stub_post(captures, status_code=500))
    hooks = [{"name": "x", "url": "https://x", "format": "slack", "events": ["breach"]}]
    results = dispatch_event(event_kind="breach", payload=_breach_payload(), webhooks=hooks)
    assert results[0]["ok"] is False
    assert results[0]["status_code"] == 500


def test_dispatch_for_test_event(monkeypatch):
    captures: list[dict] = []
    monkeypatch.setattr(notifications.httpx, "post", _stub_post(captures))
    hooks = [{"name": "x", "url": "https://x", "format": "slack", "events": ["test"]}]
    results = dispatch_event(event_kind="test", payload={"format": "slack"}, webhooks=hooks)
    assert len(results) == 1
    assert "OxySourcing webhook test" in captures[0]["body"]["text"]


def test_dispatch_no_hooks_returns_empty():
    assert dispatch_event(event_kind="breach", payload={}, webhooks=[]) == []
    assert dispatch_event(event_kind="breach", payload={}, webhooks=None) == []
