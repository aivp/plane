# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from plane.db.models import LarkWorkspaceMemberExclusion, Profile, WorkspaceMember
from plane.integrations.lark.client import LarkAPIClient, LarkAPIError
from plane.integrations.lark.identity import sync_lark_user_identity
from plane.tests.factories import WorkspaceFactory


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    [
        "new", "stuck", "member", "excluded", "frozen", "invisible", "unknown", "mismatch",
        "deep_link", "sync_off", "deactivated", "bot", "reactivate",
    ],
)
def test_lark_app_callback_assigns_only_eligible_members(case, client, monkeypatch, settings):
    # 走真实登录回调和数据库，仅替换飞书服务返回的数据。
    settings.APP_BASE_URL = "http://testserver"
    client.defaults["HTTP_USER_AGENT"] = "Mozilla/5.0"
    workspace = WorkspaceFactory(slug="aidong")
    identity = {"open_id": "ou_login", "union_id": "on_login", "name": "登录用户"}
    config = SimpleNamespace(
        client_id="test", default_workspace_slug="aidong", default_workspace_role=15, auto_sync_enabled=case != "sync_off"
    )
    monkeypatch.setattr("plane.authentication.provider.oauth.lark.ensure_lark_ready", lambda: config)
    monkeypatch.setattr(LarkAPIClient, "exchange_oauth_code", lambda *a, **kw: {"access_token": "test"})
    monkeypatch.setattr(LarkAPIClient, "get_oauth_user_info", lambda *a: identity)

    # 预置卡在引导页、已有角色和手动排除的历史账号。
    if case != "new":
        user = sync_lark_user_identity(identity, source="oauth").user
        if case == "deactivated":
            user.is_active = False
            user.last_logout_time = timezone.now()
            user.save()
        if case == "bot":
            user.is_bot = True
            user.save()
        if case == "member":
            WorkspaceMember.objects.create(workspace=workspace, member=user, role=5)
        if case in {"excluded", "reactivate"}:
            WorkspaceMember.objects.create(workspace=workspace, member=user, role=5, is_active=False)
        if case == "excluded":
            LarkWorkspaceMemberExclusion.objects.create(workspace=workspace, user=user)

    def get_contact(self, open_id):
        assert case != "member"
        assert open_id == identity["open_id"]
        if case == "invisible":
            raise LarkAPIError("out of scope")
        return {
            **identity,
            "open_id": "ou_other" if case == "mismatch" else open_id,
            "status": {} if case == "unknown" else {"is_activated": True, "is_frozen": case == "frozen"},
        }

    monkeypatch.setattr(LarkAPIClient, "get_user", get_contact)
    session = client.session
    session["state"] = "test-state"
    if case == "deep_link":
        session["next_path"] = "/aidong/projects/"
    if case == "stuck":
        session["next_path"] = "/onboarding/"
    session.save()
    response = client.get(reverse("lark-callback"), {"state": "test-state", "code": "test-code"})

    # 同时校验最终地址、成员权限和引导状态。
    assert response.status_code == 302
    profile = Profile.objects.get(user__display_name=identity["name"])
    eligible = case in {"new", "stuck", "member", "deep_link", "reactivate"}
    members = WorkspaceMember.objects.filter(workspace=workspace, member=profile.user, is_active=True)
    assert members.exists() == eligible
    assert profile.is_onboarded == eligible
    if eligible:
        assert members.get().role == (5 if case == "member" else 15)
        assert profile.last_workspace_id == workspace.id
        if case == "deep_link":
            assert urlsplit(response.url).query == "next_path=/aidong/projects/"
        else:
            assert urlsplit(response.url).path == "/aidong/"
        # 用同一已登录会话读取工作区列表，验证新成员可以立即看到工作区。
        workspaces = client.get("/api/users/me/workspaces/")
        assert workspaces.status_code == 200
        assert workspace.slug in [item["slug"] for item in workspaces.json()]
