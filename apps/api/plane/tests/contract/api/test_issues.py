# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from unittest.mock import patch
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework import status

from plane.bgtasks.work_item_link_task import crawl_work_item_link_title
from plane.db.models import (
    Issue,
    IssueAssignee,
    IssueLink,
    IssueSubscriber,
    Project,
    ProjectMember,
    State,
    WorkspaceMember,
)
from plane.tests.factories import UserFactory, WorkspaceFactory


@pytest.fixture
def project(db, workspace, create_user):
    """Create a test project with the requesting user as an active member."""
    project = Project.objects.create(
        name="Test Project",
        identifier="TP",
        workspace=workspace,
        created_by=create_user,
    )
    ProjectMember.objects.create(
        project=project,
        member=create_user,
        role=20,  # Admin
        is_active=True,
    )
    return project


@pytest.fixture
def state(db, workspace, project):
    return State.objects.create(
        name="Todo",
        project=project,
        workspace=workspace,
        group="backlog",
        default=True,
    )


@pytest.fixture
def issue(db, workspace, project, state, create_user):
    return Issue.objects.create(
        name="Test Issue",
        workspace=workspace,
        project=project,
        state=state,
        created_by=create_user,
    )


class StaleLinkWrite(AssertionError):
    """仅标记后台保存旧快照导致 URL 回退的情况。"""


@pytest.mark.contract
@pytest.mark.xfail(strict=True, raises=StaleLinkWrite, reason="后台保存链接元数据时覆盖并发更新的 URL")
def test_link_metadata_preserves_concurrent_edit(api_key_client, issue):
    # 固定后台任务先读、用户后改、后台最后保存的顺序，不依赖线程调度或公网。
    before, after = "https://example.test/first", "https://example.test/second"
    link = IssueLink.objects.create(project=issue.project, issue=issue, url=before)
    project_path = f"/api/v1/workspaces/{issue.workspace.slug}/projects/{issue.project_id}"
    path = f"{project_path}/work-items/{issue.pk}/links/{link.pk}/"
    with patch.object(crawl_work_item_link_title, "delay"):
        assert api_key_client.patch(path, {"url": after}, format="json").status_code == 200
    assert api_key_client.get(path).json()["url"] == after

    # 使用已读取的旧对象，实际保存和最后的回读都走数据库。
    metadata = {"url": before}
    with (
        patch("plane.bgtasks.work_item_link_task.crawl_work_item_link_title_and_favicon", return_value=metadata),
        patch.object(IssueLink.objects, "get", return_value=link),
    ):
        crawl_work_item_link_title.run(str(link.pk), before)
    current = api_key_client.get(path).json()
    if current["url"] == before and current["metadata"] == metadata:
        raise StaleLinkWrite(before)
    assert current["url"] == after


@pytest.mark.contract
class TestIssueListOrderByInjection:
    """Regression tests for GHSA-p885-6jpg-cr2p on the work-item list
    endpoint: GET /api/v1/workspaces/{slug}/projects/{project_id}/issues/.

    The raw ``order_by`` query parameter fell through the endpoint's hardcoded
    branch logic to ``issue_queryset.order_by(order_by_param)``, letting an
    attacker order by sensitive related columns (blind oracle) or crash the
    endpoint with an unknown field (HTTP 500). The fix sanitizes the parameter
    against ISSUE_ORDER_BY_ALLOWLIST before the branch logic runs.
    """

    def get_url(self, workspace_slug, project_id):
        return f"/api/v1/workspaces/{workspace_slug}/projects/{project_id}/issues/"

    @pytest.mark.django_db
    def test_invalid_order_by_does_not_500(self, api_key_client, workspace, project, issue):
        """Unknown field used to raise FieldError → HTTP 500; now sanitized to
        the safe default and returns 200 (DoS half of the advisory)."""
        url = self.get_url(workspace.slug, project.id)
        response = api_key_client.get(url, {"order_by": "not_a_field"})

        assert response.status_code == status.HTTP_200_OK, f"Got {response.status_code}: {response.data!r}"

    @pytest.mark.django_db
    def test_relational_order_by_injection_does_not_500(self, api_key_client, workspace, project, issue):
        """Ordering by a related-table column (``created_by__password``) used to
        reach ``.order_by()`` raw, forming a blind ordering oracle. It is now
        neutralized to the safe default. (Deterministic neutralization is
        asserted in tests/unit/utils/test_order_by_sanitize.py.)"""
        url = self.get_url(workspace.slug, project.id)
        response = api_key_client.get(url, {"order_by": "created_by__password"})

        assert response.status_code == status.HTTP_200_OK, f"Got {response.status_code}: {response.data!r}"

    @pytest.mark.django_db
    def test_legitimate_order_by_still_works(self, api_key_client, workspace, project, issue):
        """A valid, allowlisted ordering value continues to return 200 —
        the sanitizer must not break legitimate ordering."""
        url = self.get_url(workspace.slug, project.id)

        for value in ["-created_at", "priority", "state__group", "sequence_id"]:
            response = api_key_client.get(url, {"order_by": value})
            assert response.status_code == status.HTTP_200_OK, (
                f"order_by={value!r} got {response.status_code}: {response.data!r}"
            )


