"""EditFile 工具:用 old_string → new_string 精确替换(要求 old_string 唯一)。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from archcode.tools.file_io import Document, FileTool, commit, normalize

from archcode.tools.base import ToolResult, unified_diff_snippet


class EditFile(FileTool):
    name = "EditFile"
    description = "Read the target lines first, then replace an exact string. The old_string must appear exactly once in the file."
    category = "write"

    class Params(BaseModel):
        file_path: str = Field(description="Path to the file to edit")
        old_string: str = Field(min_length=1, description="The exact string to find and replace (must be unique in file)")
        new_string: str = Field(description="The replacement string")

    params_model = Params

    def change(self, path, old, params):
        target = normalize(params.old_string)
        replacement = normalize(params.new_string)
        text = old.text
        start = text.find(target)
        if start < 0:
            raise ValueError("old_string not found in file. ReadFile again with surrounding lines.")
        pos = text.find(target, start + 1)
        if pos >= 0:
            count = 1
            candidates = [start]
            while pos >= 0:
                count += 1
                if len(candidates) < 5:
                    candidates.append(pos)
                pos = text.find(target, pos + 1)
            lines = [str(text.count("\n", 0, i) + 1) for i in candidates]
            excerpts = [text[max(0, i-24):i+40] for i in candidates]
            raise ValueError(f"old_string found {count} times at lines {', '.join(lines)} "
                             f"(up to 5 shown): {excerpts!r}. ReadFile and include more surrounding context.")
        end = start + len(target)
        seen = self.state.require(path, old.version, start, end)
        if target == replacement:
            return ToolResult("Unchanged; no write needed.")
        new = Document.decode(old.replace(start, end, replacement))
        diff = unified_diff_snippet(text, new.text)
        line = text.count("\n", 0, start) + 1
        new.stamp = commit(path, old, new.raw)
        if seen.covers(0, len(text)):
            self.state.record(path, new.version, 0, len(new.text))
        else:
            self.state.record(path, new.version, start, start + len(replacement))
        return ToolResult(f"Successfully edited {params.file_path} at line {line}\n\n{diff}")
