"""逐个验证项目、成员、标签、状态、Intake 以及本地辅助工具。"""

import subprocess
from urllib.parse import urlsplit

import httpx
import pytest
import requests
from checks import KnownIssue, ToolError, known


def test_project_lifecycle(call):
    # 用独立项目验证改名、归档、恢复和删除后的可见集合。
    project = call("create_project", name="Lifecycle", identifier="LIFE")["id"]

    def visible():
        return project in {p["id"] for p in call("list_projects")["results"]}

    assert visible()
    call("update_project", project_id=project, name="Updated")
    assert call("retrieve_project", project_id=project)["name"] == "Updated"
    for archive in (True, False):
        assert call("manage_project_archive", project_id=project, archive=archive) is None
        assert visible() != archive
    assert call("delete_project", project_id=project) is None
    assert not visible()


def test_members(call):
    # 分页读取共享项目，成员集合必须与独立初始化的两个账号一致。
    projects = call("list_projects")["results"]
    shared = next(p["id"] for p in projects if p["identifier"] == "OPEN")
    for tool, args in [("get_workspace_members", {}), ("get_project_members", {"project_id": shared})]:
        first = call(tool, **args, per_page=1)
        assert first["total_count"] == 2 and first["next_page_results"]
        last = call(tool, **args, per_page=1, cursor=first["next_cursor"])
        assert not last["next_page_results"]
        assert {row["email"] for row in first["results"] + last["results"]} == {
            "owner@example.test", "member@example.test",
        }


@pytest.mark.parametrize("tool", [
    pytest.param(name, marks=known(name, "不存在的邮箱仍返回未过滤的成员列表"))
    for name in ("get_project_members", "get_workspace_members")
])
def test_member_email_filter(call, project, tool):
    # 只允许精确复现原始成员集合泄漏，其他结果必须重新核实。
    args = {"project_id": project} if tool == "get_project_members" else {}
    original = call(tool, **args)
    filtered = call(tool, **args, email="absent@example.test")
    if original["total_count"] > 0 and filtered["results"] == original["results"]:
        raise KnownIssue(tool)
    assert filtered["total_count"] == 0 and not filtered["results"]


@pytest.mark.parametrize("resource", ["label", "state"])
def test_metadata(call, project, resource):
    # 创建、改名和删除分别用列表及详情回查。
    args = {"group": "started"} if resource == "state" else {}
    obj = call(f"create_{resource}", project_id=project, name="Alpha", color="#123456", **args)
    key = {"project_id": project, f"{resource}_id": obj["id"]}

    def listed():
        return {row["id"] for row in call(f"list_{resource}s", project_id=project)}

    assert obj["id"] in listed()
    call(f"update_{resource}", **key, name="Beta")
    assert call(f"retrieve_{resource}", **key)["name"] == "Beta"
    assert call(f"delete_{resource}", **key) is None
    assert obj["id"] not in listed()


@known("create_intake_work_item", "新项目缺少默认队列，返回 500 且留下未关联任务")
def test_new_project_intake(call, project):
    # 直接创建项目时已开启 Intake，首次提交不应依赖后续手工更新。
    assert call("retrieve_project", project_id=project)["intake_view"] is True
    try:
        row = call("create_intake_work_item", project_id=project, data={"issue": {"name": "First"}})
    except ToolError as exc:
        assert "HTTP 500: Internal Server Error: Something went wrong" in str(exc)
    else:
        assert [r["issue"] for r in call("list_intake_work_items", project_id=project)] == [row["issue"]]
        return

    # 使用 API 环境的数据库驱动独立核对写入结果，不能仅凭 500 豁免失败。
    probe = """
import os, sys, psycopg
with psycopg.connect(os.environ["DATABASE_URL"]) as db:
    row = db.execute('''
        SELECT (SELECT count(*) FROM issues WHERE project_id = %s AND name = 'First'),
               (SELECT count(*) FROM intakes WHERE project_id = %s),
               (SELECT count(*) FROM intake_issues WHERE project_id = %s)
    ''', (sys.argv[1],) * 3).fetchone()
    print(*row)
"""
    counts = subprocess.check_output(["/api-env/bin/python", "-c", probe, project], text=True).strip()
    assert counts == "1 0 0"
    raise KnownIssue(counts)


@pytest.fixture
def intake(call, project):
    # 项目更新路径会初始化默认队列，独立验证队列存在时的业务流程。
    call("update_project", project_id=project, intake_view=True)
    # 详情接口的标识为关联任务 ID，和 Intake 记录本身的 ID 不同。
    row = call("create_intake_work_item", project_id=project, data={"issue": {"name": "Incoming"}})
    assert row["issue"] != row["id"]
    return {"project_id": project, "work_item_id": row["issue"]}


def test_intake(call, intake):
    project = intake["project_id"]
    assert [i["issue"] for i in call("list_intake_work_items", project_id=project)] == [intake["work_item_id"]]
    call("update_intake_work_item", **intake, source="QA")
    assert call("retrieve_intake_work_item", **intake)["source"] == "QA"
    assert "snoozed_till" in call("update_intake_work_item", **intake, status=0, error=True)
    assert "duplicate_to" in call("update_intake_work_item", **intake, status=2, error=True)
    call("delete_intake_work_item", **intake)
    assert call("list_intake_work_items", project_id=project) == []


@known("update_intake_work_item", "状态分支请求缺失的 /status/ 路由")
def test_accept_intake(call, intake):
    assert call("retrieve_intake_work_item", **intake)["status"] == -2
    call("update_intake_work_item", **intake, status=1, known_error="HTTP 404: Not Found: Page not found.")
    assert call("retrieve_intake_work_item", **intake)["status"] == 1


def test_local_tools(call, monkeypatch):
    # 允许网关续验调用方 Key，除此之外两个本地入口均不应访问业务 API。
    paths = []
    send = requests.Session.send
    async_send = httpx.AsyncClient.send

    def trace(self, request, **kwargs):
        paths.append(urlsplit(request.url).path)
        return send(self, request, **kwargs)

    async def trace_async(self, request, **kwargs):
        paths.append(request.url.path)
        return await async_send(self, request, **kwargs)

    monkeypatch.setattr(requests.Session, "send", trace)
    monkeypatch.setattr(httpx.AsyncClient, "send", trace_async)
    for detail in ("brief", "full"):
        result = call("get_pql_reference", detail=detail)
        assert result["detail"] == detail and "priority" in result["reference"]
    assert call("get_my_todos_link") == "[打开我的待办](https://plane.test:8443/main/workspace-views/my-todos/)"
    assert set(paths) <= {"/api/v1/users/me/"}


@known("get_pql_reference", "帮助推荐了当前解析器不支持的 milestone")
def test_pql_examples(call, project):
    # 以实际解析结果交叉验证帮助，不能把语法错误视作空集合。
    reference = call("get_pql_reference", detail="full")["reference"]
    data = call("list_work_items", project_id=project, pql="milestone IS EMPTY")
    if "milestone" in reference and "Unsupported PQL field 'milestone'" in data.get("error", ""):
        raise KnownIssue("milestone")
    assert "milestone" not in reference or "results" in data
