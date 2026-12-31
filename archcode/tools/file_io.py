"""Text file operations shared by the three built-in file tools."""
from __future__ import annotations

import codecs
import hashlib
import logging
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from archcode.permissions.sandbox import PathSandbox
from archcode.tools.base import Tool, ToolResult
from archcode.tools.file_state import FileState, writing


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass
class Document:
    raw: bytes
    original: str
    text: str
    digest: bytes
    newline: str
    stamp: tuple[int, int] | None = None

    @property
    def version(self):
        return self.digest, self.stamp

    @classmethod
    def load(cls, path: Path):
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            data = stream.read()
            after = os.fstat(stream.fileno())
        if before.st_mtime_ns != after.st_mtime_ns or len(data) != after.st_size:
            raise ValueError("File changed during read; repeat ReadFile")
        doc = cls.decode(data)
        doc.stamp = (after.st_mtime_ns, after.st_size)
        return doc

    @classmethod
    def decode(cls, data):
        text = data.decode("utf-8-sig")
        if "\0" in text:
            raise ValueError("Binary file; text operations refused")
        crlf = text.count("\r\n")
        counts = {"\r\n": crlf, "\n": text.count("\n") - crlf, "\r": text.count("\r") - crlf}
        newline = max(counts, key=counts.get) if any(counts.values()) else "\n"
        return cls(data, text, normalize(text), hashlib.sha256(data).digest(), newline)

    def encode(self, text):
        return (codecs.BOM_UTF8 if self.raw.startswith(codecs.BOM_UTF8) else b"") + text.encode()

    def replace(self, start, end, replacement):
        # Every CRLF preceding a normalized offset contributes one extra byte/character.
        left, right = start, end
        for i, match in enumerate(re.finditer("\r\n", self.original)):
            pos = match.start() - i
            if pos >= end:
                break
            if pos < start:
                left += 1
            right += 1
        region = self.original[left:right]
        terminator = re.search(r"\r\n|\r|\n", region)
        newline = terminator.group() if terminator else self.newline
        return self.encode(self.original[:left] + replacement.replace("\n", newline) + self.original[right:])


def commit(path: Path, old: Document | None, data: bytes):
    from archcode.turns import current, record
    turn = current.get()
    uid = None
    if turn:
        try:
            uid = turn.prepare(path, old.raw if old else None, data)
        except (ValueError, OSError) as exc:
            message = str(exc)
            reason = "quota" if "quota" in message else (
                "limit" if "limit" in message else "unsupported"
            )
            record("unprotected", path=turn.label(path), reason=reason)
    stamp = commit_raw(path, old, data)
    if uid:
        record("written", uid=uid)
    if turn is not None:
        try:
            from archcode.verification import bump_sequence, tree_for_path
            root = getattr(turn, "root", None)
            if root is not None:
                bump_sequence(root, tree_for_path(path, root))
        except Exception:
            pass
    return stamp


def commit_raw(path: Path, old: Document | None, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".archcode-", delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        recorded = tmp.stat()
        if path.resolve() != path:
            raise ValueError("Target path changed; check the path again")
        if old is None:
            # Atomic publish without overwriting a concurrently created target.
            if os.name == "nt":
                os.rename(tmp, path)  # Windows refuses an existing target.
            else:
                os.link(tmp, path)
        else:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Refusing to replace a non-regular or multiply linked file")
            if not info.st_mode & 0o222:
                raise ValueError("File is read-only")
            os.chmod(tmp, stat.S_IMODE(info.st_mode))
            if (info.st_mtime_ns, info.st_size) != old.stamp or path.read_bytes() != old.raw:
                raise ValueError("File changed during edit. ReadFile again.")
            os.replace(tmp, path)
        return recorded.st_mtime_ns, recorded.st_size
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).warning("Failed to remove temporary edit file")


class FileTool(Tool):
    recovery_kind = "file"
    recovery_key_arg = "file_path"
    page_limit = 10000

    def __init__(self, work_dir: Path, state=None, sandbox=None):
        self._work_dir = Path(work_dir)
        self.state = state or FileState()
        self.sandbox = sandbox or PathSandbox(str(work_dir))

    async def execute(self, params):
        from archcode.tools.base import runtime_check
        try:
            path = self.sandbox.target(params.file_path, read_result=self.category == "read")
            if path.exists() and not path.is_file():
                raise ValueError("Not a regular file")
            if self.category == "read":
                runtime_check(self)
                doc = Document.load(path)
                runtime_check(self)
                return self.read(path, doc, params)
            # 写入准备阶段可取消/超时；进入原子提交临界区后不再中断
            runtime_check(self)
            with writing(path):
                if self.sandbox.target(params.file_path) != path:
                    raise ValueError("Target path changed; check the path again")
                try:
                    old = Document.load(path)
                except FileNotFoundError:
                    if self.name != "WriteFile" or path in self.state.reads:
                        raise ValueError("File not found or deleted after read; check the target again")
                    old = None
                # 临界区前最后一次协作检查：之后 change() 完成原子提交
                runtime_check(self)
                return self.change(path, old, params)
        except (OSError, ValueError, RuntimeError) as exc:
            return ToolResult(f"Error: {exc}", is_error=True)
