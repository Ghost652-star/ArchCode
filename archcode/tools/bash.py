"""Bash 工具:执行 shell 命令,捕获 stdout/stderr,支持超时。"""

from __future__ import annotations

import re

import asyncio
import logging
import os
import signal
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


async def _stop(proc, job):
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGKILL)
        elif job is not None:
            import win32job
            win32job.TerminateJobObject(job, 1)
    except ProcessLookupError:
        pass
    except Exception:
        log.warning("Could not terminate the full command tree", exc_info=True)
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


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
        timeout: int = Field(default=120, ge=1, description="Timeout in seconds (max 600)")

    params_model = Params

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    async def execute(self, params: Params, *, abort: asyncio.Event | None = None) -> ToolResult:
        timeout = min(params.timeout, MAX_TIMEOUT)
        job = None
        windows = os.name == "nt"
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
                job = _windows_job(proc.pid)
                proc.stdin.write(b"1\r\n")
                await proc.stdin.drain()
                proc.stdin.close()
            done = asyncio.gather(_capture(proc.stdout), _capture(proc.stderr), proc.wait())
            waiter = asyncio.create_task(abort.wait()) if abort else None
            ready, _ = await asyncio.wait([done, waiter] if waiter else [done],
                                          timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if done not in ready:
                await _stop(proc, job)
                if waiter in ready:
                    from archcode.turns import record
                    record("command", name=command_name(params.command), code=None, status="cancelled")
                    return ToolResult("Command cancelled", is_error=True)
                from archcode.turns import record
                record("command", name=command_name(params.command), code=None, status="timeout")
                return ToolResult(f"Error: command timed out after {timeout}s", is_error=True)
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
            return ToolResult(f"Error launching or managing command: {exc}", is_error=True)
        finally:
            if job is not None:
                job.Close()
            if waiter:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            if done is not None:
                await asyncio.gather(done, return_exceptions=True)

        from archcode.turns import record
        record("command", name=command_name(params.command), code=code, status="exited")
        parts = []
        if stdout:
            parts.append(f"STDOUT:\n{stdout}")
        if stderr:
            parts.append(f"STDERR:\n{stderr}")
        if not parts:
            parts.append("(no output)")
        if code:
            parts.append(f"Exit code: {code}")
        return ToolResult("\n".join(parts), is_error=code != 0)
