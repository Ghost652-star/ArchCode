"""Tool 基类、ToolResult、常量定义。

v0.2 不做 defer 机制,Tool 上没有 should_defer 字段。
"""

from __future__ import annotations

import time as _time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".tox", ".mypy_cache"}

MAX_OUTPUT_CHARS = 10000

ToolCategory = Literal["read", "write", "command"]


class ToolCancelled(Exception):
    """Raised by a tool when it observed a cooperative cancellation request."""


class ToolTimeout(Exception):
    """Raised by a tool when it exceeded its cooperative time budget."""


def runtime_check(tool) -> None:
    """Cooperative cancellation/timeout check for read and search loops."""
    abort = getattr(tool, "_abort", None)
    if abort is not None and abort.is_set():
        raise ToolCancelled("cancelled")
    deadline = getattr(tool, "_deadline", None)
    if deadline is not None and _time.monotonic() > deadline:
        raise ToolTimeout("timeout")


@dataclass
class ToolResult:
    """工具执行结果。所有工具的 execute() 必须返回这个类型。

    不抛异常:失败也返回 is_error=True 的 result,LLM 下一轮能看到。
    """

    output: str
    is_error: bool = False
    # M6: structured execution status (success/failed/cancelled/timed_out/
    # outcome_unknown); empty = legacy callers, treat as failed/success by is_error.
    status: str = ""
    # M6 AC-25: advisory repetition-guard metadata attached to a finished call.
    guard: dict | None = None


class Tool(ABC):
    """工具抽象基类。

    子类必须:
    1. 设置 name / description / params_model 三个类属性
    2. 重写 async execute(self, params) 方法

    可选类属性:
    - category:工具分类,默认 "read"(安全默认值)
    - is_concurrency_safe:能否并发执行,默认 False
    - is_system_tool:是否系统级基础设施,默认 False(v0.2 不消费,留给 v0.3+)
    - should_defer:是否延迟加载,默认 False(MCP 工具设为 True)
    - recovery_kind / recovery_key_arg:recovery 附件分类标记(18.7),
      "file" → record_file_read(args[key])、"skill" → record_skill_invocation(args[key]);
      None → 不参与 recovery 登记
    """

    name: str
    description: str
    params_model: type[BaseModel]
    category: ToolCategory = "read"
    is_concurrency_safe: bool = False
    is_system_tool: bool = False  # v0.2 保留,框架暂不消费
    should_defer: bool = False  # MCP 工具延迟加载标记
    recovery_kind: str | None = None  # "file" | "skill" | None——recovery 附件分类标记
    recovery_key_arg: str | None = None  # 从 arguments 里取哪个字段作为 recovery 记录键

    @property
    def is_read_only(self) -> bool:
        """便捷属性:category == "read" 时为 True。"""
        return self.category == "read"

    def get_schema(self) -> dict[str, Any]:
        """生成 Anthropic 风格的工具 schema。

        返回:{name, description, input_schema}
        - input_schema 来自 Pydantic 的 model_json_schema(),去掉 title
        - OpenAI 协议再在外面包一层 {type: function, ...}
        """
        schema = self.params_model.model_json_schema()
        schema.pop("title", None)
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": schema,
        }

    @abstractmethod
    async def execute(self, params: BaseModel) -> ToolResult:
        """执行工具的入口。子类必须实现。"""
        ...


def unified_diff_snippet(old_text: str, new_text: str, *, max_lines: int = 80) -> str:
    """生成统一 diff 文本(文件修改类工具的 output 附加段,LLM 与 Web UI 共用)。

    超过 max_lines 行截断并注明剩余行数;无差异时返回空串。
    """
    import difflib

    diff = list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile="before",
            tofile="after",
        )
    )
    if not diff:
        return ""
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f"... (diff truncated, {len(diff) - max_lines} more lines)\n"]
    # difflib 保留原始行尾。无末尾换行时仍需分隔相邻的删除行和新增行。
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        for line in diff
    )