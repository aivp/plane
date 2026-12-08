/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useState } from "react";
import { CircleCheck, ClockArrowUp } from "lucide-react";
import { useTranslation } from "@plane/i18n";
import { TOAST_TYPE, setToast } from "@plane/propel/toast";
import { useWorkspaceNotifications } from "@/hooks/store/notifications";
import { NotificationItemOptionButton } from "./button";

type TNotificationItemPendingOption = {
  workspaceSlug: string;
  notificationId: string;
  isPending: boolean;
};

export function NotificationItemPendingOption({
  workspaceSlug,
  notificationId,
  isPending,
}: TNotificationItemPendingOption) {
  const { t } = useTranslation();
  const { setNotificationPending } = useWorkspaceNotifications();
  const [saving, setSaving] = useState(false);

  // 保存期间禁用按钮，失败后提示用户并允许重试。
  const handleClick = async () => {
    if (saving) return;
    setSaving(true);
    try {
      await setNotificationPending(workspaceSlug, notificationId, !isPending);
    } catch {
      setToast({ type: TOAST_TYPE.ERROR, title: t("notification.toasts.pending_failed") });
    } finally {
      setSaving(false);
    }
  };

  return (
    <NotificationItemOptionButton
      tooltipContent={t(isPending ? "notification.options.mark_handled" : "notification.options.mark_pending")}
      buttonClassName="size-7 focus-visible:ring-2 focus-visible:ring-accent-strong"
      disabled={saving}
      callBack={handleClick}
    >
      {isPending ? (
        <CircleCheck className="size-4 text-accent-primary" />
      ) : (
        <ClockArrowUp className="size-4 text-secondary" />
      )}
    </NotificationItemOptionButton>
  );
}
