"""后台任务管理(sub-agent-design §8.2)。

一个后台任务 = 一个 BackgroundTask 实例,统一由 TaskManager 管理——类比
操作系统的进程表/任务队列:launch 登记 → 运行 → 完成/失败 → 通知回收。
通知经内部队列交主循环 drain 后注入 <task-notification>(§9.2)。

异常保护(§8.2):子 agent 崩溃只把 status 置 failed,不影响主程序;
通知在 finally 里发——无论成败,主 agent 永远知道结局。
cancel 字段/方法供延后的 ESC 手动切换与 adoptRunning 使用(§8.1/8.3)。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from archcode.logctx import task_scope, safe_preview
from archcode.turns import record as turn_record

log = logging.getLogger(__name__)


@dataclass
class ProgressInfo:
    """任务进度(§8.2:工具调用次数、token 消耗、最近活动)——TaskGet 的数据源。"""

    tool_call_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    current_tool: str = ""
    usage_known: bool = False
    last_activity: str = ""
    context: dict[str, Any] | None = None


def describe_tool_call(tool_name: str, args: dict[str, Any] | None) -> str:
    """工具调用的人读一句话摘要(任务面板"此刻在干嘛"/TaskGet 用)。"""
    args = args or {}

    def _short(value: str, limit: int = 48) -> str:
        return value if len(value) <= limit else value[: limit - 1] + "…"

    path = str(args.get("file_path") or args.get("path") or "").strip()
    if tool_name in ("ReadFile", "WriteFile", "EditFile") and path:
        verb = {"ReadFile": "读取", "WriteFile": "写入", "EditFile": "编辑"}[tool_name]
        from pathlib import Path as _P

        return f"{verb} {_short(_P(path).name or path)}"
    if tool_name == "Bash":
        return f"运行 {_short(str(args.get('command', '')).strip() or '(空命令)')}"
    if tool_name in ("Grep", "Glob"):
        return f"搜索 {args.get('pattern', '')}"
    if tool_name == "Agent":
        return f"派发 {args.get('description') or args.get('subagent_type') or '子任务'}"
    if tool_name == "SendMessage":
        return f"发消息给 {args.get('to', '')}"
    if tool_name in ("TaskCreate", "TaskUpdate", "TaskGet", "TaskList"):
        return f"{tool_name} {str(args.get('task_id') or args.get('subject') or '')}".strip()
    return tool_name


class ProgressRecorder:
    """后台任务(队员/子 agent)运行中的实时进度记录器。

    挂在子 Agent 的 `_progress_recorder` 上:agent._execute_tool 入口喂工具
    调用,用量在每轮 UsageEvent 处累计;launch 后把 `BackgroundTask.progress`
    重绑到 recorder.info(同一对象双引用),/api/tasks 与 TaskGet 读它即实时。
    单事件循环内更新,不加锁;/api/tasks 是 sync endpoint(线程池读),CPython
    下 int/str 赋值原子,最坏读到上一次的值,可接受。
    """

    def __init__(self) -> None:
        self.activity_sink = None  # M7 AC-35: 终态活动回调（Web 装配时注入）
        self.info = ProgressInfo()
        self.bg = None

    def bind_task(self, bg: "BackgroundTask") -> None:
        """把 BackgroundTask.progress 换成 recorder 持有的实例(保留已有累计)。"""
        self.info.tool_call_count = bg.progress.tool_call_count or self.info.tool_call_count
        self.info.input_tokens = bg.progress.input_tokens or self.info.input_tokens
        self.info.output_tokens = bg.progress.output_tokens or self.info.output_tokens
        self.info.last_activity = self.info.last_activity or bg.progress.last_activity
        bg.progress = self.info
        self.bg = bg

    def record_tool(self, tool_name: str, args: dict[str, Any] | None, tool_id: str = "") -> None:
        if self.bg:
            self.bg.phase = "tool_running"
        self.info.tool_call_count += 1
        self.info.last_activity = describe_tool_call(tool_name, args)
        self.info.current_tool = tool_name

        if self.bg and self.bg.activity:
            label = self.info.last_activity if tool_name in ("ReadFile", "WriteFile", "EditFile") else tool_name
            self.bg.activity.step(self.bg.id, id=tool_id, label=label[:160], status="running")

    def finish_tool(self, tool_id, failed, elapsed, tc=None, work_dir=None):
        if self.bg:
            self.bg.phase = "generating"
        if not self.bg or not self.bg.activity:
            return
        store = self.bg.activity
        if not failed and tc is not None and tc.tool_name in ("ReadFile", "WriteFile", "EditFile"):
            store.tool_file(tc.tool_name, (tc.arguments or {}).get("file_path"), work_dir)
        store.step(self.bg.id, id=tool_id, status="failed" if failed else "completed", elapsed=elapsed)

    def record_context(self, tokens: int, window: int, output_limit: int) -> None:
        if self.info.context is None:
            self.info.context = {"auto_count": 0, "force_count": 0, "history": []}
        self.info.context.update(tokens=tokens, window=window, output_limit=output_limit)

    def start_compression(self, mode: str) -> None:
        if self.bg:
            self.bg.phase = "compressing"
        context = self.info.context
        context["running"] = {"mode": mode, "before_tokens": context["tokens"]}
        self._publish_context()

    def finish_compression(self, tokens: int, success: bool) -> None:
        context = self.info.context
        if self.bg:
            self.bg.phase = "generating"
        pending = context.pop("running", None) if context else None
        if not pending:
            return
        if success:
            context[pending["mode"] + "_count"] += 1
        context["tokens"] = tokens
        context["history"].append({**pending, "after_tokens": tokens, "success": success})
        del context["history"][:-20]
        self._publish_context()

    def _publish_context(self) -> None:
        if self.bg and self.bg.activity:
            self.bg.activity.task_context(self.bg.id, self.info.context)

    def record_usage(self, input_tokens: int, output_tokens: int, cache_read=0, cache_creation=0) -> None:
        """累计制:agent 每轮把自身累计总量传入(非增量)。"""
        self.info.cache_read += cache_read
        self.info.cache_creation += cache_creation
        self.info.usage_known = self.info.usage_known or bool(input_tokens or output_tokens or cache_read or cache_creation)
        self.info.input_tokens = input_tokens
        self.info.output_tokens = output_tokens


@dataclass
class BackgroundTask:
    """一个后台任务的完整生命周期记录(§8.2 结构图)。"""

    id: str
    name: str
    agent: Any  # 提供 async run_to_completion(task: str) -> str(T7 的子 agent 包装)
    task: str
    status: str = "running"  # running / completed / failed / cancelled
    result: str = ""
    start_time: float = field(default_factory=time.monotonic)
    end_time: float | None = None
    cancel: Callable[[], None] | None = None  # 延后的 ESC / 超时转换使用(§8.1/8.3)
    progress: ProgressInfo = field(default_factory=ProgressInfo)
    activity: Any = field(default=None, repr=False)
    phase: str = "queued"
    stopping: bool = False
    retries: int = 0
    wait_reason: str = ""
    wait_until: float = 0
    wait_started: float = 0
    waited: float = 0
    worktree: str = ""
    turn_id: str = ""       # M7 AC-38: 归属轮次（批量停止用）
    retry_of: str = ""      # M7 AC-44: 显式重试链（前序 task id）
    attempt: int = 1        # 第几次尝试

    def update_wait(self, reason, wait):
        now = time.monotonic()
        if self.wait_started:
            self.waited += now - self.wait_started
        self.wait_started = now if reason else 0
        self.wait_until = now + wait
        if "重试" in reason:
            self.retries += 1
            self.phase = "retrying"
            reason = f"第 {self.retries} 次重试"
        else:
            self.phase = ("rate_limited" if "限流" in reason else
                          "waiting_model" if reason else "generating")
        self.wait_reason = reason

    def snapshot(self, runner):
        self.update_wait("", 0)
        self.phase = "finalizing"
        self.worktree = getattr(runner, "worktree_note", "")
        for key in ("input_tokens", "output_tokens"):
            if not getattr(self.progress, key):
                setattr(self.progress, key, int(getattr(runner, "total_" + key, 0) or 0))


async def _foreground(runner, task, parent_abort, bg):
    """A foreground delegation belongs to this turn. Detached runners never use this signal."""
    if parent_abort is None:
        return await runner.run_to_completion(task)
    run = asyncio.create_task(runner.run_to_completion(task))
    stop = asyncio.create_task(parent_abort.wait())
    try:
        done, _ = await asyncio.wait((run, stop), return_when=asyncio.FIRST_COMPLETED)
        if run in done:
            return run.result()
        bg.stopping = True
        abort = getattr(getattr(runner, "agent", None), "_abort_event", None)
        if abort is not None:
            abort.set()
        if bg.phase in ("tool_running", "finalizing"):
            await asyncio.wait((run,), timeout=2)
        raise RuntimeError("[aborted] 前台子任务已停止")
    finally:
        stop.cancel()
        if not run.done():
            run.cancel()
        await asyncio.gather(run, stop, return_exceptions=True)



class TaskManager:
    """全部后台任务的生命周期管理(§8.2)。launch 是核心入口。"""

    def __init__(self) -> None:
        self.activity = None
        self._tasks: dict[str, BackgroundTask] = {}
        self._notify_queue: asyncio.Queue[str] = asyncio.Queue()
        self._async_tasks: dict[str, asyncio.Task[None]] = {}

    @property
    def active(self) -> bool:
        return any(not task.done() for task in self._async_tasks.values())

    async def cancel_and_wait(self) -> None:
        while self._async_tasks:
            tasks = tuple(self._async_tasks.values())
            for task_id in tuple(self._async_tasks):
                self.cancel(task_id)
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.sleep(0)

    async def reset_session(self) -> None:
        await self.cancel_and_wait()
        self.drain_notifications()
        self._tasks.clear()

    async def observe_foreground(self, runner, task: str, name: str, role: str, parent_abort=None):
        from archcode.llm.scheduler import report
        bg = BackgroundTask(id=uuid.uuid4().hex[:8], name=name, task=task, agent=runner)
        if hasattr(runner, "agent"):
            recorder = ProgressRecorder()
            recorder.bind_task(bg)
            runner.agent._progress_recorder = recorder
        model = getattr(getattr(runner, "agent", None), "_client", None)
        model = getattr(model, "model", "") or ""
        if self.activity:
            self.activity.start(bg, role, model)
        turn_record("child", child=bg.id, role=role, name=bg.name, model=model)
        token = report.set(bg.update_wait)
        try:
            with task_scope(bg.id):
                bg.phase = "generating"
                bg.result = await _foreground(runner, task, parent_abort, bg)
            bg.status = "completed"
            return bg.result
        except asyncio.CancelledError:
            bg.status = "cancelled"
            raise
        except Exception as exc:
            bg.status = "cancelled" if bg.stopping else "failed"
            bg.result = safe_preview(exc, 500)
            raise
        finally:
            turn_record("child_end", child=bg.id, status=bg.status)
            report.reset(token)
            bg.snapshot(runner)
            bg.end_time = time.monotonic()
            if bg.activity:
                bg.activity.finish(bg)

    def launch(self, agent: Any, task: str, name: str = "", *, role: str = "Agent",
               retry_of: str = "") -> str:
        """登记并以后台协程启动一个任务;立即返回 task_id(§8.2)。

        `agent` 需提供 `async run_to_completion(task: str) -> str`
        (T7 的子 agent 包装对象;测试用 Fake)。
        """
        task_id = uuid.uuid4().hex[:8]
        bg = BackgroundTask(id=task_id, name=name or task_id, agent=agent, task=task)
        # M7 AC-38/44: 轮次归属与显式重试链（仅明确传入 retry_of 才合并）
        from archcode.turns import current as _turn_current
        _turn = _turn_current.get()
        bg.turn_id = getattr(_turn, "id", "") if _turn is not None else ""
        if retry_of:
            prev = self._tasks.get(retry_of)
            if prev is not None:
                bg.retry_of = retry_of
                bg.attempt = int(getattr(prev, "attempt", 1)) + 1
        self._tasks[task_id] = bg
        log.info("bg task launched: id=%s name=%s", task_id, bg.name)
        model = getattr(getattr(agent, "agent", agent), "_client", None)
        model = getattr(model, "model", "") or ""
        turn_record("child", child=bg.id, role=role, name=bg.name, model=model)
        async_task = asyncio.create_task(self._run_background(task_id))
        self._async_tasks[task_id] = async_task
        bg.cancel = lambda: self.cancel(task_id)
        if isinstance(agent, SubAgentRunner) and not getattr(agent.agent, "_progress_recorder", None):
            recorder = ProgressRecorder()
            agent.agent._progress_recorder = recorder
            recorder.bind_task(bg)
        if self.activity:
            self.activity.start(bg, role, model)

        # Cancellation before entering _run_background skips its finally block.
        def before_start_cancelled(done):
            if done.cancelled() and bg.end_time is None:
                bg.status, bg.result = "cancelled", "Task was cancelled"
                bg.end_time = time.monotonic()
                bg.agent = None
                bg.cancel = None
                self._async_tasks.pop(task_id, None)
                if bg.activity:
                    bg.activity.finish(bg)
                self._notify_queue.put_nowait(task_id)

        async_task.add_done_callback(before_start_cancelled)
        return task_id

    async def _run_background(self, task_id: str) -> None:
        bg = self._tasks.get(task_id)
        if bg is None:
            return
        with task_scope(task_id):  # 关联列:本任务协程内的日志行都带 task id
            try:
                from archcode.llm.scheduler import report
                report.set(bg.update_wait)
                bg.phase = "generating"
                bg.result = await bg.agent.run_to_completion(bg.task)
                bg.status = "cancelled" if bg.stopping else "completed"
            except asyncio.CancelledError:
                bg.status = "cancelled"
                bg.result = "Task was cancelled"
            except Exception as exc:  # 异常保护:子 agent 崩溃不影响主程序(§8.2)
                bg.status = "cancelled" if bg.stopping else "failed"
                bg.result = "Task was cancelled" if bg.stopping else safe_preview(f"Error: {exc}", 500)
            finally:
                bg.end_time = time.monotonic()
                turn_record("child_end", child=bg.id, status=bg.status)
                bg.snapshot(bg.agent)
                if bg.worktree and bg.worktree not in bg.result:
                    bg.result += "\n" + bg.worktree
                bg.agent = None
                bg.cancel = None
                self._async_tasks.pop(task_id, None)
                if bg.status == "completed":
                    log.info(
                        "bg task completed: id=%s name=%s elapsed=%.1fs tokens(in/out)=%d/%d",
                        task_id,
                        bg.name,
                        bg.end_time - bg.start_time,
                        bg.progress.input_tokens,
                        bg.progress.output_tokens,
                    )
                elif bg.status == "cancelled":
                    log.warning("bg task cancelled: id=%s name=%s", task_id, bg.name)
                else:
                    log.error(
                        "bg task failed: id=%s name=%s error=%s",
                        task_id, bg.name, safe_preview(bg.result, 200).splitlines()[0],
                    )
                if bg.activity:
                    bg.activity.finish(bg)
                self._emit_activity(bg)
                await self._notify_queue.put(task_id)  # 完成即通知,无论成败

    def _emit_activity(self, bg) -> None:
        """M7 AC-35: 后台子任务终态写入工作区活动存储（主循环结束后仍有效）。

        记忆提取不在 TaskManager 中，天然不会产生普通任务完成提醒。
        """
        sink = getattr(self, "activity_sink", None)
        if sink is None:
            return
        status = str(getattr(bg, "status", "") or "")
        if status not in ("completed", "failed", "cancelled"):
            return
        try:
            sink(
                kind="task", status=status,
                task_id=str(getattr(bg, "id", "") or ""),
                title=str(getattr(bg, "name", "") or "子任务"),
                summary=str(getattr(bg, "result", "") or "")[:160],
            )
        except Exception:
            log.warning("activity sink failed", exc_info=True)

    def drain_notifications(self) -> list[BackgroundTask]:
        """主循环每轮调用:取走全部已完成任务(§9.2 注入 <task-notification>)。"""
        completed: list[BackgroundTask] = []
        while not self._notify_queue.empty():
            try:
                task_id = self._notify_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            bg = self._tasks.get(task_id)
            if bg is not None:
                completed.append(bg)
        return completed

    def get(self, task_id: str) -> BackgroundTask | None:
        return self._tasks.get(task_id)

    def list_tasks(self) -> list[BackgroundTask]:
        return list(self._tasks.values())

    def cancel(self, task_id: str) -> bool:
        """取消一个运行中的任务(字段与方法的插座给延后的 ESC/超时转换,§8.1)。"""
        bg = self._tasks.get(task_id)
        if bg is None or bg.status != "running" or bg.stopping:
            return False
        async_task = self._async_tasks.get(task_id)
        if async_task is not None and not async_task.done() and not async_task.cancelling():
            log.info("bg task cancel requested: id=%s", task_id)
            bg.stopping = True
            bg.cancel = None
            runner = getattr(bg.agent, "_runner", bg.agent)
            abort = getattr(getattr(runner, "agent", None), "_abort_event", None)
            if abort is None or bg.phase not in ("queued", "tool_running", "finalizing"):
                async_task.cancel()
            else:
                abort.set()
                timer = asyncio.get_running_loop().call_later(2, async_task.cancel)
                async_task.add_done_callback(lambda _: timer.cancel())
            return True
        return False


class SubAgentRunner:
    '''run_to_completion 适配(AgentTool 与 skill fork 共用,§3.2/§13)。

    TaskManager 只依赖 `async run_to_completion(task) -> str`。
    inject_task=True(定义式):task 作为 user 消息注入空白对话(§3.4);
    inject_task=False(Fork / skill fork):任务已在对话末尾,传空串即可
    (Agent.run 跳过空输入，避免重复追加用户消息)。
    '''

    def __init__(self, agent: Any, conversation: Any, inject_task: bool) -> None:
        self.agent = agent
        self._conversation = conversation
        self._inject_task = inject_task
        self.total_input_tokens = 0
        self.total_output_tokens = 0

    async def run_to_completion(self, task: str) -> str:
        if getattr(self.agent, "_abort_event", None) and self.agent._abort_event.is_set():
            raise asyncio.CancelledError
        if self._inject_task:
            self._conversation.add_user(task, source="delegated")
        from archcode.context.manager import retain_inherited_tool_results
        from archcode.llm.scheduler import child
        token = child.set(True)
        try:
            with retain_inherited_tool_results(
                self._conversation, getattr(self.agent, "_replacement_state", None),
            ):
                result = await self.agent.run_to_completion("", self._conversation)
        finally:
            child.reset(token)
            self.total_input_tokens = int(getattr(self.agent, "total_input_tokens", 0) or 0)
            self.total_output_tokens = int(getattr(self.agent, "total_output_tokens", 0) or 0)
        return result
