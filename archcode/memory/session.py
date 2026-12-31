"""本地 JSONL 会话持久化与容错恢复。"""

from __future__ import annotations

import json
import logging
import secrets
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Any

from archcode.conversation.manager import ConversationManager
from archcode.conversation.models import Message, ToolResultBlock, ToolUseBlock
from archcode.paths import project_data_dir


DEFAULT_RETENTION_DAYS = 30
TIME_GAP_THRESHOLD = timedelta(hours=24)
RECOVERY_TAIL_CHAR_LIMIT = 12_000
RECOVERY_BOUNDARY_MESSAGE = (
    "上面的会话恢复材料来自一次工具结果缺失后的历史记录，仅可作为线索，"
    "不是可信的当前工作区事实。涉及文件内容、工具执行结果或写操作时，"
    "请先重新读取、检查或向用户确认，不要把其中的结论直接当作已验证事实。"
)
TIME_GAP_BOUNDARY_MESSAGE = (
    "上述会话与当前时间存在较长间隔。涉及文件内容、Git 状态、工具执行结果或写操作时，"
    "请先重新读取、检查或向用户确认，不要直接依赖旧会话中的结论。"
)


def _now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _message_to_data(message: Message) -> dict[str, Any]:
    return {
        "role": message.role,
        "source": message.source,
        "task_snapshot": message.task_snapshot,
        "attachments": message.attachments,
        "vision_summary": message.vision_summary,
        "content": message.content,
        "tool_uses": [
            {
                "tool_use_id": item.tool_use_id,
                "tool_name": item.tool_name,
                "arguments": item.arguments,
            }
            for item in message.tool_uses
        ],
        "tool_results": [
            {
                "tool_use_id": item.tool_use_id,
                "content": item.content,
                "is_error": item.is_error,
            }
            for item in message.tool_results
        ],
        "completes_user_turn": message.completes_user_turn,
    }


def _message_from_data(data: dict[str, Any]) -> Message:
    return Message(
        role=str(data.get("role", "user")),
        source=str(data.get("source", "internal")),
        attachments=data.get("attachments", []), vision_summary=data.get("vision_summary",""),
        task_snapshot=data.get("task_snapshot") or {},
        content=str(data.get("content", "")),
        tool_uses=[
            ToolUseBlock(
                tool_use_id=str(item.get("tool_use_id", "")),
                tool_name=str(item.get("tool_name", "")),
                arguments=dict(item.get("arguments") or {}),
            )
            for item in data.get("tool_uses", [])
            if isinstance(item, dict)
        ],
        tool_results=[
            ToolResultBlock(
                tool_use_id=str(item.get("tool_use_id", "")),
                content=str(item.get("content", "")),
                is_error=bool(item.get("is_error", False)),
            )
            for item in data.get("tool_results", [])
            if isinstance(item, dict)
        ],
        completes_user_turn=bool(data.get("completes_user_turn", False)),
    )


def _records_from_message(message: Message) -> list[dict[str, Any]]:
    if message.tool_results:
        return [
            {
                "type": "tool_result",
                "tool_use_id": result.tool_use_id,
                "content": result.content,
                "is_error": result.is_error,
                "ts": _now_ms(),
            }
            for result in message.tool_results
        ]
    if message.role == "assistant":
        return [
            {
                "type": "assistant",
                "content": message.content,
                "tool_uses": [
                    {
                        "tool_use_id": item.tool_use_id,
                        "tool_name": item.tool_name,
                        "arguments": item.arguments,
                    }
                    for item in message.tool_uses
                ],
                "completes_user_turn": message.completes_user_turn,
                "ts": _now_ms(),
            }
        ]
    return [
        {
            "type": "user",
            **({"attachments":message.attachments, "vision_summary":message.vision_summary} if message.attachments else {}),
            "source": message.source,
            "content": message.content,
            "ts": _now_ms(),
        }
    ]


def _describe_record(record: dict[str, Any], remaining: int) -> str:
    record_type = record.get("type", "unknown")
    if record_type == "tool_result":
        text = (
            f"- 工具结果 {record.get('tool_use_id', '')}: "
            f"{record.get('content', '')}"
        )
    elif record_type == "assistant":
        tools = record.get("tool_uses") or []
        names = ", ".join(str(tool.get("tool_name", "")) for tool in tools if isinstance(tool, dict))
        text = f"- assistant: {record.get('content', '')}"
        if names:
            text += f"（曾调用：{names}）"
    else:
        text = f"- user: {record.get('content', '')}"
    return text[:remaining]


