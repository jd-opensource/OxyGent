"""API regression tests for previously fixed issues."""
from __future__ import annotations

from unittest.mock import MagicMock


# -- #25 'or' fallback no longer collapses 0.0 ---------------------------

def test_eval_regression_check_uses_zero_recall_not_fallback(client, pool_id):
    """If `weighted_recall_at_n` is exactly 0.0, the regression check must
    treat that as a real value, not fall through to `recall_at_n`."""
    gb = client.global_backend
    gb.save_eval_result(pool_id, {
        "id": "e1", "pool_id": pool_id, "timestamp": "2026-06-12T00:00:00Z",
        "weighted_recall_at_n": 0.85, "recall_at_n": 0.85,
        "weighted_fp_rate": 0.0, "fp_rate": 0.0, "top_n": 5,
        "total_queries": 1, "passed_count": 1, "failed_count": 0,
        "passed_cases": [], "failed_cases": [],
    })
    gb.save_eval_result(pool_id, {
        "id": "e2", "pool_id": pool_id, "timestamp": "2026-06-12T01:00:00Z",
        "weighted_recall_at_n": 0.0, "recall_at_n": 0.0,
        "weighted_fp_rate": 0.0, "fp_rate": 0.0, "top_n": 5,
        "total_queries": 1, "passed_count": 0, "failed_count": 1,
        "passed_cases": [], "failed_cases": [],
    })
    r = client.get(f"/api/eval_history/regression_check?pool_id={pool_id}&recall_drop_threshold=0.05")
    assert r.status_code == 200
    body = r.json()
    assert body.get("regressed") is True


# -- #29 delete_pool fan-outs to global cleanup helpers ------------------

def test_delete_pool_calls_global_cleanup_helpers(client, pool_id):
    gb = client.global_backend
    calls: list[str] = []

    for name in ("clear_recall_history", "delete_patches",
                  "delete_mine_candidates", "delete_test_metadata"):
        original = getattr(gb, name)

        def _make_spy(fn, n):
            def _spy(*a, **kw):
                calls.append(n)
                return fn(*a, **kw)
            return _spy

        setattr(gb, name, _make_spy(original, name))

    r = client.delete(f"/api/pools/{pool_id}")
    assert r.status_code == 204
    assert "clear_recall_history" in calls
    assert "delete_patches" in calls
    assert "delete_mine_candidates" in calls
    assert "delete_test_metadata" in calls


# -- #30 source-level guardrail for the optimizer-summary key -----------

def test_pipeline_webhook_reads_summary_proposed_in_source():
    """The dispatcher branch should consume stage.summary.proposed, not the
    nonexistent stage.output.patches_queued. This is a source-level guardrail
    against a future refactor that re-introduces the key mismatch."""
    import app.autopilot as ap
    src = open(ap.__file__).read()
    assert 'summary.get("proposed")' in src
    assert 'stage.get("output")' not in src


# -- #37 CSV export neutralizes formula injection -----------------------

def test_csv_export_neutralizes_formula_injection(client, pool_id):
    payload = {
        "name": "=cmd|'/C calc'!A0",
        "content": "+normal",
        "tags": [],
        "descriptors": ["@evil"],
        "candidates": [], "test_queries": [], "custom": {},
        "notes": "-7+5",
    }
    client.post(f"/api/resources?pool_id={pool_id}", json=payload)
    r = client.get(f"/api/resources/export?pool_id={pool_id}&format=csv")
    assert r.status_code == 200
    body = r.text
    assert "'=cmd|" in body
    assert "'+normal" in body
    assert "'@evil" in body
    assert "'-7+5" in body
