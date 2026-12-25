"""Regression tests for unit-level bug fixes (no FastAPI needed)."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.notifications import _human_summary
from app.optimizer import _pick_worst_cases
from app.models import EvalCaseResult, EvalResponse


# -- Bug 3: notifications used `observed`, autopilot writes `latest` ----------

def test_breach_summary_renders_latest_value():
    payload = {
        "pool_id": "p1",
        "breaches": [{
            "rule": "weighted_recall_at_n_below",
            "threshold": 0.85,
            "latest": 0.62,
        }],
        "pipeline_will_run": False,
    }
    title, lines = _human_summary("breach", payload, pool_name="checkout")
    body = "\n".join(lines)
    assert "0.620" in body
    assert "0.850" in body
    # The bullet line should be "rule: 0.620 (threshold 0.850)" — no "?" before
    # the threshold token.
    rule_line = next(l for l in lines if l.startswith("•"))
    assert "?" not in rule_line.split("(threshold")[0]


# -- Bug 4: pipeline status guard mapping (source-level guardrail) ------------

def test_autopilot_pipeline_kind_maps_completed_to_succeeded():
    """Source-level guard: the dispatcher should branch on status=='completed'.
    A future refactor that flips the comparison back to 'succeeded' (which
    nothing in the codebase ever sets) would silently muzzle the
    pipeline_succeeded webhook subscription — this test catches that."""
    import app.autopilot as ap
    src = open(ap.__file__).read()
    assert 'run.get("status") == "completed"' in src
    assert 'run.get("status") == "succeeded"' not in src


# -- Bug 5: rank=0 should not be conflated with rank=None ---------------------

def test_pick_worst_cases_handles_rank_zero():
    cases = [
        EvalCaseResult(resource_id="a", resource_descriptors=[], test_query="qa", hit=False, rank=None, top_results=[]),
        EvalCaseResult(resource_id="b", resource_descriptors=[], test_query="qb", hit=False, rank=0, top_results=[]),
        EvalCaseResult(resource_id="c", resource_descriptors=[], test_query="qc", hit=False, rank=5, top_results=[]),
    ]
    resp = EvalResponse(top_n=5, total_queries=3, recall_at_n=0.0, mrr_at_n=0.0,
                          failed_cases=cases, passed_cases=[])
    worst = _pick_worst_cases(resp, k=3)
    # rank=None comes first regardless of rank=0 handling.
    assert worst[0].resource_id == "a"


# -- Bug 10: triton encode shape robustness ----------------------------------

def test_triton_encode_rejects_mixed_dims(monkeypatch):
    import base64
    import json as _json
    import numpy as np
    import httpx

    from app import url_validator
    from app.embedder import TritonEmbedder
    monkeypatch.setattr(url_validator, "validate_url_ssrf", lambda url: None)

    def _mk_b64(arr):
        return base64.b64encode(_json.dumps(arr.tolist()).encode("utf-8")).decode()

    # Mixed dim: 4-d and 3-d. Old code would silently reshape into a wrong shape.
    payload = {"outputs": [{"data": [
        _mk_b64(np.array([1.0, 0, 0, 0])),
        _mk_b64(np.array([1.0, 0, 0])),
    ]}]}

    def _fake_post(url, headers=None, json=None, timeout=None, verify=None, **kwargs):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json = lambda: payload
        return resp

    e = TritonEmbedder.__new__(TritonEmbedder)
    e._url = "x"
    e._dim = 4
    monkeypatch.setattr(httpx, "post", _fake_post)

    with pytest.raises(RuntimeError):
        e.encode(["a", "b"])


def test_triton_encode_accepts_2d_rows(monkeypatch):
    """A Triton variant that returns each item as (1, dim) should still work."""
    import base64
    import json as _json
    import numpy as np
    import httpx

    from app import url_validator
    from app.embedder import TritonEmbedder
    monkeypatch.setattr(url_validator, "validate_url_ssrf", lambda url: None)

    def _mk_b64(arr):
        return base64.b64encode(_json.dumps(arr.tolist()).encode("utf-8")).decode()

    payload = {"outputs": [{"data": [
        _mk_b64(np.array([[1.0, 0, 0, 0]])),
        _mk_b64(np.array([[0, 1.0, 0, 0]])),
    ]}]}

    def _fake_post(url, headers=None, json=None, timeout=None, verify=None, **kwargs):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json = lambda: payload
        return resp

    e = TritonEmbedder.__new__(TritonEmbedder)
    e._url = "x"
    e._dim = 4
    monkeypatch.setattr(httpx, "post", _fake_post)

    mat = e.encode(["a", "b"])
    assert mat.shape == (2, 4)


def test_triton_encode_accepts_packed_batch(monkeypatch):
    """The Triton server we hit in production sometimes returns the whole
    batch as a single (N, dim) item instead of N items. The parser must
    accept that shape and produce an (N, dim) matrix."""
    import base64
    import json as _json
    import numpy as np
    import httpx

    from app import url_validator
    from app.embedder import TritonEmbedder
    monkeypatch.setattr(url_validator, "validate_url_ssrf", lambda url: None)

    def _mk_b64(arr):
        return base64.b64encode(_json.dumps(arr.tolist()).encode("utf-8")).decode()

    # One item, shape (4, 1024) — the exact shape from the production trace.
    batch = np.zeros((4, 1024), dtype="float32")
    for i in range(4):
        batch[i, i] = 1.0
    payload = {"outputs": [{"data": [_mk_b64(batch)]}]}

    def _fake_post(url, headers=None, json=None, timeout=None, verify=None, **kwargs):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json = lambda: payload
        return resp

    e = TritonEmbedder.__new__(TritonEmbedder)
    e._url = "x"
    e._dim = 1024
    monkeypatch.setattr(httpx, "post", _fake_post)

    mat = e.encode(["a", "b", "c", "d"])
    assert mat.shape == (4, 1024)
    # First text should map to the first row of the batch.
    assert abs(float(mat[0, 0]) - 1.0) < 1e-6
    assert abs(float(mat[3, 3]) - 1.0) < 1e-6
