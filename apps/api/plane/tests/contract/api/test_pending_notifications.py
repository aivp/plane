# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only

from django.utils import timezone
import pytest

from plane.db.models import Notification, Workspace


@pytest.mark.contract
def test_pending_notification_lifecycle(session_client, create_user, workspace, create_bot_user):
    """覆盖两种来源、已读、分页、计数和重复提交。"""
    root = f"/api/workspaces/{workspace.slug}/users/notifications/"
    items = [
        Notification.objects.create(workspace=workspace, receiver=create_user, entity_name="issue", sender=sender)
        for sender in ("comment", "mentioned")
    ]
    other = Notification.objects.create(
        workspace=workspace, receiver=create_bot_user, entity_name="issue", pending_at=timezone.now()
    )
    elsewhere = Workspace.objects.create(name="Other", slug="other-pending", owner=create_user)
    foreign = Notification.objects.create(
        workspace=elsewhere, receiver=create_user, entity_name="issue", pending_at=timezone.now()
    )

    # 同一工作区的其他接收人、同一接收人的其他工作区都不可操作。
    for item in [other, foreign]:
        assert session_client.post(f"{root}{item.id}/pending/").status_code == 404
        assert session_client.delete(f"{root}{item.id}/pending/").status_code == 404

    assert session_client.get(root, {"pending": "true"}).json() == []
    assert session_client.get(root + "unread/").json()["pending_notifications_count"] == 0

    for item in items:
        endpoint = f"{root}{item.id}/pending/"
        assert session_client.post(endpoint).status_code == 204
        assert session_client.post(endpoint).status_code == 204
        assert session_client.post(f"{root}{item.id}/read/").status_code == 200

    # 读取消息和常规筛选不会从个人待处理列表移除它。
    assert session_client.get(root + "unread/").json()["pending_notifications_count"] == 2
    page = session_client.get(root, {"pending": "true", "per_page": 1, "cursor": "1:0:0"}).json()
    assert len(page["results"]) == 1
    assert page["next_page_results"]
    found = session_client.get(root, {"pending": "true"}).json()
    assert {item["id"] for item in found} == {str(item.id) for item in items}

    for item in items:
        endpoint = f"{root}{item.id}/pending/"
        assert session_client.delete(endpoint).status_code == 204
        assert session_client.delete(endpoint).status_code == 204
    assert session_client.get(root, {"pending": "true"}).json() == []
    assert session_client.get(root + "unread/").json()["pending_notifications_count"] == 0
    assert {r["id"] for r in session_client.get(root, {"include_mentions": "true"}).json()} == {
        str(item.id) for item in items
    }


@pytest.mark.contract
def test_pending_is_independent_of_snooze_and_archive(session_client, create_user, workspace):
    """单条消息的不同操作只修改各自的状态。"""
    root = f"/api/workspaces/{workspace.slug}/users/notifications/"
    item = Notification.objects.create(workspace=workspace, receiver=create_user, entity_name="issue")
    endpoint = f"{root}{item.id}/"
    assert session_client.post(endpoint + "pending/").status_code == 204
    assert session_client.patch(endpoint, {"snoozed_till": timezone.now().isoformat()}, format="json").status_code == 200
    assert session_client.post(endpoint + "archive/").status_code == 200
    assert [row["id"] for row in session_client.get(root, {"pending": "true"}).json()] == [str(item.id)]
    assert session_client.delete(endpoint + "pending/").status_code == 204
    item.refresh_from_db()
    assert item.archived_at and item.snoozed_till and item.read_at is None
