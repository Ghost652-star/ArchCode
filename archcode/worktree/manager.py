"""WorktreeManager(worktree-design §2.2/§2.3.3/§2.6)。

状态元素:repo_root / worktree_dir / lock / active / current_session(file_cache 预留槽,
待 FileCache 类落地后挂入并在 enter/exit 清理)。
并发语义(§2.5 方案 3 混合):active 是集合,服务子 agent spawn 并行(不经过
current_session);current_session 仅服务人手动进出的交互场景。
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import subprocess
from pathlib import Path

from archcode.worktree.models import Worktree, WorktreeError, WorktreeSession
from archcode.worktree.session import load_worktree_session, save_worktree_session
from archcode.worktree.slug import flatten_slug, validate_slug

logger = logging.getLogger(__name__)

_GIT_TIMEOUT = 60
_LOCKFILE_WAIT_S = 0.1  # 两条 git 命令贴太近会撞 lockfile 未释放(§6 删除序列)


class WorktreeManager:
    """进程内单例(装配层构造,§4 对接清单)。"""

    def __init__(self, work_dir: str | Path, resources=None) -> None:
        self.repo_root = Path(work_dir).resolve()
        self.worktree_dir = self.repo_root / ".archcode" / "worktrees"
        # M7 AC-32: 传入共享资源对象时，锁与活动账本来自 WorkspaceResources
        # （跨会话共享）；current_session 等会话独立状态仍留本实例。
        self.resources = resources
        self.lock = resources.worktree_lock if resources is not None else asyncio.Lock()
        self.active: dict[str, Worktree] = (
            resources.worktrees if resources is not None else {}
        )
        self.current_session: WorktreeSession | None = None
        self._cleanup_task: asyncio.Task | None = None
        self._cleanup_interval: int = 3600
        self._cleanup_cutoff: int = 24
        self.busy_check = None  # 由装配层接线；共享检查在 resources.busy_checks

    # ------------------------------------------------------------------
    # git 子进程:唯一出口,纪律见 §2.3.3(后台进程宁可 fast-fail 不可挂起)
    # ------------------------------------------------------------------

    @staticmethod
    def _git_env() -> dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"  # 需要凭证时立即失败,不许在终端等输入
        env["GIT_ASKPASS"] = ""           # 同时掐掉 GUI 凭证弹窗通道
        return env

    def _run_git_sync(self, args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=cwd or str(self.repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT,
            stdin=subprocess.DEVNULL,
            env=self._git_env(),
        )

    async def _run_git(self, args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
        return await asyncio.to_thread(self._run_git_sync, args, cwd)

    # ------------------------------------------------------------------
    # AC-33 保护辅助:登记核对 / 分支存在性 / 基线与异常记录持久化
    # ------------------------------------------------------------------

    @staticmethod
    def _norm(path) -> str:
        import os as _os
        try:
            return _os.path.normcase(str(Path(path).resolve()))
        except OSError:
            return _os.path.normcase(str(path))

    async def _registered(self) -> dict[str, dict]:
        """git worktree list --porcelain → {normcase(path): {head, branch}}。

        查询失败返回空 dict（调用方据此拒绝复用/清理，宁可保守）。
        """
        result = await self._run_git(["worktree", "list", "--porcelain"])
        if result.returncode != 0:
            return {}
        entries: dict[str, dict] = {}
        current: dict = {}
        for line in result.stdout.splitlines():
            if line.startswith("worktree "):
                if current:
                    entries[self._norm(current["path"])] = current
                current = {"path": line[len("worktree "):].strip()}
            elif line.startswith("HEAD "):
                current["head"] = line[5:].strip()
            elif line.startswith("branch "):
                current["branch"] = line[len("branch "):].strip().removeprefix("refs/heads/")
        if current:
            entries[self._norm(current["path"])] = current
        return entries

    async def _registered_branch_for(self, wt_path: str) -> str | None:
        entry = (await self._registered()).get(self._norm(wt_path))
        return entry.get("branch") if entry else None

    async def _registered_branch_path(self, branch: str) -> str | None:
        for entry in (await self._registered()).values():
            if entry.get("branch") == branch:
                return entry["path"]
        return None

    async def _branch_exists(self, branch: str) -> bool:
        result = await self._run_git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
        return result.returncode == 0

    async def _resolve_commit(self, ref: str) -> str:
        result = await self._run_git(["rev-parse", "--verify", f"{ref}^{{commit}}"])
        return result.stdout.strip() if result.returncode == 0 else ""

    def _guard_busy(self, name: str) -> None:
        if self.resources is not None and self.resources.any_busy(name):
            raise WorktreeError(f"worktree {name} 有后台任务运行，拒绝该操作")
        if callable(getattr(self, "busy_check", None)):
            try:
                if self.busy_check(name):
                    raise WorktreeError(f"worktree {name} 有后台任务运行，拒绝该操作")
            except WorktreeError:
                raise
            except Exception as exc:
                raise WorktreeError("无法确认工作树占用") from exc

    def _baseline_path(self, name: str) -> Path:
        return self.worktree_dir / f"{flatten_slug(name)}.baseline.json"

    def _save_baseline(self, wt: Worktree, base_branch: str, base_commit: str, created_by: str) -> None:
        import json as _json
        import time as _time

        try:
            self.worktree_dir.mkdir(parents=True, exist_ok=True)
            data = {
                "name": wt.name, "path": wt.path, "branch": wt.branch,
                "base_branch": base_branch, "base_commit": base_commit,
                "head_commit": wt.head_commit,
                "created_at_ms": int(_time.time() * 1000),
                "created_by": created_by or "",
            }
            self._baseline_path(wt.name).write_text(
                _json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            logger.warning("worktree baseline 持久化失败: %s", wt.name, exc_info=True)

    def load_baseline(self, name: str) -> dict | None:
        import json as _json

        try:
            return _json.loads(self._baseline_path(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _delete_baseline(self, name: str) -> None:
        try:
            self._baseline_path(name).unlink()
        except OSError:
            pass

    def _record_removal_anomaly(self, name: str, stderr: str, path: str = "") -> None:
        try:
            self.worktree_dir.mkdir(parents=True, exist_ok=True)
            log_file = self.worktree_dir / f"{flatten_slug(name)}.remove-error.log"
            with log_file.open("a", encoding="utf-8") as fh:
                import time as _time

                fh.write(f"{_time.strftime('%Y-%m-%d %H:%M:%S')} path={path or name}\n"
                         f"{stderr}\n")
        except OSError:
            logger.warning("worktree 删除异常记录失败: %s", name, exc_info=True)

    # ------------------------------------------------------------------
    # 快速恢复:纯文件系统读取,不启动 git 子进程(§2.6)
    # ------------------------------------------------------------------

    @staticmethod
    def read_worktree_head_sha(wt_path: str) -> str | None:
        """读出副本 HEAD 的 commit SHA;目录无效/读不出 → None。

        副本的 .git 是指针文件(一行 gitdir: <主仓库>/.git/worktrees/<name>),
        顺着指针找 gitdir,再解析 HEAD(直接 SHA 或符号引用 ref: refs/...,
        后者依次查 gitdir/refs、commondir/refs、commondir/packed-refs)。
        """
        try:
            dot_git = Path(wt_path) / ".git"
            if not dot_git.is_file():
                return None
            content = dot_git.read_text(encoding="utf-8").strip()
            if not content.startswith("gitdir:"):
                return None
            gitdir = Path(content[len("gitdir:"):].strip())
            if not gitdir.is_absolute():
                gitdir = (Path(wt_path) / gitdir).resolve()
            head_file = gitdir / "HEAD"
            if not head_file.is_file():
                return None
            head = head_file.read_text(encoding="utf-8").strip()
            if not head:
                return None
            if not head.startswith("ref:"):
                return head  # detached:HEAD 直接就是 SHA

            ref = head[len("ref:"):].strip()
            # 候选 1:gitdir 自己的 refs(worktree 专属引用)
            candidate = gitdir / ref
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8").strip()
            # 候选 2:commondir(共享 refs 在主仓库)
            commondir_file = gitdir / "commondir"
            if not commondir_file.is_file():
                return None
            commondir = (gitdir / commondir_file.read_text(encoding="utf-8").strip()).resolve()
            candidate = commondir / ref
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8").strip()
            # 候选 3:commondir/packed-refs
            packed = commondir / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        return parts[0]
            return None
        except OSError:
            return None

    # ------------------------------------------------------------------
    # create(§2.3.3 六步,全程锁内)
    # ------------------------------------------------------------------

    async def create(self, name: str, base_branch: str = "HEAD", *,
                     auto: bool = False, user_id: str = "") -> Worktree:
        err = validate_slug(name)
        if err:
            raise WorktreeError(err)

        async with self.lock:
            if name in self.active:
                raise WorktreeError(f"worktree already exists: {name}")

            flat_slug = flatten_slug(name)
            wt_path = str(self.worktree_dir / flat_slug)
            branch_name = f"worktree-{flat_slug}"

            self._guard_busy(name)

            # AC-33: 复用前确认身份——目录必须是本仓库登记的 worktree 且分支一致
            head_sha = self.read_worktree_head_sha(wt_path)
            if head_sha is not None:
                registered = await self._registered_branch_for(wt_path)
                if registered is None:
                    raise WorktreeError(
                        f"目录已存在但不是本仓库登记的 worktree，拒绝复用: {wt_path}")
                if registered != branch_name:
                    raise WorktreeError(
                        f"目录对应分支 {registered} 与预期 {branch_name} 不一致，拒绝复用")
                logger.info("worktree 快速恢复: 复用已存在目录 %s", wt_path)
                wt = Worktree(
                    name=name,
                    path=wt_path,
                    branch=branch_name,
                    based_on=base_branch,
                    head_commit=head_sha,
                )
                self.active[name] = wt
                if self.resources is not None:
                    self.resources.register_user(name, user_id)
                return wt

            if Path(wt_path).exists():
                raise WorktreeError(
                    f"目录存在但无法识别为有效 worktree，拒绝覆盖: {wt_path}")

            # AC-33: 不再用 -B 重置分支。已有同名分支一律拒绝；
            # auto 命名（agent-<hex>）由调用方捕获后换名重试。
            registered_elsewhere = await self._registered_branch_path(branch_name)
            branch_exists = await self._branch_exists(branch_name)
            if branch_exists:
                if registered_elsewhere:
                    raise WorktreeError(
                        f"分支 {branch_name} 已被工作树占用: {registered_elsewhere}")
                raise WorktreeError(
                    f"分支 {branch_name} 已存在（可能来自此前未完成的记录），拒绝重置；"
                    + ("请换用其他名称。" if auto else "请先人工确认或删除该分支。"))

            base_commit = await self._resolve_commit(base_branch)
            self.worktree_dir.mkdir(parents=True, exist_ok=True)
            result = await self._run_git(
                ["worktree", "add", "-b", branch_name, wt_path, base_branch]
            )
            if result.returncode != 0:
                raise WorktreeError(f"git worktree add failed: {result.stderr.strip()}")

            # 创建后设置(best-effort,仅新建执行;快速恢复路径跳过,§2.3.4)
            from archcode.worktree.setup import perform_post_creation_setup

            perform_post_creation_setup(self.repo_root, wt_path)

            head_sha = self.read_worktree_head_sha(wt_path) or ""
            wt = Worktree(
                name=name,
                path=wt_path,
                branch=branch_name,
                based_on=base_branch,
                head_commit=head_sha,
            )
            self.active[name] = wt
            self._save_baseline(wt, base_branch, base_commit or head_sha, user_id)
            if self.resources is not None:
                self.resources.register_user(name, user_id)
            logger.info("worktree created: %s -> %s (%s)", name, wt_path, branch_name)
            return wt

    async def ensure(self, name: str, base_branch: str = "HEAD", user_id: str = "") -> Worktree:
        """取用现有副本或创建(队员唤醒续写用,agent-teams-design §8.2):
        已在账本 → 直接复用;不在 → 走 create(目录残留则快速恢复,否则新建)。"""
        wt = self.active.get(name)
        if wt is not None:
            return wt
        return await self.create(name, base_branch, user_id=user_id)

    # ------------------------------------------------------------------
    # 删除序列(§6)
    # ------------------------------------------------------------------

    async def _remove_worktree(self, name: str, wt: Worktree, *, discard=False) -> None:
        # AC-33: 后台任务占用/其他会话使用中 → 拒绝删除
        self._guard_busy(name)
        users = self.resources.users_of(name) if self.resources is not None else set()
        if users:
            raise WorktreeError(
                f"worktree {name} 仍被使用({','.join(sorted(users))})，拒绝删除")
        baseline = self.load_baseline(name)
        if (baseline or {}).get("retained") or (not baseline and self._baseline_path(name).exists()):
            raise WorktreeError("工作树已保留或记录损坏")
        entry = (await self._registered()).get(self._norm(wt.path), {})
        if (self._norm(wt.path) != self._norm(str(self.worktree_dir / flatten_slug(name)))
                or entry.get("branch") != wt.branch or wt.branch != f"worktree-{flatten_slug(name)}"):
            raise WorktreeError("工作树登记不匹配")
        if not discard and entry.get("head") != (baseline or {}).get("base_commit", wt.head_commit):
            raise WorktreeError("工作树提交已变化")
        self._guard_busy(name)
        if self.resources and self.resources.users_of(name):
            raise WorktreeError("工作树仍被使用")
        result = await self._run_git(["worktree", "remove", *(["--force"] if discard else []), wt.path])
        if result.returncode != 0:
            # AC-33: 目录删除失败 → 终止后续分支删除，保留账本与基线记录
            logger.warning("git worktree remove 失败(终止删除序列): %s", result.stderr.strip())
            raise WorktreeError(f"git worktree remove failed: {result.stderr.strip()}")
        await asyncio.sleep(_LOCKFILE_WAIT_S)  # 等 git lockfile 释放(经验值)
        branch_result = await self._run_git(["branch", "-D", wt.branch])
        if branch_result.returncode != 0:
            # 分支删除失败：记录异常并保留基线记录（分支仍在，需可追溯）
            self._record_removal_anomaly(name, branch_result.stderr.strip(), path=wt.path)
        self.active.pop(name, None)
        if branch_result.returncode == 0:
            self._delete_baseline(name)
        logger.info("worktree removed: %s", name)

    async def remove_path(self, path: str) -> None:
        """按路径删除(不依赖 active 账本;TeamDelete 清队员副本用,§6.5 动作序②)。

        AC-33: 目录删除失败 → 终止序列（不删分支、不清账本），
        避免管理记录与磁盘状态失真。
        """
        p = Path(path).resolve()
        if p.parent != self.worktree_dir.resolve():
            raise WorktreeError("工作树不在管理目录中")
        async with self.lock:
            record = self.load_baseline(p.name)
            if not record or not record.get("base_commit"):
                raise WorktreeError("缺少工作树基线")
            name = record["name"]
            wt = self.active.get(name) or Worktree(name, str(p), record["branch"], "HEAD", record["base_commit"])
            if Path(wt.path).resolve() != p:
                raise WorktreeError("工作树路径不匹配")
            await self._remove_worktree(name, wt)

    # ------------------------------------------------------------------
    # enter / exit(§2.1 记账不切 cwd;§6 变更保护 + 擦账本)
    # ------------------------------------------------------------------

    def _get_current_branch(self) -> str:
        r = self._run_git_sync(["rev-parse", "--abbrev-ref", "HEAD"])
        return r.stdout.strip() if r.returncode == 0 else ""

    def _get_head_commit(self) -> str:
        r = self._run_git_sync(["rev-parse", "HEAD"])
        return r.stdout.strip() if r.returncode == 0 else ""

    async def enter(self, name: str, session_id: str = "") -> WorktreeSession:
        """手动进入场景(交互工具用,spawn 隔离不走这里)。记账,不切进程 cwd。"""
        async with self.lock:
            wt = self.active.get(name)
            if wt is None:
                raise WorktreeError(f"not found: {name}")
            session = WorktreeSession(
                original_cwd=str(self.repo_root),
                worktree_path=wt.path,
                worktree_name=wt.name,
                original_branch=self._get_current_branch(),
                original_head_commit=self._get_head_commit(),
                session_id=session_id,
            )
            self.current_session = session
            if self.resources is not None:
                self.resources.register_user(name, session_id or "")
            save_worktree_session(self.worktree_dir, session)
            return session

    async def exit(
        self,
        name: str,
        action: str = "keep",
        discard_changes: bool = False,
    ) -> None:
        """退出:变更保护 → 擦账本 → 按 action 处置(§6)。"""
        async with self.lock:
            wt = self.active.get(name)
            if wt is None:
                raise WorktreeError(f"not found: {name}")

            if action == "remove" and not discard_changes:
                from archcode.worktree.changes import has_worktree_changes

                if has_worktree_changes(wt.path, wt.head_commit):
                    raise WorktreeError(
                        "worktree has changes, set discard_changes=true to force"
                    )

            # 擦账本:内存 None + 盘上写空——resume 正确工作的前提
            exiting_user = self.current_session.session_id if self.current_session else ""
            self.current_session = None
            save_worktree_session(self.worktree_dir, None)

            if self.resources is not None:
                self.resources.release_user(name, exiting_user)
            if action == "remove":
                await self._remove_worktree(name, wt, discard=discard_changes)

    # ------------------------------------------------------------------
    # auto_cleanup(§6.1:子 agent 正常退出的即时收尾)
    # ------------------------------------------------------------------

    async def auto_cleanup(self, name: str, head_commit: str | None = None) -> dict:
        """有改动 → 保留(返回路径+分支给主 agent);无改动 → 删。"""
        async with self.lock:
            wt = self.active.get(name)
            if wt is None:
                raise WorktreeError(f"not found: {name}")

        from archcode.worktree.changes import has_worktree_changes

        baseline = head_commit or wt.head_commit
        if (self.load_baseline(name) or {}).get("retained") or has_worktree_changes(wt.path, baseline):
            logger.info("auto_cleanup 保留: %s(有改动)", name)
            return {"kept": True, "path": wt.path, "branch": wt.branch}
        async with self.lock:
            wt = self.active.get(name)
            if wt is not None:
                if self.resources is not None:
                    from archcode.logctx import get_session_id
                    self.resources.release_user(name, get_session_id() or "")
                await self._remove_worktree(name, wt)
        logger.info("auto_cleanup 删除: %s(无改动)", name)
        return {"kept": False}

    # ------------------------------------------------------------------
    # 恢复(§2.7 四步)与查询
    # ------------------------------------------------------------------

    def restore_session(self) -> WorktreeSession | None:
        """启动时从盘上捡回未结束的会话;目录失效 → 清盘返回 None(宁丢不给僵尸)。"""
        session = load_worktree_session(self.worktree_dir)
        if session is None:
            return None
        head_sha = self.read_worktree_head_sha(session.worktree_path)
        if head_sha is None:
            logger.warning("worktree session 目录已失效,清除记录: %s", session.worktree_path)
            save_worktree_session(self.worktree_dir, None)
            return None
        flat_slug = flatten_slug(session.worktree_name)
        wt = Worktree(
            name=session.worktree_name,
            path=session.worktree_path,
            branch=f"worktree-{flat_slug}",
            based_on="",
            head_commit=head_sha,
        )
        self.active[wt.name] = wt
        self.current_session = session
        if self.resources is not None:
            self.resources.register_user(wt.name, session.session_id or "")
        logger.info("worktree session 恢复: %s -> %s", wt.name, wt.path)
        return session

    def list_worktrees(self) -> list[Worktree]:
        return list(self.active.values())

    def get_current_session(self) -> WorktreeSession | None:
        return self.current_session

    # ------------------------------------------------------------------
    # 后台清理任务的启停(§6.2;装配层在事件循环就绪处调用)
    # ------------------------------------------------------------------

    def ensure_cleanup_task(self, interval: int | None = None, cutoff_hours: int | None = None) -> None:
        """惰性启动常驻清理任务(已有在跑的则跳过);需在运行中的事件循环内调用。

        参数缺省时用装配层存下的配置值(默认 1 小时/次、24 小时过期,§6.2)。
        """
        from archcode.worktree.cleanup import start_stale_cleanup_task

        interval = interval if interval is not None else self._cleanup_interval
        cutoff_hours = cutoff_hours if cutoff_hours is not None else self._cleanup_cutoff
        if self.resources is not None:
            # AC-32: 同一工作区只启动一个共享清理任务
            started = self.resources.ensure_cleanup_task(
                lambda: start_stale_cleanup_task(self, interval, cutoff_hours)
            )
            if started:
                logger.info("worktree 后台清理任务已启动(共享): interval=%ss cutoff=%sh",
                            interval, cutoff_hours)
            return started
        if self._cleanup_task is not None and not self._cleanup_task.done():
            return False
        self._cleanup_task = asyncio.create_task(
            start_stale_cleanup_task(self, interval, cutoff_hours)
        )
        logger.info("worktree 后台清理任务已启动: interval=%ss cutoff=%sh", interval, cutoff_hours)
        return True

    async def shutdown_cleanup_task(self) -> None:
        if self.resources is not None:
            # 共享清理任务由工作区生命周期管理（WorkspaceResources.shutdown），
            # 单个 Manager 实例关闭不停止共享任务。
            return
        if self._cleanup_task is not None and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
        self._cleanup_task = None


def generate_worktree_name() -> str:
    """spawn 用的唯一名:agent-<8位hex>。命名模式即后台清理的临时标记
    (cleanup.EPHEMERAL_PATTERNS),两处必须同步定义(§6.2)。"""
    return f"agent-{secrets.token_hex(4)}"
