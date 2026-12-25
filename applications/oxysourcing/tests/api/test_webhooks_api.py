"""Autopilot test_webhook + breach-alert dispatch through the API."""
from __future__ import annotations

from app import notifications


def test_autopilot_test_webhook_dispatches_to_url(client, pool_id, monkeypatch):
    captures: list[dict] = []

    def _fake(url, json=None, timeout=None, **kw):
        captures.append({"url": url, "body": json})
        from unittest.mock import MagicMock
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "ok"
        return resp

    monkeypatch.setattr(notifications.httpx, "post", _fake)
    monkeypatch.setattr(notifications, "validate_url_ssrf", lambda url: None)

    r = client.post(f"/api/pools/{pool_id}/autopilot/test_webhook", json={
        "name": "team-slack",
        "url": "https://hooks/team",
        "format": "slack",
    })
    assert r.status_code == 200
    assert captures and captures[0]["url"] == "https://hooks/team"
    # Slack's wire envelope is {text: ...} — confirm we sent that.
    assert "text" in captures[0]["body"]


def test_autopilot_test_webhook_requires_url(client, pool_id):
    r = client.post(f"/api/pools/{pool_id}/autopilot/test_webhook", json={})
    assert r.status_code == 400
