"""从实际发出的请求追到对应工具，避免用模拟响应代替 API 验收。"""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from api_contract import differences, normalize


# 只登记已由严格预期失败证实的差异。未实现的筛选不能写成 API 支持的参数。
LOCAL = {"get_pql_reference", "get_my_todos_link"}
WORKSPACE = "/api/v1/workspaces/main/"
PROJECT = WORKSPACE + "projects/{uuid}/"
ITEM = PROJECT + "work-items/{uuid}/"
MISSING = {
    ("count_work_items", "GET", WORKSPACE + "work-items/count/"),
    ("list_work_items", "GET", WORKSPACE + "work-items/"),
    ("list_archived_work_items", "GET", PROJECT + "archived-work-items/"),
    ("manage_work_item_archive", "POST", ITEM + "archive/"),
    ("manage_work_item_archive", "DELETE", ITEM + "unarchive/"),
    ("list_work_item_relations", "GET", ITEM + "dependencies/"),
    ("create_work_item_relation", "POST", ITEM + "dependencies/"),
    ("create_work_item_relation", "POST", ITEM + "work-item-relations/"),
    ("remove_work_item_relation", "DELETE", ITEM + "dependencies/{uuid}/"),
    ("remove_work_item_relation", "DELETE", ITEM + "work-item-relations/{uuid}/"),
    ("update_intake_work_item", "PATCH", PROJECT + "intake-issues/{uuid}/status/"),
}
ROOT = "/api/v1/workspaces/{slug}/"
PROJ = ROOT + "projects/{project_id}/"
IGNORED = {
    ("get_project_members", PROJ + "project-members-lite/", "email"),
    ("get_workspace_members", ROOT + "members-lite/", "email"),
    ("list_cycles", PROJ + "cycles-lite/", "status"),
    ("list_cycle_work_items", PROJ + "cycles/{cycle_id}/cycle-issues/", "pql"),
    ("list_module_work_items", PROJ + "modules/{module_id}/module-issues/", "pql"),
    *(("retrieve_work_item_by_identifier", ROOT + "work-items/{project_identifier}-{issue_identifier}/", key)
      for key in ("external_id", "external_source")),
    *(("search_work_items", ROOT + "work-items/search/", key)
      for key in ("fields", "external_id", "external_source")),
}
PENDING = {
    *((tool, method, path, 404, "路径未声明") for tool, method, path in MISSING),
    *((tool, "GET", path, 200, f"query.{key} 未声明") for tool, path, key in IGNORED),
    ("create_intake_work_item", "POST", PROJ + "intake-issues/", 500, "状态 500 未声明"),
}


def inspect_calls(schema, calls, known, tools, pending=PENDING):
    # 覆盖按工具去重，每次调用按实际顺序逐步验证。无效输入可能在本地就被拒绝。
    issues, gaps, reached, resolved, called = set(), set(), set(), set(), set()
    total = 0
    for call in calls:
        tool = call["tool"]
        called.add(tool)
        if not call["steps"] and tool not in LOCAL and not call["error"]:
            issues.add(f"{tool} 成功返回但未发出业务请求")
        for index, step in enumerate(call["steps"], 1):
            total += 1
            reached.add(tool)
            method, path, status = step["method"], step["path"], step["status"]
            if method.lower() in schema["paths"].get(step["route"], {}):
                resolved.add(tool)
            for error in differences(schema, step):
                gap = (tool, method, path, status, error)
                if known.get(call["test"]) == tool and gap in pending:
                    gaps.add(gap)
                else:
                    issues.add(f"{tool} #{index} {method} {path} {status} {error}")
    # 待确认差异消失也需要复核，避免不再发出筛选参数却继续命中旧业务断言。
    for gap in sorted(pending - gaps):
        issues.add(f"待确认差异未复现 {gap}")
    untouched = tools - LOCAL - reached
    for tool in untouched | (tools ^ called) | (LOCAL & reached):
        issues.add(f"{tool} 工具覆盖或本地入口不符")
    print(f"OpenAPI 请求 {total}，业务工具 {len(reached)}，有匹配操作 {len(resolved)}，"
          f"仅缺路由 {sorted(reached - resolved)}，本地 {sorted(called & LOCAL)}，未触达 {sorted(untouched)}")
    for gap in sorted(gaps):
        print("待确认", *gap)
    return issues


