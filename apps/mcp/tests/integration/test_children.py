"""任务评论、链接及附件的写后回读。"""

import os
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import requests
from checks import KnownIssue, known


@pytest.mark.parametrize("kind, field, before, after", [
    ("comment", "comment_html", "<p>First</p>", "<p>Second</p>"),
    ("link", "url", "https://example.test/first", "https://example.test/second"),
])
def test_comment_and_link(call, item, kind, field, before, after):
    # 列表、详情与操作结果必须对应同一个任务下的同一个对象。
    row = call(f"create_work_item_{kind}", **item, **{field: before})
    key = {**item, f"{kind}_id": row["id"]}
    results = call(f"list_work_item_{kind}s", **item)
    assert [(r["id"], r[field]) for r in results] == [(row["id"], before)]
    # 串行读写先确认首次后台抓取已落库。旧快照覆盖并发编辑由 Django 契约用例单独验证。
    if kind == "link" and os.environ["MCP_TEST_WORKER"] == "1":
        deadline = time.monotonic() + 10
        while not results[0]["metadata"]:
            if time.monotonic() >= deadline:
                pytest.fail("等待首次链接元数据写入超时")
            time.sleep(0.1)
            results = call("list_work_item_links", **item)
        assert results[0]["metadata"]["url"] == before
    call(f"update_work_item_{kind}", **key, **{field: after})
    assert call(f"retrieve_work_item_{kind}", **key)[field] == after
    call(f"delete_work_item_{kind}", **key)
    assert not call(f"list_work_item_{kind}s", **item)


@pytest.mark.parametrize("tool", [
    pytest.param(name, marks=known(name, "仅写 JSON 后 HTML 为空或仍是原文"))
    for name in ("create_work_item_comment", "update_work_item_comment")
])
def test_visible_json_comment(call, item, tool):
    # 检查用户实际能看到的正文，不能只验证创建接口的状态码。
    args = item.copy()
    previous = "<p></p>"
    if tool.startswith("update"):
        previous = "<p>Before</p>"
        args["comment_id"] = call("create_work_item_comment", **item, comment_html=previous)["id"]
    text = {"type": "text", "text": "After"}
    doc = {"type": "doc", "content": [{"type": "paragraph", "content": [text]}]}
    comment = call(tool, **args, comment_json=doc)
    actual = call("retrieve_work_item_comment", **item, comment_id=comment["id"])
    if actual["comment_html"] == previous:
        raise KnownIssue(tool)
    assert "After" in actual["comment_html"]


@pytest.fixture
def attachment(call, item, monkeypatch):
    # 只为隔离桶的源文件映射测试地址，保留真实 HTTP 下载、签名上传、确认与回读。
    from plane_mcp import attachments

    source = Path("/tmp/source.url").read_text()
    assert urlsplit(source).hostname == "test-minio"

    def source_address(hostname, port):
        assert (hostname, port) == ("test-minio", 9000)
        return socket.gethostbyname(hostname)

    monkeypatch.setattr(attachments, "_resolve_and_validate", source_address)
    uploaded = call("upload_work_item_attachment_from_url", **item, url=source, name="qa.txt")
    key = {**item, "attachment_id": uploaded["id"]}
    rows = call("list_work_item_attachments", **item)
    assert [(r["id"], r["is_uploaded"]) for r in rows] == [(uploaded["id"], True)]
    yield uploaded
    call("delete_work_item_attachment", **key)
    assert call("list_work_item_attachments", **item) == []


def test_attachment_roundtrip(call, item, attachment):
    # 独立核对实际存储的字节和工具返回的文本。
    key = {**item, "attachment_id": attachment["id"]}
    link = call("get_work_item_attachment_download_url", **key)["download_url"]
    assert urlsplit(link).hostname == "test-minio"
    assert requests.get(link, timeout=5).content == b"Plane integration\n"
    assert call("read_work_item_attachment", **key) == "Plane integration\n"


@known("upload_work_item_attachment_from_url", "上传确认后工具仍返回未上传的旧元数据")
def test_upload_confirmation(attachment):
    if attachment["is_uploaded"] is False:
        raise KnownIssue("is_uploaded=False")
    assert attachment["is_uploaded"] is True
