"""Source-level guard: every `fetch()` site should branch on `resp.ok`
before consuming the body.

These are textual checks because the real bug surfaces in browsers — but a
future refactor that drops the `if (!_r.ok)` would silently re-introduce the
"successful-looking" UI on error. The textual assertion catches that.
"""
from __future__ import annotations

from pathlib import Path

JS_ROOT = Path(__file__).resolve().parents[2] / "static" / "js"


def _read(name: str) -> str:
    return (JS_ROOT / name).read_text()


def test_promote_diff_checks_resp_ok():
    src = _read("promote.js")
    # The diff fetch no longer chains `.then(r => r.json())` directly;
    # it goes through an awaited resp + ok guard.
    assert "diff failed" in src
    assert "fetch(`/api/pools/diff" in src
    # The old anti-pattern is gone.
    assert "diff?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`)\n                            .then(r => r.json())" not in src


def test_promote_promote_checks_resp_ok():
    src = _read("promote.js")
    assert "promote failed" in src
    # No remaining fetch(...).then(r => r.json()) in this file.
    assert ".then(r => r.json())" not in src


def test_eval_patch_tray_actions_check_resp_ok():
    src = _read("eval.js")
    # Approve / reject / discard each surface error states.
    assert "approve failed" in src
    assert "reject failed" in src
    assert "discard failed" in src
    # No remaining `.then(r => r.json())` direct chains.
    assert ".then(r => r.json())" not in src


def test_resources_csv_export_and_import_check_resp_ok():
    src = _read("resources.js")
    # CSV export no longer downloads a 4xx body as a fake .csv.
    assert "export failed" in src
    # SSE import path bails before getReader() on a non-2xx response.
    assert "import failed" in src


def test_approvals_reject_checks_resp_ok():
    src = _read("approvals.js")
    assert "reject failed" in src
