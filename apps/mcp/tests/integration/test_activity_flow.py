"""用独立的预期集合核对状态历史、身份交集和单任务活动。"""

from collections import Counter
from uuid import UUID

import pytest

WINDOW = {
    "start_time": "2026-12-28T12:00:00+08:00",
    "end_time": "2026-12-31T17:32:57+08:00",
    "new_value": "Done",
}
HISTORY = "list_workspace_work_item_activities"


@pytest.mark.parametrize(
    "end, sizes, unique",
    [(WINDOW["end_time"], [50, 36], 80), ("2027-01-01T00:00:00+08:00", [50, 50, 11], 105)],
)
def test_workspace_history(call, end, sizes, unique):
    # 冻结条件逐页读取，同秒发生的不同事件也必须完整保留。
    events = []
    cursor = None
    for index, size in enumerate(sizes):
        page = call(HISTORY, **{**WINDOW, "end_time": end}, per_page=50, cursor=cursor)
        assert page["total_count"] == sum(sizes)
        assert page["count"] == len(page["results"]) == size
        events.extend(page["results"])
        cursor = page["next_cursor"]
        assert page["next_page_results"] == bool(cursor) == (index < len(sizes) - 1)

    # 独立核对事件 ID、任务及次数，防止条数正确但内容有缺漏。
    expected = {f"history-{i}": 2 if i < 6 else 1 for i in range(unique)}
    assert Counter(row["title"] for row in events) == expected
    assert len({row["issue_id"] for row in events}) == unique
    assert {UUID(row["id"]).int for row in events} == set(range(1, sum(sizes) + 1))
    assert {row["project"] for row in events} == {"OPEN", "PRIVATE"}
    for row in events:
        assert row["new_value"] == "Done"
        assert row["description"] == ("" if row["title"] == "history-0" else "详情")


def test_identity_and_visibility(call):
    # 机器人与成员的交集只能看到共享项目，未绑定身份不应回退至 Key 所有者。
    owner = call("get_me")["id"]
    visible = call(HISTORY, **WINDOW, actor_id=owner, requester_union_id="on_member")
    assert visible["total_count"] == 43
    assert {row["project"] for row in visible["results"]} == {"OPEN"}
    own = call(HISTORY, **WINDOW, requester_union_id="on_member")
    assert [row["actor_id"] for row in own["results"]] == [call("get_me", user="member")["id"]]
    assert "HTTP 403" in call(HISTORY, **WINDOW, requester_union_id="on_missing", error=True)
    assert "HTTP 400" in call(HISTORY, **WINDOW, cursor="bad", error=True)


def test_single_work_item_history(call):
    # 当前已经重开的任务仍保留两次 Done，单任务列表和详情必须指向同一活动。
    page = call(HISTORY, **WINDOW)
    row = next(row for row in page["results"] if row["title"] == "history-0")
    item = {"project_id": row["project_id"], "work_item_id": row["issue_id"]}
    history = call("list_work_item_activities", **item)
    done_ids = {r["id"] for r in page["results"] if r["title"] == "history-0"}
    assert {UUID(event["id"]).int for event in history if event["id"] in done_ids} == {1, 81}
    assert any(event["new_value"] == "Todo" for event in history)
    detail = call("retrieve_work_item_activity", **item, activity_id=row["id"])
    assert detail["id"] == row["id"] and detail["new_value"] == "Done"
