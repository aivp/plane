# Plane Remote MCP 部署设计

## 已实现结论

本项目可以随现有 `docker-compose.custom.yml` 直接部署 Remote MCP，公网入口为：

```text
https://<APP_DOMAIN>/mcp
```

实现采用无 OAuth、无状态、调用方逐请求配置的模式。部署端没有以下环境变量，也不会固定某个 Plane 实例或 Workspace：

- `PLANE_API_KEY`
- `PLANE_WORKSPACE_SLUG`
- `PLANE_API_HOST_URL`

这些值属于 MCP 调用方。调用方优先通过 HTTP Header 传递，不支持自定义 Header 的平台可以使用 Query String。Plane Host 在与 MCP 同域时可以省略。网关验证后的调用方配置只对当前请求生效。

## 请求协议

| 调用方配置             | MCP HTTP Header          | Query 回退             | 用途                           |
| ---------------------- | ------------------------ | ---------------------- | ------------------------------ |
| `PLANE_API_KEY`        | `X-Plane-Api-Key`        | `PLANE_API_KEY`        | 当前调用方的 Plane API Key     |
| `PLANE_WORKSPACE_SLUG` | `X-Plane-Workspace-Slug` | `PLANE_WORKSPACE_SLUG` | 当前工具调用所使用的 Workspace |
| `PLANE_API_HOST_URL`   | `X-Plane-Api-Host-Url`   | `PLANE_API_HOST_URL`   | 可选；省略时使用 MCP 请求同域  |

同一 MCP 服务可以并发服务不同 Host、Workspace 和 API Key；配置不会写入数据库、Redis、Compose 环境变量或 MCP 服务日志负载。Query 参数名不区分大小写；Header 与 Query 冲突时拒绝请求。

## 调用流程

```mermaid
flowchart LR
  Client["MCP 调用方"] -->|"X-Plane-* Header 或 Query"| Proxy["Caddy /mcp"]
  Proxy --> MCP["无状态 MCP 网关"]
  MCP -->|"校验 Host 与 API Key"| PlaneA["调用方指定的 Plane API"]
  MCP -->|"按工具调用 SDK 或 HTTP 接口"| PlaneA
```

