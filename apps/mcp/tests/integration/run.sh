#!/bin/sh
# 即使业务断言失败也保留契约诊断，两个阶段都成功才允许通过。
set -eu
run_tests() {
    /mcp/.venv/bin/python -m pytest --tb=short -p no:cacheprovider "$@"
}
status=0
run_tests tests/integration || status=$?
run_tests -s tests/contract || status=$?
exit "$status"
