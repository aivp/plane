# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("db", "0124_github_agent_task_models")]

    # 旧消息默认不在待处理中，无需回填。
    operations = [
        migrations.AddField(model_name="notification", name="pending_at", field=models.DateTimeField(null=True)),
    ]
