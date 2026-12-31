"""周期、模块、任务转移和日期边界。"""

from datetime import datetime, timedelta, timezone

import pytest
from checks import KnownIssue, known


def create_cycle(call, project, name, **dates):
    # 周期创建需要真实用户作为负责人。
    return call("create_cycle", project_id=project, name=name, owned_by=call("get_me")["id"], **dates)


@pytest.mark.parametrize("kind", ["cycle", "module"])
def test_planning_lifecycle(call, item, kind):
    # 只在草稿周期或未完成模块上验证编辑和任务增删。
    project = item["project_id"]
    if kind == "cycle":
        row = create_cycle(call, project, "First")
    else:
        row = call("create_module", project_id=project, name="First", status="planned")
    key = {"project_id": project, f"{kind}_id": row["id"]}
    call(f"update_{kind}", **key, name="Renamed")
    assert call(f"retrieve_{kind}", **key)["name"] == "Renamed"
    assert [r["id"] for r in call(f"list_{kind}s", project_id=project)["results"]] == [row["id"]]
    task = item["work_item_id"]
    for operation, expected in [("add_ids", [task]), ("remove_ids", [])]:
        call(f"manage_{kind}_work_items", **key, **{operation: [task]})
        rows = call(f"list_{kind}_work_items", **key)["results"]
        assert [r["id"] for r in rows] == expected
    assert "add_ids" in call(f"manage_{kind}_work_items", **key, error=True)
    call(f"delete_{kind}", **key)
    assert call(f"list_{kind}s", project_id=project)["results"] == []


def test_transfer_cycle(call, item):
    # 验证转移后的实际归属，防止仅接口返回成功。
    project = item["project_id"]
    source = create_cycle(call, project, "From")["id"]
    target = create_cycle(call, project, "To")["id"]
    call("manage_cycle_work_items", project_id=project, cycle_id=source, add_ids=[item["work_item_id"]])
    call("transfer_cycle_work_items", project_id=project, cycle_id=source, new_cycle_id=target)
    for cycle_id, expected in [(source, []), (target, [item["work_item_id"]])]:
        page = call("list_cycle_work_items", project_id=project, cycle_id=cycle_id)
        assert [r["id"] for r in page["results"]] == expected


@pytest.mark.parametrize("kind", ["cycle", "module"])
def test_archive_restore(call, project, kind):
    # 创建可合法归档的对象，确认活动列表与归档列表互斥。
    if kind == "cycle":
        obj = create_cycle(call, project, "Past", start_date="2020-01-01", end_date="2020-01-07")
    else:
        obj = call("create_module", project_id=project, name="Finished", status="completed")
    key = {"project_id": project, f"{kind}_id": obj["id"]}
    for archive in (True, False):
        call(f"manage_{kind}_archive", **key, archive=archive)
        for archived in (True, False):
            page = call(f"list_{kind}s", project_id=project, archived=archived)
            assert [r["id"] for r in page["results"]] == ([obj["id"]] if archive == archived else [])


@pytest.mark.parametrize("kind", [
    pytest.param(k, marks=known(f"list_{k}_work_items", "高优先级过滤仍返回高低两项"))
    for k in ("cycle", "module")
])
def test_planning_pql(call, item, kind):
    project = item["project_id"]
    if kind == "cycle":
        obj = create_cycle(call, project, "Filter")
    else:
        obj = call("create_module", project_id=project, name="Filter")
    low = call("create_work_item", project_id=project, name="Low", priority="low")
    ids = [item["work_item_id"], low["id"]]
    key = {"project_id": project, f"{kind}_id": obj["id"]}
    call(f"manage_{kind}_work_items", **key, add_ids=ids)
    page = call(f"list_{kind}_work_items", **key, pql='priority = "high"')
    result = [r["id"] for r in page["results"]]
    if sorted(result) == sorted(ids) and page["total_count"] == 2:
        raise KnownIssue(kind)
    assert result == ids[:1] and page["total_count"] == 1


@known("list_cycles", "lite 入口忽略 draft 条件")
def test_draft_filter(call, project):
    draft = create_cycle(call, project, "Draft")
    past = create_cycle(call, project, "Past", start_date="2020-01-01", end_date="2020-01-07")
    page = call("list_cycles", project_id=project, status="draft")
    ids = {r["id"] for r in page["results"]}
    if ids == {draft["id"], past["id"]} and page["total_count"] == 2:
        raise KnownIssue("draft")
    assert ids == {draft["id"]} and page["total_count"] == 1


@pytest.mark.parametrize("tool", [
    pytest.param(name, marks=known(name, "未来周期的结束时间被提前到开始日之前"))
    for name in ("complete_cycle", "manage_cycle_archive")
])
def test_future_dates(call, project, tool):
    # 采用相对日期，避免测试随日历推进失效。归档后恢复再核对数据库读回值。
    today = datetime.now(timezone.utc).date()
    obj = create_cycle(call, project, "Future", start_date=str(today + timedelta(days=14)),
                       end_date=str(today + timedelta(days=21)))
    key = {"project_id": project, "cycle_id": obj["id"]}
    if tool == "complete_cycle":
        call(tool, **key)
    else:
        call(tool, **key, archive=True)
        call(tool, **key, archive=False)
    after = call("retrieve_cycle", **key)
    assert after["start_date"] == obj["start_date"]
    if after["end_date"] < after["start_date"] and after["end_date"][:10] == str(today):
        raise KnownIssue(tool)
    assert after["end_date"] == obj["end_date"]
