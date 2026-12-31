#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../../.."

# 每次运行独立生成凭据和项目名，覆盖宿主机同名变量，不读取任何项目 .env。
project="plane-mcp-$(openssl rand -hex 6)"
export POSTGRES_USER=plane POSTGRES_DB=mcp_tests RABBITMQ_USER=plane RABBITMQ_VHOST=plane
export AWS_ACCESS_KEY_ID=mcp-tests AWS_S3_BUCKET_NAME="$project"
POSTGRES_PASSWORD=$(openssl rand -hex 16)
RABBITMQ_PASSWORD=$(openssl rand -hex 16)
AWS_SECRET_ACCESS_KEY=$(openssl rand -hex 16)
export POSTGRES_PASSWORD RABBITMQ_PASSWORD AWS_SECRET_ACCESS_KEY
compose=(docker compose --env-file /dev/null -p "$project" -f docker-compose-test.yml -f docker-compose-mcp-test.yml)

# 只回收本次创建的容器、卷、网络及项目镜像。构建缓存可供下次复用。
cleanup() {
  # CI 可能只向脚本发送 TERM。先让 Compose 停止创建资源，再回收整个项目。
  if [[ -n ${runner:-} ]] && kill -TERM "$runner" 2>/dev/null; then
    wait "$runner" || true
  fi
  "${compose[@]}" down --volumes --rmi local --timeout 5
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "隔离测试项目 $project"
"${compose[@]}" up --build --attach api-tests --exit-code-from api-tests &
runner=$!
wait "$runner"
