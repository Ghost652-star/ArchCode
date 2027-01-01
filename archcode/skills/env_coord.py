"""技能运行环境项目级协调层（F06 / F05 / F02 共用）。

职责：
- 以规范化的环境所属项目为键协调“创建 / 安装 / 重建 / 切换 / 清理”：
  进程内 RLock（同项目重入、不同项目互不阻塞）+ 跨进程文件锁（filelock，仅覆盖短临界区）。
- 持久化“当前写操作”记录与最近一次终态（registry.operation / registry.last_job），
  使跨进程写者可见；进程异常退出后由 PID 存活检查识别为中断，而不是猜测。
- 提交日志（skill-env-commit.json）与重启恢复：只依据“最终路径可用 + 配置可读且指向新环境”
  判定提交成功，绝不按目录修改时间猜测；无法确认的记录保留目录并标记待处理。
- 本模块不导入 runtime_env / installer，避免循环导入；需要项目路径一律经 paths.py。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from filelock import FileLock, Timeout

from archcode import paths as _paths
from archcode.skills.env_errors import EnvError, EnvOperationBusy

REGISTRY_NAME = "skill-env-registry.json"
COMMIT_JOURNAL_NAME = "skill-env-commit.json"
LOCK_NAME = ".skill-env.lock"

REGISTRY_FORMAT = 1

_MEM_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.RLock] = {}
_FILE_LOCKS: dict[str, FileLock] = {}
_ACTIVE_OPS: dict[str, dict] = {}
_RECOVERING: set[str] = set()

_FROZEN_CHECK = None


def set_frozen_check(fn) -> None:
    """桌面数据目录迁移期间禁用新的环境写操作（由 Web 服务装配时注册）。"""
    global _FROZEN_CHECK
    _FROZEN_CHECK = fn


def _frozen() -> bool:
    if _FROZEN_CHECK is None:
        return False
    try:
        return bool(_FROZEN_CHECK())
    except Exception:
        return False


KIND_LABELS = {
    "create": "创建环境",
    "install": "安装依赖",
    "rebuild": "重建环境",
    "cleanup": "清理环境",
}


class RegistryCorrupt(EnvError):
    """归属登记文件损坏：拒绝猜测、保留原文件。"""


def project_key(work_dir: str | Path) -> str:
    return os.path.normcase(str(Path(work_dir).resolve()))


def _data_dir(work_dir: str | Path) -> Path:
    return Path(_paths.project_data_dir(work_dir))


def registry_path(work_dir: str | Path) -> Path:
    return _data_dir(work_dir) / REGISTRY_NAME


def journal_path(work_dir: str | Path) -> Path:
    return _data_dir(work_dir) / COMMIT_JOURNAL_NAME


def _lock_path(work_dir: str | Path) -> Path:
    return _data_dir(work_dir) / LOCK_NAME


def _atomic_json_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def project_env_lock(work_dir: str | Path):
    """同一项目串行、不同项目并行；进程内 RLock + 跨进程 FileLock。

    仅用于短临界区（登记任务、复核版本、更新指针、占用登记、清理改名），
    不得在持锁期间执行下载、子进程等待或验证。
    """
    key = project_key(work_dir)
    with _MEM_GUARD:
        rlock = _THREAD_LOCKS.get(key)
        if rlock is None:
            rlock = threading.RLock()
            _THREAD_LOCKS[key] = rlock
    with rlock:
        lp = _lock_path(work_dir)
        lp.parent.mkdir(parents=True, exist_ok=True)
        with _MEM_GUARD:
            flock = _FILE_LOCKS.get(key)
            if flock is None:
                flock = FileLock(str(lp), timeout=30, thread_local=True)
                _FILE_LOCKS[key] = flock
        try:
            flock.acquire()
        except Timeout as exc:
            raise EnvOperationBusy("等待该项目技能环境操作锁超时，请稍后重试") from exc
        try:
            yield
        finally:
            try:
                flock.release()
            except Exception:
                pass


# ── 登记文件读写（调用方通常已持项目锁；读取本身原子替换，安全）──────────────


def empty_registry() -> dict:
    return {
        "format_version": REGISTRY_FORMAT,
        "project_id": uuid.uuid4().hex,
        "revision": 0,
        "envs": {},
        "operation": None,
        "last_job": None,
    }


def read_registry(work_dir: str | Path) -> dict:
    p = registry_path(work_dir)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty_registry()
    except OSError as exc:
        raise RegistryCorrupt("技能环境归属登记文件无法读取") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RegistryCorrupt("技能环境归属登记文件损坏，请先恢复或移除该文件") from exc
    if not isinstance(data, dict) or data.get("format_version") != REGISTRY_FORMAT:
        raise RegistryCorrupt("技能环境归属登记文件版本不支持，已保留原文件")
    if not isinstance(data.get("envs"), dict) or not data.get("project_id"):
        raise RegistryCorrupt("技能环境归属登记文件结构无效")
    data.setdefault("revision", 0)
    data.setdefault("operation", None)
    data.setdefault("last_job", None)
    return data


def write_registry(work_dir: str | Path, reg: dict) -> None:
    _atomic_json_write(registry_path(work_dir), reg)


def ensure_registry_locked(work_dir: str | Path) -> dict:
    """需在 project_env_lock 内调用。不存在则创建；损坏时抛出 RegistryCorrupt。"""
    reg = read_registry(work_dir)
    if not registry_path(work_dir).exists():
        write_registry(work_dir, reg)
    return reg


def mutate_registry(work_dir: str | Path, fn: Callable[[dict], None], *, bump: bool = False) -> dict:
    """在项目锁内读取-修改-写回。fn 内可修改 reg；bump=True 时增加归属 revision。"""
    with project_env_lock(work_dir):
        reg = ensure_registry_locked(work_dir)
        fn(reg)
        if bump:
            reg["revision"] = int(reg.get("revision") or 0) + 1
        write_registry(work_dir, reg)
        return reg


# ── 提交日志 ────────────────────────────────────────────────────────────────


def read_journal(work_dir: str | Path) -> dict | None:
    p = journal_path(work_dir)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return {"__corrupt__": True}
    try:
        data = json.loads(raw)
    except ValueError:
        return {"__corrupt__": True}
    if not isinstance(data, dict):
        return {"__corrupt__": True}
    return data


def write_journal(work_dir: str | Path, journal: dict) -> None:
    _atomic_json_write(journal_path(work_dir), journal)


def update_journal(work_dir: str | Path, **fields) -> None:
    j = read_journal(work_dir)
    if not j or j.get("__corrupt__"):
        j = {}
    j.update(fields)
    write_journal(work_dir, j)


def clear_journal(work_dir: str | Path) -> None:
    try:
        journal_path(work_dir).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


# ── PID 存活探测（跨进程写者）────────────────────────────────────────────────


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                if ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return False
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


# ── 配置读取（仅用于恢复/复核，不导入 runtime_env）──────────────────────────


def read_config_safe(work_dir: str | Path) -> tuple[dict | None, str]:
    """返回 (配置字典或 None, 错误说明)。配置不存在视为 {}(不报错)。"""
    p = _data_dir(work_dir) / "skill-env.json"
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, ""
    except OSError:
        return None, "技能环境配置文件无法读取"
    try:
        data = json.loads(raw)
    except ValueError:
        return None, "技能环境配置文件损坏"
    if not isinstance(data, dict):
        return None, "技能环境配置文件结构无效"
    return data, ""


def _final_env_usable(env_dir: str | Path) -> bool:
    try:
        p = Path(env_dir)
        py = p / "Scripts" / "python.exe" if os.name == "nt" else p / "bin" / "python"
        return p.is_dir() and py.is_file()
    except OSError:
        return False


# ── 写操作登记 / 释放 / 当前状态 ────────────────────────────────────────────


def _op_owner_live(key: str, op: dict | None) -> bool:
    if not op or op.get("state") != "running":
        return False
    pid = int(op.get("pid") or 0)
    local = _ACTIVE_OPS.get(key)
    if pid == os.getpid():
        # 本进程内：必须在进程内活动表中（否则是被遗留/伪造的登记）
        return bool(local and local.get("job_id") == op.get("job_id"))
    return _pid_alive(pid)


def claim_operation(work_dir: str | Path, kind: str, job_id: str, *, validate: Callable[[dict], None] | None = None) -> dict:
    """短临界区：为该项目登记一个写操作；已有活动写操作时抛出 EnvOperationBusy。

    validate(reg) 在同一临界区内、登记写入前执行，用于复核预览/配置版本（变更时抛 EnvError 且不写登记）。
    """
    key = project_key(work_dir)
    if _frozen():
        raise EnvOperationBusy("数据目录正在迁移或即将重启，暂不能执行技能环境操作")
    with project_env_lock(work_dir):
        if _frozen():
            raise EnvOperationBusy("数据目录正在迁移或即将重启，暂不能执行技能环境操作")
        reg = ensure_registry_locked(work_dir)
        op = reg.get("operation")
        if op and op.get("state") == "running":
            if op.get("job_id") == job_id:
                return op
            if _op_owner_live(key, op):
                label = KIND_LABELS.get(str(op.get("kind") or ""), "其他操作")
                raise EnvOperationBusy(
                    f"该项目正在执行技能环境操作（{label}），请等待当前任务结束或先取消它"
                )
        if validate is not None:
            validate(reg)
            # validate 可能通过 get_env_status 触发恢复/更新登记，重新读取避免覆盖
            reg = ensure_registry_locked(work_dir)
            op = reg.get("operation")
            if op and op.get("state") == "running" and _op_owner_live(key, op) and op.get("job_id") != job_id:
                label = KIND_LABELS.get(str(op.get("kind") or ""), "其他操作")
                raise EnvOperationBusy(
                    f"该项目正在执行技能环境操作（{label}），请等待当前任务结束或先取消它"
                )
        op = {
            "job_id": job_id,
            "kind": kind,
            "pid": os.getpid(),
            "started_at": time.time(),
            "state": "running",
            "phase": "claimed",
        }
        reg["operation"] = op
        write_registry(work_dir, reg)
        _ACTIVE_OPS[key] = dict(op)
        return op


def update_operation(work_dir: str | Path, job_id: str, **fields) -> None:
    """短临界区更新当前写操作字段（阶段/提交状态等）；不匹配则不生效。"""
    key = project_key(work_dir)
    if _frozen():
        raise EnvOperationBusy("数据目录正在迁移或即将重启，暂不能执行技能环境操作")
    with project_env_lock(work_dir):
        if _frozen():
            raise EnvOperationBusy("数据目录正在迁移或即将重启，暂不能执行技能环境操作")
        reg = ensure_registry_locked(work_dir)
        op = reg.get("operation")
        if op and op.get("state") == "running" and op.get("job_id") == job_id:
            op.update(fields)
            write_registry(work_dir, reg)
        local = _ACTIVE_OPS.get(key)
        if local and local.get("job_id") == job_id:
            local.update(fields)


def release_operation(work_dir: str | Path, job_id: str, *, last_job: dict | None = None) -> None:
    """短临界区：释放本次写操作；可选写入最近终态供重启/刷新后读取。"""
    key = project_key(work_dir)
    with project_env_lock(work_dir):
        local = _ACTIVE_OPS.get(key)
        if local and local.get("job_id") == job_id:
            _ACTIVE_OPS.pop(key, None)
        # 损坏的登记保留供恢复，迟到的旧任务不能覆盖新任务的结果。
        reg = read_registry(work_dir)
        op = reg.get("operation")
        if not op or op.get("job_id") != job_id:
            return
        reg["operation"] = None
        if last_job is not None:
            reg["last_job"] = last_job
        write_registry(work_dir, reg)


def current_operation(work_dir: str | Path) -> dict | None:
    """返回当前活动的写操作（仅活着的进程/登记）；死进程登记会触发恢复后视为空闲。"""
    key = project_key(work_dir)
    try:
        reg = read_registry(work_dir)
    except RegistryCorrupt:
        return None
    op = reg.get("operation")
    if op and op.get("state") == "running" and not _op_owner_live(key, op):
        recover_project_env(work_dir)
        try:
            reg = read_registry(work_dir)
        except RegistryCorrupt:
            return None
        op = reg.get("operation")
    if op and op.get("state") == "running" and _op_owner_live(key, op):
        return dict(op)
    return None


def has_active_operation(work_dir: str | Path) -> bool:
    return current_operation(work_dir) is not None


def get_last_job(work_dir: str | Path) -> dict | None:
    try:
        return read_registry(work_dir).get("last_job")
    except RegistryCorrupt:
        return None


# ── 重启恢复：遗留写操作与提交日志 ───────────────────────────────────────────


def _recover_journal_locked(work_dir: str | Path, reg: dict) -> dict | None:
    """在项目锁内处理提交日志。返回恢复摘要（无日志则 None）。

    判定只基于：最终路径可用、配置可读且指向该环境、归属标记存在。
    绝不按目录修改时间猜测激活项。
    """
    journal = read_journal(work_dir)
    if not journal:
        return None
    if journal.get("__corrupt__"):
        return {
            "status": "journal_corrupt",
            "message": "发现无法解析的提交记录，已保留文件和目录，未做任何切换或删除",
        }
    env_id = str(journal.get("env_id") or "")
    final_dir = str(journal.get("final_dir") or "")
    old_active = str(journal.get("old_active_env_id") or "")
    cfg, cfg_err = read_config_safe(work_dir)
    active = str((cfg or {}).get("active_env_id") or "")
    usable = bool(final_dir) and _final_env_usable(final_dir)
    marker_ok = False
    if usable:
        try:
            mk = json.loads((Path(final_dir) / ".archcode-env.json").read_text(encoding="utf-8"))
            marker_ok = isinstance(mk, dict) and mk.get("format_version") == 1 and mk.get("env_id") == env_id and mk.get("project_id") == reg.get("project_id")
        except (OSError, ValueError):
            marker_ok = False

    summary: dict
    if cfg is not None and active == env_id and usable and marker_ok:
        # 提交实际已完成（可能在写终态前中断）
        entry = (reg.get("envs") or {}).get(env_id)
        if isinstance(entry, dict):
            entry["kind"] = "env"
            entry["lifecycle"] = "active"
            entry["name"] = Path(final_dir).name
        summary = {
            "status": "committed",
            "env_id": env_id,
            "message": "检测到上次提交已完成且配置指向新环境，已确认激活",
        }
        clear_journal(work_dir)
        return summary

    # 尚未提交成功：保留旧活动指针；新目录（若已改名）标记待清理，不自动删除
    if usable:
        entry = (reg.get("envs") or {}).get(env_id)
        if isinstance(entry, dict):
            entry["kind"] = "env"
            entry["lifecycle"] = "pending_cleanup"
            entry["name"] = Path(final_dir).name
            entry["note"] = "上次提交未完成，目录保留待用户确认清理"
        summary = {
            "status": "incomplete_kept",
            "env_id": env_id,
            "state": journal.get("state") or "",
            "active_env_id": active or old_active,
            "message": "上次提交未完成：已保留原活动环境，新环境目录标记待处理（未删除）",
        }
    else:
        summary = {
            "status": "incomplete_no_final",
            "env_id": env_id,
            "state": journal.get("state") or "",
            "active_env_id": active or old_active,
            "message": "上次提交未完成：未发现完整的最终环境目录，原环境保持不变",
        }
    # 不删除日志内容中的证据；清理日志但把摘要留在 registry.last_recovery
    clear_journal(work_dir)
    return summary


def recover_project_env(work_dir: str | Path) -> dict | None:
    """检查并恢复本项目的遗留写操作与未完成提交。短临界区，不执行删除。

    返回恢复摘要（无遗留则 None）。
    """
    key = project_key(work_dir)
    try:
        if not registry_path(work_dir).exists() and not journal_path(work_dir).exists():
            return None
    except OSError:
        return None
    with project_env_lock(work_dir):
        if key in _RECOVERING:
            return None
        _RECOVERING.add(key)
        try:
            try:
                reg = read_registry(work_dir)
            except RegistryCorrupt:
                return {"status": "registry_corrupt", "message": "归属登记文件损坏，未做任何处理"}
            op = reg.get("operation")
            if op and op.get("state") == "running" and _op_owner_live(key, op):
                # 本进程有活动写操作：其提交日志由操作自身管理，不做恢复处理
                return None
            journal = read_journal(work_dir)
            op_stale = bool(op and op.get("state") == "running" and not _op_owner_live(key, op))
            if not op_stale and not journal:
                return None
            summary = _recover_journal_locked(work_dir, reg) if journal else None
            if op_stale:
                if not (summary and summary.get("status") == "committed"):
                    # 未完成提交或没有提交日志 → 记为中断失败，保留目录且不改旧指针
                    reg["last_job"] = {
                        "job_id": op.get("job_id"),
                        "kind": op.get("kind"),
                        "state": "failed",
                        "stage": op.get("phase") or "interrupted",
                        "reason_code": "interrupted",
                        "step": "上次任务因应用退出或重启而中断，原环境保持不变",
                        "error": "任务被中断；残留目录已保留待确认，未自动切换或删除任何环境",
                        "old_env_usable": True,
                        "finished_at": time.time(),
                        "log": [],
                        "result": None,
                    }
                    summary = summary or {"status": "operation_interrupted", "message": "检测到中断的写操作，原环境保持不变"}
                    summary["operation"] = {"job_id": op.get("job_id"), "kind": op.get("kind"), "phase": op.get("phase")}
                else:
                    # 提交已完成：把遗留操作视为成功收尾
                    reg["last_job"] = {
                        "job_id": op.get("job_id"),
                        "kind": op.get("kind"),
                        "state": "done",
                        "stage": "committed",
                        "reason_code": "installed",
                        "step": "上次提交已完成并在重启后确认",
                        "error": "",
                        "old_env_usable": True,
                        "finished_at": time.time(),
                        "log": [],
                        "result": {"env_id": journal.get("env_id") if isinstance(journal, dict) else None},
                    }
                reg["operation"] = None
                _ACTIVE_OPS.pop(key, None)
            if summary:
                summary["at"] = time.time()
                reg["last_recovery"] = summary
            write_registry(work_dir, reg)
            return summary
        finally:
            _RECOVERING.discard(key)


def has_busy_resources_for_migration(work_dir: str | Path) -> bool:
    """桌面迁移前检查：存在活动的环境写操作即视为忙。"""
    try:
        from archcode.skills.runtime_env import env_in_use_ids
        return has_active_operation(work_dir) or bool(env_in_use_ids(work_dir))
    except Exception:
        # 无法确认时保守认为忙，避免迁移打断安装
        return True
