"""Bash 工具:执行 shell 命令,捕获 stdout/stderr,支持超时。"""

from __future__ import annotations

import re

import asyncio
import logging
import os
import signal
import time
from pathlib import Path

from pydantic import BaseModel, Field

from archcode.tools.base import Tool, ToolResult

MAX_TIMEOUT = 600


_HALF = 512 * 1024
log = logging.getLogger(__name__)


async def _capture(reader: asyncio.StreamReader) -> str:
    """Drain both pipes concurrently with a hard per-stream memory bound."""
    head, tail = bytearray(), bytearray()
    total = 0
    while chunk := await reader.read(65536):
        total += len(chunk)
        n = min(len(chunk), _HALF - len(head))
        head.extend(chunk[:n])
        tail.extend(chunk[n:])
        if len(tail) > _HALF:
            del tail[:-_HALF]
    omitted = total - len(head) - len(tail)
    if not omitted:
        return (head + tail).decode(errors="replace")
    warning = f"[TRUNCATED: {omitted} middle bytes not captured; narrow the command output]"
    return warning + "\n" + head.decode(errors="replace") + "\n...\n" + tail.decode(errors="replace")


def _windows_job(pid):
    import win32api
    import win32con
    import win32job

    job = win32job.CreateJobObject(None, "")
    try:
        process = win32api.OpenProcess(
            win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid
        )
        try:
            win32job.AssignProcessToJobObject(job, process)
        finally:
            process.Close()
        return job
    except BaseException:
        job.Close()
        raise


async def _stop(proc, job) -> bool:
    """Terminate the managed process tree; return False if exit is unconfirmed."""
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGKILL)
        elif job is not None:
            import win32job
            win32job.TerminateJobObject(job, 1)
        else:
            # Job 对象不可用时的兜底：按进程树终止，避免子进程残留占用管道
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/F", "/T", "/PID", str(proc.pid),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await asyncio.wait_for(killer.wait(), timeout=5)
            except Exception:
                log.warning("taskkill fallback failed", exc_info=True)
    except ProcessLookupError:
        pass
    except Exception:
        log.warning("Could not terminate the full command tree", exc_info=True)
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
        return True
    except asyncio.TimeoutError:
        return proc.returncode is not None


_VERIFY = re.compile(
    r"(pytest|python(?:3)? -m pytest|uv run pytest|npm run build|npm test|"
    r"npm --prefix [\w./-]+ run build|cargo test|go test)(?: [\w./=:\-]+)*"
)


def command_name(command: str) -> str:
    """Recognize common test/build commands from the actually executed command string."""
    last = re.split(r"&&|;", str(command).strip())[-1].strip()
    match = _VERIFY.fullmatch(last)
    if not match:
        return "Bash"
    name = match.group(1)
    if name.startswith("npm --prefix"):
        return "npm run build"
    return name


