# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from plane.api.serializers.issue import WorkItemSubscriberListSerializer, WorkItemSubscriberUpdateSerializer
from plane.api.views.base import BaseAPIView
from plane.app.permissions import ROLE
from plane.db.models import APIToken, Issue, IssueSubscriber


class IssueSubscriberAPIEndpoint(BaseAPIView):
    serializer_class = WorkItemSubscriberUpdateSerializer

    def _get_issue(self, *, editing=False):
        # 个人 Key 沿用成员权限，绑定工作区的 Key 不能跨工作区使用。
        slug = self.workspace_slug
        allowed_keys = APIToken.objects.filter(Q(workspace__slug=slug) | Q(workspace__isnull=True, is_service=False))
        if not allowed_keys.filter(token=self.request.auth).exists():
            raise NotFound()

        # 复用任务管理器排除草稿、分诊和归档任务，两种定位方式均限定工作区。
        issues = Issue.issue_objects.select_related("project").filter(
            workspace__slug=slug, workspace__deleted_at__isnull=True, project__deleted_at__isnull=True
        )
        if self.project_id:
            issues = issues.filter(project_id=self.project_id, pk=self.kwargs["issue_id"])
        else:
            issues = issues.filter(
                project__identifier=self.kwargs["project_identifier"].upper(),
                sequence_id=self.kwargs["issue_identifier"],
            )

        # 同一任务的批量更新串行执行，只锁任务行，避免锁住整个项目。
        if editing:
            issues = issues.select_for_update(of=("self",))
        issue = get_object_or_404(issues)
        role = issue.get_subscription_members().filter(member=self.request.user).values_list("role", flat=True).first()
        if role is None:
            raise NotFound()
        if editing and role not in (ROLE.ADMIN.value, ROLE.MEMBER.value):
            raise PermissionDenied()
        return issue

    def _visible_subscribers(self, issue):
        # 查询和移除共用网页端的范围，排除机器人和已无权查看任务的账号。
        return issue.issue_subscribers.filter(
            project_id=issue.project_id,
            subscriber__is_bot=False,
            subscriber_id__in=issue.get_subscription_members().values("member_id"),
        )

    def _response(self, issue):
        # 订阅时间相同时按主键排序，保证重试时顺序稳定。
        subscribers = self._visible_subscribers(issue).order_by("created_at", "id")
        return Response({"subscriber_ids": list(subscribers.values_list("subscriber_id", flat=True))})

    @extend_schema(tags=["Work Items"], responses=WorkItemSubscriberListSerializer)
    def get(self, request, **kwargs):
        """List visible work item subscribers, oldest first."""
        return self._response(self._get_issue())

    @extend_schema(tags=["Work Items"], responses=WorkItemSubscriberListSerializer)
    @transaction.atomic
    def patch(self, request, **kwargs):
        """Add and remove up to 100 user IDs per list atomically, without changing assignees."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        add = set(serializer.validated_data.get("add", []))
        remove = set(serializer.validated_data.get("remove", []))
        issue = self._get_issue(editing=True)

        # 先校验所有新增对象，再写入，避免无效成员导致部分变更。
        eligible = issue.get_subscription_members().filter(
            member_id__in=add, member__is_bot=False, role__in=[ROLE.ADMIN.value, ROLE.MEMBER.value]
        )
        if add and set(eligible.values_list("member_id", flat=True)) != add:
            raise ValidationError({"add": "Select active project members or administrators only."})

        # 利用现有唯一约束处理重试，移除沿用网页端的可见范围和软删除。
        IssueSubscriber.objects.bulk_create(
            [
                IssueSubscriber(
                    issue=issue,
                    project_id=issue.project_id,
                    workspace_id=issue.workspace_id,
                    subscriber_id=user_id,
                    created_by=request.user,
                )
                for user_id in add
            ],
            ignore_conflicts=True,
        )
        if remove:
            self._visible_subscribers(issue).filter(subscriber_id__in=remove).delete()
        return self._response(issue)
