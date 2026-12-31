"""Session-local, bounded observation log, separate from the model conversation."""
from __future__ import annotations

import json
import logging
import re
import tempfile
import time
from pathlib import Path
from copy import deepcopy

from archcode.logctx import get_task_id, safe_preview as _preview

log = logging.getLogger(__name__)
_LIMIT = 5 * 1024 * 1024
_TASK_TTL_MS = 15 * 24 * 60 * 60 * 1000
_ACTIVE = {"running", "queued", "retrying", "rate_limited", "waiting", "pending"}


def _now():
    return int(time.time() * 1000)


class ActivityStore:
    """One per session. No command arguments or tool results in this log."""

    def __init__(self, directory: Path, session_id: str):
        if not re.fullmatch(r"[\w.-]+", session_id):
            raise ValueError("invalid session id")
        self.path = directory / f"{session_id}.activity.jsonl"
        self._tasks = {}
        self._files = {}
        self._compressions = {}
        self._manager = None
        self._live = {}
        self._seq = 0
        self._closed = False
        self.on_change = None
        if self.path.is_symlink():
            log.warning("ignoring unsafe activity path")
            return
        if self.path.is_file():
            try:
                with self.path.open(encoding="utf-8", errors="replace") as source:
                    for line in source:
                        try:
                            entry = json.loads(line)
                            if entry["seq"] > self._seq:
                                self._apply(entry["kind"], entry["data"])
                                self._seq = entry["seq"]
                        except (ValueError, TypeError, KeyError, AttributeError):
                            continue  # tolerate incomplete writes
            except OSError:
                log.warning("activity log unavailable")
        for row in [*self._tasks.values(), *self._compressions.values()]:
            if row.get("status") in {"running", "queued", "retrying", "rate_limited"}:
                row.update(status="interrupted")
                if row.get("context"):
                    row["context"].pop("running", None)
                for step in row.get("steps", []):
                    if step["status"] == "running":
                        step["status"] = "interrupted"
        # 载入会话时顺手剔除超过 15 天的已结束子任务，并重写活动文件。
        if self._prune_tasks():
            self._compact()

    def bind(self, manager):
        self._manager = manager
        manager.activity = self

    def close(self):
        self._closed = True
        self.on_change = None
        if self._manager and self._manager.activity is self:
            self._manager.activity = None
        self._manager = None
        self._live.clear()

    def _apply(self, kind, data):
        if kind == "file":
            key = (data["kind"], data["path"])
            self._files.pop(key, None)
            self._files[key] = data
            if len(self._files) > 2000:
                del self._files[next(iter(self._files))]
        elif kind == "compression":
            self._compressions[data["id"]] = data
            if len(self._compressions) > 300:
                del self._compressions[next(iter(self._compressions))]
        elif kind == "task":
            row = self._tasks.setdefault(data["id"], {"steps": []})
            row.update(data)
            if len(self._tasks) > 200:
                for key, old in self._tasks.items():
                    if old["status"] != "running":
                        del self._tasks[key]
                        break
        elif kind == "step":
            row = self._tasks.get(data["id"])
            if row is None:
                return
            step = data["step"]
            if step["status"] == "running":
                row["steps"].append(step)
                row["activity"] = step["label"]
                row["tool_calls"] += 1
                if len(row["steps"]) > 300:
                    row["steps"].pop(0)
                    row["truncated"] = True
            else:
                for old in reversed(row["steps"]):
                    if old["id"] == step["id"]:
                        old.update(step)
                        break

    def _line(self, kind, data):
        self._seq += 1
        return json.dumps({"seq": self._seq, "kind": kind, "data": data},
                          ensure_ascii=False, separators=(",", ":")) + "\n"

    def _compact(self):
        # Pack newest task details first and shed older steps before summaries.
        entries = [("task", row) for row in self._tasks.values()]
        entries += [("compression", row) for row in self._compressions.values()]
        entries += [("file", row) for row in self._files.values()]
        budget = _LIMIT * 3 // 4
        for kind, row in entries:
            if kind == "task":
                budget -= len(json.dumps({**row, "steps": []}).encode())
            else:
                budget -= len(json.dumps(row).encode())
        for task in reversed(self._tasks.values()):
            steps = task["steps"]
            size = len(json.dumps(steps).encode())
            if size > budget:
                if steps:
                    task["truncated"] = True
                    steps.clear()
            else:
                budget -= size
        f = tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, encoding="utf-8",
                                        delete=False, suffix=".tmp")
        try:
            with f:
                for kind, row in entries:
                    f.write(self._line(kind, row))
            Path(f.name).replace(self.path)
        finally:
            Path(f.name).unlink(missing_ok=True)

    def _record(self, kind, data):
        if self._closed:
            return
        self._apply(kind, data)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_symlink():
                return
            with self.path.open("a", encoding="utf-8") as file:
                file.write(self._line(kind, data))
            if self.path.stat().st_size > _LIMIT:
                self._compact()
        except (OSError, UnicodeError):
            log.warning("cannot write activity log")
        if self.on_change and kind in ("task", "step") and data["id"] in self._tasks:
            try:
                self.on_change({"type": "task_activity", "task": self._summary(data["id"])})
            except Exception:
                log.exception("activity listener failed")

    def tool_file(self, name, path, work_dir):
        if not path or not work_dir:
            return
        try:
            relative = (Path(work_dir) / path).resolve().relative_to(self.path.parents[2].resolve())
        except (OSError, TypeError, ValueError, RuntimeError, IndexError):
            return
        self.record_file({"path": relative.as_posix(), "time": _now(),
                          "kind": "read" if name == "ReadFile" else "write"})

    def record_file(self, data):
        key = (data["kind"], data["path"])
        count = self._files.get(key, {}).get("count", 0)
        self._record("file", {**data, "count": count + 1})

    def record_compression(self, data):
        data = {**self._compressions.get(data["id"], {}), **data}
        for key in ("summary_preview", "error"):
            if data.get(key):
                data[key] = _preview(data[key], 1000)
        self._record("compression", data)

    def start(self, bg, role, model=""):
        bg.activity = self
        self._live[bg.id] = bg
        self._record("task", dict(id=bg.id, name=_preview(bg.name, 120), role=_preview(role, 120),
                                  task=_preview(bg.task, 500), parent_id=get_task_id(),
                                  turn_id=getattr(bg, "turn_id", "") or "",
                                  retry_of=getattr(bg, "retry_of", "") or "",
                                  attempt=int(getattr(bg, "attempt", 1) or 1),
                                  model=_preview(model, 160),
                                  status="running", started_at=_now(), elapsed=0,
                                  activity="", result_preview="", input_tokens=0,
                                  output_tokens=0, tool_calls=0))

    def step(self, task_id, **step):
        self._record("step", {"id": task_id, "step": step})

    def task_context(self, task_id, context):
        self._record("task", {"id": task_id, "context": deepcopy(context)})

    def finish(self, bg):
        self._live.pop(bg.id, None)
        if self._closed or bg.id not in self._tasks:
            return
        row = self._tasks[bg.id]
        for step in row["steps"]:
            if step["status"] == "running":
                self.step(bg.id, id=step["id"], status="cancelled" if bg.status == "cancelled" else "interrupted")
        context = deepcopy(bg.progress.context)
        if context:
            context.pop("running", None)
        self._record("task", dict(id=bg.id, status=bg.status, ended_at=_now(),
                                  context=context,
                                  elapsed=(bg.end_time or time.monotonic()) - bg.start_time,
                                  result_preview=_preview(bg.result, 2000), activity="",
                                  worktree=_preview(getattr(bg, "worktree", ""), 500),
                                  turn_id=getattr(bg, "turn_id", "") or "",
                                  retry_of=getattr(bg, "retry_of", "") or "",
                                  attempt=int(getattr(bg, "attempt", 1) or 1),
                                  retries=getattr(bg, "retries", 0), waited=round(getattr(bg, "waited", 0), 2),
                                  cache_read=getattr(bg.progress, "cache_read", 0),
                                  cache_creation=getattr(bg.progress, "cache_creation", 0),
                                  input_tokens=bg.progress.input_tokens,
                                  output_tokens=bg.progress.output_tokens,
                                  tool_calls=bg.progress.tool_call_count))
        if self._prune_tasks():
            self._compact()
            self._notify_activity()

    def _prune_tasks(self, *, include_finished: bool = False, now: int | None = None) -> int:
        """Remove finished task records past the 15-day retention window (or all finished ones)."""
        now = _now() if now is None else now
        removed = 0
        for key, row in list(self._tasks.items()):
            if key in self._live or row.get("status") in _ACTIVE:
                continue
            if include_finished:
                expired = True
            else:
                stamp = row.get("ended_at") or row.get("started_at") or 0
                expired = bool(stamp) and now - stamp > _TASK_TTL_MS
            if expired:
                del self._tasks[key]
                removed += 1
        return removed

    def _notify_activity(self):
        if self._closed or not self.on_change:
            return
        try:
            self.on_change({"type": "session_activity"})
        except Exception:
            log.exception("activity listener failed")

    def clear_tasks(self) -> int:
        """Remove finished task records from memory and rewrite the session activity file."""
        removed = self._prune_tasks(include_finished=True)
        if removed:
            if not self._closed:
                self._compact()
            self._notify_activity()
        return removed

    def _summary(self, task_id):
        result = {k: v for k, v in self._tasks[task_id].items() if k != "steps"}
        bg = self._live.get(task_id)
        result["cancellable"] = bool(bg and bg.cancel)
        if bg:
            if bg.progress.context:
                result["context"] = deepcopy(bg.progress.context)
            result["phase"] = "cancelling" if getattr(bg, "stopping", False) else getattr(bg, "phase", "generating")
            result["retries"] = getattr(bg, "retries", 0)
            if result["phase"] == "cancelling":
                result["activity"] = "正在取消"
            elif result["phase"] == "tool_running":
                result["activity"] = bg.progress.current_tool
            elif getattr(bg, "wait_reason", ""):
                remaining = max(0, int(bg.wait_until - time.monotonic() + .99))
                result["activity"] = bg.wait_reason + (f" · {remaining}s" if remaining else "")
            result.update(elapsed=time.monotonic() - bg.start_time,
                          input_tokens=bg.progress.input_tokens, output_tokens=bg.progress.output_tokens)
        return result

    def tasks(self):
        return [self._summary(key) for key in reversed(self._tasks)]

    def detail(self, task_id):
        if task_id in self._tasks:
            return {**self._summary(task_id), "steps": [dict(s) for s in self._tasks[task_id]["steps"]]}

    def cancel(self, task_id):
        if task_id not in self._live or not self._manager:
            return False
        return self._manager.cancel(task_id)

    def snapshot(self):
        return dict(tasks=self.tasks(), files=list(self._files.values()),
                    compressions=list(reversed(self._compressions.values())))

