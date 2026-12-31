"""ReadFile 工具:读文件,返回带行号的内容。"""

from __future__ import annotations

from copy import deepcopy

from pydantic import BaseModel, Field

from archcode.tools.file_io import FileTool
from archcode.tools.file_state import Seen

from archcode.tools.base import ToolResult, runtime_check


class ReadFile(FileTool):
    name = "ReadFile"
    description = "Read a file and return its contents with line numbers."
    category = "read"
    is_concurrency_safe = True

    class Params(BaseModel):
        file_path: str = Field(description="Absolute or relative file path, or an exact memory:// or attachment:// link")
        offset: int = Field(default=0, ge=0, description="Line offset to start reading from (0-based)")
        limit: int = Field(default=2000, ge=1, description="Maximum number of lines to read")

        column: int = Field(default=0, ge=0, description="Character offset for continuing a long line")

    params_model = Params

    def read(self, path, doc, params):
        text = doc.text
        lines = text.splitlines(keepends=True)
        index, column = params.offset, params.column
        if index > len(lines) or (index == len(lines) and (column or index)):
            raise ValueError(f"Offset past last line ({len(lines)} lines)")
        if column and column >= len(lines[index].rstrip("\n")):
            raise ValueError("Invalid column for this line")
        start = sum(map(len, lines[:index])) + column
        end = start
        budget = self.page_limit - 180
        if budget < 32:
            raise ValueError("Output budget too small for ReadFile pagination")
        rows = []
        while index < len(lines) and len(rows) < params.limit:
            if len(rows) % 256 == 0:
                runtime_check(self)
            line = lines[index][column:]
            label = f"{index + 1}\t"
            available = budget - len(label) - 1
            if len(line) > available and rows:
                break
            part = line[:available]
            rows.append(label + part.removesuffix("\n"))
            end += len(part)
            budget -= len(label) + len(part) + 1
            if len(part) < len(line):
                column += len(part)
                break
            column = 0
            index += 1
        seen = self.state.reads.get(path)
        seen = deepcopy(seen) if seen and seen.version == doc.version else Seen(doc.version)
        seen.add(start, end)
        span = f"{params.offset + 1}-{params.offset + len(rows)}" if rows else "0"
        status = f"[Lines {span} of {len(lines)}; full file read: {seen.covers(0, len(text))}]"
        if end < len(text):
            status += f" Continue ReadFile offset={index}, column={column}"
        if column or params.column:
            status += " (partial line)"
        output = "\n".join([*rows, status])
        if params.file_path.startswith(("memory://","attachment://")):
            return ToolResult(output)
        if getattr(self, "pending_id", None):
            self.state.pending[self.pending_id] = (output, path, doc.version, start, end)
        else:
            self.state.record(path, doc.version, start, end)
        return ToolResult(output)
