"""Outbound webhook dispatcher for autopilot events.
See README.md (AI-assisted optimization) for supported formats, event types, and delivery semantics.

The L4 autopilot already detects KPI breaches and acts on them (kicks
off mine + optimizer dry-run, queues patches in the tray). For team
visibility we also fan out the breach event to webhook URLs the user
configured per pool — typically Slack, Lark, or DingTalk channel bots.

Design notes:

* Format-specific shaping. Each chat platform expects a slightly
  different envelope. We translate one canonical event payload into
  the platform's wire format here so callers can stay format-agnostic.
* Best-effort. Webhook failures NEVER bubble up to the autopilot tick.
  They get swallowed and (optionally) logged. The autopilot loop must
  not stall because someone's Slack URL rotated.
* Synchronous httpx with a tight timeout. The tick already runs in the
  global background loop's executor — adding a few seconds of webhook
  IO is fine and avoids the complexity of a separate dispatcher.
* No retry. If a delivery drops, the next breach (or manual test
  button) will resend. Permanent failures should be surfaced as
  configuration warnings on the Pools page rather than buried retries.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.url_validator import validate_url_ssrf

logger = logging.getLogger("oxysourcing.notifications")

DEFAULT_TIMEOUT = 8.0


def dispatch_event(*, event_kind: str, payload: dict, webhooks: list[dict],
                    pool_name: str = "") -> list[dict]:
    """Fan out one event to every configured webhook.

    `payload` is the canonical event body — see _build_*_body for the
    fields each event kind carries. `webhooks` is whatever the user saved
    on the autopilot config (`{name, url, format, events}` per row);
    rows without a matching event subscription are skipped.

    Returns a list of per-webhook delivery records (for the test endpoint
    + audit log). Never raises.
    """
    if not webhooks:
        return []
    results = []
    for hook in webhooks:
        if not isinstance(hook, dict):
            continue
        events = hook.get("events") or ["breach"]
        if event_kind not in events:
            continue
        url = (hook.get("url") or "").strip()
        if not url:
            continue
        fmt = (hook.get("format") or "generic").lower()
        name = hook.get("name") or url
        # SSRF validation — block internal IPs, non-http schemes, CRLF, etc.
        try:
            validate_url_ssrf(url)
        except ValueError as ssrf_err:
            logger.warning("webhook URL blocked (SSRF): %s (%s) — %s", name, url, ssrf_err)
            results.append({
                "name": name,
                "format": fmt,
                "ok": False,
                "status_code": 0,
                "error": f"URL blocked: {ssrf_err}",
            })
            continue
        try:
            body = _shape_payload(fmt, event_kind, payload, pool_name=pool_name)
            r = httpx.post(url, json=body, timeout=DEFAULT_TIMEOUT)
            ok = 200 <= r.status_code < 300
            results.append({
                "name": name,
                "format": fmt,
                "ok": ok,
                "status_code": r.status_code,
                "error": "" if ok else (r.text[:200] if r.text else f"HTTP {r.status_code}"),
            })
        except Exception as e:
            logger.warning("webhook delivery failed: %s (%s) — %s", name, url, e)
            results.append({
                "name": name,
                "format": fmt,
                "ok": False,
                "status_code": 0,
                "error": str(e)[:200],
            })
    return results


def _shape_payload(fmt: str, event_kind: str, payload: dict, *, pool_name: str = "") -> Any:
    """Translate the canonical event into the wire format for `fmt`."""
    title, lines = _human_summary(event_kind, payload, pool_name=pool_name)
    if fmt == "slack":
        # Slack incoming webhooks accept either a plain {text} or a
        # blocks array. Plain text is widely supported (Mattermost too).
        return {"text": "*" + title + "*\n" + "\n".join(lines)}
    if fmt == "lark":
        # Lark / 飞书 custom bot expects a `msg_type` envelope.
        return {
            "msg_type": "text",
            "content": {"text": title + "\n" + "\n".join(lines)},
        }
    if fmt == "dingtalk":
        return {
            "msgtype": "text",
            "text": {"content": title + "\n" + "\n".join(lines)},
        }
    # generic — full structured payload, useful for HTTP listeners that
    # want to do their own routing.
    return {
        "event": event_kind,
        "pool_name": pool_name,
        "title": title,
        "summary": "\n".join(lines),
        "payload": payload,
    }


def _human_summary(event_kind: str, payload: dict, *, pool_name: str = "") -> tuple[str, list[str]]:
    """Produce a title + body lines that read well in any chat client.

    Plain text (no markdown), since Lark/DingTalk treat markdown
    inconsistently and Slack accepts it but doesn't require it.
    """
    if event_kind == "breach":
        breaches = payload.get("breaches") or []
        title = f"⚠️ OxySourcing auto-pilot: KPI breach in pool '{pool_name or payload.get('pool_id', '?')}'"
        lines = []
        for b in breaches:
            rule = b.get("rule") or "rule"
            # `latest` is the field name written by autopilot.check_breaches.
            obs = b.get("latest")
            thr = b.get("threshold")
            try:
                obs_s = f"{float(obs):.3f}" if obs is not None else "?"
            except Exception:
                obs_s = str(obs)
            try:
                thr_s = f"{float(thr):.3f}" if thr is not None else "?"
            except Exception:
                thr_s = str(thr)
            lines.append(f"• {rule}: {obs_s} (threshold {thr_s})")
        if not lines:
            lines.append("• (no rule details)")
        if payload.get("pipeline_will_run"):
            lines.append("Pipeline will run: Mine + Optimizer dry-run.")
        else:
            lines.append("Pipeline suppressed (recent run within min gap).")
        return title, lines
    if event_kind == "pipeline_succeeded":
        title = f"✅ OxySourcing auto-pilot: pipeline finished in pool '{pool_name or payload.get('pool_id', '?')}'"
        lines = [
            f"• Trigger: {payload.get('trigger', '?')}",
            f"• Stages: {', '.join((s.get('name', '?') for s in (payload.get('stages') or [])))}",
            f"• Patches queued for review: {payload.get('patches_queued', 0)}",
        ]
        return title, lines
    if event_kind == "circuit_broken":
        title = f"🛑 OxySourcing auto-pilot: circuit breaker tripped on pool '{pool_name or payload.get('pool_id', '?')}'"
        lines = [
            f"• {payload.get('error') or 'Consecutive failures.'}",
            "Auto-pilot is paused until the cooldown window ends. Investigate before re-enabling.",
        ]
        return title, lines
    if event_kind == "test":
        title = f"🔔 OxySourcing webhook test from pool '{pool_name or payload.get('pool_id', '?')}'"
        lines = [
            "If you can read this, the webhook is wired correctly.",
            f"Format: {payload.get('format', '?')}",
        ]
        return title, lines
    # Fallback for unknown kinds.
    title = f"OxySourcing event: {event_kind}"
    lines = [str(payload)[:500]]
    return title, lines
