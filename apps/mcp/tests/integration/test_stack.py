"""通过实际 MCP HTTP 入口验证身份和项目可见性。"""

from uuid import uuid4


def test_api_key_authentication(gateway, accounts):
    # tools/list 本身不需要查询项目，错误 Key 必须在工具分发前就被拒绝。
    response = gateway.post(
        "/mcp",
        headers={**accounts["owner"], "X-Plane-Api-Key": uuid4().hex},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert response.status_code == 401


def test_user_and_project_visibility(call):
    # 在同一网关交替使用两人的真实 Key，检查身份缓存与项目权限。
    assert call("get_me")["email"] == "owner@example.test"
    assert call("get_me", user="member")["email"] == "member@example.test"
    visible = {row["identifier"]: row["id"] for row in call("list_projects")["results"]}
    assert visible.keys() == {"OPEN", "PRIVATE"}
    project = call("retrieve_project", project_id=visible["OPEN"])
    assert project["cycle_view"] and project["module_view"] and project["intake_view"]
    projects = call("list_projects", user="member")
    assert [row["identifier"] for row in projects["results"]] == ["OPEN"]

    # 同一 Key 切换工作区，只有另一个工作区的项目可见。
    other = call("list_projects", workspace="other")
    assert [row["identifier"] for row in other["results"]] == ["OTHER"]
