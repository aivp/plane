# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.conf import settings
from django.db.models import Exists, F, OuterRef, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.app.permissions import ROLE
from plane.db.models import Account, APIToken, IssueActivity, ProjectMember
from plane.db.models.state import StateGroup


class ActivityQuery(serializers.Serializer):
    # 只开放状态变更，避免将评论等其他活动内容混入导出。
    start_time = serializers.DateTimeField()
    end_time = serializers.DateTimeField()
    field = serializers.ChoiceField(choices=["state"], default="state")
    actor_id = serializers.UUIDField(required=False)
    project_id = serializers.UUIDField(required=False)
    old_value = serializers.CharField(required=False)
    new_value = serializers.CharField(required=False)
    cursor = serializers.UUIDField(required=False)
    per_page = serializers.IntegerField(default=100, min_value=1, max_value=100)
    feishu = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if attrs["start_time"] >= attrs["end_time"]:
            raise ValidationError({"end_time": "Must be after start_time."})
        return attrs


# 活动是历史事件与当前可见任务信息的组合，仅用于描述接口返回结构。
class WorkspaceActivity(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField()
    field = serializers.CharField()
    old_value = serializers.CharField(allow_null=True, allow_blank=True)
    new_value = serializers.CharField(allow_null=True, allow_blank=True)
    actor_id = serializers.UUIDField()
    actor = serializers.CharField(allow_blank=True)
    project_id = serializers.UUIDField()
    project = serializers.CharField()
    issue_id = serializers.UUIDField()
    identifier = serializers.CharField()
    title = serializers.CharField()
    description = serializers.CharField(allow_blank=True)
    url = serializers.URLField()


class WorkspaceActivityPage(serializers.Serializer):
    # 最后一页没有游标，不能沿用普通偏移分页的字符串游标。
    results = WorkspaceActivity(many=True)
    count = serializers.IntegerField()
    total_count = serializers.IntegerField()
    next_cursor = serializers.UUIDField(allow_null=True)
    next_page_results = serializers.BooleanField()


def can_view(user_id):
    # 与任务的成员规则一致，受限访客只能查看自己创建的任务。
    members = ProjectMember.objects.filter(
        project_id=OuterRef("project_id"),
        workspace_id=OuterRef("workspace_id"),
        member_id=user_id,
        is_active=True,
        member__is_active=True,
        member__member_workspace__workspace_id=OuterRef("workspace_id"),
        member__member_workspace__is_active=True,
        member__member_workspace__deleted_at__isnull=True,
    ).filter(
        ~Q(role=ROLE.GUEST.value)
        | Q(project__guest_view_all_features=True)
        | Q(member_id=OuterRef("issue__created_by_id"))
    )
    return Exists(members)


class WorkspaceActivityAPIEndpoint(BaseAPIView):
    serializer_class = ActivityQuery

    @extend_schema(
        tags=["Work Items"],
        parameters=[
            ActivityQuery,
            OpenApiParameter(
                "X-Plane-Requester-Union-Id",
                location=OpenApiParameter.HEADER,
                description="Required when feishu=true.",
            ),
        ],
        responses={
            200: WorkspaceActivityPage,
            400: {"type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}}},
            403: inline_serializer(name="ActivityPermissionError", fields={"detail": serializers.CharField()}),
            404: inline_serializer(name="ActivityNotFound", fields={"detail": serializers.CharField()}),
        },
    )
    def get(self, request, slug):
        """List visible state transitions in [start_time, end_time), newest first."""
        # 先限制 Key 可访问的工作区，服务 Key 不允许无绑定地跨工作区查询。
        keys = APIToken.objects.filter(Q(workspace__slug=slug) | Q(workspace__isnull=True, is_service=False))
        if not keys.filter(token=request.auth).exists():
            raise NotFound()
        query = self.get_serializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data

        # 飞书身份只缩小权限。独立标记防止代理丢失身份头后回退到机器人本人。
        viewer = request.user.pk
        union_id = request.headers.get("X-Plane-Requester-Union-Id")
        if params["feishu"] or union_id is not None:
            if not union_id or not union_id.startswith("on_"):
                raise PermissionDenied()
            viewer = (
                Account.objects.filter(
                    provider="lark",
                    provider_account_id=union_id,
                    user__is_active=True,
                    user__member_workspace__workspace__slug=slug,
                    user__member_workspace__is_active=True,
                    user__member_workspace__deleted_at__isnull=True,
                )
                .values_list("user_id", flat=True)
                .first()
            )
            if not viewer:
                raise PermissionDenied()

        # 按历史事件筛选，保留已重开和任务级归档的记录，标题和描述取当前可见值。
        events = IssueActivity.objects.filter(
            can_view(request.user.pk),
            workspace__slug=slug,
            workspace__deleted_at__isnull=True,
            project__deleted_at__isnull=True,
            project__archived_at__isnull=True,
            issue__workspace_id=F("workspace_id"),
            issue__project_id=F("project_id"),
            issue__deleted_at__isnull=True,
            issue__is_draft=False,
            verb="updated",
            field=params["field"],
            actor_id=params.get("actor_id", viewer),
            created_at__gte=params["start_time"],
            created_at__lt=params["end_time"],
            **{key: params[key] for key in ("project_id", "old_value", "new_value") if key in params},
        ).exclude(issue__state__group=StateGroup.TRIAGE.value)
        if viewer != request.user.pk:
            events = events.filter(can_view(viewer))

        # 以时间和活动 ID 组成稳定排序，游标必须在同一可见结果集内。
        total = events.count()
        if cursor := params.get("cursor"):
            stamp = events.filter(pk=cursor).values_list("created_at", flat=True).first()
            if stamp is None:
                raise ValidationError({"cursor": "Invalid activity cursor."})
            events = events.filter(Q(created_at__lt=stamp) | Q(created_at=stamp, pk__lt=cursor))
        size = params["per_page"]
        rows = list(
            events.order_by("-created_at", "-id")
            .select_related("project", "issue", "actor")
            .only(
                "id",
                "created_at",
                "field",
                "old_value",
                "new_value",
                "actor__display_name",
                "project__name",
                "project__identifier",
                "issue__name",
                "issue__sequence_id",
                "issue__description_stripped",
            )[: size + 1]
        )
        more = len(rows) > size
        base = (settings.WEB_URL or request.build_absolute_uri("/")).rstrip("/")
        results = [
            {
                "id": row.id,
                "created_at": row.created_at,
                "field": row.field,
                "old_value": row.old_value,
                "new_value": row.new_value,
                "actor_id": row.actor_id,
                "actor": row.actor.display_name,
                "project_id": row.project_id,
                "project": row.project.name,
                "issue_id": row.issue_id,
                "identifier": f"{row.project.identifier}-{row.issue.sequence_id}",
                "title": row.issue.name,
                "description": row.issue.description_stripped or "",
                "url": f"{base}/{slug}/projects/{row.project_id}/issues/{row.issue_id}",
            }
            for row in rows[:size]
        ]
        return Response(
            {
                "results": results,
                "count": len(results),
                "total_count": total,
                "next_cursor": results[-1]["id"] if more else None,
                "next_page_results": more,
            }
        )