@pytest.mark.contract
class TestIssueListPQL:
    """Contract coverage for the PQL query used by Plane MCP clients."""

    def get_url(self, workspace_slug, project_id):
        return f"/api/v1/workspaces/{workspace_slug}/projects/{project_id}/work-items/"

    @pytest.mark.django_db
    def test_filters_current_users_open_work_items(
        self,
        api_key_client,
        workspace,
        project,
        state,
        issue,
        create_user,
    ):
        IssueAssignee.objects.create(issue=issue, assignee=create_user, project=project)
        closed_state = State.objects.create(
            name="Done",
            project=project,
            workspace=workspace,
            group="completed",
        )
        closed_issue = Issue.objects.create(
            name="Closed assigned issue",
            workspace=workspace,
            project=project,
            state=closed_state,
            created_by=create_user,
        )
        IssueAssignee.objects.create(issue=closed_issue, assignee=create_user, project=project)
        Issue.objects.create(
            name="Open unassigned issue",
            workspace=workspace,
            project=project,
            state=state,
            created_by=create_user,
        )

        response = api_key_client.get(
            self.get_url(workspace.slug, project.id),
            {"pql": "assignee = currentUser() AND stateGroup IN openStates()"},
        )

        assert response.status_code == status.HTTP_200_OK, f"Got {response.status_code}: {response.data!r}"
        assert {str(item["id"]) for item in response.data["results"]} == {str(issue.id)}

    @pytest.mark.django_db
    def test_rejects_non_allowlisted_field(self, api_key_client, workspace, project):
        response = api_key_client.get(
            self.get_url(workspace.slug, project.id),
            {"pql": 'created_by__password = "secret"'},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Unsupported PQL field" in response.data["pql"]
        assert response.data["failed_pql"] == 'created_by__password = "secret"'

    @pytest.mark.django_db
    def test_rejects_more_than_five_conditions(self, api_key_client, workspace, project):
        response = api_key_client.get(
            self.get_url(workspace.slug, project.id),
            {
                "pql": (
                    'priority = "high" OR priority = "urgent" OR priority = "medium" '
                    'OR priority = "low" OR priority = "none" OR title ~ "overflow"'
                )
            },
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "at most 5 conditions" in response.data["pql"]


@pytest.mark.contract
class TestWorkItemAttachmentUpload:
    @pytest.mark.django_db
    def test_html_attachment_can_start_upload(self, api_key_client, workspace, project, issue):
        url = (
            f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/"
            f"work-items/{issue.id}/attachments/"
        )

        with patch(
            "plane.api.views.issue.S3Storage.generate_presigned_post",
            return_value={"url": "https://storage.example.com", "fields": {}},
        ):
            response = api_key_client.post(
                url,
                {"name": "report.htm", "type": "text/html", "size": 1024},
                format="json",
            )

        assert response.status_code == status.HTTP_200_OK
        assert response.data["attachment"]["attributes"]["type"] == "text/html"


@pytest.mark.contract
@pytest.mark.django_db
class TestWorkItemSubscribers:
    # 两种路由必须指向同一份网页端订阅数据。
    @pytest.fixture
    def urls(self, issue):
        root = f"/api/v1/workspaces/{issue.workspace.slug}"
        return (
            f"{root}/work-items/tp-{issue.sequence_id}/subscribers/",
            f"{root}/projects/{issue.project_id}/work-items/{issue.id}/subscribers/",
        )

    @pytest.fixture
    def member(self, project):
        # 使用真实的项目和工作区成员关系，覆盖两层权限校验。
        user = UserFactory()
        WorkspaceMember.objects.create(workspace=project.workspace, member=user, role=15)
        ProjectMember.objects.create(project=project, member=user, role=15)
        return user

    def test_patch_and_read_from_both_routes(self, api_key_client, urls, project, issue, create_user, member):
        # 普通成员可批量增删，重试不会覆盖其他知会人或改动负责人。
        ProjectMember.objects.filter(project=project, member=create_user).update(role=15)
        IssueAssignee.objects.create(issue=issue, project=project, assignee=create_user)
        me, other = str(create_user.id), str(member.id)
        assert api_key_client.get(urls[0]).json() == {"subscriber_ids": []}
        response = api_key_client.patch(urls[1], {"add": [me, other, other]}, format="json")
        assert response.status_code == 200
        assert set(response.json()["subscriber_ids"]) == {me, other}
        for url in urls:
            response = api_key_client.patch(url, {"add": [other], "remove": [me]}, format="json")
            assert response.json() == {"subscriber_ids": [other]}
        assert api_key_client.get(urls[1]).json() == {"subscriber_ids": [other]}
        assert issue.issue_subscribers.count() == 1
        assert list(issue.assignees.values_list("id", flat=True)) == [create_user.id]

        # 网页端能立即读到新订阅，移除后可以重新添加。
        api_key_client.force_authenticate(user=create_user)
        web = f"/api/workspaces/{issue.workspace.slug}/projects/{project.id}/issues/{issue.id}/"
        assert api_key_client.get(web + "issue-subscriber-ids/").json() == [other]
        assert api_key_client.post(web + "issue-subscribers/", {"subscriber": me}, format="json").status_code == 201

    def test_invalid_batch_changes_nothing(self, api_key_client, urls, issue, create_user, member):
        # 无效成员、冲突和越界请求都不能留下部分变更。
        IssueSubscriber.objects.create(issue=issue, project=issue.project, subscriber=create_user)
        me, other = str(create_user.id), str(member.id)
        for body in (
            {"add": [other, str(uuid4())], "remove": [me]},
            {"add": [other], "remove": [other]},
            {"add": other},
            {"remove": ["invalid"]},
            {"add": [other], "remove": [123]},
            {"add": [other], "remvoe": [me]},
            {"remove": [me] * 101},
            {"add": [other] * 101},
        ):
            assert api_key_client.patch(urls[0], body, format="json").status_code == 400
        assert api_key_client.patch(urls[1], {}, format="json").json() == {"subscriber_ids": [me]}
        assert api_key_client.patch(urls[0], {"add": [other] * 100}, format="json").json() == {
            "subscriber_ids": [me, other]
        }

    @pytest.mark.parametrize("target", ["bot", "guest", "inactive", "left_workspace"])
    def test_ineligible_target(self, target, api_key_client, urls, project, member):
        # 与网页端一致，不能把机器人、访客或停用成员加为知会人。
        if target == "bot":
            member.is_bot = True
            member.save(update_fields=["is_bot"])
        elif target == "guest":
            ProjectMember.objects.filter(project=project, member=member).update(role=5)
        elif target == "inactive":
            ProjectMember.objects.filter(project=project, member=member).update(is_active=False)
        else:
            WorkspaceMember.objects.filter(workspace=project.workspace, member=member).update(is_active=False)
        body = {"add": [str(member.id)]}
        assert api_key_client.patch(urls[1], body, format="json").status_code == 400
        assert not IssueSubscriber.objects.exists()

    def test_guest_and_outsider(self, api_key_client, urls, project, create_user, member):
        # 访客即便能查看任务也不能管理订阅，退出项目后不能读取。
        project.guest_view_all_features = True
        project.save(update_fields=["guest_view_all_features"])
        caller = ProjectMember.objects.filter(project=project, member=create_user)
        caller.update(role=5)
        assert api_key_client.get(urls[0]).status_code == 200
        assert api_key_client.patch(urls[1], {"remove": [str(member.id)]}, format="json").status_code == 403
        caller.update(is_active=False)
        assert api_key_client.get(urls[1]).status_code == 404
        assert api_key_client.patch(urls[0], {"add": [str(member.id)]}, format="json").status_code == 404

    def test_hidden_subscribers_are_not_exposed_or_removed(self, api_key_client, urls, issue, member):
        # 已退出项目的用户不再可见，也不能通过批量移除绕过网页权限。
        subscription = IssueSubscriber.objects.create(issue=issue, project=issue.project, subscriber=member)
        ProjectMember.objects.filter(project=issue.project, member=member).update(is_active=False)
        assert api_key_client.get(urls[1]).json() == {"subscriber_ids": []}
        response = api_key_client.patch(urls[0], {"remove": [str(member.id)]}, format="json")
        assert response.json() == {"subscriber_ids": []}
        assert IssueSubscriber.objects.filter(pk=subscription.pk).exists()

    def test_scoping_and_authentication(self, api_client, api_token, urls, issue):
        # 未认证、项目与任务不匹配、其他工作区的 Key 均不能访问。
        assert api_client.get(urls[0]).status_code in (401, 403)
        api_client.credentials(HTTP_X_API_KEY=api_token.token)
        assert api_client.get(urls[1].replace(str(issue.project_id), str(uuid4()))).status_code == 404
        assert api_client.get(urls[0].replace(issue.workspace.slug, "other")).status_code == 404
        api_token.workspace = WorkspaceFactory()
        api_token.save(update_fields=["workspace"])
        assert api_client.get(urls[0]).status_code == 404

    @pytest.mark.parametrize("scope", ["draft", "archived", "archived_project", "triage"])
    def test_non_editable_issue(self, scope, api_key_client, urls, issue, member):
        # 草稿、归档及分诊任务遵守已有任务管理器的可见范围。
        if scope == "draft":
            Issue.objects.filter(pk=issue.pk).update(is_draft=True)
        elif scope == "archived":
            Issue.objects.filter(pk=issue.pk).update(archived_at=timezone.localdate())
        elif scope == "archived_project":
            Project.objects.filter(pk=issue.project_id).update(archived_at=timezone.now())
        else:
            State.objects.filter(pk=issue.state_id).update(group="triage", is_triage=True)
        assert api_key_client.get(urls[0]).status_code == 404
        assert api_key_client.patch(urls[1], {"add": [str(member.id)]}, format="json").status_code == 404


@pytest.mark.contract
@pytest.mark.django_db
class TestWorkspaceActivities:
    @pytest.fixture
    def history(self, issue, create_user):
        # 当前为 Todo，历史两次完成后又有评论，不能只看当前状态或最新一条。
        from plane.db.models import IssueActivity

        url = f"/api/v1/workspaces/{issue.workspace.slug}/work-item-activities/"
        params = {
            "start_time": "2026-12-28T12:00:00+08:00",
            "end_time": "2026-12-31T17:32:57+08:00",
            "field": "state",
            "new_value": "Done",
        }

        def record(item, actor, stamp, field="state"):
            row = IssueActivity.objects.create(
                workspace=item.workspace,
                project=item.project,
                issue=item,
                actor=actor,
                field=field,
                verb="updated",
                old_value="Review",
                new_value="Done",
            )
            IssueActivity.objects.filter(pk=row.pk).update(created_at=stamp)
            return str(row.pk)

        ids = [record(issue, create_user, params["start_time"]) for _ in range(2)]
        record(issue, create_user, params["end_time"])
        record(issue, create_user, "2026-12-30T08:00:00Z", "comment")
        record(issue, UserFactory(), params["start_time"])
        return url, params, ids, record

    def test_history(self, api_key_client, history, issue, create_user, workspace):
        # 跨项目、归档卡、相同时间的游标和左闭右开边界。
        url, params, ids, record = history
        other = Project.objects.create(name="Other", identifier="OT", workspace=workspace)
        ProjectMember.objects.create(project=other, member=create_user, role=15)
        archived = Issue.objects.create(project=other, workspace=workspace, name="Archived", archived_at=timezone.now())
        ids.append(record(archived, create_user, params["start_time"]))
        seen = []
        for _ in range(3):
            response = api_key_client.get(url, {**params, "per_page": 1})
            assert response.status_code == 200
            page = response.json()
            assert page["total_count"] == 3
            row = page["results"][0]
            assert row["title"] in (issue.name, "Archived")
            assert row["actor_id"] == str(create_user.pk)
            seen.append(row["id"])
            params["cursor"] = page["next_cursor"]
        assert not params.pop("cursor")
        assert seen == sorted(ids, reverse=True)
        assert api_key_client.get(url, {**params, "project_id": other.id}).json()["total_count"] == 1
        assert api_key_client.get(url, {**params, "old_value": "Backlog"}).json()["total_count"] == 0

    def test_feishu_visibility(self, api_key_client, history, project, create_user, workspace, issue):
        from plane.db.models import Account

        # 机器人和发送人须同时可见，默认操作人必须是发送人。
        url, params, _, record = history
        user = UserFactory()
        WorkspaceMember.objects.create(workspace=workspace, member=user, role=15)
        Account.objects.create(user=user, provider="lark", provider_account_id="on_sender")
        headers = {"HTTP_X_PLANE_REQUESTER_UNION_ID": "on_sender"}
        record(issue, user, params["start_time"])
        # 账号已绑定但已退出工作区时应返回权限错误，避免误报为零次变更。
        membership = WorkspaceMember.objects.filter(workspace=workspace, member=user)
        membership.update(is_active=False)
        assert api_key_client.get(url, params, **headers).status_code == 403
        membership.update(is_active=True)
        assert api_key_client.get(url, params, **headers).json()["total_count"] == 0
        ProjectMember.objects.create(project=project, member=user, role=15)
        rows = api_key_client.get(url, params, **headers).json()["results"]
        assert [r["actor_id"] for r in rows] == [str(user.id)]
        assert api_key_client.get(url, {**params, "actor_id": create_user.id}, **headers).json()["total_count"] == 2
        ProjectMember.objects.filter(project=project, member=create_user).update(is_active=False)
        assert api_key_client.get(url, params, **headers).json()["total_count"] == 0

    def test_invalid_or_unbound(self, api_key_client, api_token, history):
        # 非法条件不能静默扩大范围，身份未绑定时不能回退到 Key 所有人。
        url, params, _, _ = history
        for invalid in (
            {"cursor": "bad"},
            {"per_page": 0},
            {"actor_id": "bad"},
            {"start_time": params["end_time"]},
            {"field": "comment"},
        ):
            assert api_key_client.get(url, {**params, **invalid}).status_code == 400
        assert api_key_client.get(url, params, HTTP_X_PLANE_REQUESTER_UNION_ID="on_missing").status_code == 403
        api_token.workspace = WorkspaceFactory()
        api_token.save()
        assert api_key_client.get(url, params).status_code == 404

    def test_guest_and_hidden_tasks(self, api_key_client, history, project, issue, create_user):
        # 发起人不能借操作人参数或缺失的身份头绕过可见性。
        url, params, _, _ = history
        assert api_key_client.get(url, {**params, "feishu": True}).status_code == 403
        assert api_key_client.get(url, {**params, "cursor": uuid4()}).status_code == 400
        ProjectMember.objects.filter(project=project, member=create_user).update(role=5)
        Project.objects.filter(pk=project.pk).update(guest_view_all_features=False)
        Issue.objects.filter(pk=issue.pk).update(created_by=create_user)
        assert api_key_client.get(url, params).json()["total_count"] == 2
        Issue.objects.filter(pk=issue.pk).update(created_by=UserFactory())
        assert api_key_client.get(url, params).json()["total_count"] == 0
        Project.objects.filter(pk=project.pk).update(guest_view_all_features=True)
        assert api_key_client.get(url, params).json()["total_count"] == 2
        Issue.objects.filter(pk=issue.pk).update(is_draft=True)
        assert api_key_client.get(url, params).json()["total_count"] == 0
        Issue.objects.filter(pk=issue.pk).update(is_draft=False, deleted_at=timezone.now())
        assert api_key_client.get(url, params).json()["total_count"] == 0
