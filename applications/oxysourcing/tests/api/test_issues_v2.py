"""API regression tests for previously fixed issues."""
from __future__ import annotations


# -- #19 Prompt edit/rollback should return 400 (not 500) on missing keys ----

def test_update_prompt_missing_keys_returns_400(client):
    r = client.get("/api/prompts").json()
    pid = r[0]["id"]
    # Empty body — `system_prompt` and `user_prompt` are missing.
    resp = client.put(f"/api/prompts/{pid}", json={})
    assert resp.status_code == 400


def test_update_prompt_partial_body_returns_400(client):
    r = client.get("/api/prompts").json()
    pid = r[0]["id"]
    resp = client.put(f"/api/prompts/{pid}", json={"system_prompt": "x"})
    assert resp.status_code == 400


def test_rollback_prompt_missing_version_returns_400(client):
    r = client.get("/api/prompts").json()
    pid = r[0]["id"]
    resp = client.post(f"/api/prompts/{pid}/rollback", json={})
    assert resp.status_code == 400
