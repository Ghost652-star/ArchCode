"""Per-agent read evidence, independent of process-wide short write locks."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from weakref import WeakValueDictionary


_locks = WeakValueDictionary()
_guard = Lock()


@contextmanager
def writing(path: Path):
    # No await, prompt or network I/O while holding this lock.
    with _guard:
        lock = _locks.setdefault(path, Lock())
    with lock:
        yield


@dataclass
class Seen:
    version: tuple[bytes, tuple[int, int] | None]
    spans: list[tuple[int, int]] = field(default_factory=list)

    def add(self, start: int, end: int) -> None:
        merged = []
        for left, right in sorted([*self.spans, (start, end)]):
            if merged and left <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
            else:
                merged.append((left, right))
        self.spans = merged

    def covers(self, start: int, end: int) -> bool:
        return any(a <= start and end <= b for a, b in self.spans)


class FileState:
    def __init__(self):
        self.reads: dict[Path, Seen] = {}
        self.scope = None
        self.pending = {}

    def accept_pages(self, conversation):
        """Only give credit for pages actually included in the next model request."""
        self.bind(conversation)
        if not self.pending:
            return
        for msg in reversed(conversation.history):
            for result in msg.tool_results:
                page = self.pending.pop(result.tool_use_id, None)
                if page and not result.is_error and result.content == page[0]:
                    self.record(*page[1:])
            if not self.pending:
                break
        self.pending.clear()

    def bind(self, conversation):
        scope = (id(conversation), getattr(conversation, "file_epoch", None))
        if scope != self.scope:
            self.reads.clear()
            self.pending.clear()
            self.scope = scope

    def record(self, path, version, start, end):
        seen = self.reads.get(path)
        if not seen or seen.version != version:
            seen = self.reads[path] = Seen(version)
        seen.add(start, end)
        return seen

    def require(self, path, version, start, end):
        seen = self.reads.get(path)
        if seen and seen.version != version:
            raise ValueError("File changed since last read. ReadFile again before editing.")
        if not seen or not seen.covers(start, end):
            raise ValueError("Use ReadFile first. WriteFile needs the entire file; EditFile needs the target range.")
        return seen
