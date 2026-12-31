"""M6 AC-25: repetition / no-progress guard (advisory only).

Observes finished tool calls of one Agent and reminds the model when the same
call with the same parameters keeps producing the same result. It never blocks
a call, never edits code, never calls a model and keeps only in-memory digests
(no raw arguments or outputs are persisted).
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import deque

WINDOW = 32
THRESHOLDS = (3, 5, 8)

# Polling tools and non-observation helpers never produce repetition reminders.
SKIP_TOOLS = frozenset({
    "TodoWrite", "AskUserQuestion", "SubmitPlan", "ToolSearch", "LoadSkill",
    "TaskList", "TaskGet", "TaskCreate", "TaskUpdate", "TeamCreate", "TeamDelete",
    "SendMessage",
})

_WS = re.compile(r"\s+")


def normalize_args(args: dict) -> dict:
    """Normalize structured arguments: key order, path separators, volatile ids."""
    out = {}
    for key in sorted(args or {}):
        value = args[key]
        if key in ("client_message_id", "request_id", "tool_use_id"):
            continue
        if isinstance(value, str):
            out[key] = value.replace("\\", "/")
        elif isinstance(value, (int, float, bool)) or value is None:
            out[key] = value
        else:
            out[key] = value
    return out


def digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def result_digest(output: str, is_error: bool) -> str:
    """Stable bounded digest of a tool result (head + tail of large outputs)."""
    text = output or ""
    sample = text[:4000] + ("\x00" + text[-1000:] if len(text) > 5000 else "")
    sample = _WS.sub(" ", sample).strip()
    return hashlib.sha256((("E:" if is_error else "O:") + sample).encode("utf-8")).hexdigest()[:16]


def reminder_text(tool_name: str, count: int, level: int) -> str:
    if level == 1:
        return (
            f"[工具执行提醒] 你已经连续 {count} 次以相同参数调用 {tool_name} 且结果没有变化。\n"
            "请检查当前假设是否正确，尝试其他调查方式，避免重复无效操作。"
        )
    if level == 2:
        return (
            f"[工具执行提醒] 相同操作 {tool_name} 已重复 {count} 次且没有进展。\n"
            "建议更换方法，例如换用其他工具、调整参数或缩小范围；如果确实需要重复执行，请说明原因。"
        )
    return (
        f"[工具执行提醒] 相同操作 {tool_name} 已重复 {count} 次且结果始终一致。\n"
        "请停止重复尝试，向用户说明当前阻塞原因，或重新评估目标后改用其他方案。"
    )


class RepetitionGuard:
    """Per-Agent bounded repetition detector. Advisory only."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.reset()

    def reset(self) -> None:
        self._history: deque[str] = deque(maxlen=WINDOW)
        self._last_result: dict[str, str] = {}

    def observe(
        self,
        tool_name: str,
        args: dict,
        output: str,
        is_error: bool,
        extra_version: str = "",
    ) -> dict | None:
        """Record one finished call; return reminder info when a threshold is hit."""
        if not self.enabled or tool_name in SKIP_TOOLS:
            return None
        param_key = f"{tool_name}:{digest(normalize_args(args))}"
        key = f"{param_key}:{result_digest(output, is_error)}"
        if extra_version:
            key += f":{extra_version}"
        previous = self._last_result.get(param_key)
        if previous is not None and previous != key:
            # Same parameters now return a different result: progress was made.
            while previous in self._history:
                self._history.remove(previous)
        self._last_result[param_key] = key
        self._history.append(key)
        count = sum(1 for item in self._history if item == key)
        if count in THRESHOLDS:
            level = 1 if count == 3 else 2 if count == 5 else 3
            return {"tool": tool_name, "count": count, "level": level,
                    "message": reminder_text(tool_name, count, level)}
        if count > 8 and (count - 8) % 5 == 0:
            return {"tool": tool_name, "count": count, "level": 3,
                    "message": reminder_text(tool_name, count, 3)}
        return None
