"""任务生命周期、过滤、外部编号与路由兼容性。"""

from uuid import uuid4

import pytest
from checks import KnownIssue, known


def test_task_lifecycle(call, item):
    # 在同一对象上比较 UUID、编号、列表、搜索和删除后的结果。
    project = item["project_id"]
    code = call("retrieve_project", project_id=project)["identifier"]
    title = f"Lookup{code}"
    call("update_work_item", **item, name=title, description_stripped="回归测试")
    row = call("retrieve_work_item", **item)
    # 纯文本写入后由网关转为 HTML，详情接口不返回纯文本字段。
    assert row["name"] == title and "回归测试" in row["description_html"]
    number = f"{code}-{row['sequence_id']}"
    assert call("retrieve_work_item_by_identifier", work_item_identifier=number)["id"] == row["id"]
    assert "PROJECT-N" in call("retrieve_work_item_by_identifier", work_item_identifier="bad", error=True)
    assert [r["id"] for r in call("search_work_items", query=title)["issues"]] == [row["id"]]
    assert call("delete_work_item", **item) is None
    assert call("list_work_items", project_id=project)["total_count"] == 0


def test_assignee_and_label(call, item):
    # 两种关联独立增删，读回确认一项变更不会清空另一项。
    uid = call("get_me")["id"]
    label = call("create_label", project_id=item["project_id"], name="QA", color="#123456")["id"]
    call("manage_work_item_assignee", **item, add_user_id=uid)
    call("manage_work_item_label", **item, add_label_id=label)
    row = call("retrieve_work_item", **item)
    assert row["assignees"] == [uid] and row["labels"] == [label]
    call("manage_work_item_assignee", **item, remove_user_id=uid)
    assert call("retrieve_work_item", **item)["labels"] == [label]
    call("manage_work_item_label", **item, remove_label_id=label)
    row = call("retrieve_work_item", **item)
    assert row["assignees"] == row["labels"] == []


def test_project_filters_and_paging(call, item):
    # 一高一低两条任务，逐页集合与原始创建结果对照。
    project = item["project_id"]
    low = call("create_work_item", project_id=project, name="Low", priority="low")
    args = dict(project_id=project, per_page=1, order_by="sequence_id")
    first = call("list_work_items", **args)
    second = call("list_work_items", **args, cursor=first["next_cursor"])
    assert first["total_count"] == second["total_count"] == 2
    assert [p["results"][0]["id"] for p in (first, second)] == [item["work_item_id"], low["id"]]
    # 省略过滤参数模拟服务端忽略条件。两份响应形状合法，只有业务断言能识别多返回的低优先级任务。
    def check_high_priority(page):
        assert page["results"] == [{"id": item["work_item_id"], "name": "Regression task"}]
        assert page["total_count"] == 1

    args = dict(project_id=project, fields="id,name")
    check_high_priority(call("list_work_items", **args, pql='priority = "high"'))
    unfiltered = call("list_work_items", **args)
    assert {row["id"] for row in unfiltered["results"]} == {item["work_item_id"], low["id"]}
    with pytest.raises(AssertionError):
        check_high_priority(unfiltered)
    invalid = call("list_work_items", project_id=project, pql="title =???")
    assert invalid["failed_pql"] == "title =???" and invalid["error"]


@known("list_work_items", "未建立过关联的任务在空值判断中被反向分类")
@pytest.mark.parametrize("predicate", [
    "hasNoAssignee()", "hasNoLabel()", "assignee IS EMPTY", "label IS EMPTY",
    "assignee IS NOT EMPTY", "label IS NOT EMPTY",
])
def test_empty_relation(call, item, predicate):
    result = call("list_work_items", project_id=item["project_id"], pql=predicate)
    expected = [] if "NOT" in predicate else [item["work_item_id"]]
    ids = [row["id"] for row in result["results"]]
    if ids != expected and ids in ([], [item["work_item_id"]]) and result["total_count"] == len(ids):
        raise KnownIssue(predicate)
    assert ids == expected and result["total_count"] == len(expected)


@known("list_work_items", "外部编号命中单对象后 SDK 按分页对象解析")
def test_external_match(call, project):
    match = {"project_id": project, "external_id": "source1", "external_source": "QA"}
    row = call("create_work_item", name="External", **match)
    missing_count = "9 validation errors for PaginatedWorkItemResponse\ntotal_count\n  Field required"
    page = call("list_work_items", **match, known_error=missing_count)
    assert [obj["id"] for obj in page["results"]] == [row["id"]]


