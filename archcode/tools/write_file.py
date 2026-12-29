"""WriteFile 工具:写文件,自动创建父目录。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from archcode.tools.file_io import Document, FileTool, commit, normalize

from archcode.tools.base import ToolResult, unified_diff_snippet


class WriteFile(FileTool):
    name = "WriteFile"
    description = "Write content to a file, creating parent directories if needed. Read the entire current file before overwriting. Prefer EditFile for local edits."
    category = "write"

    class Params(BaseModel):
        file_path: str = Field(description="Path to the file to write")
        content: str = Field(description="Content to write to the file")

    params_model = Params

    def change(self, path, old, params):
        text = normalize(params.content)
        if old is not None:
            self.state.require(path, old.version, 0, len(old.text))
            if text == old.text:
                return ToolResult("Unchanged; no write needed.")
            data = old.encode(text.replace("\n", old.newline))
        else:
            data = text.encode()
        new = Document.decode(data)
        diff = unified_diff_snippet(old.text if old else "", new.text)
        new.stamp = commit(path, old, data)
        self.state.record(path, new.version, 0, len(new.text))
        return ToolResult(f"Successfully wrote to {params.file_path}\n\n{diff}")
