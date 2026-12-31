"""仅在隔离容器的 API 环境内初始化空库并运行 HTTPS 服务。"""

import json
import os
import re
import ssl
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID
from wsgiref.simple_server import make_server

import boto3
from celery.contrib.testing.worker import start_worker
from django.conf import settings
from django.core.management import call_command
from django.core.serializers.json import DjangoJSONEncoder
from django.core.wsgi import get_wsgi_application


def record_step(get_response):
    # 在 Django 解析请求前缓存正文，响应后读取实际匹配的 URL 模板。只写入容器内存盘。
    def middleware(request):
        body = request.body
        response = get_response(request)
        match = request.resolver_match
        is_json = response.get("Content-Type", "").startswith("application/json")
        route = "/" + re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", match.route) if match else None
        step = {
            "method": request.method,
            "route": route,
            "path": re.sub(r"[0-9a-f-]{36}", "{uuid}", request.path) if not match else route,
            "query": request.GET.dict(),
            "body": json.loads(body) if body else None,
            "status": response.status_code,
            "response": json.loads(response.content) if is_json and response.content else None,
        }
        with open("/tmp/steps.jsonl", "a") as stream:
            print(json.dumps(step), file=stream)
        return response

    return middleware


def seed():
    # 复用 API 测试工厂，为两名用户分配不同权限和本次运行的随机凭据。
    from plane.db.models import APIToken, DEFAULT_STATES, Intake, State
    from plane.tests.factories import (
        ProjectFactory, ProjectMemberFactory, UserFactory, WorkspaceFactory, WorkspaceMemberFactory,
    )

    owner = UserFactory(email="owner@example.test")
    member = UserFactory(email="member@example.test")
    for name, user in [("owner", owner), ("member", member)]:
        APIToken.objects.create(user=user, token=os.environ[f"TEST_KEY_{name}"])

    # 主工作区有共享和私有项目，另一工作区仅管理员可访问。
    main = WorkspaceFactory(slug="main", owner=owner)
    other = WorkspaceFactory(slug="other", owner=owner)
    for workspace in (main, other):
        WorkspaceMemberFactory(workspace=workspace, member=owner)
    WorkspaceMemberFactory(workspace=main, member=member, role=15)
    for workspace, code in [(main, "OPEN"), (main, "PRIVATE"), (other, "OTHER")]:
        project = ProjectFactory(
            workspace=workspace, identifier=code, name=code, network=0,
            cycle_view=True, module_view=True, intake_view=True,
        )
        ProjectMemberFactory(project=project, member=owner, workspace=workspace)
        if code == "OPEN":
            ProjectMemberFactory(project=project, member=member, role=15, workspace=workspace)

        # 与创建项目时相同的状态集合，供后续真实任务和 Intake 测试使用。
        State.objects.bulk_create([
            State(project=project, workspace=workspace, created_by=owner, **state)
            for state in DEFAULT_STATES
        ])
        Intake.objects.create(project=project, name=f"{code} Intake", is_default=True)
    seed_history(main, owner, member)


def seed_history(workspace, owner, member):
    # 直接写入独立样本，不依赖后台任务的执行顺序或系统当前时间。
    from plane.db.models import Account, Issue, IssueActivity, Project, State

    Account.objects.create(user=member, provider="lark", provider_account_id="on_member")
    projects = [Project.objects.get(workspace=workspace, identifier=code) for code in ("OPEN", "PRIVATE")]
    todo = [State.objects.get(project=p, name="Todo") for p in projects]
    tasks = [
        Issue.objects.create(
            workspace=workspace, project=projects[i % 2], state=todo[i % 2], name=f"history-{i}",
            description_html="" if i == 0 else "<p>详情</p>",
            archived_at="2026-12-31" if i == 1 else None,
        )
        for i in range(105)
    ]

    # 前 80 个任务中有 6 个重复完成，另 25 个事件恰好落在第一段的右边界。
    start = "2026-12-28T12:00:00+08:00"
    end = "2026-12-31T17:32:57+08:00"

    def record(task, actor, stamp, *, field="state", value="Done", **kwargs):
        event = IssueActivity.objects.create(
            workspace=workspace, project=task.project, issue=task, actor=actor,
            field=field, verb="updated", old_value="Review", new_value=value, **kwargs,
        )
        IssueActivity.objects.filter(pk=event.pk).update(created_at=stamp)

    for index, task in enumerate(tasks[:80] + tasks[:6] + tasks[80:], 1):
        record(task, owner, start if index <= 86 else end, id=UUID(int=index))

    # 反例分别验证操作人、字段、时间下界及重开后的历史保留。
    record(tasks[0], member, start)
    record(tasks[0], owner, start, field="comment")
    record(tasks[0], owner, "2026-12-28T11:59:59+08:00")
    record(tasks[0], owner, "2026-12-29T08:00:00+08:00", value="Todo")


def main():
    # 禁止从宿主环境直接运行初始化，避免对外部数据库或对象存储写入。
    db = settings.DATABASES["default"]
    if (db["HOST"], db["NAME"], settings.AWS_S3_ENDPOINT_URL) != (
        "test-db", "mcp_tests", "http://test-minio:9000"
    ):
        raise RuntimeError("仅允许在 MCP 隔离测试栈内建库")
    settings.DEBUG = False
    # 最内层能读到压缩前的 JSON，外层仍按原逻辑返回 gzip。
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, "__main__.record_step"]
    application = get_wsgi_application()
    call_command("migrate", interactive=False, verbosity=0)
    # 使用当前项目的 v1 过滤规则和实际视图生成契约，不读取外部站点或旧快照。
    from drf_spectacular.generators import SchemaGenerator
    from drf_spectacular.validation import validate_schema

    schema = SchemaGenerator().get_schema(public=True)
    validate_schema(schema)
    Path("/tmp/openapi.json").write_text(json.dumps(schema, cls=DjangoJSONEncoder))
    seed()

    # 在独立的 MinIO 上实际建桶并确认可访问。
    storage = boto3.client("s3", endpoint_url=settings.AWS_S3_ENDPOINT_URL, region_name=settings.AWS_REGION)
    storage.create_bucket(Bucket=settings.AWS_STORAGE_BUCKET_NAME)
    storage.head_bucket(Bucket=settings.AWS_STORAGE_BUCKET_NAME)
    # 从同一个隔离桶提供固定源文件，上传和下载均使用真实签名请求。
    source = {"Bucket": settings.AWS_STORAGE_BUCKET_NAME, "Key": "source.txt"}
    storage.put_object(**source, Body=b"Plane integration\n", ContentType="text/plain")
    Path("/tmp/source.url").write_text(storage.generate_presigned_url("get_object", Params=source))

    # 仅需要异步任务的场景才启动 Celery，不运行定时调度器。
    from plane.celery import app

    worker = start_worker(app, perform_ping_check=False) if os.environ["MCP_TEST_WORKER"] == "1" else nullcontext()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/tmp/plane.crt", "/tmp/plane.key")
    with worker, make_server("127.0.0.1", 8443, application) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.base_environ["HTTPS"] = "on"
        server.serve_forever()


if __name__ == "__main__":
    main()