网关通过[工具白名单](../apps/mcp/src/plane_mcp_gateway/tool_profile.py)注册公开入口。当前[依赖锁文件](../apps/mcp/uv.lock)使用 [`plane-mcp-server` v0.3.6](https://github.com/makeplane/plane-mcp-server/tree/256e2f0f08c4fa0858061cc55754a3c9dba5a9c8) 和 `plane-sdk` 0.3.1。v0.2.11 用于核对旧工具的对外契约。

## 安全边界

- MCP 入口没有 OAuth 授权、回调或 token storage 路由。
- 网关通过调用方 Host 的 `/api/v1/users/me/` 校验凭据。同一进程合并相同站点、工作区及密钥的并发校验，成功结果可复用 15 秒。Plane 对业务 API 逐次鉴权。上游校验限流时，网关返回 HTTP 429 并传递 Plane 提供的 `Retry-After`。
- Host 必须是 HTTPS 根地址，不能包含 userinfo、路径、查询或 fragment。
- Host 的全部 DNS 结果必须是公网 IP；本机、私网、链路本地和保留地址均拒绝。
- API Key 不进入部署环境，也不记录 MCP 请求/响应 payload。
- MCP 容器关闭 access log，避免自身记录 Query API Key；外部 CDN、代理和 APM 仍可能记录 URL，因此 Header 始终是首选。
- `mcp` 容器不发布 8211 端口，只允许由现有 Caddy 转发 `/mcp`。

动态公网 Host 仍然意味着 MCP 服务拥有出站网络能力。生产网络层应继续限制容器访问云元数据地址和内部管理网段，作为 DNS rebinding 的纵深防御。

## 部署影响

现有部署只增加：

- `apps/mcp` Python 容器；
- `docker-compose.custom.yml` 中默认启动的 `mcp` service；
- Caddy 的 `/mcp` 和 `/mcp/*` 反向代理；
- 一个无需鉴权的 `/mcp/healthz` 存活检查。

不需要在 `.env.custom` 增加 Plane MCP 凭据或 OAuth 配置。完整构建、升级、验证和调用方示例见[自定义镜像 Docker Compose 升级手册](./custom-docker-compose-upgrade.md#remote-mcp)。

## 兼容范围

默认 Remote MCP 提供 **77 个工具**，包括 75 个旧版兼容入口、个人待办链接 `get_my_todos_link` 和工作区状态历史查询 `list_workspace_work_item_activities`。后者调用 `GET /api/v1/workspaces/{slug}/work-item-activities/`，用法见[活动查询示例](./custom-docker-compose-upgrade.md#工作区状态历史查询)。

| 领域                 | 工具数 |
| -------------------- | -----: |
| Work items           |     12 |
| Cycles               |     10 |
| Modules              |      8 |
| Projects             |      7 |
| Intake               |      5 |
| Labels               |      5 |
| States               |      5 |
| Attachments          |      5 |
| Comments             |      5 |
| Links                |      5 |
| Relations            |      3 |
| Activities           |      3 |
| User、Workspace、PQL |      3 |
| 个人待办链接         |      1 |
| 合计                 |     77 |

默认隐藏的领域包括 Release、Customer、Initiative、Milestone、Page、自定义属性、Work item type、自定义关系定义、Work log、Role、项目估算和 Feature 管理。

白名单同时约束 `tools/list` 和 `tools/call`。隐藏工具不会出现在 Agent 上下文中，也不能绕过列表按名称直接调用。上游将来新增工具时默认保持隐藏，必须经过兼容性和用途评审后才能加入。

## 工具契约审核

在隔离开发容器的 `apps/mcp` 目录执行以下命令。测试使用合成身份，通过本地 HTTP 测试客户端访问 `/mcp`，无需生产凭据。

```sh
uv run --frozen --extra dev pytest tests/test_tool_profile.py tests/test_caller_workflows.py
```

1. 检查注册顺序和重复项，再把 HTTP `tools/list` 的有序工具数组与[完整快照](../apps/mcp/tests/fixtures/tools-list.json)逐字段核对。前 75 项还须符合[旧版哈希](../apps/mcp/tests/fixtures/v0.2.11-tools.json)。
2. 根据失败路径评审差异。例如 `get_my_todos_link.description` 是工具说明，`list_workspace_work_item_activities.inputSchema.properties.per_page.default` 是调用默认值。说明勘误单独审核。名称、顺序、参数、必填项、类型或输出变化需核对调用方，破坏性变更须先确认迁移方案。
3. 只手动更新已批准的差异，保留历史基准。涉及旧版定义时需明确记录并测试获批的差异，禁止用当前服务输出整体覆盖基准。复跑测试并检查 `tools/call` 示例，包括项目和模块归档成功时的空内容 `{"content":[],"isError":false}`。

发现契约只能验证客户端看到的定义。工作区活动的输出声明允许任意对象，分页字段和限流提示由调用示例另行检查。真实 Plane API 路由、权限和数据正确性还需要集成验证。

## 隔离集成测试

在仓库根目录运行以下命令。本地和 CI 使用同一入口。需要 Bash、OpenSSL、Docker BuildKit 和支持 `!reset`、`!override` 的 Docker Compose。Docker 引擎须能只读挂载当前检出的源码。

```sh
apps/mcp/tests/run-integration.sh
```

脚本叠加 [MCP 测试配置](../docker-compose-mcp-test.yml)和现有 API 测试配置，无需创建 `apps/api/.env`。首次构建会下载 Python 依赖并从固定的上游 Go 模块版本编译 MinIO。构建缓存可以复用，每次运行的数据库和文件均从空环境开始。

1. Compose 为本次运行生成独立项目，等待 PostgreSQL、Valkey、RabbitMQ 和 MinIO 健康。运行网络仅限本项目，不发布端口。测试凭据、证书、私钥和桶均为临时数据。
2. 测试容器在两个虚拟环境中分别运行 Django 和 MCP。Django 执行迁移、初始化两名用户和两个工作区、创建测试桶。真实 HTTPS 请求 `/api/v1/users/me/` 成功后才开始测试，等待上限为 180 秒。
3. [集成用例](../apps/mcp/tests/integration/)通过 Starlette 测试客户端请求 `/mcp`。对 `plane.test:8443` 注入测试 DNS 校验结果，容器的 hosts 将连接指向本地 Django。保留证书校验、真实 API Key 鉴权和项目权限过滤。错误 Key 应返回 401。管理员可见 OPEN 和 PRIVATE，普通成员仅可见 OPEN，管理员切换工作区后仅可见 OTHER。
4. 如需消费后台任务，运行 `MCP_TEST_WORKER=1 apps/mcp/tests/run-integration.sh`。默认不启动 worker，两种模式均不运行定时调度器。测试环境提高了 API 调用额度，不能据此判断生产限流行为。

测试先比较 `tools/list` 和已评审的契约，再按实际收到 `tools/call` 响应的不同工具名计算覆盖。工具覆盖数和业务场景通过数分开统计。一个工具可能既有通过场景，也有已知失败。漏测、多测、跳过、筛掉用例或出现新错误都会使脚本返回非零。已知失败仅允许匹配用例中明确验证的异常，原因见对应的 `known` 标记。修复后若出现严格意外通过（XPASS），应核对业务结果，移除相应标记与旧异常分支，再跑全量测试。

活动用例使用合成数据核对北京时间窗口、重复完成、归档、重开、空描述与身份权限。两个窗口分别预期 50 + 36 条活动对应 80 个任务，50 + 50 + 11 条对应 105 个任务。附件用例仅为源文件地址放行隔离的 `test-minio:9000`，通过直连 S3 端点签名上传、确认、下载并比对字节，不覆盖生产反向代理或外部 DNS。

成功时脚本返回 0，失败时返回非零。正常结束、失败或接到 INT、TERM 时会清理本次项目的容器、网络、卷和项目镜像。若主机宕机或进程被强制终止，请先根据日志首行的随机项目名和 `docker compose ls -a` 核对归属，再只清理该项目。普通 MCP 单测会跳过需要隔离环境的用例，不能替代这条集成测试命令。

### OpenAPI 与实际调用核对

每次执行 `apps/mcp/tests/run-integration.sh` 都会从当前源码重新生成并校验 OpenAPI，无需下载或提交规范快照。仅隔离容器中的 Django 进程启用 `ENABLE_DRF_SPECTACULAR=1`。生成器沿用 [项目配置](../apps/api/plane/settings/openapi.py) 和 v1 路径过滤规则，规范来自视图装饰器和序列化器。

1. [测试服务](../apps/mcp/tests/integration/serve_api.py)在响应压缩前记录 Django 实际匹配的路径模板、方法、查询、JSON 请求体、状态码和响应。记录按串行的 `tools/call` 分组，排除网关自身的 Key 校验。规范与请求数据仅保留在容器内存盘，不输出正文、鉴权头或签名地址。
2. [契约检查](../apps/mcp/tests/contract/test_api_contract.py)按工具名和请求序号逐步比对，检查实际使用的参数、必填项、结构和字段类型。多次请求中任一步不匹配都要复查。无参数的 POST 可发送空对象。两个本地工具单列，未触达业务 API、仅收到 404 和成功匹配操作分别统计。匹配操作不能保证过滤、权限和写入正确，这些由业务用例验证。
3. 已复现的缺口包括工作区查询、计数、归档、关系、Intake 状态路径缺失，成员、周期、模块任务、外部编号和搜索条件被忽略，以及新项目首次提交 Intake 返回 500。仅当同一工具在同一业务用例中严格预期失败，且方法、路径、状态码与差异逐项吻合时，才列为待确认。新增差异和已登记差异消失均返回非零。
4. 审查时先根据日志中的工具、步骤和字段重现问题。若声明不准确，修订对应视图或序列化器。若实现有误，先补业务反例，再修复实现并核对实际结果。修复后同步删除已解决的待确认项及对应的预期失败标记，重新运行完整命令。不要为未生效的参数添加支持声明。

检查范围限于本次执行到的分支。未调用的 API、任意 JSON 字典的内部字段以及对象存储请求不在本次 OpenAPI 比对范围内。可以通过删除查询参数、改变嵌套响应类型等反例验证契约检测。过滤反例使用相同字段集对比有、无优先级条件时的实际结果。

开启后台任务后，链接的串行读写用例先等待首次元数据落库，再更新地址。并发编辑时，旧的抓取任务可能覆盖已更新的 URL。这个问题不改变响应类型，需在 API 测试容器中另跑 `pytest plane/tests/contract/api/test_issues.py -k link_metadata_preserves_concurrent_edit`。该用例固定交错顺序并回读数据库，目前为严格预期失败。