@pytest.mark.skipif(os.getenv("MCP_INTEGRATION") != "1", reason="需要真实 Django 调用记录")
def test_api_contract():
    # 每次使用同一隔离栈中的规范和 HTTP 记录，测试结束后与临时卷一起销毁。
    schema = normalize(json.loads(Path("/tmp/openapi.json").read_text()))
    known = json.loads(Path("/tmp/xfail.json").read_text())
    baseline = Path(__file__).parents[1] / "fixtures" / "tools-list.json"
    tools = {tool["name"] for tool in json.loads(baseline.read_text())}
    with open("/tmp/calls.jsonl") as stream:
        issues = inspect_calls(schema, map(json.loads, stream), known, tools)
    if issues:
        pytest.fail("\n".join(sorted(issues)))


@pytest.mark.parametrize("change,field", [
    ("rename", "路径"),
    ("method", "方法"),
    ("parameter", "query.per_page"),
    ("request", "body.name"),
    ("response", "response.results.0.count"),
])
def test_drift(change, field, capsys):
    # 两步请求仅修改第二步的声明，诊断须同时包含工具、序号和字段。
    count = {"type": "integer"}
    row = {"type": "object", "properties": {"count": count}}
    results = {"type": "array", "items": row}
    page = {"type": "object", "properties": {"results": results}}
    body = {"type": "object", "properties": {"name": {"type": "string"}}}
    operation = {
        "parameters": [{"name": "per_page", "in": "query", "schema": {"type": "integer"}}],
        "requestBody": {"content": {"application/json": {"schema": body}}},
        "responses": {"200": {"content": {"application/json": {"schema": page}}}},
    }
    paths = {"/first/": {"post": deepcopy(operation)}, "/tasks/": {"post": operation}}
    step = {
        "method": "POST", "path": "/tasks/", "route": "/tasks/", "query": {"per_page": "1"},
        "body": {"name": "Example"}, "status": 200, "response": {"results": [{"count": 1}]},
    }
    assert not differences(normalize({"paths": paths}), step)
    if change == "rename":
        paths["/renamed/"] = paths.pop("/tasks/")
    elif change == "method":
        paths["/tasks/"] = {"get": operation}
    elif change == "parameter":
        operation["parameters"].clear()
    elif change == "request":
        body["properties"].clear()
    else:
        count["type"] = "string"

    first = {**step, "path": "/first/", "route": "/first/"}
    calls = [{"tool": "example", "steps": [first, step], "test": "case"}]
    issues = inspect_calls(normalize({"paths": paths}), calls, {}, {"example"}, pending=set())
    assert "OpenAPI 请求 2" in capsys.readouterr().out
    assert any("example #2" in issue and field in issue for issue in issues)
    assert not any("#1" in issue for issue in issues)


def test_missing_and_local(capsys):
    # 没有请求的本地工具不能冲抵缺失的业务工具，本地入口一旦发出业务请求也必须失败。
    tool = "get_my_todos_link"
    call = {"tool": tool, "steps": [], "error": False, "test": "local"}
    schema = {"paths": {}}
    assert not inspect_calls(schema, [call], {}, {tool}, pending=set())
    assert "未触达 []" in capsys.readouterr().out
    issues = inspect_calls(schema, [call], {}, {tool, "get_me"}, pending=set())
    assert "未触达 ['get_me']" in capsys.readouterr().out
    assert any("get_me" in issue for issue in issues)
    call["steps"] = [{"method": "GET", "route": None, "path": "/unknown/", "status": 404}]
    assert inspect_calls(schema, [call], {}, {tool}, pending=set())
    assert "业务工具 1" in capsys.readouterr().out


def test_pending_must_match(capsys):
    # 同一路径的错误若没有对应业务反例、已变更或未再出现，都不能静默消失。
    tool = "count_work_items"
    path = WORKSPACE + "work-items/count/"
    step = {"method": "GET", "route": None, "path": path, "status": 404}
    call = {"tool": tool, "test": "count", "steps": [step]}
    known = {"count": tool}
    pending = {(tool, "GET", path, 404, "路径未声明")}

    def check(evidence):
        return inspect_calls({"paths": {}}, [call], evidence, {tool}, pending)

    assert not check(known)
    assert "待确认 count_work_items" in capsys.readouterr().out
    assert check({})
    step["status"] = 500
    issues = check(known)
    assert any("#1" in issue for issue in issues)
    assert any("未复现" in issue for issue in issues)
    assert "待确认" not in capsys.readouterr().out
