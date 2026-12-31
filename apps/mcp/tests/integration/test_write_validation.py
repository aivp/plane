"""拒绝非法枚举时，不应悄悄写入其余字段或回退默认值。"""

from uuid import uuid4

import pytest
from checks import KnownIssue, ToolError, known

# 每个创建和更新入口都独立验收。只有精确匹配历史回退值才列为已知失败。
CASES = [
    ("project", "timezone", "UTC"),
    ("work_item", "priority", "none"),
    ("state", "group", "backlog"),
    ("module", "status", "planned"),
    ("work_item_comment", "access", "INTERNAL"),
]


@pytest.mark.parametrize("kind, action, field, fallback", [
    pytest.param(kind, action, field, fallback, id=f"{action}_{kind}",
                 marks=known(f"{action}_{kind}", f"非法 {field} 被丢弃但写入成功"))
    for kind, field, fallback in CASES
    for action in ("create", "update")
])
def test_invalid_write(call, item, kind, action, field, fallback):
    # 准备真实依赖，更新场景先写入合法对象，之后用详情工具检查实际落库结果。
    base = {"project_id": item["project_id"]}
    data = {"name": "Original"}
    key = f"{kind}_id"
    if kind == "project":
        base = {}
        data["identifier"] = "P" + uuid4().hex[:7].upper()
    elif kind == "state":
        data["color"] = "#abcdef"
    elif kind == "work_item_comment":
        base = item.copy()
        data = {"comment_html": "<p>Original</p>"}
        key = "comment_id"

    text = "comment_html" if kind == "work_item_comment" else "name"
    new_text = "<p>Changed</p>" if kind == "work_item_comment" else "Changed"
    if action == "update":
        row = call(f"create_{kind}", **base, **data)
        base[key] = row["id"]
        data = {}

    try:
        written = call(f"{action}_{kind}", **base, **{**data, text: new_text, field: "not-valid"})
    except ToolError as exc:
        # 修复后须明确指出非法字段，拒绝更新也不能导致部分字段已被覆盖。
        assert field in str(exc)
        if action == "update":
            actual = call(f"retrieve_{kind}", **base)
            assert actual[text] == row[text] and actual[field] == row[field]
            if kind == "project":
                call("delete_project", **base)
        return
    if action == "create":
        base[key] = written["id"]
    actual = call(f"retrieve_{kind}", **base)
    if kind == "project":
        call("delete_project", **base)
    if actual[text] == new_text and actual[field] == fallback:
        raise KnownIssue(field)
    pytest.fail(f"非法 {field} 被接受，返回了未预期的值")
