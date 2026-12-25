"""Patch tray approval flow: pre-seed a patch → approve → store mutates."""
from __future__ import annotations

import uuid


def test_approve_pending_patch_applies_to_store(client, pool_id):
    # Create a resource we'll add a descriptor to.
    r = client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "send_email", "content": "Send email.", "tags": [],
        "descriptors": ["xyz"], "candidates": [],
        "test_queries": [], "custom": {},
    })
    rid = r.json()["id"]

    # Pre-seed a pending patch directly through the global backend (the same
    # path the optimizer uses).
    patch = {
        "id": uuid.uuid4().hex,
        "run_id": uuid.uuid4().hex,
        "iter": 1,
        "status": "pending",
        "action": {
            "type": "add_descriptors",
            "resource_id": rid,
            "descriptors": ["send email to colleague"],
        },
        "action_type": "add_descriptors",
        "resource_id": rid,
        "resource_name": "send_email",
        "case_query": "send email to colleague",
        "verdict": "weak_descriptors",
        "confidence": None,
        "created_at": "now",
        "requested_by": "tester",
    }
    client.global_backend.save_patches(pool_id, [patch])

    # Approve it.
    r2 = client.post(f"/api/patch_tray/approve?pool_id={pool_id}",
                      json={"patch_ids": [patch["id"]]})
    assert r2.status_code == 200
    body = r2.json()
    assert body["applied"]
    assert body["skipped"] == []

    # The store now contains the new descriptor.
    r3 = client.get(f"/api/resources/{rid}?pool_id={pool_id}").json()
    assert "send email to colleague" in r3["descriptors"]


def test_approve_unknown_patch_returns_skip(client, pool_id):
    r = client.post(f"/api/patch_tray/approve?pool_id={pool_id}",
                      json={"patch_ids": ["does-not-exist"]})
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] == []
    assert body["skipped"] and body["skipped"][0]["reason"] == "not found"


def test_approve_requires_non_empty_list(client, pool_id):
    r = client.post(f"/api/patch_tray/approve?pool_id={pool_id}",
                      json={"patch_ids": []})
    assert r.status_code == 400


def test_reject_patch_marks_status_rejected(client, pool_id):
    r = client.post(f"/api/resources?pool_id={pool_id}", json={
        "name": "x", "content": "x", "tags": [],
        "descriptors": ["d"], "candidates": [], "test_queries": [], "custom": {},
    })
    rid = r.json()["id"]

    pid = uuid.uuid4().hex
    client.global_backend.save_patches(pool_id, [{
        "id": pid, "run_id": "r", "iter": 1, "status": "pending",
        "action": {"type": "add_descriptors", "resource_id": rid, "descriptors": ["new"]},
        "action_type": "add_descriptors", "resource_id": rid, "resource_name": "x",
        "case_query": "q", "verdict": "", "confidence": None,
        "created_at": "now", "requested_by": "",
    }])
    r2 = client.post(f"/api/patch_tray/reject?pool_id={pool_id}",
                      json={"patch_ids": [pid], "reason": "not relevant"})
    assert r2.status_code == 200
    # The tray endpoint groups by run_id; flatten to find our patch's status.
    tray = client.get(f"/api/patch_tray?pool_id={pool_id}").json()
    flattened = [p for run in tray["runs"] for p in run["patches"]]
    rec = next((p for p in flattened if p["id"] == pid), None)
    assert rec is not None
    assert rec["status"] == "rejected"
