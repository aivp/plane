"""只有命中已核实的异常形态时才允许预期失败。"""

import pytest


class ToolError(AssertionError):
    """工具明确返回 isError，与网络或协议异常分开处理。"""


class KnownIssue(AssertionError):
    """普通断言、网络错误和非预期异常仍须使回归失败。"""


def known(tool, reason):
    # 复现条件消失后 XPASS 也阻断测试，复核通过才能移除标记。
    return pytest.mark.xfail(reason=f"{tool} {reason}", raises=KnownIssue, strict=True)
