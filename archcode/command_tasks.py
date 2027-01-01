"""M6 AC-27: managed background commands for Bash run_in_background.

Each CommandTaskManager belongs to one session runtime (agent). Records and
logs are stored under ``<project data>/jobs/<task_id>.json|.log``. Records live
longer than the agent run; explicit background commands keep running after the
main task ends and are stopped by the user or on application shutdown.
"""
from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import re
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from archcode.paths import project_data_dir
from archcode.skills.runtime_env import begin_command_env_usage, current_agent_ctx, end_command_env_usage

log = logging.getLogger(__name__)

MAX_PER_SESSION = 4
MAX_GLOBAL = 8
DEFAULT_TIMEOUT = 1800.0
MAX_TIMEOUT = 86400.0
MAX_LOG_BYTES = 10 * 1024 * 1024
MAX_MODEL_READ = 16 * 1024
CLEANUP_DAYS = 7
ACTIVE_STATES = {"created", "starting", "running", "cancelling"}
TERMINAL_STATES = {"completed", "failed", "timed_out", "cancelled", "interrupted", "outcome_unknown"}

_SECRET_LINE = re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd|authorization)\s*[:=]")
_GLOBAL_ACTIVE = 0
_LIVE_PROCESSES: set[tuple[object, object]] = set()


def _now_ms() -> int:
    return int(time.time() * 1000)


def sanitize_title(text: str, limit: int = 80) -> str:
    value = " ".join(str(text or "").split())
    if _SECRET_LINE.search(value):
        value = _SECRET_LINE.sub(lambda m: m.group(1) + "=***", value)
    return value[:limit] or "后台命令"


def _kill_on_exit() -> None:
    """Best-effort cleanup of managed processes at interpreter exit."""
    for proc, job in list(_LIVE_PROCESSES):
        try:
            if os.name == "nt":
                if job is not None:
                    import win32job
                    win32job.TerminateJobObject(job, 1)
                if getattr(proc, "returncode", None) is None:
                    proc.kill()
            else:
                os.killpg(proc.pid, 9)
        except Exception:
            pass
    _LIVE_PROCESSES.clear()


atexit.register(_kill_on_exit)


@dataclass
class CommandRecord:
    task_id: str
    kind: str = "command"
    session_id: str = ""
    turn_id: str = ""
    agent_task_id: str = ""
    tool_call_id: str = ""
    workspace: str = ""
    worktree: str = ""
    title: str = ""
    status: str = "created"
    started_at: int = 0
    ended_at: int | None = None
    exit_code: int | None = None
    stop_reason: str = ""
    truncated: bool = False
    total_bytes: int = 0
    pid: int | None = None
    verify_name: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "CommandRecord":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        if not isinstance(known.get("task_id"), str) or not known["task_id"]:
            raise ValueError("invalid task id")
        return cls(**known)


def _windows_kill_on_close_job(pid: int):
    """Create a Job Object that kills the whole tree when its handle closes."""
    import win32api
    import win32con
    import win32job

    job = win32job.CreateJobObject(None, "")
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        process = win32api.OpenProcess(
            win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid
        )
        try:
            win32job.AssignProcessToJobObject(job, process)
        finally:
            process.close()
        return job
    except BaseException:
        job.Close()
        raise


async def _kill_tree(proc, job) -> bool:
    """Terminate a managed process tree; return True only when exit is confirmed."""
    try:
        if os.name != "nt":
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
        elif job is not None:
            import win32job
            win32job.TerminateJobObject(job, 1)
        else:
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
        log.warning("Could not terminate command tree", exc_info=True)
    if getattr(proc, "returncode", None) is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
        return True
    except asyncio.TimeoutError:
        return proc.returncode is not None


