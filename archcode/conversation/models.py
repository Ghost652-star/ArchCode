from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolUseBlock:
    tool_use_id: str
    tool_name: str
    arguments: dict[str, Any]


@dataclass
class ToolResultBlock:
    tool_use_id: str
    content: str
    is_error: bool = False


@dataclass
class ThinkingBlock:
    thinking: str
    signature: str = ""


@dataclass
class Message:
    """协议无关的内部消息。序列化层负责转成各家 API 格式。"""

    role: str
    content: str
    tool_uses: list[ToolUseBlock] = field(default_factory=list)
    tool_results: list[ToolResultBlock] = field(default_factory=list)
    thinking_blocks: list[ThinkingBlock] = field(default_factory=list)
    # 仅由 Agent 在一个用户任务的最终回答上标记。ReAct 的工具调用、
    # max_tokens 续写和中间消息均不应被当成已完成的用户级回复。
    completes_user_turn: bool = False
    # 消息创建时刻(epoch ms,WebUI 用户气泡时间的数据源,§13-A1)。
    created_at: int = field(default_factory=lambda: int(time.time() * 1000))
    source: str = field(default="internal", compare=False)

    attachments: list[dict] = field(default_factory=list)
    vision_summary: str = ""
    task_snapshot: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def is_memory_index(self) -> bool:
        return self.source == "memory" or (self.source == "internal" and self.role == "user"
                                          and self.content.startswith("<memory-context>"))


_CHARS_PER_TOKEN = 3.5


def estimate_tokens(messages: list[Message]) -> int:
    total = 0
    for message in messages:
        total += len(message.content) + len(message.vision_summary)
        if message.attachments:
            from archcode.attachments.vision import active
            ctx = active.get()
            total += sum(150 + len(r["name"]) for r in message.attachments)
            if ctx and ctx["refs"] is message.attachments:
                total += int(4096 * len(ctx["images"]) * _CHARS_PER_TOKEN)
        for thinking_block in message.thinking_blocks:
            total += len(thinking_block.thinking)
        for tool_use in message.tool_uses:
            total += len(tool_use.tool_name) + len(
                json.dumps(tool_use.arguments, ensure_ascii=False)
            )
        for tool_result in message.tool_results:
            total += len(tool_result.content)
    return int(total / _CHARS_PER_TOKEN)
