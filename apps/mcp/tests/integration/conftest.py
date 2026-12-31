"""隔离测试仅为本地服务替换地址校验。鉴权、TLS、SDK 和业务请求均走真实链路。"""

import json
import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
import requests
from checks import KnownIssue, ToolError
from starlette.testclient import TestClient

from plane_mcp_gateway.app import create_app
from plane_mcp_gateway.auth import validate_api_key_with_plane


# 只统计实际收到 tools/call 响应的工具，避免静态清单造成虚假覆盖。
discovered = set()
called = set()
steps = Path("/tmp/steps.jsonl")


def pytest_sessionfinish(session, exitstatus):
    if os.environ.get("MCP_INTEGRATION") != "1":
        return
    # 区分部分场景存在已知问题的工具和全部场景正常的工具。
    reporter = session.config.pluginmanager.getplugin("terminalreporter")
    stats = reporter.stats
    known_failures = stats.get("xfailed", [])
    expected = {r.wasxfail.split()[0] for r in known_failures}
    # 契约缺口必须在相同测试中被业务断言复现，不能只靠工具名豁免。
    Path("/tmp/xfail.json").write_text(json.dumps({
        r.nodeid: r.wasxfail.split()[0] for r in known_failures
    }))
    failures = len(stats.get("failed", [])) + len(stats.get("error", []))
    skipped = len(stats.get("skipped", []))
    deselected = len(stats.get("deselected", []))
    missing, extra = discovered - called, called - discovered
    reporter.write_line("")
    reporter.write_line(
        f"MCP 覆盖 {len(discovered & called)}/{len(discovered)}，"
        f"跳过 {skipped}，未选中 {deselected}，"
        f"漏测 {sorted(missing)}，多测 {sorted(extra)}"
    )
    reporter.write_line(
        f"场景通过 {len(stats.get('passed', []))}，已知失败 {len(known_failures)}，"
        f"意外失败或错误 {failures}，已知问题涉及 {len(expected)} 个工具 {sorted(expected)}"
    )
    if missing or extra or skipped or deselected or not discovered or expected - called:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(scope="session")
def accounts():
    # 普通 MCP 单测无需数据库，只有专用执行器能启动 API。
    if os.environ.get("MCP_INTEGRATION") != "1":
        pytest.skip("请通过 apps/mcp/tests/run-integration.sh 运行")
    host = "https://plane.test:8443"
    keys = {name: secrets.token_hex(24) for name in ("owner", "member")}
    headers = {
        name: {
            "X-Plane-Api-Key": key,
            "X-Plane-Api-Host-Url": host,
            "X-Plane-Workspace-Slug": "main",
            "Accept": "application/json, text/event-stream",
        }
        for name, key in keys.items()
    }

    # 证书与私钥只存在于本次容器的内存盘，两个 HTTP 客户端都校验证书。
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=plane.test", "-addext", "subjectAltName=DNS:plane.test",
        "-keyout", "/tmp/plane.key", "-out", "/tmp/plane.crt",
    ], check=True, stderr=subprocess.DEVNULL)
    env = dict(os.environ, PYTHONPATH="/api", ENABLE_DRF_SPECTACULAR="1")
    env.update({f"TEST_KEY_{name}": key for name, key in keys.items()})
    api = subprocess.Popen(
        ["/api-env/bin/python", Path(__file__).with_name("serve_api.py")], env=env
    )
    try:
        # 只有真实身份查询成功才允许进入用例，建库失败时立即退出。
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if api.poll() is not None:
                pytest.fail(f"Plane API 提前退出，状态码 {api.returncode}")
            try:
                response = requests.get(
                    f"{host}/api/v1/users/me/", headers={"X-Api-Key": keys["owner"]}, timeout=5
                )
            except requests.exceptions.SSLError:
                raise
            except requests.ConnectionError:
                time.sleep(0.5)
                continue
            response.raise_for_status()
            assert response.json()["email"] == "owner@example.test"
            break
        else:
            pytest.fail("等待 Plane API 就绪超时")
        yield headers
    finally:
        api.terminate()
        api.wait(timeout=10)


@pytest.fixture(scope="session")
def gateway(accounts):
    # 仅为测试域名模拟公网 DNS 校验结果，实际 TCP 连接由容器 hosts 指向本地 HTTPS。
    def resolve(host, port, *, type):
        assert (host, port) == ("plane.test", 8443)
        return [(socket.AF_INET, type, 6, "", ("93.184.216.34", port))]

    async def authenticate(config):
        # 只剔除网关校验 Key 的请求，保留 get_me 本身对同一路径的业务调用。
        valid = await validate_api_key_with_plane(config)
        steps.write_text("")
        return valid

    with TestClient(create_app(resolver=resolve, api_key_validator=authenticate)) as client:
        # 先读取真实目录，并与已评审的基线逐项比对。
        baseline = Path(__file__).parents[1] / "fixtures" / "tools-list.json"
        listing = client.post(
            "/mcp", headers=accounts["owner"],
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        ).json()["result"]
        assert not listing.get("nextCursor")
        assert listing["tools"] == json.loads(baseline.read_text(encoding="utf-8"))
        discovered.update(tool["name"] for tool in listing["tools"])
        yield client


@pytest.fixture
def call(gateway, accounts, request):
    # 从真实 /mcp 入口发起工具调用，禁止把协议错误当成空结果。
    def invoke(tool, *, user="owner", workspace="main", error=False, known_error=None, **arguments):
        # 本容器串行执行，每次 tools/call 单独收集所有 Django 请求，包括预期失败的分支。
        steps.write_text("")
        response = gateway.post(
            "/mcp",
            headers={**accounts[user], "X-Plane-Workspace-Slug": workspace},
            json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
        )
        response.raise_for_status()
        result = response.json()["result"]
        called.add(tool)
        with open("/tmp/calls.jsonl", "a") as stream:
            print(json.dumps({
                "tool": tool, "test": request.node.nodeid, "error": result["isError"],
                "steps": [json.loads(line) for line in steps.read_text().splitlines()],
            }), file=stream)
        if result["isError"]:
            message = result["content"][0]["text"]
            if known_error and known_error in message:
                raise KnownIssue(f"{tool} {known_error}")
            if error:
                return message
            raise ToolError(message)
        assert not error, f"{tool} 应拒绝本次请求"
        # FastMCP 对数组和标量加 result 外壳，部分入口仅返回文本或空内容。
        if "structuredContent" in result:
            value = result["structuredContent"]
            return value["result"] if set(value) == {"result"} else value
        return result["content"][0]["text"] if result["content"] else None

    return invoke


@pytest.fixture
def project(call):
    # 每个写入场景使用独立项目，分页与过滤断言不依赖用例顺序。
    code = "QA" + uuid4().hex[:7].upper()
    created = call(
        "create_project", name=code, identifier=code,
        cycle_view=True, module_view=True, intake_view=True,
    )
    yield created["id"]
    call("delete_project", project_id=created["id"])


@pytest.fixture
def item(call, project):
    # 使用真实创建结果传递任务标识，不依赖固定 UUID。
    row = call("create_work_item", project_id=project, name="Regression task", priority="high")
    return {"project_id": project, "work_item_id": row["id"]}