class Bash(Tool):
    name = "Bash"
    description = "Execute a shell command and return stdout and stderr."
    category = "command"

    class Params(BaseModel):
        command: str = Field(description="Shell command to execute")
        timeout: int | None = Field(
            default=None, ge=1,
            description="Timeout in seconds. Foreground: default 120, max 600. "
                        "Background: default 1800, max 86400.",
        )
        run_in_background: bool = Field(
            default=False,
            description="Start as a managed background command and return a task ID immediately "
                        "(main interactive agent only; use TaskGet/TaskStop to manage it).",
        )
        description: str = Field(default="", description="Short task title shown in the task panel (background only)")

    params_model = Params

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    async def execute(self, params: Params, *, abort: asyncio.Event | None = None) -> ToolResult:
        timeout = min(params.timeout or 120, MAX_TIMEOUT)
        started_at = time.time()

        def _record_effect(status: str, exit_code: int | None) -> None:
            """AC-28: record verification results or unobservable command effects."""
            try:
                from archcode import verification
                from archcode.turns import current as _turn_current
                turn = _turn_current.get()
                root = getattr(turn, "root", self._work_dir) if turn is not None else self._work_dir
                tree = verification.tree_label(self._work_dir, getattr(turn, "root", None) if turn is not None else None)
                name = command_name(params.command)
                turn_id = getattr(turn, "id", "") if turn is not None else ""
                session_id = Path(turn.folder).name if turn is not None and getattr(turn, "folder", None) else ""
                if name == "Bash":
                    verification.note_unknown(root, tree)
                else:
                    verification.record_command(
                        root, tree, name, status=status, exit_code=exit_code,
                        started_at=started_at, ended_at=time.time(),
                        turn_id=turn_id, session_id=session_id,
                    )
            except Exception:
                log.warning("verification record failed", exc_info=False)
        job = None
        windows = os.name == "nt"
        # F03：不整轮覆盖 PATH / 环境；仅在命令运行期间登记本命令涉及的受管环境占用，
        # 受管解释器由技能 SOP 中的绝对路径显式指定，子进程默认继承宿主环境。
        from archcode.skills.runtime_env import current_agent_ctx, begin_command_env_usage, end_command_env_usage
        agent_ctx = current_agent_ctx.get()
        usage_keys = begin_command_env_usage(agent_ctx, self._work_dir)
        # cmd waits for one line on our private pipe until it belongs to the job.
        command = ("set /p _ARCHCODE_START=>nul & " if windows else "") + params.command
        launch = asyncio.create_task(asyncio.create_subprocess_shell(
            command, cwd=self._work_dir,
            stdin=asyncio.subprocess.PIPE if windows else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=not windows,
        ))
        proc = None
        done = None
        waiter = None
        try:
            proc = await asyncio.shield(launch)
            if windows:
                try:
                    job = _windows_job(proc.pid)
                except Exception:
                    job = None
                    log.warning("Windows job object unavailable; using process-tree fallback")
                proc.stdin.write(b"1\r\n")
                await proc.stdin.drain()
                proc.stdin.close()
            done = asyncio.gather(_capture(proc.stdout), _capture(proc.stderr), proc.wait())
            waiter = asyncio.create_task(abort.wait()) if abort else None
            ready, _ = await asyncio.wait([done, waiter] if waiter else [done],
                                          timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if done not in ready:
                stopped = await _stop(proc, job)
                if waiter in ready:
                    from archcode.turns import record
                    record("command", name=command_name(params.command), code=None, status="cancelled")
                    _record_effect("cancelled", None)
                    if not stopped:
                        return ToolResult(
                            "Command cancel requested, but process exit could not be confirmed; outcome unknown.",
                            is_error=True, status="outcome_unknown",
                        )
                    return ToolResult("Command cancelled", is_error=True, status="cancelled")
                from archcode.turns import record
                record("command", name=command_name(params.command), code=None, status="timeout")
                _record_effect("timed_out", None)
                if not stopped:
                    return ToolResult(
                        f"Error: command timed out after {timeout}s and process exit could not be confirmed; outcome unknown.",
                        is_error=True, status="outcome_unknown",
                    )
                return ToolResult(f"Error: command timed out after {timeout}s", is_error=True, status="timed_out")
            stdout, stderr, code = done.result()
        except asyncio.CancelledError:
            if proc is None:
                try:
                    proc = await launch
                except Exception:
                    pass
            if proc is not None:
                await _stop(proc, job)
            raise
        except Exception as exc:
            if proc is not None:
                await _stop(proc, job)
            _record_effect("failed", None)
            return ToolResult(f"Error launching or managing command: {exc}", is_error=True, status="failed")
        finally:
            end_command_env_usage(usage_keys, proc)
            if job is not None:
                job.Close()
            if waiter:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            if done is not None:
                # 子进程树异常残留时管道可能不关闭：有界等待后取消读取任务，避免挂起
                try:
                    await asyncio.wait_for(asyncio.gather(done, return_exceptions=True), timeout=2)
                except asyncio.TimeoutError:
                    done.cancel()
                    await asyncio.gather(done, return_exceptions=True)

        from archcode.turns import record
        record("command", name=command_name(params.command), code=code, status="exited")
        _record_effect("passed" if code == 0 else "failed", code)
        parts = []
        if stdout:
            parts.append(f"STDOUT:\n{stdout}")
        if stderr:
            parts.append(f"STDERR:\n{stderr}")
        if not parts:
            parts.append("(no output)")
        if code:
            parts.append(f"Exit code: {code}")
        return ToolResult("\n".join(parts), is_error=code != 0,
                          status="failed" if code else "success")