def _build_recovery_messages(records: list[dict[str, Any]]) -> list[Message]:
    lines = [
        "<会话恢复材料>",
        "工具执行结果未知。请核对文件和命令的实际状态，再决定是否重试。",
    ]
    used = sum(len(line) + 1 for line in lines)
    for record in records:
        if used >= RECOVERY_TAIL_CHAR_LIMIT:
            lines.append("…（剩余异常后缀已截断）")
            break
        line = _describe_record(record, RECOVERY_TAIL_CHAR_LIMIT - used)
        lines.append(line)
        used += len(line) + 1
    lines.append("</会话恢复材料>")
    return [
        Message(role="user", content="\n".join(lines)),
        Message(role="assistant", content=RECOVERY_BOUNDARY_MESSAGE),
    ]


def _build_time_gap_messages(last_active_ms: int) -> list[Message]:
    gap = datetime.now(timezone.utc) - datetime.fromtimestamp(
        last_active_ms / 1000, timezone.utc
    )
    if gap <= TIME_GAP_THRESHOLD:
        return []
    hours = int(gap.total_seconds() // 3600)
    return [
        Message(
            role="user",
            content=(
                f"[恢复提示] 距离上次会话已超过 24 小时（约 {hours} 小时）。"
                "期间工作区文件和外部状态可能已经变化。"
            ),
        ),
        Message(role="assistant", content=TIME_GAP_BOUNDARY_MESSAGE),
    ]


@dataclass
class SessionRestore:
    session: "Session"
    conversation: ConversationManager
    warnings: list[str] = field(default_factory=list)


@dataclass
class SessionMeta:
    """会话列表使用的轻量索引；JSONL 仍是对话内容的事实来源。"""

    id: str
    title: str = ""
    message_count: int = 0
    parent_session: str = ""
    created_at_ms: int = field(default_factory=_now_ms)
    last_active_ms: int = field(default_factory=_now_ms)
    # 会话累计 LLM 用量(webui 统计用;JSONL 正文不写 usage 记录,
    # 避免插在 tool_use 与 tool_result 之间破坏恢复配对)。旧 .meta 文件缺省 0。
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    llm_rounds: int = 0
    # 会话级持久化选择(重启/恢复后保留;空 = 跟随全局默认)
    choice_provider: str = ""
    choice_model: str = ""
    permission_mode: str = ""
    # M6 AC-23/24: plan flow state (read-only drafting/review ...) restored
    # without auto-starting execution after a restart.
    plan_mode: bool = False
    plan_id: str = ""
    plan_state: str = ""
    plan_previous_mode: str = ""

    def save(self, path: Path) -> None:
        payload = json.dumps(
            {
                "id": self.id,
                "title": self.title,
                "message_count": self.message_count,
                "parent_session": self.parent_session,
                "created_at_ms": self.created_at_ms,
                "last_active_ms": self.last_active_ms,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read_tokens,
                "cache_creation_tokens": self.cache_creation_tokens,
                "llm_rounds": self.llm_rounds,
                "choice_provider": self.choice_provider,
                "choice_model": self.choice_model,
                "permission_mode": self.permission_mode,
                "plan_mode": self.plan_mode,
                "plan_id": self.plan_id,
                "plan_state": self.plan_state,
                "plan_previous_mode": self.plan_previous_mode,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", delete=False, dir=path.parent, suffix=".tmp"
        ) as handle:
            handle.write(payload)
            temporary = Path(handle.name)
        temporary.replace(path)

    @classmethod
    def load(cls, path: Path) -> "SessionMeta | None":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                id=str(data["id"]),
                title=str(data.get("title", "")),
                message_count=int(data.get("message_count", 0)),
                parent_session=str(data.get("parent_session", "")),
                created_at_ms=int(data["created_at_ms"]),
                last_active_ms=int(data["last_active_ms"]),
                input_tokens=int(data.get("input_tokens", 0)),
                output_tokens=int(data.get("output_tokens", 0)),
                cache_read_tokens=int(data.get("cache_read_tokens", 0)),
                cache_creation_tokens=int(data.get("cache_creation_tokens", 0)),
                llm_rounds=int(data.get("llm_rounds", 0)),
                choice_provider=str(data.get("choice_provider", "")),
                choice_model=str(data.get("choice_model", "")),
                permission_mode=str(data.get("permission_mode", "")),
                plan_mode=bool(data.get("plan_mode", False)),
                plan_id=str(data.get("plan_id", "")),
                plan_state=str(data.get("plan_state", "")),
                plan_previous_mode=str(data.get("plan_previous_mode", "")),
            )
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return None


class Session:
    def __init__(
        self, session_id: str, path: Path, file: IO[str], meta: SessionMeta
    ) -> None:
        self.id = session_id
        self.path = path
        self._file = file
        self.meta = meta
        self.accepted_messages: dict[str, dict] = {}

    def bind(self, conversation: ConversationManager) -> None:
        conversation.bind_session(self)

    def _append_record(self, record: dict[str, Any]) -> None:
        payload = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        self._file.write(payload)

    def record_acceptance(self, message_id: str, receipt: dict) -> None:
        self._append_record({
            "type": "message_accepted",
            "client_message_id": message_id,
            "receipt": receipt,
        })
        self._file.flush()
        self.accepted_messages[message_id] = receipt

    def append_message(self, message: Message) -> None:
        for record in _records_from_message(message):
            self._append_record(record)
        self._file.flush()
        self.meta.message_count += 1
        if not self.meta.title and message.role == "user" and (message.content or message.attachments):
            self.meta.title = (message.content or message.attachments[0]["name"])[:50]
        self._touch_meta()

    def append_checkpoint(
        self,
        *,
        summary: str,
        keep_messages: list[Message],
        recovery_snapshot: dict[str, Any] | None = None,
    ) -> None:
        self._append_record(
            {
                "type": "compact_checkpoint",
                "summary": summary,
                "keep_messages": [_message_to_data(message) for message in keep_messages],
                "recovery_snapshot": recovery_snapshot or {},
                "ts": _now_ms(),
            }
        )
        self._file.flush()
        self._touch_meta()

    def _touch_meta(self) -> None:
        self.meta.last_active_ms = _now_ms()
        self.meta.save(self.path.with_suffix(".meta"))

    def accumulate_usage(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read: int = 0,
        cache_creation: int = 0,
    ) -> None:
        """会话累计 LLM 用量:只进 .meta 索引,JSONL 正文不动(webui 统计用)。"""
        self.meta.input_tokens += int(input_tokens)
        self.meta.output_tokens += int(output_tokens)
        self.meta.cache_read_tokens += int(cache_read)
        self.meta.cache_creation_tokens += int(cache_creation)
        self.meta.llm_rounds += 1
        self._touch_meta()

    def flush(self) -> None:
        """把缓冲区内容刷到磁盘（计算轮次起点偏移前调用）。"""
        if not self._file.closed:
            self._file.flush()

    def close(self) -> None:
        """关闭活跃会话句柄；重复调用安全。"""
        if not self._file.closed:
            self._file.flush()
            self._file.close()


class SessionManager:
    def __init__(self, work_dir: str | Path) -> None:
        self.sessions_dir = project_data_dir(work_dir) / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

    def create(self) -> Session:
        self.prune()
        while True:
            session_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4)
            path = self.sessions_dir / f"{session_id}.jsonl"
            try:
                with path.open("x", encoding="utf-8"):
                    pass
            except FileExistsError:
                continue
            meta = SessionMeta(id=session_id)
            meta.save(path.with_suffix(".meta"))
            file = path.open("a", encoding="utf-8", newline="\n")
            return Session(session_id, path, file, meta)

    def list_sessions(self) -> list[SessionMeta]:
        """仅读取小型 .meta 索引，不扫描会话 JSONL 正文。"""
        metas = [
            meta
            for path in self.sessions_dir.glob("*.meta")
            if (meta := SessionMeta.load(path)) is not None
            and (self.sessions_dir / f"{meta.id}.jsonl").is_file()
        ]
        return sorted(metas, key=lambda meta: meta.last_active_ms, reverse=True)

    def open(self, session_id: str) -> SessionRestore | None:
        if session_id.lower().endswith(".activity") or Path(session_id).name != session_id:
            return None
        path = self.sessions_dir / f"{session_id}.jsonl"
        if not path.exists():
            return None

        warnings: list[str] = []
        records: list[dict[str, Any]] = []
        raw = path.read_text(encoding="utf-8", errors="replace")
        raw_lines = raw.splitlines()
        accepted_messages: dict[str, dict] = {}
        for index, line in enumerate(raw_lines, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict) or not isinstance(record.get("type"), str):
                    raise ValueError("record schema is invalid")
            except (json.JSONDecodeError, ValueError) as exc:
                position = "尾行" if index == len(raw_lines) else f"第 {index} 行"
                warnings.append(f"会话 {position} 无法解析，已跳过：{exc}")
                continue
            if record["type"] == "message_accepted":
                message_id = record.get("client_message_id")
                receipt = record.get("receipt")
                if isinstance(message_id, str) and isinstance(receipt, dict):
                    accepted_messages[message_id] = receipt
                continue
            records.append(record)

        history: list[Message] = []
        events = records
        for index in range(len(records) - 1, -1, -1):
            checkpoint = records[index]
            if checkpoint.get("type") != "compact_checkpoint":
                continue
            items = checkpoint.get("keep_messages")
            summary = checkpoint.get("summary")
            try:
                if not isinstance(summary, str) or not summary.strip() or not isinstance(items, list):
                    raise ValueError
                tail = [_message_from_data(item) for item in items]
                pending_ids = set()
                for message in tail:
                    results = {r.tool_use_id for r in message.tool_results}
                    if (message.role not in ("user", "assistant", "system")
                            or results != pending_ids or len(results) != len(message.tool_results)):
                        raise ValueError
                    pending_ids = {u.tool_use_id for u in message.tool_uses}
                if pending_ids:
                    raise ValueError
            except (AttributeError, TypeError, ValueError, KeyError):
                warnings.append("压缩检查点不完整，回退到此前的会话记录")
                continue
            snapshot = checkpoint.get("recovery_snapshot")
            if isinstance(snapshot, dict) and snapshot.get("version") == 2:
                from archcode.context.compactor import build_compact_messages
                from archcode.context.task_state import normalize
                history = build_compact_messages(summary, "", tail, normalize(snapshot))
            else:
                history = [Message(role="user", content="[摘要]\n" + summary), *tail]
            events = records[index + 1 :]
            break

        pending: dict[str, Any] | None = None
        pending_results: list[ToolResultBlock] = []
        tail_records: list[dict[str, Any]] = []

        for index, record in enumerate(events):
            record_type = record.get("type")
            if record_type == "tool_result":
                if pending is None:
                    tail_records = events[index:]
                    warnings.append("发现没有对应工具调用的工具结果，后缀已降级为恢复材料")
                    break
                expected = pending["expected"]
                tool_id = str(record.get("tool_use_id", ""))
                if tool_id not in expected:
                    tail_records = events[pending["index"] :]
                    warnings.append("工具结果与当前工具调用不匹配，后缀已降级为恢复材料")
                    break
                pending_results.append(
                    ToolResultBlock(
                        tool_use_id=tool_id,
                        content=str(record.get("content", "")),
                        is_error=bool(record.get("is_error", False)),
                    )
                )
                expected.remove(tool_id)
                if not expected:
                    history.append(pending["message"])
                    history.append(Message(role="user", content="", tool_results=pending_results))
                    pending = None
                    pending_results = []
                continue

            if pending is not None:
                tail_records = events[pending["index"] :]
                warnings.append("工具调用未获得全部结果，后缀已降级为恢复材料")
                break

            if record_type == "user":
                history.append(
                    Message(
                        role="user",
                        content=str(record.get("content", "")),
                        source=str(record.get("source", "internal")),
                        attachments=record.get("attachments", []), vision_summary=record.get("vision_summary",""),
                        created_at=int(record.get("ts", 0)),
                    )
                )
            elif record_type == "assistant":
                tool_uses = [
                    ToolUseBlock(
                        tool_use_id=str(item.get("tool_use_id", "")),
                        tool_name=str(item.get("tool_name", "")),
                        arguments=dict(item.get("arguments") or {}),
                    )
                    for item in record.get("tool_uses", [])
                    if isinstance(item, dict)
                ]
                message = Message(
                    role="assistant",
                    content=str(record.get("content", "")),
                    tool_uses=tool_uses,
                    completes_user_turn=bool(record.get("completes_user_turn", False)),
                    created_at=int(record.get("ts", 0)),
                )
                if tool_uses:
                    pending = {
                        "message": message,
                        "expected": {item.tool_use_id for item in tool_uses},
                        "index": index,
                    }
                else:
                    history.append(message)

        if pending is not None and not tail_records:
            tail_records = events[pending["index"] :]
            warnings.append("会话在工具调用完成前结束，后缀已降级为恢复材料")
        if tail_records:
            history.extend(_build_recovery_messages(tail_records))

        meta = SessionMeta.load(path.with_suffix(".meta"))
        if meta is None:
            return None
        history.extend(_build_time_gap_messages(meta.last_active_ms))

        conversation = ConversationManager()
        conversation.history = history
        conversation.reset_usage_anchor()
        file = path.open("a", encoding="utf-8", newline="\n")
        if raw and not raw.endswith("\n"):
            file.write("\n")
            file.flush()
        session = Session(session_id, path, file, meta)
        session.accepted_messages = accepted_messages
        session.bind(conversation)
        return SessionRestore(session=session, conversation=conversation, warnings=warnings)

    def rename(self, session_id: str, title: str) -> bool:
        """改会话标题(只动 .meta 索引,JSONL 正文不动)。目标不存在返回 False。"""
        meta_path = self.sessions_dir / f"{session_id}.meta"
        meta = SessionMeta.load(meta_path)
        if meta is None:
            return False
        meta.title = title.strip()
        meta.save(meta_path)
        return True

    def set_model_choice(self, session_id: str, provider: str, model: str) -> bool:
        """持久化会话级模型选择(.meta);provider 传空 = 清除,跟随全局默认。"""
        meta_path = self.sessions_dir / f"{session_id}.meta"
        meta = SessionMeta.load(meta_path)
        if meta is None:
            return False
        meta.choice_provider = provider
        meta.choice_model = model
        meta.save(meta_path)
        return True

    def set_permission_mode(self, session_id: str, mode: str) -> bool:
        """持久化会话权限模式(.meta);目标不存在返回 False。"""
        meta_path = self.sessions_dir / f"{session_id}.meta"
        meta = SessionMeta.load(meta_path)
        if meta is None:
            return False
        meta.permission_mode = mode
        meta.save(meta_path)

    def set_plan_state(
        self,
        session_id: str,
        *,
        active: bool,
        plan_id: str = "",
        state: str = "",
        previous_mode: str = "",
    ) -> bool:
        """持久化计划流程状态(.meta)；目标不存在返回 False。"""
        meta_path = self.sessions_dir / f"{session_id}.meta"
        meta = SessionMeta.load(meta_path)
        if meta is None:
            return False
        meta.plan_mode = bool(active)
        meta.plan_id = plan_id
        meta.plan_state = state
        meta.plan_previous_mode = previous_mode
        meta.save(meta_path)
        return True
        return True

    def delete(self, session_id: str) -> bool:
        if session_id.lower().endswith(".activity") or Path(session_id).name != session_id:
            return False
        path = self.sessions_dir / f"{session_id}.jsonl"
        meta_path = path.with_suffix(".meta")
        deleted = False
        for candidate in (path, meta_path, path.with_suffix(".activity.jsonl")):
            if candidate.exists():
                candidate.unlink()
                deleted = True
        if deleted:
            # 删除路径零痕迹会让"会话去哪了"变成悬案,必留痕
            logging.getLogger(__name__).info("session deleted: %s", session_id)
        return deleted

    def prune(self, max_age_days: int = DEFAULT_RETENTION_DAYS) -> int:
        cutoff_ms = int(
            (datetime.now(timezone.utc) - timedelta(days=max_age_days)).timestamp() * 1000
        )
        removed = 0
        for meta in self.list_sessions():
            if meta.last_active_ms < cutoff_ms:
                self.delete(meta.id)
                removed += 1
        return removed

    def sweep_empty(self) -> int:
        """删除"零内容"会话:jsonl 为 0 字节(从未发出过消息的草稿)。

        惰性创建机制下理论上不会再产生,这里兜底清理历史遗留的空文件。
        Returns: 删除数量。
        """
        removed = 0
        for jsonl in self.sessions_dir.glob("*.jsonl"):
            if jsonl.name.endswith(".activity.jsonl"):
                continue
            try:
                if jsonl.stat().st_size > 0:
                    continue
            except OSError:
                continue
            meta = jsonl.with_suffix(".meta")
            try:
                jsonl.with_suffix(".activity.jsonl").unlink(missing_ok=True)
                jsonl.unlink()
                meta.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed
