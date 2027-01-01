from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import aclosing
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

from pydantic import ValidationError

from archcode.conversation.manager import ConversationManager
from archcode.conversation.models import Message, ThinkingBlock, ToolResultBlock, ToolUseBlock
from archcode.llm.client import (
    AuthenticationError, LLMClient, LLMError, NetworkError, RateLimitError,
    TemporaryError, is_prompt_too_long_error,
)
from archcode.llm.events import (
    StreamEnd,
    TextDelta,
    ThinkingComplete,
    ThinkingDelta,
    ToolCallComplete,
    ToolCallDelta,
    ToolCallStart,
)
from archcode.permissions import Decision, PermissionChecker, PermissionMode
from archcode.permissions.checker import extract_content
from archcode.hooks.models import HookContext, ToolRejectedError
from archcode.memory.long_term import MemoryConflict
from archcode.memory import (
    InstructionDiagnostic,
    InstructionDocumentLoader,
    MemoryManager,
)
from archcode.prompts import (
    append_project_instructions,
    build_plan_mode_reminder,
    build_progress_reminder,
)
from archcode.paths import project_data_dir
from archcode.tools.base import MAX_OUTPUT_CHARS, ToolResult
from archcode.tools import Bash, Glob, Grep
from archcode.tools.file_io import FileTool
from archcode.tools.file_state import FileState
from archcode.tools.registry import ToolRegistry

# 压缩模块:可选依赖,没启用压缩时所有 hook 都跳过
from archcode.config import CompressionConfig
from archcode.context.compactor import (
    CompactCircuitBreaker,
    CompactEvent,
    ForceCompactBreaker,
    auto_compact,
    force_compact,
    compute_compact_threshold,
)
from archcode.context.manager import (
    ContentReplacementState,
    SINGLE_RESULT_CHAR_LIMIT,
    apply_tool_result_budget,
    ensure_session_dir,
    make_persisted_preview,
    store_result,
)
from archcode.context.recovery import RecoveryState


log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# AgentEvent 事件类型
# ---------------------------------------------------------------------------


@dataclass
class StreamText:
    text: str


@dataclass
class ThinkingText:
    text: str


@dataclass
class ToolUseEvent:
    tool_name: str
    tool_id: str
    arguments: dict


@dataclass
class ToolResultEvent:
    """工具执行结果事件（发往 UI 显示）。"""

    tool_id: str
    tool_name: str
    output: str
    is_error: bool
    elapsed: float
    guard: dict | None = None
    status: str = ""


@dataclass
class PermissionRequest:
    """权限请求事件——HITL 层：agent 暂停等待用户确认。

    app.py 捕获此事件，弹出 PermissionModal；
    用户选择 allow/deny 后，通过 future.set_result(True/False) 解除阻塞。

    两种模式：
    - 权限询问（question=None, options=None）：弹 Yes/No
    - AskUserQuestion（question=..., options=[...]）：弹 LLM 给的选项
    """

    tool_name: str
    category: str
    reason: str
    future: asyncio.Future
    question: str | None = None
    options: list | None = None
    multi_select: bool = False
    target: str | None = None
    command: str | None = None
    plan: dict | None = None


@dataclass
class TurnComplete:
    turn: int


@dataclass
class ErrorEvent:
    message: str


@dataclass
class InstructionDiagnosticsEvent:
    """任务开始时，指令文档变更产生的加载诊断。"""

    diagnostics: tuple[InstructionDiagnostic, ...]


@dataclass
class LoopComplete:
    total_turns: int
    text: str = ""


@dataclass
class UsageEvent:
    input_tokens: int
    output_tokens: int
    cache_read: int = 0
    cache_creation: int = 0


@dataclass
class RetryEvent:
    reason: str
    wait: float = 0.0


@dataclass
class CompactStarted:
    """压缩开始事件 —— UI 用此挂载进度 widget。
    mode: "auto" / "manual" / "force" —— 区分触发来源。"""
    mode: str  # "auto" / "manual" / "force"


@dataclass
class CompactProgress:
    """压缩过程中,每收到一段流式摘要文本触发一次。
    UI 用此更新进度(字符数 / 摘要预览),不阻塞 agent loop。
    回调异常不能影响压缩主流程(已在 compactor.py 内部 try)。"""
    delta: str
    total_chars: int


@dataclass
class CompactFinished:
    """压缩结束事件 —— UI 用此卸载进度 widget,显示最终结果。
    success: 是否成功生成摘要并替换 history。
    dropped: 丢弃的消息数(success 时才有意义)。
    summary_preview: 摘要前 200 字符(success 时才有意义)。
    error: 失败原因(success=False 才有意义)。"""
    success: bool
    dropped: int = 0
    summary_preview: str = ""
    error: str = ""


AgentEvent = (
    StreamText
    | ThinkingText
    | ToolUseEvent
    | ToolResultEvent
    | PermissionRequest
    | TurnComplete
    | ErrorEvent
    | InstructionDiagnosticsEvent
    | LoopComplete
    | UsageEvent
    | RetryEvent
    | CompactStarted
    | CompactProgress
    | CompactFinished
)


# ---------------------------------------------------------------------------
# LLM 响应收集器
# ---------------------------------------------------------------------------


@dataclass
class ThinkingBlock_:
    thinking: str
    signature: str


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCallComplete] = field(default_factory=list)
    thinking_blocks: list[ThinkingBlock_] = field(default_factory=list)
    stop_reason: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    cache_known: bool = True


class StreamCollector:
    def __init__(self, *, emit_tool_uses: bool = True) -> None:
        self.emit_tool_uses = emit_tool_uses
        self.response = LLMResponse()
        self.emitted = False

    async def consume(
        self, stream: AsyncIterator[StreamEvent]
    ) -> AsyncIterator[AgentEvent]:
        """消费 LLM 流式事件,边折叠状态边向外 yield AgentEvent。

        调用方拿到的是 ``AgentEvent`` 流:
        - 折叠过的状态读 ``self.response``(text / tool_calls / thinking_blocks / stop_reason / token 用量)
        - 即时 UI 事件从 ``async for event in collector.consume(...)`` 直接拿到
        """
        try:
            async for event in stream:
                self.emitted = True
                if isinstance(event, TextDelta):
                    self.response.text += event.text
                    yield StreamText(text=event.text)
                elif isinstance(event, ThinkingDelta):
                    yield ThinkingText(text=event.text)
                elif isinstance(event, ThinkingComplete):
                    self.response.thinking_blocks.append(
                        ThinkingBlock_(thinking=event.thinking, signature=event.signature)
                    )
                elif isinstance(event, (ToolCallStart, ToolCallDelta)):
                    pass
                elif isinstance(event, ToolCallComplete):
                    self.response.tool_calls.append(event)
                    if self.emit_tool_uses:
                        yield ToolUseEvent(
                            tool_name=event.tool_name,
                            tool_id=event.tool_id,
                            arguments=event.arguments,
                        )
                elif isinstance(event, StreamEnd):
                    self.response.stop_reason = event.stop_reason
                    self.response.input_tokens = event.input_tokens
                    self.response.output_tokens = event.output_tokens
                    self.response.cache_read = event.cache_read
                    self.response.cache_creation = event.cache_creation
                    self.response.cache_known = bool(getattr(event, "cache_known", True))
        finally:
            if close := getattr(stream, "aclose", None):
                await close()


# ---------------------------------------------------------------------------
# 工具批量执行
# ---------------------------------------------------------------------------


@dataclass
class ToolBatch:
    concurrent: bool
    calls: list[ToolCallComplete]


def partition_tool_calls(
    tool_calls: list[ToolCallComplete],
    registry: ToolRegistry,
) -> list[ToolBatch]:
    """将 tool_calls 按并发安全性和 registry 状态分组。

    同一个 batch 内的 calls 可以并发执行；不同 batch 之间必须串行。
    """
    batches: list[ToolBatch] = []
    for tc in tool_calls:
        tool = registry.get(tc.tool_name)
        safe = (
            tool is not None
            and tool.is_concurrency_safe
            and registry.is_enabled(tc.tool_name)
        )
        if safe and batches and batches[-1].concurrent:
            batches[-1].calls.append(tc)
        else:
            batches.append(ToolBatch(concurrent=safe, calls=[tc]))
    return batches


# ---------------------------------------------------------------------------
# Agent 主循环
# ---------------------------------------------------------------------------


def seal_dangling_tool_calls(conversation: ConversationManager) -> None:
    """补写悬空 tool_calls 的合成占位结果,防止对话协议悬空。

    run 因中断/异常/消费方取消结束时,assistant 消息的 tool_calls 可能
    没有对应 tool_results —— 之后每条消息都会被 OpenAI 兼容 API 以
    "insufficient tool messages" 400 拒绝,会话等于报废。
    检查所有 assistant(tool_uses) 与其后继消息的配对,缺哪个 id 补哪个;
    已有部分结果则补进同一条 results 消息,否则插入新消息。
    """
    history = conversation.history
    idx = 0
    while idx < len(history):
        message = history[idx]
        if message.role != "assistant" or not message.tool_uses:
            idx += 1
            continue
        nxt = history[idx + 1] if idx + 1 < len(history) else None
        covered = (
            {r.tool_use_id for r in nxt.tool_results}
            if nxt is not None and nxt.role == "user"
            else set()
        )
        missing = [u for u in message.tool_uses if u.tool_use_id not in covered]
        if not missing:
            idx += 2
            continue
        seal_blocks = [
            ToolResultBlock(
                tool_use_id=block.tool_use_id,
                content="[中断] 工具执行结果未知。请核对文件和命令的实际状态，再决定是否重试。",
                is_error=True,
            )
            for block in missing
        ]
        if nxt is not None and nxt.role == "user" and nxt.tool_results:
            nxt.tool_results.extend(seal_blocks)
        else:
            history.insert(idx + 1, Message(role="user", content="", tool_results=seal_blocks))
        log.warning(
            "sealed %d dangling tool call(s) after history[%d] (%s)",
            len(seal_blocks), idx, message.content[:50] or "(tool call)",
        )
        idx += 2



# HITL 等待被中断时的哨兵值(与任何用户回答区分开)
HITL_ABORTED = object()


async def wait_hitl_answer(future: asyncio.Future, abort: asyncio.Event):
    """等用户回填 future,同时监听中断信号。

    弹窗等待期间按"停"必须能生效——裸 await future 会让停止键在
    "对话框/提问等待"状态里完全失灵(用户实测)。abort 先到 → 返回哨兵。
    """
    if abort.is_set():
        return HITL_ABORTED
    waiter = asyncio.ensure_future(abort.wait())
    try:
        done, _pending = await asyncio.wait(
            {future, waiter}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        waiter.cancel()
    if future in done:
        return future.result()
    return HITL_ABORTED


class Agent:
    """Agent 循环：用户消息 → LLM 流式事件 → 工具执行 → 结果写回 → 循环直到模型结束。

    完整 ReAct 循环：
    - while True 驱动，max_iterations 为硬上限
    - 每轮：stream LLM → 收集 TextDelta + ToolCallComplete →
           无 tool_calls → TurnComplete + LoopComplete 退出
           有 tool_calls → 执行所有工具 → 写 ToolResultBlock →
           回到循环顶部继续
    - consecutive_unknown 连续 3 次未知工具则退出
    - max_tokens 停止原因触发重试逻辑

    Plan Mode（可选）：
    - 通过 ``plan_mode=True`` 开启,_execute_tool 拦截非 read 工具并提示用户先关掉开关
    - plan 文件路径:``<work_dir>/.archcode/plans/{slug}.md``
    - 用 ``set_plan_mode(True/False)`` 切换
    - plan reminder 不入 system 字段,通过每轮 ``conversation.add_system_reminder()`` 注入到 messages
    """

    # plan mode reminder 文本已搬到 prompts/reminders.py,这里只留路径生成

    _ADJECTIVES = ["bold", "bright", "calm", "deep", "fair", "fast",
                   "glad", "keen", "kind", "neat", "pure", "safe",
                   "soft", "warm", "wise", "swift", "vivid"]
    _NOUNS = ["sketch", "draft", "spark", "trail", "ridge", "grove",
              "field", "forge", "frost", "haven", "pearl", "stone",
              "river", "tower", "delta", "orbit", "pulse", "shore"]

    def __init__(
        self,
        client: LLMClient,
        system_prompt: str,
        tool_registry: ToolRegistry | None = None,
        permission_checker: PermissionChecker | None = None,
        max_output_tokens: int | None = None,
        max_iterations: int = 50,
        work_dir: str | Path | None = None,
        plan_mode: bool = False,
        compression: CompressionConfig | None = None,
        instruction_loader: InstructionDocumentLoader | None = None,
        tool_result_namespace: str | None = None,
    ) -> None:
        self._client = client
        self._base_system_prompt = system_prompt
        self._system_prompt = system_prompt
        self._plan_mode = False
        self._plan_path: Path | None = None
        # M6 AC-23: plan flow state is tracked separately from the ordinary
        # permission preference; the previous mode is restored on exit.
        self._plan_previous_mode: PermissionMode | None = None
        self._plan_id: str | None = None
        self._plan_state: str = "inactive"
        self._plan_session_id: str = ""
        self._plan_store_obj = None
        self._plan_listener = None
        self._plan_defer = False
        # M6 AC-25: advisory repetition guard, one per Agent instance.
        from archcode.guard import RepetitionGuard
        self._guard = RepetitionGuard()
        self._guard_user_count = 0
        # M6 AC-27: managed background commands (set by runtime; None in bare tests).
        self._command_tasks = None
        self._allow_background_commands = True
        # M6 AC-30: only the interactive main agent may search authorized history.
        self._interactive_agent = True
        self._file_state = FileState()
        self._tool_registry = tool_registry
        self._permission_checker = permission_checker
        self._max_iterations = max_iterations
        self._work_dir = Path(work_dir).resolve() if work_dir else None
        self._instruction_loader = instruction_loader or (
            InstructionDocumentLoader() if self._work_dir is not None else None
        )
        self._instruction_fingerprint: str | None = None
        self.last_instruction_diagnostics: tuple[InstructionDiagnostic, ...] = ()
        self._memory_manager = (
            MemoryManager(self._work_dir) if self._work_dir is not None else None
        )
        self._memory_tasks: set[asyncio.Task[None]] = set()
        self._max_output_tokens = max_output_tokens
        if plan_mode:
            self.set_plan_mode(True)

        # ── Skills 子系统(skills-design.md 5.2) ─────────────
        self.active_skills: dict[str, str] = {}      # name → 渲染后 SOP(激活集合)
        self._active_skill_env_dirs: dict[str, str] = {}  # name → 激活时提示的受管环境目录（命令占用保护用）
        self._skill_env_owner_root: str | None = None     # 仅受管 Worktree 子任务由运行时显式标注可继承的主项目根
        self._skill_loader = None                    # SkillLoader,启动接线时设置
        self._current_conversation: ConversationManager | None = None

        # ── 子 agent 系统(sub-agent-design §10/§11 接线位)──
        self._agent_loader = None                    # AgentLoader,启动接线时设置(§2.5 catalog)
        self._background_notifier = None             # 后台通知 drain 回调,接线时设置(§9.2)
        self.is_fork: bool = False                   # 防递归标记:fork 产生的子 agent 为 True(§5.5)
        self.parent_id: str | None = None            # 父 agent 标识(caller 判定/诊断,§5.5)
        self._spawned: bool = False                   # 子 agent 标记(由 AgentTool/skill fork 构造处置位;日志 who 列)

        # ── 运行计量(后台任务进度/收尾快照的数据源)──────────
        # 每轮 LLM 用量在此累计;_progress_recorder 由后台派发置位(队员/后台
        # 子 agent),主 agent 不挂(零开销)——见 task_manager.ProgressRecorder
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self._progress_recorder = None

        # ── Hook 子系统(hooks-design §6.1) ─────────────────
        self._hook_engine = None                     # HookEngine,启动接线时设置

        # ── 压缩子系统(可选) ───────────────────────────────
        # 当 compression is None 或 enabled=False 时,所有 hook 都不执行,
        # Agent 行为退化为「原样发请求」。
        self._compression: CompressionConfig | None = compression
        self._replacement_state: ContentReplacementState = ContentReplacementState()
        self._recovery_state: RecoveryState = RecoveryState()
        self._tool_result_root = (
            ensure_session_dir(work_dir)
            if compression is not None and compression.enabled and work_dir is not None
            else None
        )
        if self._tool_result_root is not None:
            self._session_dir: Path | None = self._tool_result_root / (
                tool_result_namespace or f"run-{uuid4().hex}"
            )
            self._session_dir.mkdir(parents=True, exist_ok=True)
            self._auto_compact_breaker = CompactCircuitBreaker(
                max_failures=compression.max_summary_failures
            )
            self._force_compact_breaker = ForceCompactBreaker(
                max_failures=compression.max_force_compact_failures
            )
        else:
            self._session_dir = None
            self._auto_compact_breaker = CompactCircuitBreaker()
            self._force_compact_breaker = ForceCompactBreaker()

        # 中断信号:app.py 按 Esc 时 set_reactive / set_event,
        # 默认 new 一个 Event 保证 FakeAgent 也能跑
        if not hasattr(self, "_abort_event"):
            self._abort_event: asyncio.Event = asyncio.Event()

    def _get_plan_store(self):
        if self._work_dir is None:
            return None
        if self._plan_store_obj is None:
            from archcode.plans import PlanStore
            self._plan_store_obj = PlanStore(self._work_dir)
        return self._plan_store_obj

    def plan_info(self) -> dict:
        """Current plan flow snapshot (persisted to session meta / sent to UI)."""
        record = None
        if self._plan_id:
            store = self._get_plan_store()
            if store is not None:
                rec = store.load(self._plan_id)
                if rec is not None:
                    record = rec.to_dict()
        return {
            "active": bool(self._plan_mode),
            "state": self._plan_state,
            "plan_id": self._plan_id or "",
            "plan_path": str(self._plan_path) if self._plan_path else "",
            "previous_permission_mode": (
                self._plan_previous_mode.value if self._plan_previous_mode else ""
            ),
            "permission_mode": (
                self._permission_checker.mode.value if self._permission_checker else ""
            ),
            "record": record,
        }

    def _notify_plan(self, kind: str | None = None) -> None:
        listener = getattr(self, "_plan_listener", None)
        if listener is None:
            return
        payload = self.plan_info()
        if kind:
            payload["_event"] = kind
        try:
            listener(payload)
        except Exception:  # pragma: no cover - listener failures never block agent state
            log.warning("plan listener failed", exc_info=True)

    def enter_plan(
        self,
        *,
        session_id: str | None = None,
        title: str = "",
        plan_id: str | None = None,
        state: str = "drafting",
    ):
        """Enter the strict read-only plan flow.

        Saves the ordinary permission preference that was effective before
        entering and restores it later from :meth:`exit_plan`.
        """
        from archcode.plans import DRAFTING, PlanRecord, RESTORE_ACTIVE_STATES
        checker = self._permission_checker
        if session_id is not None:
            self._plan_session_id = session_id
        store = self._get_plan_store()
        rec = None
        if self._plan_mode and self._plan_id and plan_id is None:
            rec = store.load(self._plan_id) if store is not None else None
            if rec is not None:
                return rec
        # Only capture the preference while not already in plan mode.
        if checker is not None and checker.mode != PermissionMode.PLAN:
            self._plan_previous_mode = checker.mode
        if self._plan_previous_mode is None:
            self._plan_previous_mode = PermissionMode.DEFAULT
        if store is not None:
            if plan_id:
                rec = store.load(plan_id)
            if rec is None:
                rec = store.create(
                    self._plan_session_id,
                    self._plan_previous_mode.value,
                    title,
                    plan_id=plan_id,
                )
            plan_path = store.body_path(rec.plan_id)
        else:
            plan_path = self._get_plan_path()
            stamp = int(time.time() * 1000)
            rec = PlanRecord(
                plan_id=plan_path.stem,
                session_id=self._plan_session_id,
                title=title or "实施计划",
                previous_permission_mode=self._plan_previous_mode.value,
                created_at=stamp,
                updated_at=stamp,
            )
            if not plan_path.exists():
                plan_path.write_text(f"# {rec.title}\n", encoding="utf-8")
        self._plan_id = rec.plan_id
        self._plan_path = plan_path
        self._plan_mode = True
        target_state = state if state in RESTORE_ACTIVE_STATES else DRAFTING
        rec.status = target_state
        if rec.previous_permission_mode and rec.previous_permission_mode != "plan":
            try:
                self._plan_previous_mode = PermissionMode(rec.previous_permission_mode)
            except ValueError:
                pass
        if store is not None:
            store.save(rec)
        self._plan_state = target_state
        if checker is not None:
            checker.mode = PermissionMode.PLAN
            checker.plan_file_path = str(plan_path)
        sandbox = getattr(checker, "sandbox", None)
        if sandbox is not None:
            sandbox.plan_target = plan_path.resolve()
        self._notify_plan()
        return rec

    def exit_plan(self, *, status: str = "cancelled") -> None:
        """Leave the plan flow and restore the previous ordinary permission."""
        from archcode.plans import CANCELLED
        checker = self._permission_checker
        restore = self._plan_previous_mode or PermissionMode.DEFAULT
        if restore == PermissionMode.PLAN:
            restore = PermissionMode.DEFAULT
        if checker is not None:
            checker.mode = restore
            checker.plan_file_path = ""
        sandbox = getattr(checker, "sandbox", None)
        if sandbox is not None:
            sandbox.plan_target = None
        was_active = self._plan_mode
        self._plan_mode = False
        if self._plan_id and status:
            final = status if status else CANCELLED
            self._plan_state = final
            store = self._get_plan_store()
            if store is not None:
                rec = store.load(self._plan_id)
                if rec is not None and rec.status in ("drafting", "review"):
                    rec.status = final
                    store.save(rec)
        else:
            self._plan_state = "inactive"
        self._plan_previous_mode = None
        if was_active:
            self._notify_plan()

    def set_plan_mode(self, on: bool) -> None:
        """Compatibility wrapper: enter or leave the read-only plan flow."""
        if on:
            self.enter_plan()
        else:
            self.exit_plan(status="cancelled")

    @property
    def guard_enabled(self) -> bool:
        return bool(self._guard.enabled)

    @guard_enabled.setter
    def guard_enabled(self, value: bool) -> None:
        self._guard.enabled = bool(value)

    def reset_guard(self) -> None:
        """Reset repetition detection (new user turn / new constraints)."""
        self._guard.reset()

    def _history_search_allowed(self) -> bool:
        if getattr(self, "_spawned", False) or self.is_fork or getattr(self, "_is_teammate", False):
            return False
        if not getattr(self, "_interactive_agent", True):
            return False
        if self._work_dir is None:
            return False
        try:
            from archcode.history_search import is_authorized
            return bool(is_authorized(self._work_dir))
        except Exception:
            return False

    def _command_stop_available(self) -> bool:
        manager = getattr(self, "_command_tasks", None)
        if manager is None or not getattr(self, "_allow_background_commands", True):
            return False
        if getattr(self, "_spawned", False) or self.is_fork:
            return False
        try:
            return bool(manager.has_active())
        except Exception:
            return False

    async def _run_background_bash(self, args: dict, *, tool_call_id: str = "") -> ToolResult:
        """Start a managed background command (M6 AC-27). Never treats launch as success."""
        from archcode.command_tasks import sanitize_title
        manager = getattr(self, "_command_tasks", None)
        if manager is None:
            return ToolResult("Error: 后台命令管理未初始化。", is_error=True, status="failed")
        if getattr(self, "_spawned", False) or self.is_fork:
            return ToolResult(
                "Error: 子 Agent / Fork / 团队不提供独立后台命令，请使用前台 Bash。",
                is_error=True, status="failed",
            )
        if not getattr(self, "_allow_background_commands", True):
            return ToolResult(
                "Error: 当前非交互模式（-p）不允许独立后台命令，请使用前台 Bash。",
                is_error=True, status="failed",
            )
        if self._plan_mode:
            return ToolResult("Error: 计划模式严格只读，禁止启动后台命令。", is_error=True, status="failed")
        command = str(args.get("command") or "").strip()
        if not command:
            return ToolResult("Error: 后台命令不能为空。", is_error=True, status="failed")
        session_id = manager.session_id
        if not session_id:
            conversation = self._current_conversation
            session_id = getattr(conversation, "session_id", "") or ""
            if session_id:
                manager.bind_session(session_id)
        turn_id = ""
        try:
            from archcode.turns import current as _turn_current
            turn = _turn_current.get()
            turn_id = getattr(turn, "id", "") or ""
        except Exception:
            turn_id = ""
        description = str(args.get("description") or "").strip()
        title = sanitize_title(description or command)
        from archcode.tools.bash import command_name as _command_name
        _vname = _command_name(command)
        verify_name = _vname if _vname != "Bash" else ""
        try:
            rec = await manager.start(
                command,
                session_id=session_id,
                turn_id=turn_id,
                tool_call_id=tool_call_id,
                title=title,
                timeout=args.get("timeout"),
                cwd=str(self._work_dir) if self._work_dir is not None else None,
                verify_name=verify_name,
            )
        except (RuntimeError, ValueError) as exc:
            return ToolResult(f"Error: {exc}", is_error=True, status="failed")
        return ToolResult(
            "后台任务已启动\n\n"
            f"任务 ID  {rec.task_id}\n"
            f"任务名称  {rec.title}\n"
            "当前状态  running\n\n"
            "可使用 TaskGet 查看进度与结果，TaskStop 停止任务（需要确认）。",
            is_error=False, status="success",
        )

    @staticmethod
    def _count_user_messages(conversation: Any) -> int:
        total = 0
        for message in getattr(conversation, "history", []) or []:
            if getattr(message, "role", "") != "user":
                continue
            if getattr(message, "tool_results", None):
                continue
            if not str(getattr(message, "content", "") or "").strip():
                continue
            source = getattr(message, "source", "user") or "user"
            if source in ("user", "delegated"):
                total += 1
        return total

    def _guard_version(self, tool_name: str, args: dict[str, Any]) -> str:
        """File version marker so unchanged reads after a modification do not
        count as repetitions (M6 AC-25)."""
        if tool_name != "ReadFile":
            return ""
        target = str(args.get("file_path") or "")
        if not target or target.startswith("memory://"):
            return ""
        try:
            base = self._work_dir or Path.cwd()
            path = Path(target)
            if not path.is_absolute():
                path = base / path
            stat = path.stat()
            return f"v:{stat.st_mtime_ns}:{stat.st_size}"
        except (OSError, ValueError):
            return "v:missing"

    @property
    def memory_manager(self) -> MemoryManager | None:
        """Expose the long-term memory service without leaking its storage path."""
        return self._memory_manager

    def _get_plan_path(self) -> Path:
        """生成 plan 文件路径 <work_dir>/.archcode/plans/{slug}.md。"""
        import datetime
        import random

        base = self._work_dir or Path.cwd()
        plans_dir = project_data_dir(base) / "plans"
        plans_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%m%d-%H%M")
        slug = f"{random.choice(self._ADJECTIVES)}-{random.choice(self._NOUNS)}-{ts}"
        return plans_dir / f"{slug}.md"

    def _tool_schemas(self) -> list[dict[str, Any]] | None:
        """根据 client protocol 返回对应格式的工具 schema 列表。

        延迟工具(should_defer)未发现时不发 schema——由 ToolSearch 按需加载,
        system-reminder 每轮提示名字清单。有激活 Skill 声明 allowedTools 时
        再收窄(建议性层,0.6):集合外工具对模型不可见;强制力由 _execute_tool
        的守卫保证。系统工具(LoadSkill 等)豁免,始终可见。
        """
        if self._tool_registry is None:
            return None
        protocol = self._client.protocol
        # Plan-only tools (SubmitPlan) are visible only to the interactive main
        # agent while the plan flow is active, so the default 15 tools stay
        # unchanged in normal mode.
        allow_plan_tools = self._plan_mode and not self._spawned and not self.is_fork
        schemas = self._tool_registry.get_all_schemas(protocol, include_plan_only=allow_plan_tools)
        # TaskStop 仅在存在可停止的后台命令时对主 Agent 可见（默认工具数量不变）
        if not self._command_stop_available():
            schemas = [s for s in schemas if s.get("name") != "TaskStop"]
        # M6 AC-30: 未授权 / 子 Agent / 非交互模式下 SessionSearch 不可见
        if not self._history_search_allowed():
            schemas = [s for s in schemas
                       if not getattr(self._tool_registry.get(s.get("name", "")), "requires_history_auth", False)]
        effective = self._effective_allowed_tools()
        if effective is not None and schemas:
            schemas = [
                s
                for s in schemas
                if s.get("name") in effective
                or getattr(
                    self._tool_registry.get(s.get("name", "")), "is_system_tool", False
                )
            ]
        return schemas or None

    def _effective_allowed_tools(self) -> set[str] | None:
        """激活 Skill 声明的 allowedTools 交集(0.6);全部未声明 → None(不收窄)。"""
        if self._skill_loader is None or not self.active_skills:
            return None
        declared: list[set[str]] = []
        for name in self.active_skills:
            manifest = self._skill_loader.get(name)
            if manifest is not None and manifest.allowed_tools:
                declared.append(set(manifest.allowed_tools))
        if not declared:
            return None
        return set.intersection(*declared)

    def _refresh_project_instructions(self) -> tuple[InstructionDiagnostic, ...]:
        """在一个新用户任务开始前冻结该任务使用的稳定指令前缀。"""
        if self._work_dir is None or self._instruction_loader is None:
            return ()

        result = self._instruction_loader.load(self._work_dir)
        if result.fingerprint == self._instruction_fingerprint:
            return ()

        self._instruction_fingerprint = result.fingerprint
        self._system_prompt = append_project_instructions(
            self._base_system_prompt,
            result.compiled_text,
        )
        self.last_instruction_diagnostics = result.diagnostics
        return result.diagnostics

    def refresh_memory_context(self, conversation: ConversationManager) -> bool:
        """在安全边界把两个长期记忆目录的索引注入当前对话。

        只在新用户任务或压缩替换 history 后调用；目录 revision 未变化时，
        ConversationManager 会原样保留已有上下文消息。
        """
        if self._memory_manager is None:
            return False
        try:
            context = self._memory_manager.load_context()
        except (MemoryConflict, OSError, ValueError, RuntimeError):
            log.warning("Memory catalog unavailable")
            self._memory_manager.status = {"state": "failed", "error": "storage"}
            return conversation.refresh_memory_context("", -1, -1)
        return conversation.refresh_memory_context(
            context.content,
            context.user_revision,
            context.project_revision,
        )

    # ── Skills 子系统(skills-design.md 0.2 / 0.6 / 5.2) ─────────

    def _refresh_skill_catalog(self) -> None:
        """Task 边界刷新 system prompt 中的 Skill 目录 section(0.2)。

        在 _refresh_project_instructions 之后调用:指令重建会重置 system
        prompt,目录随后重新追加。目录内容未变时 block 已在 prompt 中,
        直接返回——不产生任何字节变化(cache 前缀稳定)。
        """
        if self._skill_loader is None:
            return
        catalog = self._skill_loader.get_catalog_text()
        block = f"<skill-catalog>\n{catalog}\n</skill-catalog>" if catalog else ""
        prompt = self._system_prompt
        if block and block in prompt:
            return
        start = prompt.find("<skill-catalog>")
        if start != -1:
            end = prompt.find("</skill-catalog>", start)
            if end != -1:
                prompt = (
                    prompt[:start] + prompt[end + len("</skill-catalog>") :]
                ).strip()
        if block:
            prompt = f"{prompt}\n\n{block}" if prompt else block
        self._system_prompt = prompt

    def _refresh_agent_catalog(self) -> None:
        """Task 边界刷新 system prompt 中的 agent catalog section(§2.5)。

        在 _refresh_skill_catalog 之后调用;目录内容未变时 block 已在
        prompt 中,直接返回——不产生任何字节变化(cache 前缀稳定)。
        """
        if self._agent_loader is None:
            return
        catalog = self._agent_loader.get_catalog_text()
        block = f"<agent-catalog>\n{catalog}\n</agent-catalog>" if catalog else ""
        prompt = self._system_prompt
        if block and block in prompt:
            return
        start = prompt.find("<agent-catalog>")
        if start != -1:
            end = prompt.find("</agent-catalog>", start)
            if end != -1:
                prompt = (prompt[:start] + prompt[end + len("</agent-catalog>") :]).strip()
        if block:
            prompt = f"{prompt}\n\n{block}" if prompt else block
        self._system_prompt = prompt

    def refresh_active_skills_pin(self, conversation: ConversationManager) -> bool:
        """任务边界/压缩后重钉 <active-skills> 消息(事件式重钉的例行刷新点)。"""
        return conversation.refresh_active_skills_pin(self.active_skills)

    def activate_skill(
        self,
        name: str,
        rendered: str,
        conversation: ConversationManager | None = None,
    ) -> None:
        """写入激活集合并事件式重钉。conversation 缺省用当前会话。"""
        self.active_skills[name] = rendered
        conv = conversation or self._current_conversation
        if conv is not None:
            conv.refresh_active_skills_pin(self.active_skills)

    def clear_active_skills(
        self, conversation: ConversationManager | None = None
    ) -> None:
        """/clear 与 resume 的对齐点(0.4):清空激活集合并摘除钉住消息;
        目录型 Skill 的专属工具按所有权一并注销(0.5)。"""
        if self._tool_registry is not None:
            for name in list(self.active_skills):
                self._tool_registry.unregister_owner(f"skill:{name}")
        self.active_skills.clear()
        self._active_skill_env_dirs.clear()
        conv = conversation or self._current_conversation
        if conv is not None:
            conv.refresh_active_skills_pin(self.active_skills)

    @property
    def has_background_work(self) -> bool:
        manager = getattr(self, "_task_manager", None)
        return bool(manager and manager.active) or any(
            not task.done() for task in self._memory_tasks
        )

    async def stop_background_work(self, *, reset_session: bool = False) -> None:
        manager = getattr(self, "_task_manager", None)
        tasks = tuple(self._memory_tasks)
        for task in tasks:
            task.cancel()
        if manager is not None:
            if reset_session:
                await manager.reset_session()
            else:
                await manager.cancel_and_wait()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def finish_memory(self):
        if self._memory_tasks:
            await asyncio.wait(tuple(self._memory_tasks), timeout=3)

    def _schedule_memory_extraction(self, conversation: ConversationManager, goal="") -> None:
        """最终回复后后台提取记忆，绝不阻塞用户拿到结果。"""
        if self._memory_manager is None or self._spawned:
            return
        if not self._memory_manager.auto_extract:
            return
        snapshot = self._memory_manager._task_snapshot(conversation, goal)
        if not snapshot:
            return
        task = asyncio.create_task(self._memory_manager.extract(self._client, snapshot))
        self._memory_tasks.add(task)
        task.add_done_callback(self._memory_tasks.discard)

    def _build_hook_context(
        self, event_name: str, tool_name: str, tool_args: dict[str, Any] | None,
        message: str = "", error: str = "",
    ) -> HookContext:
        """构造 HookContext 实况快照(hooks-design §6:参数推入,引擎零反向依赖)。

        file_path 复用 permissions/checker.py 的 extract_content(即 _CONTENT_FIELDS
        映射)做预提取——Bash→command、WriteFile→file_path 等。
        """
        args = tool_args or {}
        return HookContext(
            event_name=event_name,
            tool_name=tool_name,
            tool_args=args,
            file_path=extract_content(tool_name, args),
            message=message,
            error=error,
        )

    async def _execute_tool(
        self, tc: ToolCallComplete
    ) -> AsyncIterator[tuple[ToolResult | PermissionRequest, float, bool]]:
        """执行单个工具调用——async generator。

        yield 三种之一：
        1. PermissionRequest — HITL 暂停等用户
        2. (ToolResult, elapsed, is_unknown) — 工具执行结果（最后一次 yield）
        """
        if self._tool_registry is None:
            yield (
                ToolResult(output="no tool registry configured", is_error=True),
                0.0,
                False,
            )
            return

        # 实时进度:后台子 agent/队员的工具活动(主 agent 无 recorder,零开销)
        recorder = self._progress_recorder
        if recorder is not None:
            recorder.record_tool(tc.tool_name, tc.arguments, tc.tool_id)

        tool = self._tool_registry.get(tc.tool_name)
        start = time.monotonic()

        if tool is None:
            log.warning("unknown tool: %s", tc.tool_name)
            yield (
                ToolResult(output=f"Error: unknown tool '{tc.tool_name}'", is_error=True),
                time.monotonic() - start,
                True,  # is_unknown
            )
            return

        if not self._tool_registry.is_enabled(tc.tool_name):
            log.warning("tool disabled: %s", tc.tool_name)
            yield (
                ToolResult(
                    output=f"Error: tool '{tc.tool_name}' is disabled", is_error=True
                ),
                time.monotonic() - start,
                False,
            )
            return

        if getattr(tool, "requires_history_auth", False) and not self._history_search_allowed():
            yield (
                ToolResult(
                    "Error: 当前项目未开启历史会话检索授权，或当前 Agent / 模式不允许主动检索历史会话。",
                    is_error=True, status="failed",
                ),
                time.monotonic() - start,
                False,
            )
            return

        if tc.tool_name == "TaskStop" and not self._command_stop_available():
            yield (
                ToolResult(
                    "Error: 当前没有可停止的后台命令，或当前 Agent 无权停止后台命令。",
                    is_error=True, status="failed",
                ),
                time.monotonic() - start,
                False,
            )
            return

        if getattr(tool, "plan_only", False) and (
            not self._plan_mode or self._spawned or self.is_fork or not self._plan_id
        ):
            yield (
                ToolResult(
                    output=f"Error: 工具 '{tc.tool_name}' 仅在计划模式的主 Agent 中可用",
                    is_error=True,
                ),
                time.monotonic() - start,
                False,
            )
            return

        # ── Skill 工具边界守卫(0.6 执行层强制):激活 Skill 声明了 allowedTools 时,
        # 集合外的工具直接拒绝(系统工具豁免)。守卫排在权限之前——边界属于能力可见性。
        effective = self._effective_allowed_tools()
        if (
            effective is not None
            and tc.tool_name not in effective
            and not getattr(tool, "is_system_tool", False)
        ):
            log.info("skill boundary reject: tool=%s", tc.tool_name)
            yield (
                ToolResult(
                    output=(
                        f"Error: '{tc.tool_name}' 不在当前激活 Skill 的工具边界内"
                        f"(边界: {', '.join(sorted(effective))})"
                    ),
                    is_error=True,
                ),
                time.monotonic() - start,
                False,
            )
            return

        # ── §18.8 重排:Pydantic 校验提前到权限之前,保证权限/日志看到结构正确参数 ──
        try:
            params = tool.params_model.model_validate(tc.arguments)
        except ValidationError as e:
            log.warning(
                "invalid arguments: tool=%s %s",
                tc.tool_name,
                " ".join(str(e).split())[:200],
            )
            yield (
                ToolResult(output=f"Error: invalid arguments: {e}", is_error=True),
                time.monotonic() - start,
                False,
            )
            return
        normalized_args = params.model_dump(exclude_none=True)
        sandbox = getattr(self._permission_checker, "sandbox", None)
        checker = self._permission_checker
        if tc.tool_name == "ReadFile" and str(normalized_args.get("file_path", "")).startswith("memory://"):
            sandbox = copy(sandbox or tool.sandbox)
            if self._memory_manager:
                sandbox.memory_resolver = self._memory_manager.resolve_memory_path
            if checker is not None:
                checker = checker.with_sandbox(sandbox)
        if sandbox is not None:
            sandbox.result_dir = self._session_dir.resolve() if self._session_dir else None
        if isinstance(tool, (FileTool, Glob, Grep)):
            tool = copy(tool)
            if sandbox is not None:
                tool.sandbox = sandbox
            if isinstance(tool, FileTool):
                self._file_state.bind(getattr(self, "_current_conversation", None))
                tool.state = self._file_state
                if self._current_conversation is not None:
                    tool.pending_id = tc.tool_id
                tool.page_limit = min(MAX_OUTPUT_CHARS, getattr(self._compression, "single_char_limit", MAX_OUTPUT_CHARS))

        # ── 权限判定：5 层检查;Skill 专属工具走专用路径(0.5);用 normalized_args ──
        if self._permission_checker is not None:
            if getattr(tool, "is_skill_tool", False):
                if self._permission_checker.mode == PermissionMode.PLAN:
                    decision = Decision(
                        effect="deny",
                        reason="Plan 模式严格只读：Skill 专属工具在计划阶段不可用",
                        layer="plan_deny",
                    )
                else:
                    decision = Decision(
                        effect="allow",
                        reason="Skill 专属工具(激活该 Skill 即已同意)",
                        layer="skill_tool",
                    )
            else:
                decision = checker.check(
                    tool_name=tc.tool_name,
                    category=getattr(tool, "category", "read"),
                    arguments=normalized_args,
                )
            from archcode.operations import diagnostic
            diagnostic(
                "permission", decision.effect, tc.tool_name,
                layer=getattr(decision, "layer", ""),
            )
            if decision.effect == "deny":
                log.info(
                    "permission denied: tool=%s reason=%s",
                    tc.tool_name,
                    decision.reason,
                )
                yield (
                    ToolResult(
                        output=(
                            f"权限拦截: {decision.reason}\n"
                            f"工具 '{tc.tool_name}' 被拒绝执行。"
                        ),
                        is_error=True,
                    ),
                    time.monotonic() - start,
                    False,
                )
                return

        # ── Gate hooks: pre_tool_use(§18.8 步骤 8;只能把 allow 收紧为 deny) ──
        if self._hook_engine is not None:
            gate_ctx = self._build_hook_context(
                "pre_tool_use", tc.tool_name, normalized_args,
            )
            rejection = await self._hook_engine.gate(gate_ctx)
            if rejection is not None:
                log.info(
                    "gate hook reject: tool=%s hook=%s reason=%.80s",
                    tc.tool_name,
                    rejection.hook_id,
                    rejection.reason,
                )
                yield (
                    ToolResult(
                        output=(
                            f"Hook '{rejection.hook_id}' 拦截: {rejection.reason}"
                        ),
                        is_error=True,
                    ),
                    time.monotonic() - start,
                    False,
                )
                return

        # ── HITL ask(§18.8 步骤 9) ──
        if self._permission_checker is not None and decision is not None:
            if decision.effect == "ask":
                # HITL：yield PermissionRequest 出去，等用户回填 future
                future: asyncio.Future = asyncio.Future()
                question = None
                options = None
                multi_select = False
                if tc.tool_name == "AskUserQuestion":
                    args = normalized_args or {}
                    question = args.get("question")
                    options = args.get("options")
                    multi_select = bool(args.get("multi_select", False))
                req = PermissionRequest(
                    tool_name=tc.tool_name,
                    category=getattr(tool, "category", "read"),
                    reason=decision.reason,
                    future=future,
                    question=question,
                    options=options,
                    multi_select=multi_select,
                    target=normalized_args.get("file_path") if tc.tool_name in ("ReadFile", "WriteFile", "EditFile") else None,
                    command=normalized_args.get("command") if tc.tool_name == "Bash" else None,
                )
                yield req
                diagnostic("approval", "asked", tc.tool_name)
                value = await wait_hitl_answer(future, self._abort_event)
                if value is HITL_ABORTED:
                    # 等待回答时用户按了停:写占位结果,循环下一轮开头退出
                    log.info("hitl aborted while waiting: tool=%s", tc.tool_name)
                    diagnostic("approval", "aborted", tc.tool_name)
                    yield (
                        ToolResult(
                            output="[中断] 对话已被用户取消,该确认未获得回答。",
                            is_error=True,
                        ),
                        0.0,
                        False,
                    )
                    return

                # 解析用户决策
                if tc.tool_name == "AskUserQuestion":
                    diagnostic("approval", "answered", tc.tool_name)
                    user_answer = value if value else "用户没选择"
                    yield (
                        ToolResult(
                            output=f"用户选择了: {user_answer}",
                            is_error=False,
                        ),
                        0.0,
                        False,
                    )
                    return
                else:
                    allowed = bool(value)
                    if not allowed:
                        log.info("user denied tool=%s", tc.tool_name)
                        diagnostic("approval", "denied", tc.tool_name)
                        yield (
                            ToolResult(
                                output=f"用户拒绝了工具 '{tc.tool_name}' 的执行请求。",
                                is_error=True,
                            ),
                            0.0,
                            False,
                        )
                        return
                    diagnostic("approval", "allowed", tc.tool_name)
                    # 允许 → 继续执行工具（透传到下面）

        # ── M6 AC-24: SubmitPlan 提交审阅（接入既有 HITL 机制）──────────
        plan_result: ToolResult | None = None
        if tc.tool_name == "SubmitPlan":
            submission = self._prepare_plan_submission(normalized_args)
            if isinstance(submission, ToolResult):
                yield submission, time.monotonic() - start, False
                return
            future: asyncio.Future = asyncio.Future()
            req = PermissionRequest(
                tool_name="SubmitPlan",
                category="read",
                reason=f"请审阅实施计划《{submission['title']}》",
                future=future,
                question=self._plan_review_question(submission),
                options=[
                    {"label": "批准并实施", "value": "approve"},
                    {"label": "提出修改", "value": "revise"},
                    {"label": "暂不执行", "value": "defer"},
                ],
                multi_select=False,
                plan=dict(submission),
            )
            yield req
            diagnostic("approval", "asked", "SubmitPlan")
            value = await wait_hitl_answer(future, self._abort_event)
            if value is HITL_ABORTED:
                diagnostic("approval", "aborted", "SubmitPlan")
                plan_result = ToolResult(
                    "Error: 等待计划审阅时任务被取消，计划文件已保存并保持待审阅状态。",
                    is_error=True,
                )
            else:
                diagnostic("approval", "answered", "SubmitPlan")
                plan_result = self._resolve_plan_submission(submission, value)

        # ── 执行工具(§18.8 步骤 11) ──
        # M6 AC-26: unified budget / cooperative cancellation / outcome status.
        from archcode.tools.base import ToolCancelled, ToolTimeout
        budget = None
        if plan_result is None and not isinstance(tool, Bash):
            from archcode.tool_runtime import budget_for
            if isinstance(tool, (FileTool, Glob, Grep)):
                tool._abort = self._abort_event
            budget = budget_for(tc.tool_name, getattr(tool, "category", "read"))
            if budget is not None and isinstance(tool, (FileTool, Glob, Grep)):
                tool._deadline = time.monotonic() + budget
        try:
            if plan_result is not None:
                result = plan_result
            elif self._abort_event.is_set():
                result = ToolResult("Cancelled before execution", is_error=True, status="cancelled")
            elif tc.tool_name == "Bash" and normalized_args.get("run_in_background"):
                result = await self._run_background_bash(normalized_args, tool_call_id=tc.tool_id)
            elif isinstance(tool, Bash):
                result = await tool.execute(params, abort=self._abort_event)
            elif budget is not None:
                try:
                    result = await asyncio.wait_for(tool.execute(params), timeout=budget + 1.0)
                except ToolCancelled:
                    result = ToolResult(
                        "Error: 工具执行已取消，操作未确认完成，结果不完整。",
                        is_error=True, status="cancelled",
                    )
                except (ToolTimeout, asyncio.TimeoutError):
                    if tc.tool_name.startswith("mcp_"):
                        result = ToolResult(
                            "Error: 外部工具调用超时，结果未知（可能已在远端执行），"
                            "请核对实际状态后再决定是否重试，不要盲目重复调用。",
                            is_error=True, status="outcome_unknown",
                        )
                    elif isinstance(tool, FileTool) and getattr(tool, "category", "") != "read":
                        result = ToolResult(
                            "Error: 文件操作超时，尚未提交修改，原文件保持不变。",
                            is_error=True, status="timed_out",
                        )
                    else:
                        result = ToolResult(
                            "Error: 工具执行超时，结果不完整，请缩小范围或调整参数后重试。",
                            is_error=True, status="timed_out",
                        )
            else:
                try:
                    result = await tool.execute(params)
                except ToolCancelled:
                    if isinstance(tool, FileTool):
                        msg = "Error: 文件操作已取消，未提交修改，原文件保持不变。"
                    else:
                        msg = "Error: 工具执行已取消，结果不完整。"
                    result = ToolResult(msg, is_error=True, status="cancelled")
                except ToolTimeout:
                    if isinstance(tool, FileTool):
                        msg = "Error: 文件操作超时，尚未提交修改，原文件保持不变。"
                    else:
                        msg = "Error: 工具执行超时，结果不完整，请缩小范围后重试。"
                    result = ToolResult(msg, is_error=True, status="timed_out")
        except ValidationError as e:
            result = ToolResult(output=f"Error: invalid arguments: {e}", is_error=True, status="failed")
        except Exception as e:
            result = ToolResult(output=f"Tool execution error: {e}", is_error=True, status="failed")
        if not getattr(result, "status", ""):
            result.status = "failed" if result.is_error else "success"

        # ── observe: post_tool_use / post_tool_use_failure(§18.8 步骤 13) ──
        if self._hook_engine is not None:
            hook_event = (
                "post_tool_use" if not result.is_error else "post_tool_use_failure"
            )
            hook_ctx = self._build_hook_context(
                hook_event, tc.tool_name, normalized_args,
                error=result.output if result.is_error else "",
            )
            await self._hook_engine.observe(hook_event, hook_ctx)

        # Either threshold may require persistence before truncation.
        original = result
        result = self._maybe_persist_or_truncate(tc.tool_id, result, tail=tc.tool_name == "Bash")
        if result is not original and len(result.output) < len(original.output):
            if observe := getattr(self, "_web_compression", None):
                observe("layer1", 1)
        del original

        # 记录 Read 类工具的输出,供压缩后恢复上下文用
        self._record_recovery_data(tool, tc, result)

        # 执行类结果统一在此记(与上方各拦截路径的日志各记一处,不重复)
        if result.is_error:
            log.warning(
                "tool error: %s: %.200s",
                tc.tool_name,
                " ".join(result.output.split()),
            )
        else:
            log.debug("tool ok: %s elapsed=%.2fs", tc.tool_name, time.monotonic() - start)
        # M6 AC-25: advisory repetition reminder (never blocks, never errors).
        try:
            reminder = self._guard.observe(
                tc.tool_name, normalized_args, result.output, bool(result.is_error),
                self._guard_version(tc.tool_name, normalized_args),
            )
            if reminder is not None:
                if reminder["message"] not in result.output:
                    result.output = result.output.rstrip() + "\n\n" + reminder["message"]
                result.guard = {
                    "tool": reminder["tool"], "count": reminder["count"],
                    "level": reminder["level"], "message": reminder["message"],
                }
                diagnostic("guard", "reminder", tc.tool_name,
                           count=reminder["count"], level=reminder["level"])
        except Exception:  # Guard 内部错误不影响工具执行
            log.warning("repetition guard failed", exc_info=False)
        yield result, time.monotonic() - start, False

    def _prepare_plan_submission(self, args: dict[str, Any]):
        """Validate plan file + structured fields and record a review revision."""
        from archcode.plans import REVIEW, plan_content_hash
        store = self._get_plan_store()
        if not self._plan_mode or not self._plan_id or not self._plan_path or store is None:
            return ToolResult(
                "Error: SubmitPlan 仅在计划模式下可用，且需要有效的计划文件。", is_error=True
            )
        ok, why = store.validate(self._plan_id)
        if not ok:
            return ToolResult(
                f"Error: 无法提交计划：{why}。请先完善计划文件 {self._plan_path} 再提交。",
                is_error=True,
            )
        title = str(args.get("title") or "").strip()
        summary = str(args.get("summary") or "").strip()
        raw_steps = args.get("steps") or []
        raw_acc = args.get("acceptance") or []
        steps = [str(item).strip() for item in raw_steps
                 if isinstance(item, str) and str(item).strip()]
        acceptance = [str(item).strip() for item in raw_acc
                      if isinstance(item, str) and str(item).strip()]
        if not title:
            return ToolResult("Error: title 不能为空", is_error=True)
        if len(title) > 200 or len(summary) > 2000:
            return ToolResult("Error: title 或 summary 过长", is_error=True)
        if not steps:
            return ToolResult("Error: steps 至少需要一个实施步骤", is_error=True)
        if len(steps) > 30 or any(len(item) > 500 for item in steps):
            return ToolResult("Error: steps 过多或单个步骤过长（最多 30 步，每步 500 字符）", is_error=True)
        if len(acceptance) > 20 or any(len(item) > 300 for item in acceptance):
            return ToolResult("Error: acceptance 过多或单项过长（最多 20 项，每项 300 字符）", is_error=True)
        rec = store.load(self._plan_id)
        if rec is None:
            return ToolResult("Error: 计划记录不存在，请重新进入计划模式。", is_error=True)
        body = store.read_body(self._plan_id) or ""
        rec.title = title
        rec.summary = summary
        rec.steps = steps
        rec.acceptance = acceptance
        rec.revision = max(0, int(rec.revision or 0)) + 1
        rec.status = REVIEW
        rec.decision = None
        rec.approved_at = None
        rec.content_hash = plan_content_hash(body, rec)
        store.save(rec)
        self._plan_state = REVIEW
        self._notify_plan(kind="plan_submitted")
        return {
            "plan_id": rec.plan_id,
            "revision": rec.revision,
            "content_hash": rec.content_hash,
            "title": title,
            "summary": summary,
            "steps": steps,
            "acceptance": acceptance,
            "path": str(self._plan_path),
        }

    @staticmethod
    def _plan_review_question(sub: dict) -> str:
        lines = [f"审阅实施计划《{sub['title']}》（修订 {sub['revision']}）"]
        if sub.get("summary"):
            lines += ["", sub["summary"]]
        lines += ["", "实施步骤:"]
        lines += [f"{i}. {step}" for i, step in enumerate(sub.get("steps", []), 1)]
        if sub.get("acceptance"):
            lines += ["", f"验收项 {len(sub['acceptance'])} 条"]
        return "\n".join(lines)

    @staticmethod
    def _normalize_plan_decision(value):
        """Map HITL answer (dict / TUI label / bool / free text) to an action."""
        feedback = ""
        action = ""
        if isinstance(value, dict):
            action = str(value.get("action") or "").strip().lower()
            feedback = str(value.get("feedback") or "").strip()
        elif value is True:
            action = "approve"
        elif value is False:
            action = "defer"
        elif isinstance(value, str):
            text = value.strip()
            mapping = {
                "批准并实施": "approve", "批准": "approve", "approve": "approve",
                "提出修改": "revise", "修改": "revise", "revise": "revise",
                "暂不执行": "defer", "暂不": "defer", "defer": "defer",
            }
            if text in mapping:
                action = mapping[text]
            elif text:
                action, feedback = "revise", text
        if action not in ("approve", "revise", "defer"):
            action = "defer" if not feedback else "revise"
        return action, feedback[:4000]

    def _resolve_plan_submission(self, sub: dict, value: Any) -> ToolResult:
        from archcode.plans import APPROVED, DRAFTING, PAUSED, plan_content_hash
        store = self._get_plan_store()
        if store is None or not self._plan_id:
            return ToolResult("Error: 计划存储不可用。", is_error=True)
        rec = store.load(self._plan_id)
        if rec is None or rec.plan_id != sub.get("plan_id"):
            return ToolResult("Error: 计划记录已失效，请重新进入计划模式。", is_error=True)
        action, feedback = self._normalize_plan_decision(value)
        body = store.read_body(rec.plan_id) or ""
        current_hash = plan_content_hash(body, rec)
        stale = bool(rec.content_hash) and current_hash != rec.content_hash
        stamp = int(time.time() * 1000)
        if action == "approve":
            if stale:
                rec.status = DRAFTING
                rec.content_hash = ""
                store.save(rec)
                self._plan_state = DRAFTING
                self._notify_plan(kind="plan_decision")
                return ToolResult(
                    "Error: 计划文件在提交审阅后已被修改，旧批准请求失效。"
                    "请重新调用 SubmitPlan 提交当前计划内容。",
                    is_error=True,
                )
            rec.status = APPROVED
            rec.approved_at = stamp
            rec.decision = {"action": "approve", "feedback": feedback, "at": stamp}
            rec.content_hash = current_hash
            store.save(rec)
            restore_mode = (self._plan_previous_mode or PermissionMode.DEFAULT).value
            self.exit_plan(status="approved")
            self._notify_plan(kind="plan_decision")
            return ToolResult(
                f"用户已批准实施计划《{rec.title}》（plan_id: {rec.plan_id}，revision: {rec.revision}）。\n"
                f"已退出计划模式并恢复权限模式：{restore_mode}。\n"
                f"计划文件：{sub.get('path', '')}\n"
                "请立即按计划开始实施：先读取计划文件确认内容，并用 TodoWrite 跟踪步骤"
                "（每个步骤内容以「1. 」「2. 」编号对应计划步骤）。"
                "修改文件与执行命令仍需遵守当前权限模式与审批规则。",
                is_error=False,
            )
        if action == "revise":
            rec.status = DRAFTING
            rec.decision = {"action": "revise", "feedback": feedback, "at": stamp}
            store.save(rec)
            self._plan_state = DRAFTING
            self._notify_plan(kind="plan_decision")
            if feedback:
                text = (
                    f"用户选择修改计划，反馈意见：\n{feedback}\n\n"
                    f"请保持计划模式只读，修改计划文件 {sub.get('path', '')}，"
                    "完成后再次调用 SubmitPlan 提交审阅。"
                )
            else:
                text = (
                    "用户希望修改计划但尚未给出具体意见。请先询问需要调整的内容"
                    "（可使用 AskUserQuestion），然后在计划模式下修改计划文件并再次调用 SubmitPlan。"
                )
            return ToolResult(text, is_error=False)
        rec.status = PAUSED
        rec.decision = {"action": "defer", "feedback": feedback, "at": stamp}
        store.save(rec)
        restore_mode = (self._plan_previous_mode or PermissionMode.DEFAULT).value
        self._plan_defer = True
        self.exit_plan(status="paused")
        self._notify_plan(kind="plan_decision")
        return ToolResult(
            f"用户选择暂不执行。计划《{rec.title}》已保存（revision {rec.revision}），"
            f"已退出计划模式并恢复权限模式：{restore_mode}。\n"
            "请立即停止当前任务，不要再修改项目文件或继续调用工具；用户可在计划面板中再次审阅并批准。",
            is_error=False,
        )

    def _record_recovery_data(
        self, tool: Any, tc: ToolCallComplete, result: ToolResult
    ) -> None:
        """Record file reads + skill invocations for the recovery attachment.

        File tools record authorized reads or invalidate the old text after a write.
        Skill invocations are recorded for ``recovery_kind == "skill"`` tools
        (LoadSkill), using the rendered prompt from the activation set.

        Failures (network, validation) are NOT recorded — the recovery attachment
        only shows what the model successfully saw.
        """
        if result.is_error or self._tool_registry is None:
            return
        tool_def = self._tool_registry.get(tc.tool_name)
        if tool_def is None:
            return
        args = tc.arguments or {}
        recovery_kind = getattr(tool_def, "recovery_kind", None)
        recovery_key = getattr(tool_def, "recovery_key_arg", None)
        if recovery_kind == "file" and isinstance(tool, FileTool):
            path = args.get(recovery_key)
            if isinstance(path, str) and path.startswith("memory://"):
                return
            if isinstance(path, str) and path and not result.output.startswith("Unchanged;"):
                try:
                    target = tool.sandbox.target(path, read_result=tc.tool_name == "ReadFile")
                    self._recovery_state.track_file(target, tc.tool_name, result.output)
                except (OSError, RuntimeError, ValueError):
                    log.warning("Could not record file recovery metadata")
        if recovery_kind == "skill" and isinstance(args.get(recovery_key or ""), str):
            skill_name = args[recovery_key]
            rendered = self.active_skills.get(skill_name) or result.output
            self._recovery_state.record_skill_invocation(
                skill_name, rendered
            )

    @staticmethod
    def _truncate_tool_result(result: ToolResult) -> ToolResult:
        """工具结果超 MAX_OUTPUT_CHARS 就在尾部加 [TRUNCATED] 标记。

        LLM 看到 [TRUNCATED] 关键字就知道内容被砍,自己会看 schema 找补救方法
        (比如 ReadFile 的 offset/limit)。不写太具体的提示,让模型自己判断。
        """
        if len(result.output) <= MAX_OUTPUT_CHARS:
            return result
        kept = result.output[:MAX_OUTPUT_CHARS]
        full_size = len(result.output)
        return ToolResult(
            output=(
                f"{kept}\n\n"
                f"[TRUNCATED: shown {MAX_OUTPUT_CHARS:,}, full {full_size:,} chars; full output not saved]"
            ),
            is_error=result.is_error,
        )

    def _maybe_persist_or_truncate(
        self, tool_use_id: str, result: ToolResult, *, tail: bool = False
    ) -> ToolResult:
        """Persist before either the configured limit or the inline limit cuts output."""
        content = result.output
        limit = getattr(self._compression, "single_char_limit", SINGLE_RESULT_CHAR_LIMIT)
        if self._session_dir and len(content) > min(limit, MAX_OUTPUT_CHARS):
            # Avoid copying recognizable credentials to a full-output file.
            if re.search(r"(?i)bearer\s+\S{8,}|sk-[\w.-]{12,}|-----BEGIN [\w ]*PRIVATE KEY-----|"
                         r"""(?:api[_-]?key|password|token|secret)["']?\s*[:=]\s*["']?[\w./+-]{8,}""",
                         content):
                return ToolResult("[TRUNCATED: possible credentials; full output not saved. "
                                  "Request a narrower, redacted result.]", result.is_error)
            try:
                fp = store_result(tool_use_id, content, self._session_dir)
            except (ValueError, OSError):
                pass
            else:
                self._replacement_state.replacements[tool_use_id] = str(fp)
                self._replacement_state.seen_ids.add(tool_use_id)
                preview = min(MAX_OUTPUT_CHARS - 512, max(1, getattr(self._compression, "preview_chars", 2000)))
                return ToolResult(
                    make_persisted_preview(content, tool_use_id, fp, preview, tail=tail),
                    is_error=result.is_error,
                )
        if tail and len(content) > MAX_OUTPUT_CHARS:
            half = MAX_OUTPUT_CHARS // 2
            return ToolResult(content[:half] + "\n[TRUNCATED: full output not saved]\n" +
                              content[-half:], result.is_error)
        return self._truncate_tool_result(result)

    async def _execute_batch_parallel(
        self, calls: list[ToolCallComplete]
    ) -> list[tuple[ToolCallComplete, ToolResult, float, bool]]:
        """并发执行同一个 batch 内的所有工具调用。

        HITL 不走并发路径——batch 里只要有 ask 的工具就会被拆成串行，
        不会走到这里。这里只处理纯安全工具的并发。
        """
        import asyncio

        async def run_one(tc: ToolCallComplete) -> tuple[ToolCallComplete, ToolResult, float, bool]:
            # 收集最后一次 yield（必定是 ToolResult，不会有 PermissionRequest）
            final = None
            async for item in self._execute_tool(tc):
                if isinstance(item, PermissionRequest):
                    if not item.future.done():
                        item.future.set_result(False)
                    continue
                final = item
            if final is None:
                return tc, ToolResult(output="no result", is_error=True), 0.0, False
            result, elapsed, is_unknown = final
            if self._progress_recorder is not None:
                self._progress_recorder.finish_tool(tc.tool_id, result.is_error, elapsed, tc, self._work_dir)
            return tc, result, elapsed, is_unknown

        tasks = [run_one(tc) for tc in calls]
        return list(await asyncio.gather(*tasks))

    def auto_compact_threshold(self, context_window: int) -> int | None:
        config = self._compression
        if config is None or not config.enabled:
            return None
        return compute_compact_threshold(
            context_window,
            summary_output_reserve=config.summary_output_reserve,
            auto_safety_margin=config.auto_safety_margin,
            output_tokens=self._max_output_tokens or getattr(self._client, "max_output_tokens", 0) or 0,
        )

    def bind_tool_result_session(self, session_id: str | None) -> None:
        if self._tool_result_root is None or session_id is None:
            return
        if not session_id or session_id in (".", "..") or any(
            separator in session_id for separator in ("/", "\\", ":")
        ):
            raise ValueError("Invalid session ID for tool results")
        directory = self._tool_result_root / f"session-{session_id}"
        if self._session_dir != directory:
            self._file_state = FileState()
            self._session_dir = directory
            self._replacement_state = ContentReplacementState()
            self._recovery_state = RecoveryState()
            self._auto_compact_breaker.record_success()
            self._force_compact_breaker.record_success()

    async def run(
        self,
        user_input: str,
        conversation: ConversationManager,
        *, attachments=None, vision_summary="",
    ) -> AsyncIterator[AgentEvent]:
        client = self._client
        recorder = self._progress_recorder
        from archcode.turns import record as turn_record
        request_options = {}
        if self._max_output_tokens is not None:
            request_options["max_output_tokens"] = self._max_output_tokens
        def report_context() -> None:
            if recorder is not None:
                recorder.record_context(
                    conversation.current_tokens(), client.context_window,
                    request_options.get("max_output_tokens", getattr(client, "max_output_tokens", 4096)),
                )

        instruction_diagnostics = self._refresh_project_instructions()
        if instruction_diagnostics:
            yield InstructionDiagnosticsEvent(diagnostics=instruction_diagnostics)

        self.refresh_memory_context(conversation)
        # Skills:保存当前会话引用(供工具触达重钉)+ Task 边界刷新目录与钉住消息
        self._current_conversation = conversation
        if self._skill_loader and not getattr(self, "_spawned", False):
            self._skill_loader.refresh_if_changed()
            available = self._skill_loader.manifests()
            for name in list(self.active_skills):
                if name not in available:
                    if self._tool_registry is not None:
                        self._tool_registry.unregister_owner(f"skill:{name}")
                    del self.active_skills[name]
                    self._active_skill_env_dirs.pop(name, None)
        self._refresh_skill_catalog()
        self._refresh_agent_catalog()
        self.refresh_active_skills_pin(conversation)
        # 起始封口(§R4):上次 run 留下的悬空 tool_calls 在此自愈,
        # 否则本条消息的第一次 LLM 调用就会被 API 400 拒绝。
        seal_dangling_tool_calls(conversation)
        # SubAgentRunner / fork 已将任务放入历史，空串表示沿用该任务。
        if attachments:
            conversation.add_user(user_input, attachments=attachments, vision_summary=vision_summary)
        elif user_input.strip():
            conversation.add_user(user_input)

        # 日志关联(logging plan):有会话 ID 时重绑 session 列;
        # 子 agent 对话未绑 Session → 不动,保留继承值
        sid = conversation.session_id
        self.bind_tool_result_session(sid)
        if sid:
            from archcode.logctx import set_session_id

            set_session_id(sid)

        task_start = time.monotonic()
        who = "sub" if self._spawned else "main"
        preview = " ".join(user_input.split())[:80]
        log.info("task start: who=%s input=%s", who, preview or "(none)")

        # ── observe: turn_start(hooks-design §3,每 Task 一次) ──
        if self._hook_engine is not None:
            hook_ctx = self._build_hook_context("turn_start", "", {}, message=user_input)
            await self._hook_engine.observe("turn_start", hook_ctx)

        # M6 AC-25: each new user turn starts with a fresh repetition state.
        self._guard.reset()
        self._guard_user_count = self._count_user_messages(conversation)
        # M6 AC-30: per-turn history search query budget resets each new user turn.
        try:
            if self._tool_registry is not None:
                _search_tool = self._tool_registry.get("SessionSearch")
                if _search_tool is not None and hasattr(_search_tool, "reset_turn"):
                    _search_tool.reset_turn()
        except Exception:
            pass
        iteration = 0
        consecutive_unknown = 0
        final_text = ""
        continuation_parts: list[str] = []
        continue_output = False

        def request_conversation() -> ConversationManager:
            if not continue_output:
                return conversation
            request = copy(conversation)
            request.history = [
                *conversation.history,
                Message(role="user", content=(
                    "Resume directly where you stopped. If a tool call was interrupted, "
                    "issue it again in full. Do not repeat previous content."
                )),
            ]
            return request
        # 中断信号:app.py 按 Esc → self._abort_event.set()
        # loop 每轮开头 + 每个 stream 事件点检查 → 立刻退出
        abort = self._abort_event

        from archcode.skills.runtime_env import current_agent_ctx
        _skill_agent_token = current_agent_ctx.set(self)
        try:
            # 封口保护(§R4):整个 ReAct 循环包在 try/finally 里,
            # 无论正常结束、异常还是被消费方取消(GeneratorExit),都保证不留下
            # 悬空的 tool_calls —— 否则该会话之后每条消息都被 API 400 拒绝。
            while True:
                drain = getattr(self, "_steering", None)
                if drain and not abort.is_set():
                    drain(conversation)
                # 用户补充了新的约束(steering/新消息) → 重置无进展判断
                current_user_count = self._count_user_messages(conversation)
                if current_user_count > self._guard_user_count:
                    self._guard.reset()
                    self._guard_user_count = current_user_count
                iteration += 1

                # 用户主动打断:每轮开头检查,避免半路强行 cancel SDK 请求
                if abort.is_set():
                    log.info("task aborted: user cancel (turns=%d)", iteration)
                    yield ErrorEvent(message="[aborted] 用户取消")
                    yield LoopComplete(total_turns=iteration, text=final_text)
                    return

                # 硬上限
                if iteration > self._max_iterations:
                    log.warning("task aborted: max iterations (%d) reached", self._max_iterations)
                    yield ErrorEvent(
                        message=f"Agent reached maximum iterations ({self._max_iterations})"
                    )
                    yield LoopComplete(total_turns=iteration, text=final_text)
                    return

                # 每轮重新注入 plan mode reminder(对话历史可能会污染 LLM 判断)
                # ── 动态上下文注入点(扩展契约)────────────────────────────────
                # 当前只注入 plan reminder 与 MCP 延迟工具提示。长期记忆索引
                # 已在新任务边界/压缩后通过 refresh_memory_context 注入，不能
                # 在这里每个 ReAct iteration 重复追加。
                # 注意:不要动 self._system_prompt(那会破 Anthropic prompt cache),
                # 任何会变的内容都走 conversation.add_system_reminder 这条路。
                # 详细设计见 docs/prompts-design.md。
                if self._plan_mode and self._plan_path is not None:
                    work_dir_str = str(self._work_dir) if self._work_dir else None
                    conversation.add_system_reminder(
                        build_plan_mode_reminder(
                            plan_path=str(self._plan_path),
                            work_dir=work_dir_str,
                            iteration=iteration,
                        )
                    )

                # 长任务中途进度核对（advisory）：提示区分"还有明确步骤"与
                # "关键结果已获得但反复核对"，不按工具或固定次数强制停止。
                progress_reminder = build_progress_reminder(iteration)
                if progress_reminder is not None:
                    conversation.add_system_reminder(progress_reminder)

                # ── 队员邮箱注入(teams §5.3):每轮 Loop 开头 drain 未读消息 ──
                mailbox_drain = getattr(self, "_mailbox_drain", None)
                if mailbox_drain is not None:
                    team_text = mailbox_drain()
                    if team_text:
                        conversation.add_system_reminder(team_text)

                # ── MCP 延迟工具注入(独立于 plan_mode,每轮都注) ────
                if self._tool_registry is not None:
                    deferred_names = []
                    for _name in self._tool_registry.get_deferred_tool_names():
                        _tool = self._tool_registry.get(_name)
                        if getattr(_tool, "requires_history_auth", False) and not self._history_search_allowed():
                            continue
                        deferred_names.append(_name)
                    if deferred_names:
                        conversation.add_system_reminder(
                            "以下工具可通过 ToolSearch 加载(完整 schema 默认不发):\n"
                            + "\n".join(f"  - {n}" for n in deferred_names)
                            + '\n用法:ToolSearch(query="select:name1,name2") 或 '
                            + 'ToolSearch(query="关键词")'
                        )

                # ── 后台任务通知注入(§9.2:fork/后台子 agent 完成回传) ──
                # 每轮 drain TaskManager 通知队列,以 user 消息注入 <task-notification>
                # ——不破坏 tool-pair 配对;经 _background_notifier 回调接线,agent
                # 不反向依赖 agents/ 包(§11)。
                if self._background_notifier is not None:
                    self._background_notifier(conversation)

                # ── 上下文压缩:Layer 1 (单条预算) + Layer 2 (累积阈值) ──
                # 顺序:先轻量(per-message budget),再昂贵(LLM 摘要)
                if (
                    self._compression is not None
                    and self._compression.enabled
                    and self._session_dir is not None
                ):
                    try:
                        replacements = apply_tool_result_budget(
                            conversation=conversation,
                            session_dir=self._session_dir,
                            state=self._replacement_state,
                            single_char_limit=self._compression.single_char_limit,
                            aggregate_char_limit=self._compression.aggregate_char_limit,
                            preview_chars=self._compression.preview_chars,
                            old_result_snip_chars=self._compression.old_result_snip_chars,
                            keep_recent_turns=self._compression.keep_recent_turns,
                        )
                        if any(record.reason == "stale" for record in replacements):
                            self._file_state.reads.clear()
                        observe = getattr(self, "_web_compression", None)
                        if replacements and observe:
                            observe("layer1", len(replacements))
                    except Exception:
                        # Layer 1 失败不能阻塞 agent loop,降级到原样发
                        pass

                    threshold = self.auto_compact_threshold(client.context_window)
                    if threshold is not None and conversation.current_tokens() >= threshold:
                        # Layer 2: 摘要
                        # 用 on_started 回调:真正开始调 LLM 才标记 started,
                        # auto_compact 跑完后才 yield CompactStarted,避免
                        # 「阈值过但 to_summarize 空」时短暂挂 widget
                        progress_chars = [0]
                        started_flag: list[str] = []  # 长度=1 表示 started 已触发

                        def _on_progress(delta: str) -> None:
                            progress_chars[0] += len(delta)

                        def _on_started() -> None:
                            if not started_flag:
                                started_flag.append("started")
                                if recorder is not None:
                                    report_context()
                                    recorder.start_compression("auto")
                                if observe := getattr(self, "_web_compression", None):
                                    observe("auto")

                        try:
                            tool_schemas = self._tool_schemas()
                            event = await auto_compact(
                                conversation=conversation,
                                client=client,
                                context_window=client.context_window,
                                session_dir=self._session_dir,
                                recovery=self._recovery_state,
                                tool_schemas=tool_schemas,
                                breaker=self._auto_compact_breaker,
                                manual=False,
                                auto_threshold=threshold,
                                keep_recent_turns=self._compression.keep_recent_turns,
                                keep_recent_tokens=self._compression.keep_recent_tokens,
                                keep_max_tokens=self._compression.keep_max_tokens,
                                min_keep_turns=self._compression.min_keep_turns,
                                min_summarize_prefix_tokens=self._compression.min_summarize_prefix_tokens,
                                recovery_file_limit=self._compression.recovery_file_limit,
                                recovery_tokens_per_file=self._compression.recovery_tokens_per_file,
                                recovery_skills_budget=self._compression.recovery_skills_budget,
                                recovery_tokens_per_skill=self._compression.recovery_tokens_per_skill,
                                max_retries=self._compression.max_summary_retries,
                                on_text_delta=_on_progress,
                                on_started=_on_started,
                            )
                            if recorder is not None and started_flag:
                                recorder.finish_compression(conversation.current_tokens(), isinstance(event, CompactEvent))
                            from archcode.operations import diagnostic as _diag
                            if isinstance(event, CompactEvent):
                                _diag("compression", "success", "auto",
                                      before=conversation.current_tokens())
                            elif isinstance(event, str):
                                _diag("compression", "failed", "auto", code=event[:120])
                            else:
                                _diag("compression", "skipped", "auto")
                            # 只在 started_flag 非空时才发任何进度事件
                            if started_flag:
                                yield CompactStarted(mode="auto")
                                if progress_chars[0] > 0:
                                    yield CompactProgress(
                                        delta="",
                                        total_chars=progress_chars[0],
                                    )
                            if isinstance(event, str):
                                # 失败 / 熔断 → 注入 system_reminder 让模型看到
                                conversation.add_system_reminder(
                                    f"[compression] {event}"
                                )
                                if started_flag:
                                    yield CompactFinished(
                                        success=False, error=event
                                    )
                            elif event is None:
                                # 阈值过但 to_summarize 空 — Widget 没挂,啥也不发
                                pass
                            elif isinstance(event, CompactEvent):
                                self.refresh_memory_context(conversation)
                                self.refresh_active_skills_pin(conversation)
                                snippet = event.summary[:200].replace("\n", " ")
                                yield CompactFinished(
                                    success=True,
                                    dropped=event.dropped_messages,
                                    summary_preview=snippet,
                                )
                        except Exception as e:
                            if recorder is not None:
                                recorder.finish_compression(conversation.current_tokens(), False)
                            # 摘要异常不能阻塞 agent loop
                            msg = f"自动压缩异常: {type(e).__name__}: {e}"
                            conversation.add_system_reminder(f"[compression] {msg}")
                            if started_flag:
                                yield CompactStarted(mode="auto")
                                yield CompactFinished(success=False, error=msg)

                report_context()

                # 构造 LLM 响应收集器
                # ``result_collector`` 在 force-compact 重试成功后会被替换为新收集器
                # 这样下游 (record_usage_anchor / add_assistant_message) 读的就是
                # 重试那次的 response。
                self._file_state.accept_pages(conversation)
                result_collector = StreamCollector(emit_tool_uses=False)

                try:
                    stream_iter = result_collector.consume(
                        client.stream(
                            request_conversation(),
                            system=self._system_prompt,
                            tools=self._tool_schemas(),
                            **request_options,
                        )
                    )
                    async with aclosing(stream_iter):
                        while True:
                            # 每 yield 一次前检查 abort — 取消的话立刻 break,
                            # 不会把 StreamEnd / partial text 加进 conversation
                            if abort.is_set():
                                break
                            try:
                                event = await anext(stream_iter)
                            except StopAsyncIteration:
                                break
                            yield event
                            if abort.is_set():
                                break

                except LLMError as e:
                    # prompt 超出窗口 → 触发 force-compact 重试一次
                    if (
                        not result_collector.emitted
                        and not isinstance(e, (AuthenticationError, RateLimitError, NetworkError, TemporaryError))
                        and self._compression is not None
                        and self._compression.enabled
                        and self._session_dir is not None
                        and is_prompt_too_long_error(e)
                    ):
                        # 仅在 force_compact 真要调 LLM 时,才向 UI 发 Started
                        # (跟 auto_compact 保持一致:熔断 / 空 history / 空 to_summarize 都跳过)
                        force_progress_chars = [0]
                        force_started_flag: list[str] = []

                        def _on_force_progress(delta: str) -> None:
                            force_progress_chars[0] += len(delta)

                        def _on_force_started() -> None:
                            if not force_started_flag:
                                force_started_flag.append("started")
                                if recorder is not None:
                                    report_context()
                                    recorder.start_compression("force")
                                if observe := getattr(self, "_web_compression", None):
                                    observe("force")

                        try:
                            tool_schemas = self._tool_schemas()
                            compact_event = await force_compact(
                                conversation=conversation,
                                client=client,
                                context_window=client.context_window,
                                session_dir=self._session_dir,
                                recovery=self._recovery_state,
                                tool_schemas=tool_schemas,
                                breaker=self._force_compact_breaker,
                                keep_recent_turns=self._compression.keep_recent_turns,
                                keep_recent_tokens=self._compression.keep_recent_tokens,
                                keep_max_tokens=self._compression.keep_max_tokens,
                                min_keep_turns=self._compression.min_keep_turns,
                                min_summarize_prefix_tokens=self._compression.min_summarize_prefix_tokens,
                                recovery_file_limit=self._compression.recovery_file_limit,
                                recovery_tokens_per_file=self._compression.recovery_tokens_per_file,
                                recovery_skills_budget=self._compression.recovery_skills_budget,
                                recovery_tokens_per_skill=self._compression.recovery_tokens_per_skill,
                                max_retries=self._compression.max_summary_retries,
                                on_text_delta=_on_force_progress,
                                on_started=_on_force_started,
                            )
                            if recorder is not None and force_started_flag:
                                recorder.finish_compression(conversation.current_tokens(), isinstance(compact_event, CompactEvent))
                            from archcode.operations import diagnostic as _diag
                            if isinstance(compact_event, CompactEvent):
                                _diag("compression", "success", "force")
                            elif isinstance(compact_event, str):
                                _diag("compression", "failed", "force", code=compact_event[:120])
                            else:
                                _diag("compression", "skipped", "force")
                            # 仅在真的进 LLM 之后,才把 Started/Progress 事件投出去
                            if force_started_flag:
                                yield CompactStarted(mode="force")
                                if force_progress_chars[0] > 0:
                                    yield CompactProgress(
                                        delta="",
                                        total_chars=force_progress_chars[0],
                                    )
                            if isinstance(compact_event, CompactEvent):
                                self.refresh_memory_context(conversation)
                                self.refresh_active_skills_pin(conversation)
                                snippet = compact_event.summary[:200].replace("\n", " ")
                                if force_started_flag:
                                    yield CompactFinished(
                                        success=True,
                                        dropped=compact_event.dropped_messages,
                                        summary_preview=snippet,
                                    )
                                # 重试一次
                                report_context()
                                retry_collector = StreamCollector(emit_tool_uses=False)
                                try:
                                    retry_stream = retry_collector.consume(
                                        client.stream(
                                            request_conversation(),
                                            system=self._system_prompt,
                                            tools=self._tool_schemas(),
                                            **request_options,
                                        )
                                    )
                                    async with aclosing(retry_stream):
                                        async for event in retry_stream:
                                            if abort.is_set():
                                                break
                                            yield event
                                            if abort.is_set():
                                                break
                                    result_collector = retry_collector
                                except LLMError as retry_error:
                                    # 重试仍失败 → 走错误路径
                                    log.error(
                                        "LLM error: %s (retry after force-compact)",
                                        retry_error,
                                        exc_info=True,
                                    )
                                    yield ErrorEvent(message=str(retry_error))
                                    yield LoopComplete(
                                        total_turns=iteration, text=final_text
                                    )
                                    return
                            else:
                                # force_compact 也挂了(熔断 / 空 history / 空 to_summarize / 摘要失败)
                                err_msg = (
                                    compact_event
                                    if isinstance(compact_event, str)
                                    else "未知失败"
                                )
                                log.warning("force-compact failed: %s", err_msg)
                                if force_started_flag:
                                    yield CompactFinished(success=False, error=err_msg)
                                yield ErrorEvent(
                                    message=f"[force-compact 失败] {err_msg}"
                                )
                                yield LoopComplete(
                                    total_turns=iteration, text=final_text
                                )
                                return
                        except Exception as fc_err:
                            if recorder is not None:
                                recorder.finish_compression(conversation.current_tokens(), False)
                            fc_msg = f"[force-compact 异常] {type(fc_err).__name__}: {fc_err}"
                            log.warning("force-compact failed: %s", fc_msg)
                            if force_started_flag:
                                yield CompactStarted(mode="force")
                                yield CompactFinished(success=False, error=fc_msg)
                            yield ErrorEvent(message=fc_msg)
                            yield LoopComplete(total_turns=iteration, text=final_text)
                            return
                    else:
                        log.error("LLM error: %s", e, exc_info=True)
                        yield ErrorEvent(message=str(e))
                        yield LoopComplete(total_turns=iteration, text=final_text)
                        return
                except Exception as e:
                    log.error("unexpected error in agent loop: %s", e, exc_info=True)
                    yield ErrorEvent(message=str(e))
                    yield LoopComplete(total_turns=iteration, text=final_text)
                    return

                # 从收集器取 tool_calls
                tool_calls = result_collector.response.tool_calls

                # 向 UI 报告本轮实际用量。Conversation 的 usage anchor 要等
                # assistant 消息写入 history 后再建立，避免下一轮重复估算输出。
                log.info(
                    "llm call: turn=%d in=%d out=%d cache_read=%d stop=%s",
                    iteration,
                    result_collector.response.input_tokens,
                    result_collector.response.output_tokens,
                    result_collector.response.cache_read,
                    result_collector.response.stop_reason,
                )
                # 运行计量:每轮累计(后台任务进度实时更新 + 收尾快照的数据源)
                self.total_input_tokens += result_collector.response.input_tokens
                self.total_output_tokens += result_collector.response.output_tokens
                if self._progress_recorder is not None:
                    self._progress_recorder.record_usage(
                        self.total_input_tokens, self.total_output_tokens,
                        result_collector.response.cache_read, result_collector.response.cache_creation,
                    )
                from archcode.turns import record_client_usage
                record_client_usage(
                    self._client, result_collector.response,
                    "sub" if self._spawned else "main",
                )
                yield UsageEvent(
                    input_tokens=result_collector.response.input_tokens,
                    output_tokens=result_collector.response.output_tokens,
                    cache_read=result_collector.response.cache_read,
                    cache_creation=result_collector.response.cache_creation,
                )

                # A length stop can leave tool arguments incomplete.
                if result_collector.response.stop_reason == "max_tokens":
                    partial = result_collector.response.text
                    if partial:
                        conversation.add_assistant_message(partial)
                        continuation_parts.append(partial)
                        final_text = "".join(continuation_parts)
                    conversation.record_usage_anchor(
                        result_collector.response.input_tokens,
                        result_collector.response.output_tokens,
                        result_collector.response.cache_read,
                        result_collector.response.cache_creation,
                    )
                    if not partial.strip():
                        yield ErrorEvent(message="模型已达到输出上限，且未生成可续写的正文。")
                        yield LoopComplete(total_turns=iteration, text=final_text)
                        return
                    continue_output = True
                    yield RetryEvent(reason="max_tokens continuation")
                    continue

                continue_output = False
                final_text = "".join(continuation_parts) + result_collector.response.text

                # 无 tool_calls → 本轮结束，退出循环
                if not tool_calls:
                    conv_thinking = [
                        ThinkingBlock(thinking=tb.thinking, signature=tb.signature)
                        for tb in result_collector.response.thinking_blocks
                    ]
                    conversation.add_assistant_message(
                        result_collector.response.text,
                        thinking_blocks=conv_thinking or None,
                        completes_user_turn=True,
                    )
                    conversation.record_usage_anchor(
                        result_collector.response.input_tokens,
                        result_collector.response.output_tokens,
                        result_collector.response.cache_read,
                        result_collector.response.cache_creation,
                    )
                    if drain and not abort.is_set() and drain(conversation):
                        continue
                    # ── observe: turn_end(hooks-design §3,每 Task 一次) ──
                    if self._hook_engine is not None:
                        hook_ctx = self._build_hook_context(
                            "turn_end", "", {}, message=final_text,
                        )
                        await self._hook_engine.observe("turn_end", hook_ctx)
                    log.info(
                        "task complete: who=%s turns=%d elapsed=%.1fs",
                        who,
                        iteration,
                        time.monotonic() - task_start,
                    )
                    yield TurnComplete(turn=iteration)
                    if user_input.strip() and final_text.strip() and not abort.is_set():
                        self._schedule_memory_extraction(conversation, user_input)
                    yield LoopComplete(total_turns=iteration, text=final_text)
                    return

                # 有 tool_calls → 记录 assistant 回复（含 tool_uses）
                uses = [
                    ToolUseBlock(
                        tool_use_id=tc.tool_id,
                        tool_name=tc.tool_name,
                        arguments=tc.arguments,
                    )
                    for tc in tool_calls
                ]
                conv_thinking = [
                    ThinkingBlock(thinking=tb.thinking, signature=tb.signature)
                    for tb in result_collector.response.thinking_blocks
                ]
                conversation.add_assistant_message(
                    result_collector.response.text,
                    tool_uses=uses,
                    thinking_blocks=conv_thinking or None,
                )
                conversation.record_usage_anchor(
                    result_collector.response.input_tokens,
                    result_collector.response.output_tokens,
                    result_collector.response.cache_read,
                    result_collector.response.cache_creation,
                )

                for call in tool_calls:
                    yield ToolUseEvent(
                        tool_name=call.tool_name,
                        tool_id=call.tool_id,
                        arguments=call.arguments,
                    )

                # 执行工具分组：同一 batch 可并发，不同 batch 串行
                tool_results: list[ToolResultBlock] = []
                batches = partition_tool_calls(tool_calls, self._tool_registry)

                for batch in batches:
                    if batch.concurrent and len(batch.calls) > 1:
                        # 并发执行
                        batch_results = await self._execute_batch_parallel(batch.calls)
                        for tc, result, elapsed, is_unknown in batch_results:
                            if is_unknown:
                                consecutive_unknown += 1
                            else:
                                consecutive_unknown = 0

                            block = ToolResultBlock(
                                tool_use_id=tc.tool_id,
                                content=result.output,
                                is_error=result.is_error,
                            )
                            tool_results.append(block)
                            turn_record("tool", name=tc.tool_name, uid=tc.tool_id, failed=result.is_error, elapsed=elapsed)
                            yield ToolResultEvent(
                                tool_id=tc.tool_id,
                                tool_name=tc.tool_name,
                                output=result.output,
                                is_error=result.is_error,
                                elapsed=elapsed,
                                guard=getattr(result, "guard", None),
                                status=getattr(result, "status", "") or "",
                            )
                    else:
                        # 串行执行：async for 处理 _execute_tool 的 yield
                        for tc in batch.calls:
                            result = None
                            elapsed = 0.0
                            is_unknown = False
                            async for item in self._execute_tool(tc):
                                if isinstance(item, PermissionRequest):
                                    # HITL: yield 给 app.py 处理（app 端 set_result 后解除）
                                    yield item
                                    continue
                                result, elapsed, is_unknown = item
                                if self._progress_recorder is not None:
                                    self._progress_recorder.finish_tool(tc.tool_id, result.is_error, elapsed, tc, self._work_dir)

                            if result is None:
                                # 工具被取消 / 没结果
                                continue

                            if is_unknown:
                                consecutive_unknown += 1
                            else:
                                consecutive_unknown = 0

                            block = ToolResultBlock(
                                tool_use_id=tc.tool_id,
                                content=result.output,
                                is_error=result.is_error,
                            )
                            tool_results.append(block)
                            turn_record("tool", name=tc.tool_name, uid=tc.tool_id, failed=result.is_error, elapsed=elapsed)
                            yield ToolResultEvent(
                                tool_id=tc.tool_id,
                                tool_name=tc.tool_name,
                                output=result.output,
                                is_error=result.is_error,
                                elapsed=elapsed,
                                guard=getattr(result, "guard", None),
                                status=getattr(result, "status", "") or "",
                            )

                # 连续未知工具超过 3 次 → 退出
                if consecutive_unknown >= 3:
                    log.warning("task aborted: too many consecutive unknown tool calls")
                    yield ErrorEvent(
                        message="Agent terminated: too many consecutive unknown tool calls"
                    )
                    yield LoopComplete(total_turns=iteration, text=final_text)
                    return

                # 将 tool results 写回对话，进入下一轮
                conversation.add_tool_results_message(tool_results)
                yield TurnComplete(turn=iteration)
                if self._plan_defer:
                    # 用户选择“暂不执行”：结束当前模型执行，不继续调用模型
                    self._plan_defer = False
                    conversation.add_assistant_message(
                        "已将计划暂存，尚未开始实施。可在计划面板中再次审阅并批准。",
                        completes_user_turn=True,
                    )
                    yield LoopComplete(
                        total_turns=iteration,
                        text="已将计划暂存，尚未开始实施。可在计划面板中再次审阅并批准。",
                    )
                    return
        finally:
            current_agent_ctx.reset(_skill_agent_token)
            seal_dangling_tool_calls(conversation)
            report_context()

    async def run_to_completion(
        self,
        user_input: str,
        conversation: ConversationManager,
    ) -> str:
        result = ""
        async with aclosing(self.run(user_input, conversation)) as events:
            async for event in events:
                if isinstance(event, PermissionRequest):
                    if not event.future.done():
                        event.future.set_result(False)
                elif isinstance(event, LoopComplete):
                    result = event.text
                elif isinstance(event, ErrorEvent):
                    raise RuntimeError(event.message)
        return result
