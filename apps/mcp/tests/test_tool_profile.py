from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_caller_workflows import gateway as gateway, rpc

from plane_mcp_gateway.app import create_app
from plane_mcp_gateway.tool_profile import (
    PROJECT_MANAGEMENT_TOOL_NAMES,
    apply_project_management_tool_profile,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def tool_contract():
    # 独立读取评审过的有序清单，测试不改写快照。
    return json.loads((FIXTURES / "tools-list.json").read_text(encoding="utf-8"))


def test_tool_registration_order(tool_contract):
    # FastMCP 会合并同名工具，直接核对每次注册才能发现重复。
    registry = Mock()
    apply_project_management_tool_profile(registry)
    registered = [call.args[0].__name__ for call in registry.tool.call_args_list]
    assert registered == [tool["name"] for tool in tool_contract]
    assert len(set(registered)) == len(registered) == 77
    assert set(registered) == PROJECT_MANAGEMENT_TOOL_NAMES


def _contract_differences(actual, expected, path):
    # 一个签名变动可能同时影响默认值和必填项，列出所有相关路径。
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(actual.keys() - expected.keys()):
            yield f"{path}.{key} 新增"
        for key, value in expected.items():
            if key not in actual:
                yield f"{path}.{key} 缺失"
            else:
                yield from _contract_differences(actual[key], value, f"{path}.{key}")
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(actual) != len(expected):
            yield f"{path} 长度 {len(expected)} → {len(actual)}"
        for index, (item, value) in enumerate(zip(actual, expected)):
            yield from _contract_differences(item, value, f"{path}[{index}]")
    elif type(actual) is not type(expected) or actual != expected:
        # Python 中 True 等于 1，契约中必须保留 JSON 类型差异。
        yield f"{path} {expected!r} → {actual!r}"


def test_http_tools_list_matches_contract(gateway, tool_contract):
    # 以客户端收到的 HTTP 响应为准，先检查顺序再逐项核对说明和输入输出。
    result = rpc(gateway, "tools/list", {})
    assert not result.get("nextCursor")
    names = [tool["name"] for tool in result["tools"]]
    assert names == [tool["name"] for tool in tool_contract]
    differences = []
    for actual, tool in zip(result["tools"], tool_contract, strict=True):
        differences.extend(_contract_differences(actual, tool, tool["name"]))
    if differences:
        pytest.fail("\n".join(differences))


async def test_project_management_profile_keeps_core_workflows():
    app = create_app()

    tool_names = {
        tool.name
        for tool in await app.state.fastmcp_server.list_tools(run_middleware=False)
    }

    assert {
        "list_projects",
        "create_work_item",
        "update_work_item",
        "manage_work_item_assignee",
        "manage_cycle_work_items",
        "manage_module_work_items",
        "create_work_item_comment",
        "upload_work_item_attachment_from_url",
        "get_workspace_members",
        "list_workspace_work_item_activities",
    } <= tool_names


async def test_project_management_profile_hides_unused_or_unsupported_domains():
    app = create_app()
    mcp = app.state.fastmcp_server

    tool_names = {tool.name for tool in await mcp.list_tools(run_middleware=False)}

    assert {
        "create_release",
        "create_customer",
        "create_initiative",
        "create_milestone",
        "create_page",
        "create_work_item_property",
        "create_work_item_type",
        "create_work_log",
        "create_work_item_relation_definition",
        "update_workspace_features",
        "create_project_estimate",
    }.isdisjoint(tool_names)
    assert await mcp.get_tool("create_release") is None


def test_contract_preserves_v0211(tool_contract):
    # 保持旧版独立基准，防止用新服务生成的快照掩盖旧工具的回归。
    legacy = json.loads((FIXTURES / "v0.2.11-tools.json").read_text())
    assert len(legacy) == 75
    assert [tool["name"] for tool in tool_contract[:75]] == list(legacy)
    for tool in tool_contract[:75]:
        payload = json.dumps(tool, sort_keys=True, separators=(",", ":")).encode()
        assert hashlib.sha256(payload).hexdigest() == legacy[tool["name"]], tool["name"]
