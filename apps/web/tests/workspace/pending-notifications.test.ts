// Copyright (c) 2023-present Plane Software, Inc. and contributors
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, test, vi } from "vitest";
import { ENotificationQueryParamType, ENotificationTab } from "@plane/constants";
import type { CoreRootStore } from "../../core/store/root.store";
import { WorkspaceNotificationStore } from "../../core/store/notifications/workspace-notifications.store";
import type { TNotification } from "@plane/types";

vi.mock("@plane/utils", () => ({ convertToEpoch: Date.parse }));
const { setPending, fetchUnreadNotificationsCount } = vi.hoisted(() => ({
  setPending: vi.fn(),
  fetchUnreadNotificationsCount: vi.fn(),
}));
vi.mock("@/services/workspace-notification.service", () => ({
  default: { setPending, fetchUnreadNotificationsCount },
}));
vi.mock("@/store/notifications/notification", () => import("../../core/store/notifications/notification"));

describe("个人待处理通知", () => {
  test("普通消息和提及共用待处理列表，读完保留，完成后仍在全部中", () => {
    const store = new WorkspaceNotificationStore({ router: {} } as CoreRootStore);
    // 用真实的通知模型检查服务端字段能进入前端可观察状态。
    const pending = { created_at: "2026-01-01", workspace: "w", pending_at: "2026-01-01", read_at: "2026-01-02" };
    store.mutateNotifications([
      { ...pending, id: "comment" },
      { ...pending, id: "mention", is_mentioned_notification: true },
      { workspace: "w", id: "other" },
    ] as TNotification[]);
    store.setCurrentNotificationTab(ENotificationTab.PENDING);
    expect(store.generateNotificationQueryParams(ENotificationQueryParamType.INIT)).toMatchObject({ pending: true });
    expect(store.notificationIdsByWorkspaceId("w")).toEqual(["comment", "mention"]);
    store.notifications.mention.mutateNotification({ pending_at: null });
    expect(store.notificationIdsByWorkspaceId("w")).toEqual(["comment"]);
    store.setCurrentNotificationTab(ENotificationTab.ALL);
    expect(store.notificationIdsByWorkspaceId("w")).toContain("mention");
  });

  test("保存成功才更新标记，失败后仍可重试", async () => {
    const store = new WorkspaceNotificationStore({ router: { workspaceSlug: "team" } } as CoreRootStore);
    store.mutateNotifications([{ workspace: "w", id: "old" }] as TNotification[]);
    // 已加载的旧消息也要原地更新；重复提交不能重复计数。
    setPending.mockRejectedValueOnce(new Error("offline"));
    await expect(store.setNotificationPending("team", "old", true)).rejects.toThrow("offline");
    expect(store.notifications.old.pending_at).toBeNull();
    await store.setNotificationPending("team", "old", true);
    await store.setNotificationPending("team", "old", true);
    expect(store.unreadNotificationsCount.pending_notifications_count).toBe(1);
    await store.setNotificationPending("team", "old", false);
    expect(store.unreadNotificationsCount.pending_notifications_count).toBe(0);
    expect(store.notifications.old.pending_at).toBeNull();
  });

  test("两台设备标记同一条消息后，以服务端计数为准", async () => {
    const store = new WorkspaceNotificationStore({ router: { workspaceSlug: "team" } } as CoreRootStore);
    store.mutateNotifications([{ workspace: "w", id: "same" }] as TNotification[]);
    // 其他设备先标记，角标已刷新，但本页的消息卡片尚未刷新。
    store.unreadNotificationsCount.pending_notifications_count = 1;
    fetchUnreadNotificationsCount.mockResolvedValueOnce({ pending_notifications_count: 1 });
    await store.setNotificationPending("team", "same", true);
    expect(store.unreadNotificationsCount.pending_notifications_count).toBe(1);
  });
});
