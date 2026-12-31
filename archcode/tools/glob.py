"""Glob 工具:文件名 glob 匹配。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel, Field

from archcode.permissions.sandbox import PathSandbox
from archcode.tools.base import SKIP_DIRS, Tool, ToolResult, ToolCancelled, ToolTimeout, runtime_check


class Glob(Tool):
    name = "Glob"
    description = "Find files matching a glob pattern, returning relative paths."
    category = "read"
    is_concurrency_safe = True

    class Params(BaseModel):
        pattern: str = Field(description="Glob pattern to match (e.g. '**/*.py')")
        path: str = Field(default=".", description="Base directory to search from")

    params_model = Params

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir
        self.sandbox = PathSandbox(str(work_dir))

    async def execute(self, params: Params) -> ToolResult:
        try:
            base = self.sandbox.target(params.path)
            pattern = params.pattern
            if Path(pattern).anchor or ".." in Path(pattern).parts:
                raise ValueError("Use a relative search pattern within the selected directory")
        except (OSError, ValueError, RuntimeError) as exc:
            return ToolResult(f"Error: {exc}", is_error=True)
        if not base.exists():
            return ToolResult(output=f"Error: path not found: {params.path}", is_error=True)
        try:
            found: list[str] = []
            for index, p in enumerate(base.glob(params.pattern)):
                if index % 64 == 0:
                    runtime_check(self)
                    await asyncio.sleep(0)
                if self.sandbox.check(str(p))[0] and p.is_file() and not any(part in SKIP_DIRS for part in p.parts):
                    found.append(p.relative_to(base).as_posix())
            matches = sorted(found)
        except (ToolCancelled, ToolTimeout):
            raise
        except Exception as e:
            return ToolResult(output=f"Error: {e}", is_error=True)
        if not matches:
            return ToolResult(output="No files matched the pattern.")
        return ToolResult(output="\n".join(matches))