"""L3 — Recall Optimizer Agent (sandbox mode).
See README.md (AI-assisted optimization) for the optimizer architecture and patch lifecycle.

Goal-driven autonomous loop, but **never mutates the production store**.

    plan -> diagnose (LLM) -> stage in sandbox -> simulated re-eval -> decide

The optimizer iterates against an in-memory overlay (`Sandbox`) that
layers proposed adds/removes on top of the live store at scoring time.
When the run finishes, all staged patches are persisted to the **Patch
Tray** (status=pending). A human reviews and approves them on the Eval
page; only on approval do they hit the real store via `apply_patch`.

This means:
  - Production recall output is NEVER affected by the optimizer.
  - Re-eval between iterations is *simulated* — directionally accurate
    but with ±1-3pp absolute drift vs real eval. That's enough signal
    for the agent to decide whether to keep iterating.
  - Final accuracy is established by a real eval the user runs after
    approving the patches.

Streams progress as SSE events.

Event types:
  - run_started        {run_id, goal, baseline_recall, baseline_mrr, sim_note}
  - iteration_started  {iter, target_count, current_recall, current_mrr}
  - case_diagnosed     {iter, case_idx, query, expected_name, verdict, summary, patches_n, actions_preview}
  - case_failed        {iter, case_idx, query, error}
  - patch_proposed     {iter, action_type, resource_id, resource_name, detail}
  - patch_skipped      {iter, reason, action_type, resource_id}
  - iteration_finished {iter, patches_proposed, sim_recall, sim_mrr, delta_sim_recall}
  - run_finished       {run_id, iterations, proposed, stop_reason, baseline, sim_final, summary, tray_url_hint}
  - error              {error}
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Iterable

from app.llm_client import chat, chat_json, LLMError
from app.models import EvalResponse
from app.optimizer_sandbox import Sandbox

logger = logging.getLogger("oxysourcing.optimizer")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pick_worst_cases(eval_resp: EvalResponse, k: int) -> list:
    """Worst = missed entirely (rank=None) first, then largest rank."""
    cases = list(eval_resp.failed_cases or [])
    # Use an explicit sentinel so rank=0 isn't conflated with rank=None.
    cases.sort(key=lambda c: (c.rank is None, c.rank if c.rank is not None else 0), reverse=True)
    return cases[:k]


def _format_top_block(case_top_results: list, store) -> str:
    """Stable 'name + matched + all-descriptors' rendering for the LLM prompt."""
    lines = []
    for i, r in enumerate(case_top_results):
        rid = r.resource.id
        rname = r.resource.name
        matched = r.matched_descriptor
        rr = store.get_resource(rid)
        descs = rr.descriptors if rr is not None else []
        lines.append(
            f"#{i+1} score={r.score:.3f} resource_id={rid} name=\"{rname}\"\n"
            f"   matched_descriptor: {matched!r}\n"
            f"   all descriptors: {descs}"
        )
    return "\n".join(lines)


def _diagnose_case(prompt_store, store, case, top_n: int) -> dict:
    """Call diagnose_failure prompt, return validated patches dict (or {} on no-op)."""
    expected_id = case.resource_id
    expected = store.get_resource(expected_id)
    if expected is None:
        return {}
    expected_rank = case.rank if case.rank else 0
    top_block = _format_top_block(case.top_results or [], store)
    system_msg, user_msg, temperature = prompt_store.render(
        "diagnose_failure",
        {
            "query": case.test_query,
            "expected_id": expected.id,
            "expected_name": expected.name,
            "expected_content": (expected.content or "")[:600],
            "expected_descriptors": str(expected.descriptors),
            "top_n": str(top_n),
            "top_results_block": top_block,
            "expected_rank": str(expected_rank) if expected_rank > 0 else "not in top-K",
        },
    )
    try:
        diag = chat_json(system_msg, user_msg, temperature=temperature, expect="object",
                         prompt_id="diagnose_failure", caller="optimizer")
    except LLMError as e:
        return {"_error": str(e)}

    seen_rids = {r.resource.id for r in (case.top_results or [])}
    patches = diag.get("patches") or {}
    raw_removes = patches.get("remove_descriptors_from_intercepting") or []
    safe_removes = []
    for entry in raw_removes:
        if not isinstance(entry, dict):
            continue
        rid = str(entry.get("resource_id", ""))
        desc = str(entry.get("descriptor", ""))
        if not rid or not desc or rid not in seen_rids:
            continue
        rr = store.get_resource(rid)
        if rr is None or desc not in rr.descriptors:
            continue
        safe_removes.append({"resource_id": rid, "descriptor": desc, "reason": str(entry.get("reason", ""))})

    add_descs = [str(x).strip() for x in (patches.get("add_descriptors_to_expected") or []) if str(x).strip()]
    add_descs = [d for d in add_descs if d not in expected.descriptors]

    return {
        "verdict": str(diag.get("verdict", "")),
        "summary": str(diag.get("summary", "")),
        "expected_resource_id": expected.id,
        "expected_resource_name": expected.name,
        "add_descriptors_to_expected": add_descs,
        "remove_descriptors_from_intercepting": safe_removes,
        "promote_test_query": bool(patches.get("promote_test_query", False)),
        "promote_test_query_text": case.test_query,
    }


def _patches_to_actions(patches: dict, allow_remove: bool, allow_promote: bool) -> list[dict]:
    """Translate diagnosis into atomic action dicts (one per change)."""
    actions: list[dict] = []
    rid = patches.get("expected_resource_id")
    for d in patches.get("add_descriptors_to_expected", []):
        if not d:
            continue
        actions.append({"type": "add_descriptors", "resource_id": rid, "descriptors": [d]})
    if allow_remove:
        for entry in patches.get("remove_descriptors_from_intercepting", []):
            actions.append({
                "type": "remove_descriptor",
                "resource_id": entry["resource_id"],
                "descriptor": entry["descriptor"],
                "reason": entry.get("reason", ""),
            })
    if allow_promote and patches.get("promote_test_query"):
        actions.append({
            "type": "promote_test_query",
            "resource_id": rid,
            "text": patches.get("promote_test_query_text", ""),
        })
    return actions


def _stage_action_in_sandbox(sandbox: Sandbox, store, action: dict) -> tuple[bool, str]:
    """Stage a proposed action in the overlay. Never writes to the store.

    Returns (ok, message). Validates against current store state so we
    don't propose patches that are already obsolete (e.g. descriptor
    already exists in the resource).
    """
    if not isinstance(action, dict):
        return False, "invalid action"
    atype = action.get("type")
    rid = str(action.get("resource_id", ""))
    r = store.get_resource(rid) if rid else None
    if r is None:
        return False, "resource not found"
    try:
        if atype == "add_descriptors":
            phrases = [str(x).strip() for x in (action.get("descriptors") or []) if str(x).strip()]
            phrases = [p for p in phrases if p not in r.descriptors]
            if not phrases:
                return False, "all already present"
            for p in phrases:
                sandbox.stage_add_descriptor(rid, p)
            return True, f"+{len(phrases)} desc (sim)"
        if atype == "remove_descriptor":
            desc = str(action.get("descriptor", ""))
            if desc not in r.descriptors or len(r.descriptors) <= 1:
                return False, "not present or last descriptor"
            sandbox.stage_remove_descriptor(rid, desc)
            return True, "-1 desc (sim)"
        if atype == "promote_test_query":
            text = str(action.get("text", "")).strip()
            if not text:
                return False, "empty text"
            if text in r.descriptors:
                return False, "already a descriptor"
            sandbox.stage_add_descriptor(rid, text)
            return True, "↑ promoted (sim)"
        return False, f"unknown action type {atype!r}"
    except Exception as e:
        return False, f"error: {e}"


def _action_to_patch_record(
    action: dict, *, store, run_id: str, iter_num: int, case_query: str, verdict: str, confidence: float | None,
    requested_by: str = "",
) -> dict:
    """Build the persistent Patch Tray record for an action."""
    rid = str(action.get("resource_id", ""))
    r = store.get_resource(rid) if rid else None
    rname = r.name if r else ""
    return {
        "id": uuid.uuid4().hex,
        "run_id": run_id,
        "iter": iter_num,
        "status": "pending",
        "action": action,
        "action_type": action.get("type"),
        "resource_id": rid,
        "resource_name": rname,
        "case_query": case_query,
        "verdict": verdict,
        "confidence": confidence,
        "created_at": _now_iso(),
        "requested_by": requested_by,
    }


def run_optimizer(
    *,
    store,
    prompt_store,
    global_backend,
    pool_id: str,
    audit_fn,
    is_disconnected,
    goal_recall: float | None = None,
    goal_mrr: float | None = None,
    top_n: int = 5,
    max_iterations: int = 5,
    targets_per_iter: int = 5,
    allow_remove: bool = True,
    allow_promote: bool = True,
    dry_run: bool = False,
    requested_by: str = "",
) -> Iterable[dict]:
    """Yield SSE-shaped events.

    Sandbox mode: every patch is **proposed**, not applied. At run
    completion the proposed patches are persisted to the Patch Tray for
    human approval. Production recall output is unaffected.

    `dry_run=True` further suppresses persisting to the tray (pure
    preview — useful for "show me what the LLM would propose").
    """
    iter_count = 0
    proposed_total = 0
    iter_log: list[str] = []
    run_id = uuid.uuid4().hex
    pending_records: list[dict] = []

    try:
        sandbox = Sandbox(store)
        sandbox.prepare()

        if sandbox.total_queries == 0:
            yield {"type": "run_finished", "stop_reason": "no_test_queries",
                   "run_id": run_id, "iterations": 0, "proposed": 0,
                   "baseline": {"recall": 0.0, "mrr": 0.0},
                   "sim_final": {"recall": 0.0, "mrr": 0.0},
                   "summary": "No test queries to optimize against. Add some to your resources first.",
                   "dry_run": dry_run}
            return

        # Baseline simulated eval (no overlay yet → identical to real eval).
        eval_resp = sandbox.simulated_eval(top_n=top_n)
        baseline_recall = eval_resp.recall_at_n
        baseline_mrr = eval_resp.mrr_at_n
        current_recall = baseline_recall
        current_mrr = baseline_mrr

        yield {
            "type": "run_started",
            "run_id": run_id,
            "goal_recall": goal_recall,
            "goal_mrr": goal_mrr,
            "top_n": top_n,
            "max_iterations": max_iterations,
            "targets_per_iter": targets_per_iter,
            "allow_remove": allow_remove,
            "allow_promote": allow_promote,
            "dry_run": dry_run,
            "baseline_recall": baseline_recall,
            "baseline_mrr": baseline_mrr,
            "total_queries": eval_resp.total_queries,
            "failed_count": len(eval_resp.failed_cases or []),
            "sim_note": "All metrics are simulated against an in-memory overlay. The store is untouched.",
        }

        if _goal_met(current_recall, current_mrr, goal_recall, goal_mrr):
            yield _finish(run_id, "goal_already_met", iter_count, proposed_total,
                          baseline_recall, baseline_mrr, current_recall, current_mrr,
                          summary=f"Goal already met at baseline (recall@{top_n}={current_recall:.3f}).",
                          dry_run=dry_run)
            return

        consecutive_no_progress = 0

        while iter_count < max_iterations:
            if is_disconnected():
                _persist_tray(global_backend, pool_id, pending_records, dry_run, audit_fn, run_id)
                yield _finish(run_id, "cancelled", iter_count, proposed_total,
                              baseline_recall, baseline_mrr, current_recall, current_mrr,
                              summary="Cancelled by user.", dry_run=dry_run)
                return

            iter_count += 1
            failed = _pick_worst_cases(eval_resp, targets_per_iter)
            yield {
                "type": "iteration_started",
                "iter": iter_count,
                "target_count": len(failed),
                "current_recall": current_recall,
                "current_mrr": current_mrr,
            }
            if not failed:
                yield {"type": "iteration_finished", "iter": iter_count,
                       "patches_proposed": 0, "sim_recall": current_recall, "sim_mrr": current_mrr,
                       "delta_sim_recall": 0.0, "skipped_reason": "no failed cases left"}
                iter_log.append(f"iter {iter_count}: no failed cases — break")
                break

            iter_proposed = 0
            for case_idx, case in enumerate(failed):
                if is_disconnected():
                    break
                patches = _diagnose_case(prompt_store, store, case, top_n)
                if "_error" in patches:
                    yield {"type": "case_failed", "iter": iter_count, "case_idx": case_idx,
                           "query": case.test_query, "error": patches["_error"]}
                    continue

                actions = _patches_to_actions(patches, allow_remove=allow_remove, allow_promote=allow_promote)
                yield {
                    "type": "case_diagnosed",
                    "iter": iter_count,
                    "case_idx": case_idx,
                    "query": case.test_query,
                    "expected_name": patches.get("expected_resource_name", ""),
                    "verdict": patches.get("verdict", ""),
                    "summary": patches.get("summary", ""),
                    "patches_n": len(actions),
                    "actions_preview": actions[:6],
                }

                for action in actions:
                    ok, msg = _stage_action_in_sandbox(sandbox, store, action)
                    if ok:
                        rr = store.get_resource(action.get("resource_id", ""))
                        rname = rr.name if rr else action.get("resource_id", "")
                        yield {"type": "patch_proposed", "iter": iter_count,
                               "action_type": action.get("type"),
                               "resource_id": action.get("resource_id"),
                               "resource_name": rname, "detail": msg}
                        # Stash for tray persistence.
                        rec = _action_to_patch_record(
                            action, store=store, run_id=run_id, iter_num=iter_count,
                            case_query=case.test_query,
                            verdict=patches.get("verdict", ""),
                            confidence=None,
                            requested_by=requested_by,
                        )
                        pending_records.append(rec)
                        iter_proposed += 1
                        proposed_total += 1
                    else:
                        yield {"type": "patch_skipped", "iter": iter_count, "reason": msg,
                               "action_type": action.get("type"),
                               "resource_id": action.get("resource_id")}

            if iter_proposed == 0:
                yield {"type": "iteration_finished", "iter": iter_count,
                       "patches_proposed": 0, "sim_recall": current_recall, "sim_mrr": current_mrr,
                       "delta_sim_recall": 0.0, "skipped_reason": "no patches proposed"}
                iter_log.append(f"iter {iter_count}: no patches proposed")
                _persist_tray(global_backend, pool_id, pending_records, dry_run, audit_fn, run_id)
                yield _finish(run_id, "no_patches_to_apply", iter_count, proposed_total,
                              baseline_recall, baseline_mrr, current_recall, current_mrr,
                              summary=_llm_summary(prompt_store, goal_recall, goal_mrr, top_n,
                                                   iter_count, baseline_recall, baseline_mrr,
                                                   current_recall, current_mrr,
                                                   proposed_total, "no_patches_to_apply", iter_log),
                              dry_run=dry_run)
                return

            # Simulated re-eval.
            eval_resp = sandbox.simulated_eval(top_n=top_n)
            new_recall = eval_resp.recall_at_n
            new_mrr = eval_resp.mrr_at_n
            delta_recall = new_recall - current_recall
            iter_log.append(
                f"iter {iter_count}: proposed={iter_proposed}, "
                f"sim_recall {current_recall:.3f}→{new_recall:.3f} (Δ{delta_recall:+.3f}), "
                f"sim_mrr {current_mrr:.3f}→{new_mrr:.3f}"
            )
            current_recall = new_recall
            current_mrr = new_mrr
            yield {
                "type": "iteration_finished",
                "iter": iter_count,
                "patches_proposed": iter_proposed,
                "sim_recall": new_recall,
                "sim_mrr": new_mrr,
                "delta_sim_recall": delta_recall,
            }

            if _goal_met(current_recall, current_mrr, goal_recall, goal_mrr):
                _persist_tray(global_backend, pool_id, pending_records, dry_run, audit_fn, run_id)
                yield _finish(run_id, "goal_met", iter_count, proposed_total,
                              baseline_recall, baseline_mrr, current_recall, current_mrr,
                              summary=_llm_summary(prompt_store, goal_recall, goal_mrr, top_n,
                                                   iter_count, baseline_recall, baseline_mrr,
                                                   current_recall, current_mrr,
                                                   proposed_total, "goal_met", iter_log),
                              dry_run=dry_run)
                return

            if delta_recall <= 0.0001:
                consecutive_no_progress += 1
                if consecutive_no_progress >= 2:
                    _persist_tray(global_backend, pool_id, pending_records, dry_run, audit_fn, run_id)
                    yield _finish(run_id, "no_progress", iter_count, proposed_total,
                                  baseline_recall, baseline_mrr, current_recall, current_mrr,
                                  summary=_llm_summary(prompt_store, goal_recall, goal_mrr, top_n,
                                                       iter_count, baseline_recall, baseline_mrr,
                                                       current_recall, current_mrr,
                                                       proposed_total, "no_progress", iter_log),
                                  dry_run=dry_run)
                    return
            else:
                consecutive_no_progress = 0

        _persist_tray(global_backend, pool_id, pending_records, dry_run, audit_fn, run_id)
        yield _finish(run_id, "max_iterations", iter_count, proposed_total,
                      baseline_recall, baseline_mrr, current_recall, current_mrr,
                      summary=_llm_summary(prompt_store, goal_recall, goal_mrr, top_n,
                                           iter_count, baseline_recall, baseline_mrr,
                                           current_recall, current_mrr,
                                           proposed_total, "max_iterations", iter_log),
                      dry_run=dry_run)

    except Exception as e:
        logger.exception("optimizer crashed")
        yield {"type": "error", "error": str(e)}
        # Even on crash, persist the patches we already staged so the user
        # can decide whether to apply or discard them.
        try:
            _persist_tray(global_backend, pool_id, pending_records, dry_run, audit_fn, run_id)
        except Exception:
            logger.exception("failed to persist patch tray after crash")


def _finish(run_id, stop_reason, iter_count, proposed_total,
            baseline_recall, baseline_mrr, sim_recall, sim_mrr, *,
            summary, dry_run) -> dict:
    return {
        "type": "run_finished",
        "run_id": run_id,
        "stop_reason": stop_reason,
        "iterations": iter_count,
        "proposed": proposed_total,
        "baseline": {"recall": baseline_recall, "mrr": baseline_mrr},
        "sim_final": {"recall": sim_recall, "mrr": sim_mrr},
        "summary": summary,
        "dry_run": dry_run,
    }


def _persist_tray(global_backend, pool_id: str, records: list[dict], dry_run: bool, audit_fn, run_id: str):
    """Write proposed patches to the Patch Tray (skipped if dry-run)."""
    if dry_run:
        return
    if not records:
        return
    try:
        global_backend.save_patches(pool_id, records)
        audit_fn(action="optimizer_proposed",
                 target_id=run_id,
                 detail=f"Optimizer queued {len(records)} patch(es) for human review (run {run_id[:8]})")
    except Exception:
        logger.exception("save_patches failed")


def _goal_met(recall: float, mrr: float, goal_recall: float | None, goal_mrr: float | None) -> bool:
    if goal_recall is not None and recall < goal_recall:
        return False
    if goal_mrr is not None and mrr < goal_mrr:
        return False
    if goal_recall is None and goal_mrr is None:
        return False
    return True


def _llm_summary(
    prompt_store,
    goal_recall, goal_mrr, top_n,
    iter_count,
    start_recall, start_mrr,
    final_recall, final_mrr,
    patches_applied,
    stop_reason,
    iter_log,
) -> str:
    """Best-effort: ask LLM for a concise natural-language summary."""
    goal_str = []
    if goal_recall is not None: goal_str.append(f"recall@{top_n} ≥ {goal_recall:.3f}")
    if goal_mrr is not None: goal_str.append(f"mrr@{top_n} ≥ {goal_mrr:.3f}")
    goal_str = "; ".join(goal_str) or "(no explicit threshold)"
    try:
        sys, usr, temp = prompt_store.render("optimizer_summary", {
            "goal": goal_str,
            "iter_count": str(iter_count),
            "top_n": str(top_n),
            "start_recall": f"{start_recall:.3f}",
            "start_mrr": f"{start_mrr:.3f}",
            "final_recall": f"{final_recall:.3f}",
            "final_mrr": f"{final_mrr:.3f}",
            "patches_applied": str(patches_applied),
            "stop_reason": stop_reason,
            "iter_log": "\n".join(iter_log) if iter_log else "(no iterations)",
        })
        return chat(sys, usr, temperature=temp, timeout=30,
                    prompt_id="optimizer_summary", caller="optimizer")
    except Exception:
        delta = final_recall - start_recall
        return (f"Stopped: {stop_reason}. {iter_count} iteration(s), {patches_applied} patch(es) proposed. "
                f"Simulated recall@{top_n} {start_recall:.3f} → {final_recall:.3f} (Δ{delta:+.3f}). "
                f"Note: numbers are simulated; the real metric will be confirmed when you approve patches.")