@pytest.mark.parametrize("tool", [
    pytest.param(name, marks=known(name, "详情忽略冲突的外部标识"))
    for name in ("retrieve_work_item", "retrieve_work_item_by_identifier")
])
def test_external_conflict(call, project, tool):
    row = call("create_work_item", project_id=project, name="External", external_source="QA", external_id="A")
    args = dict(project_id=project, work_item_id=row["id"])
    if tool.endswith("by_identifier"):
        code = call("retrieve_project", project_id=project)["identifier"]
        args = {"work_item_identifier": f"{code}-{row['sequence_id']}"}
    result = call(tool, **args, external_source="QA", external_id="B")
    if result["id"] == row["id"] and result["external_id"] == "A":
        raise KnownIssue(tool)
    assert not result


@known("search_work_items", "搜索忽略指定字段或不匹配的外部编号")
@pytest.mark.parametrize("params", [{"fields": "id,name"}, {"external_source": "QA", "external_id": "B"}])
def test_search_parameters(call, project, params):
    # 先确认关键字唯一命中，再检查附加条件是否真实生效。
    title = f"lookup{uuid4().hex}"
    row = call("create_work_item", project_id=project, name=title, external_source="QA", external_id="A")
    original = call("search_work_items", query=title)["issues"]
    assert [r["id"] for r in original] == [row["id"]]
    actual = call("search_work_items", query=title, **params)["issues"]
    expected = [{"id": row["id"], "name": title}] if "fields" in params else []
    if actual == original and actual != expected:
        raise KnownIssue(params)
    assert actual == expected


@known("search_work_items", "默认只给出十条匹配项且没有续页信息")
def test_search_limit(call, project):
    query = f"match{uuid4().hex}"
    ids = {call("create_work_item", project_id=project, name=f"{query} {i}")["id"] for i in range(11)}
    data = call("search_work_items", query=query)
    actual = {row["id"] for row in data["issues"]}
    if len(data["issues"]) == len(actual) == 10 and actual < ids and not data.get("next_cursor"):
        raise KnownIssue("search_work_items")
    assert actual == ids or data["next_cursor"]


# 只有确定的缺路由响应可预期失败。鉴权错误、对象不存在和上游故障均不能放行。
@pytest.mark.parametrize("tool, branch", [
    pytest.param(tool, branch, marks=known(tool, f"{branch} 路由返回 404"))
    for tool, branch in [
        ("list_work_items", "workspace"), ("count_work_items", "count"),
        ("list_archived_work_items", "archived"), ("manage_work_item_archive", "archive"),
        ("manage_work_item_archive", "unarchive"), ("list_work_item_relations", "relations"),
        ("create_work_item_relation", "blocking"), ("remove_work_item_relation", "dependency"),
        ("create_work_item_relation", "custom-create"), ("remove_work_item_relation", "custom"),
    ]
])
def test_missing_routes(call, item, tool, branch):
    args = item.copy()
    if branch in {"workspace", "count"}:
        args = {}
    elif branch == "archived":
        args.pop("work_item_id")
    elif branch == "archive":
        states = call("list_states", project_id=item["project_id"])
        done = next(s["id"] for s in states if s["group"] == "completed")
        call("update_work_item", **item, state=done)
        args["archive"] = True
    elif branch == "unarchive":
        # 使用已归档的种子数据，接口恢复时由严格 XPASS 提醒更换为独立写入样本。
        page = call("list_workspace_work_item_activities", start_time="2026-12-28T12:00:00+08:00",
                    end_time="2026-12-31T17:32:57+08:00", new_value="Done")
        archived = next(row for row in page["results"] if row["title"] == "history-1")
        args = dict(project_id=archived["project_id"], work_item_id=archived["issue_id"], archive=False)
    elif branch in {"blocking", "dependency", "custom", "custom-create"}:
        other = call("create_work_item", project_id=item["project_id"], name="Peer")
        if branch == "blocking":
            args.update(work_item_ids=[other["id"]], relation_type="blocking")
        elif branch == "custom-create":
            args.update(work_item_ids=[other["id"]], relation_definition_id=str(uuid4()),
                        relation_definition_label="Parent")
        else:
            args.update(related_work_item_id=other["id"], is_dependency=branch == "dependency")
    call(tool, **args, known_error="HTTP 404: Not Found: Page not found.")
