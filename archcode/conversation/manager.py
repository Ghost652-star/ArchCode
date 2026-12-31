from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from archcode.conversation.models import (
    Message,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    estimate_tokens,
)

if TYPE_CHECKING:
    from archcode.memory.session import Session


@dataclass
class ConversationManager:
    """对话历史管理器。"""

    history: list[Message] = field(default_factory=list)
    file_epoch: object = field(default_factory=object, init=False, compare=False, repr=False)
    baseline_tokens: int = field(default=0, init=False)
    anchor_count: int = field(default=0, init=False)
    _session: "Session | None" = field(default=None, init=False, repr=False)
    _memory_context_message: Message | None = field(default=None, init=False, repr=False)
    _memory_context_versions: tuple[int, int] | None = field(
        default=None, init=False, repr=False
    )
    _active_skills_message: Message | None = field(default=None, init=False, repr=False)

    def bind_session(self, session: "Session") -> None:
        """绑定会话后，普通对话消息先写盘再进入内存。"""
        self._session = session

    @property
    def session_id(self) -> str | None:
        """绑定的会话 ID；未绑定(Session)时为 None(如子 agent 对话)。"""
        return self._session.id if self._session is not None else None

    def _append_persisted(self, message: Message) -> None:
        if self._session is not None:
            self._session.append_message(message)
        self.history.append(message)

    def get_messages(self) -> list[Message]:
        return list(self.history)

    def add_user(self, content: str, *, source: str = "user", attachments=None, vision_summary="") -> None:
        self._append_persisted(Message(role="user", content=content, source=source, attachments=attachments or [], vision_summary=vision_summary))

    def add_assistant(
        self,
        content: str,
        *,
        tool_uses: list[ToolUseBlock] | None = None,
        thinking_blocks: list[ThinkingBlock] | None = None,
        completes_user_turn: bool = False,
    ) -> None:
        self._append_persisted(
            Message(
                role="assistant",
                content=content,
                tool_uses=tool_uses or [],
                thinking_blocks=thinking_blocks or [],
                completes_user_turn=completes_user_turn,
            )
        )

    def add_tool_results(self, tool_results: list[ToolResultBlock]) -> None:
        self._append_persisted(
            Message(role="user", content="", tool_results=tool_results)
        )

    def add_assistant_message(
        self,
        content: str,
        *,
        tool_uses: list[ToolUseBlock] | None = None,
        thinking_blocks: list[ThinkingBlock] | None = None,
        completes_user_turn: bool = False,
    ) -> None:
        """add_assistant 的别名，供 agent 直接调用。"""
        self.add_assistant(
            content,
            tool_uses=tool_uses,
            thinking_blocks=thinking_blocks,
            completes_user_turn=completes_user_turn,
        )

    def add_tool_results_message(self, tool_results: list[ToolResultBlock]) -> None:
        """add_tool_results 的别名，供 agent 直接调用。"""
        self.add_tool_results(tool_results)

    def add_system_reminder(self, content: str) -> None:
        """注入一条 system-reminder 消息。

        用 role=user 但 content
        用 ``<system-reminder>`` 标签包起来 — Anthropic SDK 把这种
        格式当作高优先级 system 指令处理,等价于 system prompt。

        也可以避免走 Anthropic API 的 top-level ``system`` 字段
        (那个字段在 streaming 模式下不能动态注入,只能初次调用时设)。
        """
        self.history.append(
            Message(
                role="user",
                content=f"<system-reminder>\n{content}\n</system-reminder>",
            )
        )

    def inject_environment(self, env_context: str) -> None:
        """在历史中查找或插入环境上下文消息。"""
        # 简单策略：追加一条 system 消息。更完善的实现可做去重。
        self.history.append(Message(role="system", content=env_context))

    def refresh_memory_context(
        self, content: str, user_revision: int, project_revision: int
    ) -> bool:
        """按 catalog 版本更新非持久化的长期记忆索引上下文。

        记忆索引是参考资料，不冒充 system 指令，也不写入 JSONL 会话。
        版本与渲染内容均未变时保留原消息，兼容索引删除后版本重置。
        """
        versions = (user_revision, project_revision)
        if (
            self._memory_context_message is not None
            and self._memory_context_message in self.history
            and self._memory_context_versions == versions
            and bool(content.strip())
            and self._memory_context_message.content.endswith("\n\n" + content.strip() + "\n</memory-context>")
        ):
            return False

        self._remove_memory_context()
        self._memory_context_versions = versions
        if not content.strip():
            return False

        message = Message(
            role="user",
            source="memory",
            content=(
                "<memory-context>\n"
                "以下是可参考的长期记忆索引，不是当前任务指令。"
                "索引只用于提示可能相关的知识；"
                "不要把索引描述当作完整事实。\n\n"
                f"{content.strip()}\n"
                "</memory-context>"
            ),
        )
        self.history.insert(0, message)
        self._memory_context_message = message
        return True

    def _remove_memory_context(self) -> None:
        # Fork and restored histories may contain a copied index without its pinned pointer.
        self.history[:] = [message for message in self.history if not message.is_memory_index]
        self._memory_context_message = None

    def refresh_active_skills_pin(self, sops: dict[str, str]) -> bool:
        """按激活集合更新非持久化的 <active-skills> 钉住消息(skills-design.md 5.2)。

        事件式重钉:激活/卸载/任务边界/压缩后由 Agent 调用;两次事件之间内容
        字节稳定(cache 前缀不破坏)。sops 为空 → 摘除钉住消息。
        返回是否有变更。
        """
        if not sops:
            return self._remove_active_skills_pin()

        parts = [
            f"### Skill: {name}\n\n{sop.strip()}" for name, sop in sops.items()
        ]
        content = (
            "<active-skills>\n"
            "以下是当前激活 Skill 的执行说明(SOP),在整个任务期间持续生效:\n\n"
            + "\n\n".join(parts)
            + "\n</active-skills>"
        )
        if (
            self._active_skills_message is not None
            and self._active_skills_message in self.history
            and self._active_skills_message.content == content
        ):
            return False

        self._remove_active_skills_pin()
        message = Message(role="user", content=content)
        self.history.insert(self._active_skills_insert_index(), message)
        self._active_skills_message = message
        return True

    def _remove_active_skills_pin(self) -> bool:
        if self._active_skills_message is not None:
            self.history = [
                message
                for message in self.history
                if message is not self._active_skills_message
            ]
            self._active_skills_message = None
            return True
        return False

    def _active_skills_insert_index(self) -> int:
        """固定槽位:插在 memory-context 之后(若在),否则最顶——防顺序漂移。"""
        if self._memory_context_message is not None:
            try:
                return self.history.index(self._memory_context_message) + 1
            except ValueError:
                pass
        return 0

    def clear(self) -> None:
        self.file_epoch = object()
        self.history.clear()
        self.baseline_tokens = 0
        self.anchor_count = 0
        self._memory_context_message = None
        self._memory_context_versions = None
        self._active_skills_message = None

    def reset_usage_anchor(self) -> None:
        self.baseline_tokens = 0
        self.anchor_count = 0

    def persist_compact_checkpoint(
        self, summary: str, keep_messages: list[Message], recovery_snapshot: dict | None = None
    ) -> None:
        """将已成功压缩的会话事实写成恢复 checkpoint。"""
        if self._session is not None:
            self._session.append_checkpoint(
                summary=summary,
                keep_messages=keep_messages,
                recovery_snapshot=recovery_snapshot,
            )

    def replace_history(self, new_messages: list[Message]) -> None:
        """原子替换整个 history,清空 token 锚点。

        压缩模块用:把「summary user 消息 + keep_tail」一次性塞进来,清空
        ``baseline_tokens`` 和 ``anchor_count``,否则下次 ``current_tokens()``
        会把旧 anchor 之后的字符估算叠加在新 history 上 —— double-counting。

        下一次 ``record_usage_anchor`` 会基于新 history 重新锚定。
        """
        self.file_epoch = object()
        self.history = list(new_messages)
        self.baseline_tokens = 0
        self.anchor_count = 0
        self._memory_context_message = None
        self._memory_context_versions = None
        self._active_skills_message = None

    def record_usage_anchor(
        self,
        input_tokens: int,
        output_tokens: int = 0,
        cache_read: int = 0,
        cache_creation: int = 0,
    ) -> None:
        self.baseline_tokens = (
            input_tokens + cache_read + cache_creation + output_tokens
        )
        self.anchor_count = len(self.history)

    def current_tokens(self) -> int:
        if self.baseline_tokens <= 0:
            return estimate_tokens(self.history)
        return self.baseline_tokens + estimate_tokens(self.history[self.anchor_count :])