class CommandTaskManager:
    def __init__(self, work_dir: str | Path, session_id: str = "") -> None:
        self.work_dir = Path(work_dir).resolve()
        self.dir = project_data_dir(self.work_dir) / "jobs"
        self.session_id = session_id
        self.on_event = None
        self._records: dict[str, CommandRecord] = {}
        self._active: dict[str, asyncio.Task] = {}
        self._live: dict[str, tuple[object, object]] = {}
        self._stop_reason: dict[str, str] = {}
        self._killed: dict[str, bool] = {}
        self._load()

    # ── persistence ────────────────────────────────────────────────
    def meta_path(self, task_id: str) -> Path:
        return self.dir / f"{task_id}.json"

    def log_path(self, task_id: str) -> Path:
        return self.dir / f"{task_id}.log"

    def _save(self, rec: CommandRecord) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(rec.to_dict(), ensure_ascii=False)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", delete=False, dir=self.dir, suffix=".tmp"
            ) as handle:
                handle.write(payload)
                temp = Path(handle.name)
            temp.replace(self.meta_path(rec.task_id))
        except OSError:
            log.warning("cannot persist command task", exc_info=True)

    def _load(self) -> None:
        if not self.dir.is_dir():
            return
        for path in sorted(self.dir.glob("*.json")):
            try:
                rec = CommandRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                continue
            if rec.session_id != self.session_id or rec.task_id in self._records:
                continue
            if rec.status in ACTIVE_STATES:
                # Restart: never re-run an old command; just mark it interrupted.
                rec.status = "interrupted"
                rec.ended_at = rec.ended_at or _now_ms()
                rec.stop_reason = "app_restarted"
                self._save(rec)
            self._records[rec.task_id] = rec

    def bind_session(self, session_id: str) -> None:
        if not session_id or session_id == self.session_id:
            return
        self.session_id = session_id
        self._load()

    def _emit_activity(self, rec: CommandRecord) -> None:
        """M7 AC-35: 后台命令终态写入工作区活动存储。

        只记录任务标识与状态，不记录命令全文（可能含密钥）。
        """
        sink = getattr(self, "activity_sink", None)
        if sink is None:
            return
        if str(rec.status) not in ("completed", "failed", "cancelled",
                                   "timed_out", "outcome_unknown", "interrupted"):
            return
        try:
            sink(kind="command", status=str(rec.status), task_id=rec.task_id,
                 title="后台命令" + (f" · {rec.verify_name}" if rec.verify_name else ""),
                 summary="")
        except Exception:
            log.warning("activity sink failed", exc_info=True)

    def _emit(self, kind: str, rec: CommandRecord, **extra) -> None:
        callback = self.on_event
        if callback is None:
            return
        try:
            callback({"type": kind, "task": self.summary(rec), "task_id": rec.task_id, **extra})
        except Exception:
            log.warning("command event listener failed", exc_info=True)

    # ── lifecycle ──────────────────────────────────────────────────
    def has_active(self, session_id: str | None = None) -> bool:
        if session_id is not None and self.session_id and session_id != self.session_id:
            return False
        return bool(self._active)

    def active_count(self) -> int:
        return len(self._active)

    def has_active_for_worktree(self, worktree_path: str) -> bool:
        """True when an active command runs inside the given worktree path."""
        from pathlib import Path as _Path
        try:
            target = _Path(str(worktree_path)).resolve()
        except (OSError, ValueError):
            return False
        for task_id in self._active:
            rec = self._records.get(task_id)
            if rec is None or not rec.worktree:
                continue
            try:
                wt = _Path(rec.worktree).resolve()
            except (OSError, ValueError):
                continue
            if target == wt or target in wt.parents or wt in target.parents:
                return True
        return False

    def active_worktrees(self) -> set[str]:
        return {
            self._records[tid].worktree
            for tid in self._active
            if self._records.get(tid) and self._records[tid].worktree
        }

    async def start(
        self,
        command: str,
        *,
        session_id: str | None = None,
        turn_id: str = "",
        agent_task_id: str = "",
        tool_call_id: str = "",
        title: str = "",
        timeout: float | None = None,
        cwd: str | None = None,
        worktree: str = "",
        verify_name: str = "",
    ) -> CommandRecord:
        global _GLOBAL_ACTIVE
        command = str(command or "").strip()
        if not command:
            raise ValueError("命令不能为空")
        sid = session_id if session_id is not None else self.session_id
        if len(self._active) >= MAX_PER_SESSION:
            raise RuntimeError(f"本会话运行中的后台命令已达上限（{MAX_PER_SESSION}）")
        if _GLOBAL_ACTIVE >= MAX_GLOBAL:
            raise RuntimeError(f"后台命令并发已达上限（{MAX_GLOBAL}）")
        try:
            timeout_sec = DEFAULT_TIMEOUT if timeout is None else float(timeout)
        except (TypeError, ValueError):
            timeout_sec = DEFAULT_TIMEOUT
        timeout_sec = max(1.0, min(timeout_sec, MAX_TIMEOUT))
        task_id = "cmd_" + uuid.uuid4().hex[:8]
        self.dir.mkdir(parents=True, exist_ok=True)
        rec = CommandRecord(
            task_id=task_id,
            session_id=sid,
            turn_id=turn_id,
            agent_task_id=agent_task_id,
            tool_call_id=tool_call_id,
            workspace=str(self.work_dir),
            worktree=str(worktree or ""),
            title=sanitize_title(title or command),
            status="starting",
            started_at=_now_ms(),
            verify_name=str(verify_name or ""),
        )
        self._records[task_id] = rec
        try:
            self.log_path(task_id).write_bytes(b"")
        except OSError as exc:
            self._records.pop(task_id, None)
            raise RuntimeError(f"无法创建任务日志：{exc}") from exc
        windows = os.name == "nt"
        shell_cmd = ("set /p _ARCHCODE_START=>nul & " if windows else "") + command
        usage_keys = []
        proc = None
        try:
            usage_keys = begin_command_env_usage(current_agent_ctx.get(), cwd or self.work_dir)
            proc = await asyncio.create_subprocess_shell(
                shell_cmd,
                cwd=cwd or str(self.work_dir),
                stdin=asyncio.subprocess.PIPE if windows else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=not windows,
            )
        except asyncio.CancelledError:
            end_command_env_usage(usage_keys)
            rec.status = "cancelled"
            rec.ended_at = _now_ms()
            rec.stop_reason = "cancelled_by_user"
            self._save(rec)
            raise
        except Exception as exc:
            end_command_env_usage(usage_keys)
            rec.status = "failed"
            rec.ended_at = _now_ms()
            rec.stop_reason = "spawn_failed"
            self._save(rec)
            raise RuntimeError(f"无法启动后台命令：{exc}") from exc
        job = None
        if windows:
            try:
                job = _windows_kill_on_close_job(proc.pid)
            except Exception:
                try:
                    from archcode.tools.bash import _windows_job
                    job = _windows_job(proc.pid)
                except Exception:
                    job = None
            try:
                proc.stdin.write(b"1\r\n")
                await proc.stdin.drain()
                proc.stdin.close()
            except asyncio.CancelledError:
                try:
                    await _kill_tree(proc, job)
                finally:
                    end_command_env_usage(usage_keys, proc)
                    if job is not None:
                        job.Close()
                    rec.status = "cancelled" if proc.returncode is not None else "outcome_unknown"
                    rec.ended_at = _now_ms()
                    rec.stop_reason = "cancelled_by_user"
                    self._save(rec)
                raise
            except Exception:
                pass
        if usage_keys:
            self.__dict__.setdefault("_env_usage_keys", {})[task_id] = usage_keys
        rec.status = "running"
        rec.pid = proc.pid
        self._save(rec)
        if rec.verify_name:
            try:
                from archcode import verification
                verification.start_background(
                    self.work_dir, "main", rec.verify_name, rec.task_id,
                    started_at=rec.started_at / 1000.0,
                    turn_id=rec.turn_id, session_id=rec.session_id,
                )
            except Exception:
                log.warning("verification start failed", exc_info=False)
        _GLOBAL_ACTIVE += 1
        _LIVE_PROCESSES.add((proc, job))
        self._live[task_id] = (proc, job)
        runner = asyncio.create_task(self._run(rec, proc, job, timeout_sec), name=f"command-{task_id}")
        self._active[task_id] = runner
        self._emit("command_started", rec)
        return rec

    async def _run(self, rec: CommandRecord, proc, job, timeout_sec: float) -> None:
        global _GLOBAL_ACTIVE
        task_id = rec.task_id
        log_fh = None
        written = 0
        truncated = False
        last_emit = 0.0
        stopped = False
        status = "failed"
        exit_code = None
        reason = ""
        pumps: list[asyncio.Task] = []
        try:
            log_fh = open(self.log_path(task_id), "ab")
            log_limit = MAX_LOG_BYTES

            async def pump(reader) -> None:
                nonlocal written, truncated, last_emit
                while True:
                    try:
                        chunk = await reader.read(65536)
                    except Exception:
                        break
                    if not chunk:
                        break
                    now = time.time()
                    room = log_limit - written
                    if room > 0:
                        part = chunk[:room]
                        try:
                            log_fh.write(part)
                            log_fh.flush()
                        except OSError:
                            pass
                        written += len(part)
                    if len(chunk) > room and not truncated:
                        truncated = True
                        rec.truncated = True
                        try:
                            log_fh.write(b"\n[output truncated: log limit reached]\n")
                            log_fh.flush()
                        except OSError:
                            pass
                    rec.total_bytes = written
                    if now - last_emit >= 1.0:
                        last_emit = now
                        self._emit("command_progress", rec)

            pumps = [
                asyncio.create_task(pump(proc.stdout)),
                asyncio.create_task(pump(proc.stderr)),
            ]
            wait_task = asyncio.create_task(proc.wait())
            timer = asyncio.create_task(asyncio.sleep(timeout_sec))
            done, pending = await asyncio.wait(
                {wait_task, timer}, return_when=asyncio.FIRST_COMPLETED
            )
            if wait_task not in done:
                # Timeout: terminate the whole managed tree and confirm exit.
                self._stop_reason.setdefault(task_id, "timeout")
                ok = await _kill_tree(proc, job)
                self._killed[task_id] = ok
                try:
                    await asyncio.wait_for(wait_task, timeout=5)
                except Exception:
                    pass
                stopped = True
            else:
                timer.cancel()
                try:
                    await timer
                except (asyncio.CancelledError, Exception):
                    pass
            for task in pumps:
                if not task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
                    except (asyncio.TimeoutError, Exception):
                        task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            exit_code = proc.returncode
            requested = self._stop_reason.get(task_id, "")
            if requested == "timeout":
                status = "timed_out" if exit_code is not None or self._killed.get(task_id) else "outcome_unknown"
                reason = "timeout"
            elif requested == "cancelled_by_user":
                status = "cancelled" if exit_code is not None or self._killed.get(task_id) else "outcome_unknown"
                reason = "cancelled_by_user"
            elif exit_code is None:
                status = "outcome_unknown"
                reason = "exit_unknown"
            else:
                status = "completed" if exit_code == 0 else "failed"
                reason = "exit_zero" if exit_code == 0 else "exit_nonzero"
        except asyncio.CancelledError:
            # The runner itself should not normally be cancelled; kill and mark.
            self._stop_reason.setdefault(task_id, "cancelled_by_user")
            ok = await _kill_tree(proc, job)
            status = "cancelled" if ok else "outcome_unknown"
            reason = "cancelled_by_user"
            exit_code = proc.returncode
        except Exception:
            log.warning("background command runner failed", exc_info=True)
            try:
                await _kill_tree(proc, job)
            except Exception:
                pass
            status = "outcome_unknown"
            reason = "runner_error"
            exit_code = proc.returncode
        finally:
            keys = getattr(self, "_env_usage_keys", {}).pop(task_id, None)
            if keys:
                end_command_env_usage(keys, proc)
            for task in pumps:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            if log_fh is not None:
                try:
                    log_fh.close()
                except OSError:
                    pass
            if job is not None:
                try:
                    job.Close()
                except Exception:
                    pass
            _LIVE_PROCESSES.discard((proc, job))
            self._live.pop(task_id, None)
            self._active.pop(task_id, None)
            if _GLOBAL_ACTIVE > 0:
                _GLOBAL_ACTIVE -= 1
            rec.status = status
            rec.exit_code = exit_code
            rec.stop_reason = reason or self._stop_reason.get(task_id, "")
            rec.ended_at = _now_ms()
            rec.truncated = truncated or rec.truncated
            rec.total_bytes = written if written else rec.total_bytes
            self._save(rec)
            self._emit_activity(rec)
            try:
                from archcode import verification
                if rec.verify_name:
                    verification.finish_background(
                        self.work_dir, "main", task_id, status=rec.status,
                        exit_code=rec.exit_code,
                        ended_at=(rec.ended_at or _now_ms()) / 1000.0,
                    )
                else:
                    verification.note_unknown(self.work_dir, "main")
            except Exception:
                log.warning("verification finish failed", exc_info=False)
            self._emit("command_completed", rec)

    async def stop(self, task_id: str) -> bool:
        """Stop a command. Idempotent: repeated calls are safe no-ops."""
        rec = self._records.get(task_id)
        if rec is None:
            raise KeyError(task_id)
        runner = self._active.get(task_id)
        if runner is None:
            return True
        if self._stop_reason.get(task_id) == "cancelled_by_user":
            # M7 AC-36: 重复停止请求幂等——等待同一次取消收尾，不重复执行
            return await self._await_stop(runner, task_id)
        self._stop_reason[task_id] = "cancelled_by_user"
        rec.status = "cancelling"
        rec.stop_reason = "cancelled_by_user"
        self._save(rec)
        self._emit("command_progress", rec)
        live = self._live.get(task_id)
        if live is not None:
            ok = await _kill_tree(live[0], live[1])
            self._killed[task_id] = ok
        return await self._await_stop(runner, task_id)

    async def _await_stop(self, runner, task_id: str) -> str:
        """等待取消收尾；超时保留未确认状态，不提前报告成功。"""
        try:
            await asyncio.wait_for(asyncio.shield(runner), timeout=10)
        except asyncio.TimeoutError:
            # AC-36: 进程可能仍在收尾——不假装已停止
            return "unknown"
        except Exception:
            pass
        if task_id not in self._active:
            rec = self._records.get(task_id)
            if rec is not None and str(rec.status) in ("completed", "failed"):
                return str(rec.status)
            return "stopped"
        return "unknown"
        self._stop_reason[task_id] = "cancelled_by_user"
        rec.status = "cancelling"
        rec.stop_reason = "cancelled_by_user"
        self._save(rec)
        self._emit("command_progress", rec)
        live = self._live.get(task_id)
        if live is not None:
            ok = await _kill_tree(live[0], live[1])
            self._killed[task_id] = ok
        try:
            await asyncio.wait_for(asyncio.shield(runner), timeout=10)
        except Exception:
            pass
        return True

    async def stop_all(self) -> None:
        for task_id in list(self._active):
            try:
                await self.stop(task_id)
            except Exception:
                log.warning("stop_all failed for %s", task_id, exc_info=False)

    # ── queries ────────────────────────────────────────────────────
    def elapsed(self, rec: CommandRecord) -> float:
        end = rec.ended_at if rec.ended_at is not None else _now_ms()
        return max(0.0, (end - rec.started_at) / 1000.0)

    def summary(self, rec: CommandRecord) -> dict:
        return {
            "id": rec.task_id,
            "kind": "command",
            "name": rec.title,
            "title": rec.title,
            "status": rec.status,
            "elapsed": self.elapsed(rec),
            "started_at": rec.started_at,
            "ended_at": rec.ended_at,
            "exit_code": rec.exit_code,
            "truncated": bool(rec.truncated),
            "stop_reason": rec.stop_reason,
            "cancellable": rec.task_id in self._active,
            "tool_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }

    def list_records(self) -> list[CommandRecord]:
        return sorted(self._records.values(), key=lambda r: r.started_at, reverse=True)

    def list_summaries(self) -> list[dict]:
        return [self.summary(rec) for rec in self.list_records()]

    def get(self, task_id: str) -> CommandRecord | None:
        return self._records.get(task_id)

    def detail(self, task_id: str) -> dict | None:
        rec = self._records.get(task_id)
        if rec is None:
            return None
        data = self.summary(rec)
        data.update({"turn_id": rec.turn_id, "worktree": rec.worktree,
                     "workspace": rec.workspace, "steps": []})
        return data

    def log_size(self, task_id: str) -> int:
        try:
            return self.log_path(task_id).stat().st_size
        except OSError:
            return 0

    def read_output(self, task_id: str, cursor: int | None = None, limit: int | None = None) -> dict:
        rec = self._records.get(task_id)
        if rec is None:
            raise KeyError(task_id)
        try:
            size = self.log_path(task_id).stat().st_size
        except OSError:
            size = 0
        try:
            limit_n = int(limit) if limit is not None else 4096
        except (TypeError, ValueError):
            limit_n = 4096
        limit_n = max(1, min(limit_n, MAX_MODEL_READ))
        if cursor is None:
            start = max(0, size - limit_n)
        else:
            try:
                start = max(0, int(cursor))
            except (TypeError, ValueError):
                start = 0
        note = ""
        if start > size:
            note = "（游标超出当前日志长度，日志可能已清理或截断）"
            start = size
        end = min(size, start + limit_n)
        data = b""
        if end > start:
            try:
                with self.log_path(task_id).open("rb") as handle:
                    handle.seek(start)
                    data = handle.read(end - start)
            except OSError:
                data = b""
        text = data.decode("utf-8", errors="replace")
        if note:
            text = note + text
        return {
            "task_id": task_id,
            "output": text,
            "cursor": start,
            "next_cursor": end,
            "eof": end >= size,
            "truncated": bool(rec.truncated),
            "total_bytes": size,
            "status": rec.status,
            "running": task_id in self._active,
        }

    def format_taskget(self, task_id: str, cursor: int | None = None, limit: int | None = None) -> str | None:
        rec = self._records.get(task_id)
        if rec is None:
            return None
        piece = self.read_output(task_id, cursor=cursor, limit=limit)
        elapsed = self.elapsed(rec)
        lines = [
            f"Task ID: {rec.task_id}",
            "Kind: command",
            f"Name: {rec.title}",
            f"Status: {rec.status}",
            f"Elapsed: {elapsed:.1f}s",
            f"Exit code: {rec.exit_code if rec.exit_code is not None else '(running)'}",
        ]
        if rec.stop_reason:
            lines.append(f"Stop reason: {rec.stop_reason}")
        if rec.truncated or piece["truncated"]:
            lines.append(f"Output truncated: yes (log limit; total {piece['total_bytes']} bytes)")
        lines.append(f"Output bytes: {piece['total_bytes']}")
        body = piece["output"] if piece["output"] else ("(no output yet)" if rec.status in ACTIVE_STATES else "(no output)")
        lines.append("Output:\n" + body)
        lines.append(f"Next cursor: {piece['next_cursor']}" + (" (eof)" if piece["eof"] else " (more output available)"))
        return "\n".join(lines)

    def cleanup_finished(self, *, days: float = CLEANUP_DAYS, all_finished: bool = False) -> dict:
        return cleanup_jobs(self.work_dir, active_ids=set(self._active), days=days,
                            all_finished=all_finished, session_id=None)


def cleanup_jobs(
    work_dir: str | Path,
    *,
    active_ids: set[str] | None = None,
    days: float = CLEANUP_DAYS,
    all_finished: bool = False,
    session_id: str | None = None,
) -> dict:
    """Remove finished command records/logs (7-day retention by default).

    Only files inside ``<project data>/jobs`` are touched; active tasks and
    tasks of other kinds (sessions, checkpoints, diagnostics ...) are never
    deleted here.
    """
    base = project_data_dir(Path(work_dir).resolve()) / "jobs"
    active = set(active_ids or ())
    removed = freed = failed = 0
    if not base.is_dir():
        return {"removed": 0, "freed": 0, "failed": 0}
    cutoff = time.time() - max(0.0, days) * 86400
    for meta in list(base.glob("*.json")):
        task_id = meta.stem
        if task_id in active:
            continue
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("kind", "command") != "command":
            continue
        if session_id is not None and data.get("session_id") != session_id:
            continue
        status = str(data.get("status") or "")
        if status in ACTIVE_STATES:
            continue
        ended = data.get("ended_at")
        ended_ts = (float(ended) / 1000.0) if isinstance(ended, (int, float)) else meta.stat().st_mtime
        if not all_finished and ended_ts > cutoff:
            continue
        log_file = base / f"{task_id}.log"
        try:
            size = log_file.stat().st_size if log_file.is_file() and not log_file.is_symlink() else 0
            meta.unlink()
            if log_file.is_file() and not log_file.is_symlink():
                log_file.unlink()
            removed += 1
            freed += size
        except OSError:
            failed += 1
    return {"removed": removed, "freed": freed, "failed": failed}
