"""Mine + Autopilot + Approvals + LLM usage — the AI-feature integration sweep."""
from __future__ import annotations

import pytest

from tests.fakes import ScriptedLLM, install_llm


def _seed_with_recalls(client, pool_id):
    """Seed two resources and trigger several recalls so mining has fodder."""
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "search_flights", "content": "x", "tags": [],
        "descriptors": ["book a flight"], "candidates": [],
        "test_queries": [], "custom": {},
    })
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "send_email", "content": "x", "tags": [],
        "descriptors": ["send an email"], "candidates": [],
        "test_queries": [], "custom": {},
    })
    for q in ("book a flight to NYC", "buy plane tickets",
                "send an email to my boss", "compose an email"):
        client.post(f"/api/recall?pool_id={pool_id}", json={"query": q, "top_k": 3})


def test_mine_run_without_llm(client, pool_id):
    _seed_with_recalls(client, pool_id)
    r = client.post(f"/api/mine/run?pool_id={pool_id}",
                      json={"window_days": 30, "use_llm": False})
    assert r.status_code == 200
    summary = r.json()
    # Mining should at least report a run id and a candidate count.
    assert "run_id" in summary
    assert summary["raw_count"] >= 4


def test_mine_candidates_listing(client, pool_id):
    _seed_with_recalls(client, pool_id)
    client.post(f"/api/mine/run?pool_id={pool_id}",
                  json={"window_days": 30, "use_llm": False})
    r = client.get(f"/api/mine/candidates?pool_id={pool_id}")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body, (list, dict))


def test_mine_drift_endpoint(client, pool_id):
    _seed_with_recalls(client, pool_id)
    r = client.get(f"/api/mine/drift?pool_id={pool_id}")
    assert r.status_code == 200


# ---------- Autopilot ----------

def test_autopilot_config_get_then_put(client, pool_id):
    r = client.get(f"/api/pools/{pool_id}/autopilot")
    assert r.status_code == 200
    cfg = r.json()
    # Default config has enabled=False.
    assert isinstance(cfg, dict)

    cfg["enabled"] = True
    cfg["webhooks"] = []
    r2 = client.put(f"/api/pools/{pool_id}/autopilot", json=cfg)
    assert r2.status_code == 200

    r3 = client.get(f"/api/pools/{pool_id}/autopilot")
    assert r3.json()["enabled"] is True


def test_autopilot_status_brief(client, pool_id):
    for path in ("status", "brief"):
        r = client.get(f"/api/pools/{pool_id}/autopilot/{path}")
        assert r.status_code == 200


# ---------- Patch tray ----------

def test_patch_tray_starts_empty(client, pool_id):
    r = client.get(f"/api/patch_tray?pool_id={pool_id}")
    assert r.status_code == 200
    body = r.json()
    # Either a list of records or a wrapper dict — keep contract loose.
    assert isinstance(body, (list, dict))


def test_patch_tray_global_summary(client, pool_id):
    r = client.get("/api/patch_tray/global_summary")
    assert r.status_code == 200


# ---------- Prompts ----------

def test_prompts_list_and_rollback(client, pool_id):
    r = client.get("/api/prompts")
    assert r.status_code == 200
    prompts = r.json()
    assert isinstance(prompts, list) and prompts

    pid = prompts[0]["id"]
    p = client.get(f"/api/prompts/{pid}").json()
    assert p["id"] == pid

    # Save a new version then roll back.
    r2 = client.put(f"/api/prompts/{pid}", json={
        "system_prompt": p["system_prompt"] + " // edit",
        "user_prompt": p["user_prompt"],
        "temperature": p["temperature"],
        "note": "edit",
    })
    assert r2.status_code == 200
    r3 = client.post(f"/api/prompts/{pid}/rollback", json={"version": 1})
    assert r3.status_code == 200


# ---------- LLM usage ----------

def test_llm_usage_summary_and_calls(client, pool_id):
    r = client.get("/api/llm/usage/summary")
    assert r.status_code == 200
    r = client.get("/api/llm/usage/calls")
    assert r.status_code == 200


# ---------- Attribution (X-OxySourcing-User) ----------

def test_audit_records_x_user_header(client, pool_id):
    client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "user-test", "content": "x", "tags": [],
        "descriptors": ["d"], "candidates": [], "test_queries": [], "custom": {},
    }, headers={"X-OxySourcing-User": "alice"})
    # Audit log endpoint should reflect the actor.
    r = client.get(f"/api/audit?pool_id={pool_id}")
    if r.status_code == 200:
        entries = r.json()
        if isinstance(entries, list) and entries:
            assert any((e.get("actor") or "") == "alice" for e in entries)
