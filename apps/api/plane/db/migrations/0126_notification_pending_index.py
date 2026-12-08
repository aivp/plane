# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("db", "0125_notification_pending")]

    # 沿用通知表的并发建索引方式，构建期间仍可写入新消息。
    operations = [
        AddIndexConcurrently(
            model_name="notification",
            index=models.Index(
                fields=["receiver", "workspace", "-created_at"],
                condition=models.Q(pending_at__isnull=False),
                name="notif_pending_idx",
            ),
        ),
    ]
