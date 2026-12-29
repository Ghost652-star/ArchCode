"""Collect Web activity without retaining raw tool payloads or changing the LLM history."""
import logging
import time
import uuid
from pathlib import Path

from archcode.agent import CompactStarted, CompactProgress, CompactFinished, ToolUseEvent, ToolResultEvent

log = logging.getLogger(__name__)


def relative_file(root, path):
    if not isinstance(path, str) or not path:
        return None
    try:
        root = Path(root).resolve()
        target = (root / path).resolve()
        if target != root and target.is_relative_to(root):
            return target.relative_to(root).as_posix()
    except (ValueError, OSError, RuntimeError):
        return None


class Observations:
    def __init__(self, rt):
        self.rt = rt
        self.tools = {}
        self.compact = None

    def notify(self, payload):
        channel = self.rt.events
        if channel and not channel.done:
            channel.publish(payload)

    def file(self, path, kind):
        relative = relative_file(self.rt.workspace.work_dir, path)
        if relative:
            self.rt.activity.record_file(dict(path=relative, kind=kind, time=int(time.time()*1000)))

    def compression(self, mode, count=0):
        """Invoked at the actual start of summary generation or after a budget pass."""
        try:
            row = dict(id=uuid.uuid4().hex, time=int(time.time()*1000), mode=mode)
            if mode == "layer1":
                row.update(status="completed", dropped=count)
            else:
                row.update(status="running", before_tokens=self.rt.conversation.current_tokens())
                self.compact = row
                self.started = time.monotonic()
            self.rt.activity.record_compression(row)
            self.notify({"type": "session_activity"})
        except Exception:
            log.warning("Could not record context activity", exc_info=True)

    def event(self, event):
        if isinstance(event, ToolUseEvent) and event.tool_name in ("ReadFile","EditFile","WriteFile"):
            self.tools[event.tool_id] = (event.arguments or {}).get("file_path")
        elif isinstance(event, ToolResultEvent):
            path = self.tools.pop(event.tool_id, None)
            if path and not event.is_error and not event.output.startswith("Unchanged;"):
                self.file(path, "read" if event.tool_name == "ReadFile" else "write")
        elif isinstance(event, CompactStarted) and not self.compact:
            self.compression(event.mode)
        elif isinstance(event, CompactProgress) and self.compact:
            self.compact["total_chars"] = event.total_chars
        elif isinstance(event, CompactFinished) and self.compact:
            self.compact.update(status="completed" if event.success else "failed",
                                summary_preview=event.summary_preview, error=event.error,
                                dropped=event.dropped, elapsed=time.monotonic()-self.started,
                                after_tokens=self.rt.conversation.current_tokens())
            if event.success:
                history = self.rt.conversation.history
                for i, message in enumerate(history):
                    if message.source == "summary":
                        state = message.task_snapshot
                        self.compact.update(retained=max(0, len(history)-i-2),
                                            requests=len(state.get("requests", [])),
                                            files=len(state.get("files", [])),
                                            failed_tools=len(state.get("failed", {})))
                        break
            self.rt.activity.record_compression(self.compact)
            self.compact = None

    def finish(self):
        self.tools.clear()
        if self.compact:
            self.compact.update(status="interrupted")
            self.rt.activity.record_compression(self.compact)
            self.compact = None

