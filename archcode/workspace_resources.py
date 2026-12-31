"""M7 AC-32: per-repository shared resource coordination.

多个会话（以及 TUI/子 Agent）操作同一个项目时，真正需要共享的是
*仓库级资源协调机制*：worktree 的创建/删除/清理互斥、活动工作树账本、
使用中的使用者登记、过期清理任务与 Team 持久化写协调。

会话独立的状态（Agent 权限、工具表、current_session、团队身份）不在这里，
仍然留在各自的 Manager 实例上——禁止把包含全部会话状态的 Manager 无条件共享。
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_LOCK_TIMEOUT_S = 5.0


def canonical_repo_root(work_dir: str | Path) -> Path:
    """规范化仓库根目录：git 仓库按 common-dir 归一，识别同一仓库的不同入口。"""
    root = Path(work_dir).resolve()
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, stdin=subprocess.DEVNULL,
            env={**__import__("os").environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        if result.returncode == 0:
            common_dir = Path(result.stdout.strip()).resolve()
            candidate = common_dir.parent
            if common_dir.name == ".git" and candidate.is_dir():
                return candidate
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return root


class WorkspaceResources:
    """一个仓库（工作区）一份的共享资源协调对象。

    - worktree_lock：创建/删除/清理的共享互斥（跨会话）。
    - worktrees：共享活动工作树账本（WorktreeManager.active 的共享视图）。
    - worktree_users：工作树 → 使用者（会话/Agent id 集合）登记，防止
      会话 A 正在使用的副本被会话 B 或清理任务删除。
    - cleanup_task：同一工作区只启动一个过期清理任务。
    - team_lock：Team 持久化数据写协调（进程内），配合盘上锁文件跨进程。
    """

    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.worktree_lock = asyncio.Lock()
        self.worktrees: dict[str, object] = {}
        self.worktree_users: dict[str, set[str]] = {}
        self.team_lock = threading.RLock()
        self._cleanup_task: asyncio.Task | None = None
        self._cleanup_owner: str = ""
        self._closed = False
        # 后台命令占用检查（每个会话的 CommandTaskManager 各注册一份）
        self._busy_checks: list = []

    def register_busy_check(self, check) -> None:
        if callable(check) and check not in self._busy_checks:
            self._busy_checks.append(check)

    def any_busy(self, worktree_name: str) -> bool:
        for check in self._busy_checks:
            try:
                if check(worktree_name):
                    return True
            except Exception:
                return True
        return False

    # ── 使用者登记 ────────────────────────────────────────────────
    def register_user(self, worktree_name: str, user_id: str) -> None:
        users = self.worktree_users.setdefault(worktree_name, set())
        if user_id:
            users.add(user_id)

    def release_user(self, worktree_name: str, user_id: str) -> None:
        users = self.worktree_users.get(worktree_name)
        if users is not None:
            users.discard(user_id)
            if not users:
                self.worktree_users.pop(worktree_name, None)

    def users_of(self, worktree_name: str) -> set[str]:
        return set(self.worktree_users.get(worktree_name, ()))

    # ── 清理任务（每工作区一份）──────────────────────────────────
    def ensure_cleanup_task(self, factory, *, owner: str = "") -> bool:
        """启动共享清理任务；已存在时返回 False（不重复启动）。"""
        if self._closed:
            return False
        if self._cleanup_task is not None and not self._cleanup_task.done():
            return False
        self._cleanup_task = asyncio.create_task(factory())
        self._cleanup_owner = owner
        return True

    @property
    def cleanup_task(self) -> asyncio.Task | None:
        return self._cleanup_task

    # ── 生命周期 ────────────────────────────────────────────────
    async def shutdown(self) -> None:
        """工作区关闭时统一释放关联资源（清理任务等）。"""
        self._closed = True
        task, self._cleanup_task = self._cleanup_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                logger.info("workspace cleanup task stopped: %s", self.repo_root)
        self.worktree_users.clear()


_RESOURCES: dict[str, WorkspaceResources] = {}
_REGISTRY_LOCK = threading.Lock()


def resources_for(work_dir: str | Path) -> WorkspaceResources:
    """取（或创建）指定工作目录对应的共享资源对象。

    以规范化仓库根为键：指向同一仓库的不同入口共享同一份资源。
    """
    root = canonical_repo_root(work_dir)
    key = str(root).lower()
    with _REGISTRY_LOCK:
        rs = _RESOURCES.get(key)
        if rs is None or rs._closed:
            rs = WorkspaceResources(root)
            _RESOURCES[key] = rs
        return rs


def known_resources() -> list[WorkspaceResources]:
    with _REGISTRY_LOCK:
        return [rs for rs in _RESOURCES.values() if not rs._closed]


def release_resources(work_dir: str | Path) -> bool:
    """（AC-43 手动释放用）关闭并移除指定仓库的共享资源对象。"""
    root = canonical_repo_root(work_dir)
    key = str(root).lower()
    with _REGISTRY_LOCK:
        rs = _RESOURCES.pop(key, None)
    if rs is not None:
        # shutdown 是协程；在事件循环外以独立 loop 收尾（调用方通常在请求处理内）
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(rs.shutdown())
            return True
        task = loop.create_task(rs.shutdown())
        # 不阻塞请求；后台完成释放
        del task
        return True
    return False


class CrossProcessLock:
    """轻量跨进程锁：O_CREAT|O_EXCL 锁文件 + 有界重试。

    用于 Team 持久化等低频写操作；异常退出会残留锁文件，超时后强制接管
    （业务写入本身有原子替换兜底，不会因锁损坏丢失数据）。
    """

    def __init__(self, path: Path, timeout: float = _LOCK_TIMEOUT_S) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self._fd = None

    def __enter__(self):
        import os
        import time

        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                if time.monotonic() > deadline:
                    # 超时接管：删除陈旧锁文件后重试一次
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    deadline = time.monotonic() + self.timeout
                    continue
                time.sleep(0.02)
            except OSError:
                return self  # 无法加锁时不阻塞业务（写入本身原子）

    def __exit__(self, *exc):
        import os

        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        try:
            self.path.unlink()
        except OSError:
            pass
        return False
