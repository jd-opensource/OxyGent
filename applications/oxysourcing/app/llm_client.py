"""Centralized LLM chat-completion helper.
See README.md for the LLM client overview and telemetry mechanism.

Existing call sites (generate_candidates, batch_generate_candidates) inlined
the httpx + auth + JSON-extract dance. Reusing that across the new L2/L3
features (draft_resource, diagnose_failure, etc.) deserves one place.

Returns the raw text content; callers do their own structured-output
parsing (JSON-array, JSON-object, etc.). Strips a leading ```json fence if
present, since the LLM occasionally wraps even when told not to.

Each call emits a usage record (model, prompt_id, prompt_tokens,
completion_tokens, latency, cost, optional input/output snapshots) via the
telemetry callback at the bottom — that's how the Prompts page builds the
"Token usage" dashboard and the prompt-replay feature.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from app.config import get_config

logger = logging.getLogger("oxysourcing.llm")


class LLMError(RuntimeError):
    pass


# --- Telemetry sink ---------------------------------------------------------
# A callable installed by app.main on startup to persist each LLM call as
# an audit row. Kept as module-level so optimizer.py / mine.py / etc. don't
# need to thread a backend reference through every helper. Default is a
# no-op so unit tests / cli scripts don't blow up on an unwired logger.

_telemetry_sink: Callable[[dict], None] | None = None


def set_telemetry_sink(fn: Callable[[dict], None] | None):
    """Install a function to receive each completed LLM call's metadata."""
    global _telemetry_sink
    _telemetry_sink = fn


def _emit(record: dict):
    sink = _telemetry_sink
    if sink is None:
        return
    try:
        sink(record)
    except Exception:
        logger.exception("LLM telemetry sink failed")


def chat(
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.7,
    timeout: float = 90.0,
    response_format: str | None = None,  # "json_object" hint (best-effort)
    prompt_id: str | None = None,
    caller: str | None = None,
    pool_id: str | None = None,
    record_io: bool = True,
) -> str:
    """Run a single chat completion against the configured OpenAI-compatible LLM.

    Returns the assistant message content as a stripped string.

    `prompt_id` / `caller` / `pool_id` are passed through to the telemetry
    sink so the Prompts page can break down usage by template, by feature,
    and by pool. `record_io=True` (default) snapshots system/user/output
    text so the Replay feature can re-run with a new prompt template.
    """
    config = get_config()
    payload: dict[str, Any] = {
        "model": config.llm.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
    }
    if response_format == "json_object":
        # Many OpenAI-compatible servers honor this; the strict prompt
        # instructions still drive correctness on servers that don't.
        payload["response_format"] = {"type": "json_object"}
    started = time.time()
    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "model": config.llm.model,
        "prompt_id": prompt_id or "",
        "caller": caller or "",
        "pool_id": pool_id or "",
        "temperature": temperature,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "latency_ms": 0,
        "ok": False,
        "error": "",
    }
    if record_io:
        record["system_prompt"] = system_prompt
        record["user_prompt"] = user_prompt
    try:
        resp = httpx.post(
            config.llm.base_url,
            headers={
                "Authorization": f"Bearer {config.llm.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        record["prompt_tokens"] = prompt_tokens
        record["completion_tokens"] = completion_tokens
        record["total_tokens"] = prompt_tokens + completion_tokens
        # Cost = (input * cost_in + output * cost_out) / 1000
        record["cost_usd"] = round(
            (prompt_tokens * (config.llm.cost_per_1k_input or 0)
             + completion_tokens * (config.llm.cost_per_1k_output or 0)) / 1000.0, 6)
        record["ok"] = True
    except httpx.HTTPError as e:
        record["error"] = f"{type(e).__name__}: {e}"
        record["latency_ms"] = int((time.time() - started) * 1000)
        _emit(record)
        logger.exception("LLM call failed")
        raise LLMError(f"LLM call failed: {e}") from e
    record["latency_ms"] = int((time.time() - started) * 1000)
    stripped = _strip_fence(content.strip())
    if record_io:
        record["output"] = stripped
    _emit(record)
    return stripped


def chat_json(
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.7,
    timeout: float = 90.0,
    expect: str = "object",  # "object" or "array"
    prompt_id: str | None = None,
    caller: str | None = None,
    pool_id: str | None = None,
    record_io: bool = True,
) -> Any:
    """Like `chat`, but parses the response as JSON and validates the top type."""
    raw = chat(
        system_prompt,
        user_prompt,
        temperature=temperature,
        timeout=timeout,
        response_format="json_object" if expect == "object" else None,
        prompt_id=prompt_id,
        caller=caller,
        pool_id=pool_id,
        record_io=record_io,
    )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        # Last-ditch: find the first balanced JSON value in the text.
        salvaged = _salvage_json(raw)
        if salvaged is None:
            logger.error("LLM returned non-JSON: %r", raw[:500])
            raise LLMError(f"LLM did not return valid JSON: {e}") from e
        parsed = salvaged
    if expect == "object" and not isinstance(parsed, dict):
        raise LLMError(f"LLM returned {type(parsed).__name__}, expected JSON object")
    if expect == "array" and not isinstance(parsed, list):
        raise LLMError(f"LLM returned {type(parsed).__name__}, expected JSON array")
    return parsed


def _strip_fence(text: str) -> str:
    """Remove a leading/trailing ```...``` fence the model may emit."""
    if text.startswith("```"):
        # ```json\n... \n```  or  ```\n...\n```
        first_nl = text.find("\n")
        if first_nl > 0:
            text = text[first_nl + 1 :]
        if text.endswith("```"):
            text = text[: -3]
        text = text.strip()
    return text


def _salvage_json(text: str):
    """Find the first balanced JSON object or array in text, parse it, return None on failure."""
    starts = [i for i, c in enumerate(text) if c in "{["]
    for start in starts:
        opener = text[start]
        closer = "}" if opener == "{" else "]"
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
                continue
            if c == opener:
                depth += 1
            elif c == closer:
                depth -= 1
                if depth == 0:
                    snippet = text[start : i + 1]
                    try:
                        return json.loads(snippet)
                    except json.JSONDecodeError:
                        break
    return None
