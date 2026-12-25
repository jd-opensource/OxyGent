"""llm_client: chat/chat_json with mocked httpx, telemetry sink, JSON salvage."""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from app import llm_client
from app.llm_client import LLMError, chat, chat_json, set_telemetry_sink, _strip_fence, _salvage_json


def _stub_post(content: str, *, prompt_tokens: int = 10, completion_tokens: int = 5):
    """Build a callable that mimics httpx.post returning a chat-completion."""
    def _fake_post(url, headers=None, json=None, timeout=None):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json = lambda: {
            "choices": [{"message": {"content": content}}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        return resp
    return _fake_post


def test_chat_returns_stripped_content_and_emits_telemetry(monkeypatch):
    records: list[dict] = []
    set_telemetry_sink(records.append)
    try:
        monkeypatch.setattr(llm_client.httpx, "post", _stub_post("hello world"))
        out = chat("you are X", "hi", prompt_id="p1", caller="optimizer", pool_id="pool-x")
        assert out == "hello world"
        assert len(records) == 1
        rec = records[0]
        assert rec["prompt_tokens"] == 10
        assert rec["completion_tokens"] == 5
        assert rec["prompt_id"] == "p1"
        assert rec["caller"] == "optimizer"
        assert rec["pool_id"] == "pool-x"
        assert rec["ok"] is True
    finally:
        set_telemetry_sink(None)


def test_chat_strips_json_fence(monkeypatch):
    monkeypatch.setattr(llm_client.httpx, "post", _stub_post('```json\n{"k":1}\n```'))
    out = chat("s", "u")
    assert out == '{"k":1}'


def test_chat_json_object(monkeypatch):
    monkeypatch.setattr(llm_client.httpx, "post", _stub_post('{"k":1, "v":[1,2]}'))
    parsed = chat_json("s", "u", expect="object")
    assert parsed == {"k": 1, "v": [1, 2]}


def test_chat_json_salvages_dirty_output(monkeypatch):
    # Model emitted prose then a JSON object — salvage should still recover it.
    monkeypatch.setattr(llm_client.httpx, "post", _stub_post('here is the json: {"k":42}'))
    parsed = chat_json("s", "u", expect="object")
    assert parsed == {"k": 42}


def test_chat_json_raises_on_unrecoverable(monkeypatch):
    monkeypatch.setattr(llm_client.httpx, "post", _stub_post("totally not json"))
    with pytest.raises(LLMError):
        chat_json("s", "u", expect="object")


def test_chat_json_array_type_check(monkeypatch):
    monkeypatch.setattr(llm_client.httpx, "post", _stub_post('{"k":1}'))
    with pytest.raises(LLMError):
        chat_json("s", "u", expect="array")


def test_chat_emits_telemetry_on_failure(monkeypatch):
    """Even when the HTTP call fails, telemetry should still record an `ok=False` entry."""
    import httpx

    def _boom(url, **kwargs):
        raise httpx.ConnectError("connection refused")

    records: list[dict] = []
    set_telemetry_sink(records.append)
    try:
        monkeypatch.setattr(llm_client.httpx, "post", _boom)
        with pytest.raises(LLMError):
            chat("s", "u", prompt_id="p", caller="c")
        assert len(records) == 1
        assert records[0]["ok"] is False
        assert "ConnectError" in records[0]["error"]
    finally:
        set_telemetry_sink(None)


# ---------- pure helpers ----------

def test_strip_fence_handles_plain_and_fenced():
    assert _strip_fence("hello") == "hello"
    assert _strip_fence("```json\n{\"k\":1}\n```") == '{"k":1}'
    assert _strip_fence("```\n[1,2]\n```") == "[1,2]"


def test_salvage_json_finds_object():
    assert _salvage_json('hi {"k":1} bye') == {"k": 1}


def test_salvage_json_finds_array():
    assert _salvage_json("trail [1,2,3] tail") == [1, 2, 3]


def test_salvage_json_returns_none_on_garbage():
    assert _salvage_json("totally not json") is None
