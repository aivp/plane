# API 与 MCP 锁定的 HTTP 库版本不同，在同一隔离容器使用两个独立环境。
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
RUN apt-get update -qq && apt-get install -y --no-install-recommends gcc libc6-dev libpq-dev openssl \
    && rm -rf /var/lib/apt/lists/*
COPY apps/api/requirements/base.txt apps/api/requirements/test.txt /requirements/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /api-env && uv pip install --python /api-env/bin/python -r /requirements/test.txt

# 只构建依赖层，测试时只读挂载当前工作区的源码。
WORKDIR /mcp
COPY apps/mcp/pyproject.toml apps/mcp/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --extra dev --no-install-project
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/mcp/src MCP_INTEGRATION=1
USER 1000
ENTRYPOINT ["sh", "tests/integration/run.sh"]
