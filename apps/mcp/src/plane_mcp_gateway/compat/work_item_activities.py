"""单任务活动兼容旧数组格式，工作区历史查询保留分页信息。"""

from typing import Any

import requests
from plane.models.work_items import PaginatedWorkItemActivityResponse, WorkItemActivity
from plane_mcp.tools import workitem_activity

from plane_mcp_gateway.client import (
    get_caller_plane_client_context as get_plane_client_context,
)
from plane_mcp_gateway.compat.resources import resource_handler

workitem_activity_action = resource_handler(workitem_activity)


def list_work_item_activities(
    project_id: str,
    work_item_id: str,
    params: dict[str, Any] | None = None,
) -> list[WorkItemActivity]:
    """
    List activities for a work item.

    Args:
        project_id: UUID of the project
        work_item_id: UUID of the work item
        params: Optional query parameters as a dictionary

    Returns:
        List of WorkItemActivity objects
    """
    # 调用方按旧约定直接读取活动数组。
    client, workspace_slug = get_plane_client_context()
    response: PaginatedWorkItemActivityResponse = client.work_items.activities.list(
        workspace_slug=workspace_slug,
        project_id=project_id,
        work_item_id=work_item_id,
        params=params,
    )
    return response.results


def retrieve_work_item_activity(
    project_id: str,
    work_item_id: str,
    activity_id: str,
) -> WorkItemActivity:
    """
    Retrieve a specific activity for a work item.

    Args:
        project_id: UUID of the project
        work_item_id: UUID of the work item
        activity_id: UUID of the activity

    Returns:
        WorkItemActivity object
    """
    # 将旧标识参数绑定到指定资源的读取操作。
    return workitem_activity_action(
        "retrieve",
        project_id=project_id,
        workitem_id=work_item_id,
        activity_id=activity_id,
    )


def list_workspace_work_item_activities(
    start_time: str,
    end_time: str,
    field: str = "state",
    actor_id: str | None = None,
    project_id: str | None = None,
    old_value: str | None = None,
    new_value: str | None = None,
    cursor: str | None = None,
    per_page: int = 100,
    requester_union_id: str | None = None,
) -> dict[str, Any]:
    """按操作人和时间查可见项目的状态变更，包含已重开及已归档任务。
    使用带时区的 ISO 时间，含起点不含终点。默认本人，可按状态原名精确过滤。
    保持条件不变并跟随 next_cursor 到末页。遇到 retry_after 时等待指定秒数重试本页。
    """
    # SDK 尚无工作区活动接口，沿用本次请求的站点、工作区和 Key。
    client, slug = get_plane_client_context()
    config = client.config
    params = {
        "start_time": start_time,
        "end_time": end_time,
        "field": field,
        "actor_id": actor_id,
        "project_id": project_id,
        "old_value": old_value,
        "new_value": new_value,
        "cursor": cursor,
        "per_page": per_page,
    }
    headers = {"X-Api-Key": config.api_key}
    if requester_union_id is not None:
        headers["X-Plane-Requester-Union-Id"] = requester_union_id
        params["feishu"] = "true"

    # 禁止跨站跳转携带身份头，限流交给调用方异步等待，避免长时间占用请求。
    response = requests.get(
        f"{config.base_path}/workspaces/{slug}/work-item-activities/",
        headers=headers,
        params=params,
        timeout=config.timeout,
        allow_redirects=False,
    )
    if response.status_code == 429:
        delay = response.headers.get("Retry-After", "")
        return {"retry_after": int(delay) if delay.isdecimal() else 60}
    if response.status_code != 200:
        raise ValueError(f"Plane activity query failed (HTTP {response.status_code})")
    return response.json()
