"""
Unit tests for FunctionTool
"""

from typing import Any, Optional

import pytest
from pydantic import Field

from oxygent.oxy.function_tools.function_tool import FunctionTool
from oxygent.schemas import OxyRequest, OxyState


# ──────────────────────────────────────────────────────────────────────────────
# ❶ Function
# ──────────────────────────────────────────────────────────────────────────────
async def add(
    a: int = Field(..., description="first"), b: int = Field(..., description="second")
):
    return a + b


async def explode():
    raise ValueError("boom")


# ──────────────────────────────────────────────────────────────────────────────
# ❷ Fixtures
# ──────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def add_tool():
    return FunctionTool(name="add_tool", desc="add two numbers", func_process=add)


@pytest.fixture
def error_tool():
    return FunctionTool(name="err_tool", desc="raise error", func_process=explode)


@pytest.fixture
def oxy_request():
    return OxyRequest(
        arguments={"a": 2, "b": 3},
        caller="tester",
        caller_category="agent",
        current_trace_id="trace123",
    )


# ──────────────────────────────────────────────────────────────────────────────
# ❸ Tests
# ──────────────────────────────────────────────────────────────────────────────
def test_input_schema(add_tool):
    schema = add_tool.input_schema
    assert schema["required"] == ["a", "b"]
    assert schema["properties"]["a"]["type"] == "int"
    assert schema["properties"]["a"]["description"] == "first"
    assert schema["properties"]["b"]["description"] == "second"


@pytest.mark.asyncio
async def test_execute_success(add_tool, oxy_request):
    resp = await add_tool._execute(oxy_request)
    assert resp.state is OxyState.COMPLETED
    assert resp.output == 5


@pytest.mark.asyncio
async def test_execute_failure(error_tool):
    req = OxyRequest(
        arguments={}, caller="tester", caller_category="agent", current_trace_id="id2"
    )
    resp = await error_tool._execute(req)
    assert resp.state is OxyState.FAILED
    assert "boom" in resp.output


@pytest.fixture
def empty_oxy_request():
    return OxyRequest(
        arguments={},
        caller="tester",
        caller_category="agent",
        current_trace_id="defaults",
    )


@pytest.mark.asyncio
async def test_execute_field_default_factory(empty_oxy_request):
    factory_calls = []

    def make_value():
        factory_calls.append("called")
        return 23

    async def echo(value: int = Field(default_factory=make_value)):
        return value

    tool = FunctionTool(name="factory_tool", func_process=echo)
    assert tool.input_schema["required"] == []
    assert factory_calls == []

    resp = await tool._execute(empty_oxy_request)

    assert resp.state is OxyState.COMPLETED
    assert resp.output == 23
    assert factory_calls == ["called"]


@pytest.mark.asyncio
async def test_execute_field_default_factory_is_fresh(empty_oxy_request):
    created_lists = []

    def make_items():
        items = []
        created_lists.append(items)
        return items

    async def append_item(items: list = Field(default_factory=make_items)):
        items.append("item")
        return items

    tool = FunctionTool(name="list_factory_tool", func_process=append_item)
    assert tool.input_schema["required"] == []
    assert created_lists == []

    first = await tool._execute(empty_oxy_request)
    second = await tool._execute(empty_oxy_request)

    assert first.state is OxyState.COMPLETED
    assert second.state is OxyState.COMPLETED
    assert first.output == ["item"]
    assert second.output == ["item"]
    assert first.output is not second.output
    assert len(created_lists) == 2
    assert created_lists[0] is not created_lists[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value", [0, False, [], None], ids=["zero", "false", "empty_list", "none"]
)
async def test_execute_provided_value_does_not_call_factory(empty_oxy_request, value):
    factory_calls = []

    def make_value():
        factory_calls.append("called")
        return "default"

    async def echo(value: Optional[Any] = Field(default_factory=make_value)):
        return value

    tool = FunctionTool(name="provided_value_tool", func_process=echo)
    empty_oxy_request.arguments = {"value": value}

    resp = await tool._execute(empty_oxy_request)

    assert resp.state is OxyState.COMPLETED
    assert resp.output is value
    assert factory_calls == []


@pytest.mark.asyncio
async def test_execute_static_field_default(empty_oxy_request):
    async def echo(value: int = Field(7)):
        return value

    tool = FunctionTool(name="static_field_tool", func_process=echo)

    resp = await tool._execute(empty_oxy_request)

    assert resp.state is OxyState.COMPLETED
    assert resp.output == 7


@pytest.mark.asyncio
async def test_execute_ordinary_default(empty_oxy_request):
    async def echo(value: int = 11):
        return value

    tool = FunctionTool(name="ordinary_default_tool", func_process=echo)

    resp = await tool._execute(empty_oxy_request)

    assert resp.state is OxyState.COMPLETED
    assert resp.output == 11
