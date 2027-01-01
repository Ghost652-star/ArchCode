"""第三方技能隔离 Python 运行环境（R04 + F01–F06 修复）。

- 只使用用户选择/系统已安装的 Python 解释器创建项目隔离 venv，不下载 Python。
- 永不把冻结 Sidecar（PyInstaller backend.exe）当解释器；不改系统 Python、主项目 .venv 或全局 os.environ/PATH。
- 所有环境位于 paths.py 解析的项目数据目录 skill-envs/ 下（经项目路径助手支持桌面自定义数据目录）。
- F01：解析只认“当前项目自己的配置”，或在运行时明确持有 Worktree 归属且允许继承时使用所属主项目；
  不再遍历祖先目录、不靠路径前缀 / Git 关系 / 子 Agent 标志猜测；配置损坏明确报错不静默回退。
- F02：每个受管环境目录内写入归属标记（项目 ID/环境 ID/生命周期/nonce），并与项目登记文件交叉核对；
  未确认归属的目录绝不被清理。
- F03：不再整轮覆盖 Bash 的 PATH；适用技能在 SOP 中给出受管解释器绝对路径；命令级只登记占用而不改全局环境。
- F06：全部创建/切换/占用登记经项目级协调器（线程 + 跨进程文件锁）短临界区完成。
"""
from __future__ import annotations

import asyncio
import contextvars
import glob
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from archcode import paths as _paths
from archcode.skills import env_coord
from archcode.skills.env_errors import (
    EnvCancelled,
    EnvError,
    EnvFailure,
    EnvOperationBusy,
    EnvTimeout,
)
from archcode.skills.state import state_lock

log = logging.getLogger(__name__)

current_agent_ctx: contextvars.ContextVar[object | None] = contextvars.ContextVar("archcode_skill_agent_ctx", default=None)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_BREAKAWAY_FROM_JOB = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)

MARKER_NAME = ".archcode-env.json"
MARKER_FORMAT = 1

_ZIP_PREFIXES = ("env-",)


class EnvProcessFailed(EnvError):
    """子进程非零退出（F04：不得归类为取消）。"""

    def __init__(self, returncode: int, tail: str = "") -> None:
        super().__init__(f"子进程失败（退出码 {returncode}）")
        self.returncode = returncode
        self.tail = tail


# ── 环境变量与解释器发现 ─────────────────────────────────────────────────────


def _clean_host_env(work_dir_tmp: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")}
    work_dir_tmp.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = env["TMP"] = str(work_dir_tmp)
    env["PIP_CACHE_DIR"] = str(work_dir_tmp.parent / ".pip-cache")
    return env


def is_frozen_sidecar(path: str | Path) -> bool:
    p = Path(path)
    if p.name.lower() in ("backend.exe", "backend"):
        return True
    if getattr(sys_module(), "frozen", False) and p.resolve() == Path(sys_module().executable).resolve():
        return True
    return False


def sys_module():
    import sys
    return sys


def validate_interpreter(path: str | Path, timeout: float = 6.0) -> dict:
    if not path:
        raise EnvError("解释器路径为空")
    p = Path(str(path).strip().strip('"')).resolve()
    if not p.is_file():
        raise EnvError(f"解释器不存在: {p}")
    if is_frozen_sidecar(p):
        raise EnvError("不能将冻结桌面后端程序当作 Python 解释器")
    probe = "import sys,json; print(json.dumps({'exe': sys.executable, 'version': list(sys.version_info[:4])}))"
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME")}
    try:
        cp = subprocess.run(
            [str(p), "-I", "-c", probe],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
            env=env, creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise EnvError("解释器响应超时") from exc
    except OSError as exc:
        raise EnvError(f"无法启动解释器: {exc}") from exc
    if cp.returncode != 0:
        raise EnvError("解释器执行自检失败")
    try:
        data = json.loads(cp.stdout.strip().splitlines()[-1])
        ver = data["version"]
    except (ValueError, KeyError, IndexError) as exc:
        raise EnvError("解释器输出无法解析") from exc
    if not (ver[0] == 3 and 9 <= ver[1] <= 13):
        raise EnvError(f"暂不支持的 Python 版本: {ver[:3]}（支持 Python 3.9–3.13）")
    ver_str = ".".join(str(x) for x in ver[:3])
    is_main_venv = (not getattr(sys_module(), "frozen", False)) and p == Path(sys_module().executable).resolve()
    return {
        "path": str(p),
        "real_path": str(p.resolve()),
        "version": ver_str,
        "is_running_python": is_main_venv,
        "label": f"Python {ver_str}" + ("（ArchCode 当前运行环境，仅作参考）" if is_main_venv else ""),
    }


def discover_interpreters() -> list[dict]:
    candidates: list[str] = []
    for name in ("python", "python3"):
        w = shutil.which(name)
        if w:
            candidates.append(w)
    sys = sys_module()
    base_exe = getattr(sys, "_base_executable", None)
    if base_exe and not getattr(sys, "frozen", False):
        candidates.append(base_exe)

    extra = os.environ.get("ARCHCODE_EXTRA_PYTHON_PATHS", "")
    for item in extra.split(os.pathsep):
        if item.strip():
            candidates.append(item.strip())

    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        for pat in ("Programs/Python/Python3*/python.exe", "Programs/Python/Python3*/python3.exe"):
            candidates.extend(glob.glob(str(Path(local_app) / pat)))
    for pf in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if pf:
            candidates.extend(glob.glob(str(Path(pf) / "Python3*" / "python.exe")))
    for pat in ("C:/Python3*/python.exe",):
        candidates.extend(glob.glob(pat))

    py_launcher = shutil.which("py") if os.name == "nt" else None
    if py_launcher:
        try:
            cp = subprocess.run(
                [py_launcher, "-0p"], stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=5, creationflags=CREATE_NO_WINDOW,
            )
            for line in cp.stdout.splitlines():
                m = re.search(r"([A-Za-z]:\\[^\r\n]+python\.exe)", line)
                if m:
                    candidates.append(m.group(1).strip())
        except (OSError, subprocess.TimeoutExpired):
            pass

    out: list[dict] = []
    seen: set[str] = set()
    for c in candidates:
        try:
            rp = str(Path(c).resolve()).lower()
        except OSError:
            continue
        if rp in seen:
            continue
        seen.add(rp)
        try:
            info = validate_interpreter(c)
        except EnvError:
            continue
        if info["path"].lower() not in [x["real_path"].lower() for x in out]:
            info["real_path"] = info["path"]
        out.append(info)
    return out


# ── 项目路径（一律经 paths.py，支持桌面自定义数据目录）────────────────────────


def _config_file(work_dir: str | Path) -> Path:
    return _paths.project_data_dir(work_dir) / "skill-env.json"


def _env_root(work_dir: str | Path) -> Path:
    return _paths.project_skill_envs_dir(work_dir)


def read_env_config(work_dir: str | Path) -> dict | None:
    path = _config_file(work_dir)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise EnvError("技能环境配置文件损坏，请恢复或移除该配置文件后重试") from exc
    except OSError as exc:
        raise EnvError("技能环境配置文件无法读取") from exc


def _write_config_raw(work_dir: str | Path, cfg: dict) -> None:
    p = _config_file(work_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_env_config(work_dir: str | Path, cfg: dict) -> None:
    """原子写环境配置；随后对已有可靠登记的旧环境补标归属（禁止批量认领）。"""
    _write_config_raw(work_dir, cfg)
    try:
        sync_legacy_ownership(work_dir, cfg)
    except Exception:
        log.warning("legacy env ownership sync failed", exc_info=False)


def _venv_python(env_dir: Path) -> Path:
    if os.name == "nt":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def _env_bin_dir(env_dir: Path) -> Path:
    return env_dir / ("Scripts" if os.name == "nt" else "bin")


def default_python_path() -> str | None:
    return shutil.which("python") or shutil.which("python3")


# ── 归属标记与项目登记（F02）──────────────────────────────────────────────────


def _is_link_like(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    try:
        is_j = getattr(path, "is_junction", None)
        if is_j is not None and is_j():
            return True
    except OSError:
        pass
    try:
        import stat as _stat

        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        if attrs & getattr(_stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return True
    except OSError:
        return True
    return False


def marker_path(env_dir: str | Path) -> Path:
    return Path(env_dir) / MARKER_NAME


def read_marker(env_dir: str | Path) -> dict | None:
    try:
        data = json.loads(marker_path(env_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _write_marker(env_dir: Path, marker: dict) -> None:
    tmp = env_dir / (MARKER_NAME + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, env_dir / MARKER_NAME)


def write_marker_file(env_dir: str | Path, marker: dict) -> None:
    _write_marker(Path(env_dir), marker)


def expected_env_id(name: str) -> str | None:
    if name.startswith("env-"):
        return name
    for prefix in (".building-", ".staging-"):
        if name.startswith(prefix):
            return name[len(prefix):]
    return None


def register_owned_env(
    work_dir: str | Path,
    env_id: str,
    env_dir: str | Path,
    *,
    kind: str,
    lifecycle: str,
    nonce: str | None = None,
    job_id: str = "",
) -> dict:
    """登记环境归属并写入目录内标记（写入型调用，需在创建/改名后立即执行）。"""
    root = Path(work_dir).resolve()
    d = Path(env_dir)
    with env_coord.project_env_lock(root):
        reg = env_coord.ensure_registry_locked(root)
        old = reg["envs"].get(env_id) or {}
        nonce = nonce or old.get("nonce") or uuid.uuid4().hex
        created = old.get("created_at") or time.time()
        marker = {
            "format_version": MARKER_FORMAT,
            "project_id": reg["project_id"],
            "env_id": env_id,
            "kind": kind,
            "lifecycle": lifecycle,
            "nonce": nonce,
            "job_id": job_id,
            "created_at": created,
        }
        _write_marker(d, marker)
        entry = {
            "env_id": env_id,
            "kind": kind,
            "name": d.name,
            "lifecycle": lifecycle,
            "nonce": nonce,
            "created_at": created,
            "job_id": job_id,
        }
        reg["envs"][env_id] = entry
        reg["revision"] = int(reg.get("revision") or 0) + 1
        env_coord.write_registry(root, reg)
        return marker


def update_owned_env(
    work_dir: str | Path,
    env_id: str,
    *,
    env_dir: str | Path | None = None,
    kind: str | None = None,
    lifecycle: str | None = None,
    note: str | None = None,
) -> bool:
    root = Path(work_dir).resolve()
    with env_coord.project_env_lock(root):
        try:
            reg = env_coord.read_registry(root)
        except env_coord.RegistryCorrupt:
            return False
        entry = reg["envs"].get(env_id)
        if not entry:
            return False
        d = Path(env_dir) if env_dir is not None else (_env_root(root) / entry["name"])
        new_kind = kind or entry.get("kind") or "env"
        new_life = lifecycle or entry.get("lifecycle") or "previous"
        mk = read_marker(d)
        if not mk:
            return False
        mk.update(kind=new_kind, lifecycle=new_life)
        try:
            if d.is_dir() and not _is_link_like(d):
                _write_marker(d, mk)
        except OSError:
            return False
        entry.update({"kind": new_kind, "lifecycle": new_life, "name": d.name})
        if note is not None:
            entry["note"] = note
        reg["revision"] = int(reg.get("revision") or 0) + 1
        env_coord.write_registry(root, reg)
        return True


def rename_owned_env(work_dir: str | Path, env_id: str, new_dir: str | Path, *, lifecycle: str | None = None) -> bool:
    """目录改名后同步登记（只写登记文件，不写目录内文件，供提交临界区使用）。"""
    root = Path(work_dir).resolve()
    nd = Path(new_dir)
    with env_coord.project_env_lock(root):
        try:
            reg = env_coord.read_registry(root)
        except env_coord.RegistryCorrupt:
            return False
        entry = reg["envs"].get(env_id)
        if not entry:
            return False
        entry["name"] = nd.name
        if lifecycle:
            entry["lifecycle"] = lifecycle
        reg["revision"] = int(reg.get("revision") or 0) + 1
        env_coord.write_registry(root, reg)
        return True


def remove_owned_env_entry(work_dir: str | Path, env_id: str) -> None:
    root = Path(work_dir).resolve()
    with env_coord.project_env_lock(root):
        try:
            reg = env_coord.read_registry(root)
        except env_coord.RegistryCorrupt:
            return
        if env_id in reg["envs"]:
            reg["envs"].pop(env_id, None)
            reg["revision"] = int(reg.get("revision") or 0) + 1
            env_coord.write_registry(root, reg)


def verify_owned_env(
    work_dir: str | Path,
    env_root: Path,
    env_dir: Path,
    *,
    reg: dict | None = None,
) -> tuple[bool, str, dict | None]:
    """交叉核对：规范路径/非链接 + 目录标记 + 项目登记（项目 ID / env_id / kind / name / nonce）。"""
    root = Path(work_dir).resolve()
    env_root = Path(env_root).resolve()
    try:
        d_res = env_dir.resolve(strict=True)
    except OSError:
        return False, "目录不存在或无法解析", None
    if _is_link_like(env_dir) or env_dir.is_symlink():
        return False, "链接或联接点目录，已跳过", None
    if d_res.parent != env_root or d_res == env_root:
        return False, "目录不在本项目环境根目录内，已跳过", None
    if env_dir.name.startswith(".") and not (env_dir.name.startswith(".retired-") or env_dir.name.startswith(".staging-") or env_dir.name.startswith(".building-")):
        return False, "非常规环境目录，已跳过", None
    mk = read_marker(env_dir)
    if not isinstance(mk, dict):
        return False, "未确认归属，已跳过（缺少或无法识别的归属标记）", None
    if mk.get("format_version") != MARKER_FORMAT:
        return False, "未确认归属，已跳过（归属标记版本未知）", None
    if reg is None:
        try:
            reg = env_coord.read_registry(root)
        except env_coord.RegistryCorrupt:
            return False, "未确认归属，已跳过（项目归属登记不可用）", None
    if mk.get("project_id") != reg.get("project_id"):
        return False, "未确认归属，已跳过（标记属于其他项目）", None
    env_id = str(mk.get("env_id") or "")
    entry = reg.get("envs", {}).get(env_id)
    if not isinstance(entry, dict):
        return False, "未确认归属，已跳过（未在项目登记中）", None
    if entry.get("nonce") != mk.get("nonce"):
        return False, "未确认归属，已跳过（标记与登记不一致）", None
    if entry.get("kind") != mk.get("kind"):
        return False, "未确认归属，已跳过（标记与登记类型不一致）", None
    if entry.get("name") != env_dir.name:
        return False, "未确认归属，已跳过（登记目录名不一致）", None
    exp = expected_env_id(env_dir.name)
    if exp is not None and env_id != exp:
        return False, "未确认归属，已跳过（目录名与环境 ID 不匹配）", None
    return True, "", entry


def sync_legacy_ownership(work_dir: str | Path, cfg: dict | None) -> None:
    """仅对已有可靠登记（skill-env.json 的 active/previous）且 recipe.json 核对一致的旧环境补标。

    禁止扫描目录批量认领；没有可靠登记的旧目录保持未确认归属状态（清理时跳过）。
    """
    if not cfg:
        return
    root = Path(work_dir).resolve()
    try:
        env_root = _env_root(root).resolve()
    except Exception:
        return
    active = str(cfg.get("active_env_id") or "")
    ids = ([active] if active else []) + [str(x) for x in (cfg.get("previous_env_ids") or []) if x]
    if not ids:
        return
    with env_coord.project_env_lock(root):
        try:
            reg = env_coord.read_registry(root)
        except env_coord.RegistryCorrupt:
            return
        changed = False
        for eid in ids:
            if eid in reg["envs"]:
                continue
            d = env_root / eid
            if not d.is_dir() or _is_link_like(d) or d.resolve().parent != env_root:
                continue
            try:
                meta = json.loads((d / "recipe.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict) or meta.get("env_id") != eid:
                continue
            created = str(meta.get("created_env_path") or "")
            if not created or os.path.normcase(str(Path(created))) != os.path.normcase(str(d.resolve())):
                continue
            nonce = uuid.uuid4().hex
            marker = {
                "format_version": MARKER_FORMAT,
                "project_id": reg["project_id"],
                "env_id": eid,
                "kind": "env",
                "lifecycle": "active" if eid == active else "previous",
                "nonce": nonce,
                "job_id": "backfill",
                "created_at": time.time(),
            }
            try:
                _write_marker(d, marker)
            except OSError:
                continue
            reg["envs"][eid] = {
                "env_id": eid,
                "kind": "env",
                "name": d.name,
                "lifecycle": "active" if eid == active else "previous",
                "nonce": nonce,
                "created_at": marker["created_at"],
                "job_id": "backfill",
            }
            changed = True
        if changed:
            reg["revision"] = int(reg.get("revision") or 0) + 1
            env_coord.write_registry(root, reg)


def _delete_tree_strict(path: Path) -> None:
    shutil.rmtree(path)


def retire_owned_env(root: str | Path, env_id: str, *, env_dir: str | Path | None = None) -> tuple[str, str]:
    """清理一个已确认归属的环境目录：改名移出活动路径后严格物理删除。

    返回 ("deleted", "") / ("retired", 原因) / ("failed", 原因)。只处理本项目已核实归属的环境。
    """
    root = Path(root).resolve()
    with env_coord.project_env_lock(root):
        try:
            reg = env_coord.read_registry(root)
        except env_coord.RegistryCorrupt:
            return "failed", "归属登记不可用，无法安全清理"
        entry = reg["envs"].get(env_id)
        if not entry:
            return "failed", "未确认归属，已跳过"
        env_root = _env_root(root).resolve()
        src = Path(env_dir) if env_dir is not None else env_root / str(entry.get("name") or "")
        ok, reason, _ = verify_owned_env(root, env_root, src, reg=reg)
        if not ok:
            return "failed", reason
        if src.name.startswith(".retired-"):
            target = src
        else:
            target = src.with_name(f".retired-{src.name[:48]}-{uuid.uuid4().hex[:8]}")
            try:
                src.rename(target)
            except OSError:
                return "failed", "无法移出活动路径（可能已被占用或权限不足）"
            try:
                mk = read_marker(target) or {}
                mk.update(kind="retired", lifecycle="retired")
                _write_marker(target, mk)
            except OSError:
                pass
            entry.update({"kind": "retired", "lifecycle": "retired", "name": target.name})
            reg["revision"] = int(reg.get("revision") or 0) + 1
            env_coord.write_registry(root, reg)
    # 物理删除在项目锁外进行（目录已移出活动路径，不再可能被新解析选中）
    try:
        _delete_tree_strict(target)
    except OSError:
        return "retired", "已移出活动路径，物理清理未完成（文件可能被占用或受保护）"
    remove_owned_env_entry(root, env_id)
    return "deleted", ""


def _retire_path(path: Path) -> None:
    """通用临时目录清理（wheel 目录等，非受管环境）：改名后尽力删除，失败保留 .retired-。"""
    if not path.exists():
        return
    retired = path.with_name(f".retired-{path.name[:48]}-{uuid.uuid4().hex[:6]}")
    try:
        path.rename(retired)
    except OSError:
        retired = path
    try:
        shutil.rmtree(retired, ignore_errors=True)
    except Exception:
        pass


# ── 状态解析（F01 统一解析）────────────────────────────────────────────────────


def get_env_status(work_dir: str | Path) -> dict:
    root = Path(work_dir).resolve()
    try:
        env_coord.recover_project_env(root)
    except Exception:
        log.debug("env recovery check failed", exc_info=False)
    default_py = default_python_path()
    base_status = {
        "default_python": default_py,
        "envs_root": str(_env_root(root)),
        "config_rev": 0,
        "workspace": str(root),
        "owner_project": str(root),
        "inherited": False,
    }
    try:
        cfg = read_env_config(root)
    except EnvError as exc:
        return {"state": "invalid_config", "state_reason": str(exc), **base_status}
    if not cfg:
        return {"state": "not_configured", **base_status}

    env_id = str(cfg.get("active_env_id") or "")
    env_dir = (_env_root(root) / env_id).resolve()
    base_py = str(cfg.get("base_python") or "")
    base_ok = bool(base_py) and Path(base_py).is_file() and not is_frozen_sidecar(base_py)
    py_exe = _venv_python(env_dir)
    recipe_path = env_dir / "recipe.json"
    meta = {}
    if recipe_path.is_file():
        try:
            meta = json.loads(recipe_path.read_text(encoding="utf-8"))
        except ValueError:
            meta = {}

    common = {
        **base_status,
        "env_id": env_id,
        "env_dir": str(env_dir),
        "python": str(py_exe),
        "base_python": base_py,
        "base_python_exists": base_ok,
        "python_version": meta.get("python_version") or cfg.get("python_version") or "",
        "packages": cfg.get("packages") or {},
        "recipes": cfg.get("recipes") or [],
        "linked_skills": cfg.get("linked_skills") or [],
        "config_rev": int(cfg.get("config_rev") or 0),
        "previous_env_count": len(cfg.get("previous_env_ids") or []),
    }
    if not env_id or not env_dir.is_dir() or not py_exe.is_file():
        return {"state": "broken", "state_reason": "隔离环境目录或解释器不存在，请重新准备环境", **common}
    if _is_link_like(env_dir) or env_dir.resolve().parent != _env_root(root).resolve():
        return {"state": "broken", "state_reason": "隔离环境目录路径异常，已拒绝使用", **common}
    created_path = str(meta.get("created_env_path") or cfg.get("created_env_path") or "")
    if created_path and os.path.normcase(created_path) != os.path.normcase(str(env_dir.resolve())):
        return {
            "state": "needs_rebuild",
            "state_reason": "项目数据目录已迁移，虚拟环境不可直接搬运；已保存解释器与配方，确认后可重建（不自动下载 Python）",
            **common,
        }
    if not base_ok:
        return {"state": "broken", "state_reason": "原基础 Python 解释器已不可用，请重新选择解释器", **common}
    return {"state": "ready", **common}


def resolve_skill_env(work_dir: str | Path | None = None, *, agent=None) -> dict:
    """F01 统一解析：当前项目自己的配置优先；只有运行时显式持有的受管 Worktree 归属才可继承主项目。

    绝不遍历祖先目录、不依据路径前缀 / Git 关系 / 子 Agent 标志推断；配置损坏或路径失效明确返回原因，
    不改用父目录或其他项目。
    """
    eff_work = work_dir if work_dir is not None else getattr(agent, "_work_dir", None)
    if eff_work is None:
        return {"state": "not_configured", "state_reason": "当前没有项目工作目录", "reason_code": "no_workspace",
                "workspace": "", "owner_project": None, "inherited": False}
    root = Path(eff_work).resolve()
    try:
        own_cfg_path = _config_file(root)
        own_exists = own_cfg_path.exists()
    except Exception as exc:
        return {"state": "error", "state_reason": "项目数据目录不可用", "reason_code": "data_dir_invalid",
                "workspace": str(root), "owner_project": None, "inherited": False}

    if own_exists:
        st = get_env_status(root)
        return {**st, "workspace": str(root), "owner_project": str(root), "inherited": False,
                "reason_code": _state_reason_code(st)}

    owner = _explicit_worktree_owner(agent, root)
    if owner is not None:
        own_owner = Path(owner).resolve()
        st = get_env_status(own_owner)
        return {**st, "workspace": str(root), "owner_project": str(own_owner), "inherited": True,
                "reason_code": _state_reason_code(st)}

    return {
        "state": "not_configured",
        "state_reason": "当前项目未配置技能隔离环境（不继承其他目录的环境配置）",
        "reason_code": "no_config",
        "workspace": str(root),
        "owner_project": None,
        "inherited": False,
        "envs_root": str(_env_root(root)),
        "config_rev": 0,
    }


def _explicit_worktree_owner(agent, work_dir: Path) -> Path | None:
    """仅当运行时在 Agent 上显式标注了受管 Worktree 归属且当前目录匹配时才允许继承。"""
    if agent is None:
        return None
    owner = getattr(agent, "_skill_env_owner_root", None)
    if not owner:
        return None
    a_work = getattr(agent, "_work_dir", None)
    if a_work is None:
        return None
    try:
        if Path(a_work).resolve() != work_dir.resolve():
            return None
        owner_p = Path(owner).resolve()
    except OSError:
        return None
    if owner_p == work_dir:
        return None
    return owner_p


def _state_reason_code(st: dict) -> str:
    state = st.get("state")
    return {
        "ready": "ready",
        "not_configured": "no_config",
        "invalid_config": "invalid_config",
        "broken": "broken",
        "needs_rebuild": "needs_rebuild",
    }.get(state, "error")


def link_skills_to_env(work_dir: str | Path, skill_names: list[str]) -> None:
    with state_lock:
        cfg = read_env_config(work_dir)
        if not cfg:
            return
        names = sorted(set(cfg.get("linked_skills") or []) | set(skill_names))
        cfg["linked_skills"] = names
        cfg["config_rev"] = int(cfg.get("config_rev") or 0) + 1
        _write_env_config(work_dir, cfg)


# ── 子进程工具（F04：区分取消 / 超时 / 非零退出）────────────────────────────────


def _redact(text: str) -> str:
    return re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1***:***@", text)


def _dotenv_redact(text: str) -> str:
    return _redact(text)


def _run_subprocess(
    argv: list[str],
    *,
    env: dict,
    cwd: str | None = None,
    timeout: float = 180,
    log_lines: list[str] | None = None,
    cancel_event: threading.Event | None = None,
    sanitize=None,
) -> int:
    """运行子进程并在完成后返回退出码。

    - 取消：抛出 EnvCancelled（仅取消事件/取消请求触发）；
    - 超时：抛出 EnvTimeout；
    - 非零退出：抛出 EnvProcessFailed（绝不归类为取消）；
    - 日志行经脱敏（含可选 sanitize 回调，用于隐藏私有源地址等）。
    """
    proc = subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace",
        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        start_new_session=(os.name != "nt"),
    )
    deadline = time.monotonic() + timeout
    tail: list[str] = []

    def _clean(line: str) -> str:
        s = line.rstrip("\r\n")
        if sanitize is not None:
            try:
                s = sanitize(s)
            except Exception:
                pass
        s = _redact(s)
        return s

    def _pump() -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                s = _clean(raw)[:240]
                if not s:
                    continue
                if log_lines is not None:
                    log_lines.append(s)
                    if len(log_lines) > 80:
                        del log_lines[:20]
                tail.append(s)
                if len(tail) > 40:
                    del tail[:10]
        except Exception:
            pass

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    try:
        while True:
            code = proc.poll()
            if code is not None:
                break
            if cancel_event is not None and cancel_event.is_set():
                _kill_tree(proc)
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                raise EnvCancelled("cancelled")
            if time.monotonic() > deadline:
                _kill_tree(proc)
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                raise EnvTimeout(f"命令执行超时（{int(timeout)} 秒）")
            time.sleep(0.05)
    finally:
        try:
            reader.join(timeout=2)
        except Exception:
            pass
        if proc.poll() is None:
            _kill_tree(proc)
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
    if cancel_event is not None and cancel_event.is_set() and code == 0:
        raise EnvCancelled("cancelled")
    if code != 0:
        tail_text = "；".join(x.strip() for x in tail[-3:] if x.strip())[:400] or "命令失败"
        raise EnvProcessFailed(int(code), tail_text)
    return int(code)


def _tail_error(text: str) -> str:
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return _redact("；".join(lines[-3:]))[:400] or "命令失败"


def _kill_tree(proc) -> None:
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


# ── 创建隔离环境 ───────────────────────────────────────────────────────────────


def create_isolated_env(
    work_dir: str | Path,
    interpreter_path: str | Path,
    *,
    switch: bool = True,
    log_lines: list[str] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    info = validate_interpreter(interpreter_path)
    root = Path(work_dir).resolve()
    job_id = "create-" + uuid.uuid4().hex[:10]
    env_coord.claim_operation(root, "create", job_id)
    env_id = f"env-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    staging: Path | None = None
    final_dir: Path | None = None
    renamed = False
    try:
        try:
            env_root = _env_root(root).resolve()
        except Exception as exc:
            raise EnvError("项目数据目录不可用") from exc
        env_root.mkdir(parents=True, exist_ok=True)
        tmp_base = env_root / ".tmp"
        tmp_base.mkdir(exist_ok=True)
        target_dir = (env_root / env_id).resolve()
        if not target_dir.is_relative_to(env_root):
            raise EnvError("环境路径越界")
        final_dir = target_dir
        env = _clean_host_env(tmp_base)
        env["VIRTUAL_ENV"] = str(target_dir)

        staging = env_root / f".building-{env_id}"
        staging.mkdir(parents=False, exist_ok=False)
        registered = False
        try:
            register_owned_env(root, env_id, staging, kind="staging", lifecycle="building", job_id=job_id)
            registered = True
        except Exception as exc:
            try:
                staging.rmdir()
            except OSError:
                pass
            raise EnvError("无法登记技能环境归属，已停止创建") from exc

        try:
            code = _run_subprocess(
                [info["real_path"], "-m", "venv", str(staging)],
                env=env, timeout=180, log_lines=log_lines, cancel_event=cancel_event,
            )
        except EnvCancelled as exc:
            raise EnvFailure("cancelled", "已取消创建环境（未影响现有环境）") from exc
        except EnvTimeout as exc:
            raise EnvFailure("timeout", "创建虚拟环境超时（已清理临时目录，未影响现有环境）") from exc
        except EnvProcessFailed as exc:
            raise EnvFailure("create_failed", "创建虚拟环境失败，请检查解释器与磁盘空间") from exc
        py_exe = _venv_python(staging)
        if not py_exe.is_file():
            raise EnvFailure("create_failed", "虚拟环境未生成解释器")
        recipe_meta = {
            "env_id": env_id,
            "base_python": info["real_path"],
            "python_version": info["version"],
            "installed": {},
            "recipes": [],
            "created_env_path": str(target_dir),
        }
        (staging / "recipe.json").write_text(json.dumps(recipe_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        staging.rename(target_dir)
        renamed = True
        register_owned_env(root, env_id, target_dir, kind="env", lifecycle="unused", job_id=job_id)
        try:
            with env_coord.project_env_lock(root):
                if switch:
                    old = None
                    try:
                        old = read_env_config(root)
                    except EnvError:
                        old = {}
                    old = old or {}
                    prev_ids = [x for x in (old.get("previous_env_ids") or []) if isinstance(x, str)]
                    old_active = str(old.get("active_env_id") or "")
                    if old_active and old_active != env_id:
                        prev_ids.append(old_active)
                    cfg = {
                        "version": 1,
                        "active_env_id": env_id,
                        "base_python": info["real_path"],
                        "python_version": info["version"],
                        "created_env_path": str(target_dir),
                        "packages": {},
                        "recipes": [],
                        "linked_skills": old.get("linked_skills") or [],
                        "previous_env_ids": prev_ids,
                        "config_rev": int(old.get("config_rev") or 0) + 1,
                    }
                    _write_env_config(root, cfg)
                    update_owned_env(root, env_id, env_dir=target_dir, kind="env", lifecycle="active")
                    if old_active and old_active != env_id:
                        update_owned_env(root, old_active, kind="env", lifecycle="previous")
                else:
                    update_owned_env(root, env_id, env_dir=target_dir, kind="env", lifecycle="previous")
        except OSError as exc:
            raise EnvFailure("config_write_failed", "写入环境配置失败，已保留原环境") from exc
        return {"env_id": env_id, "env_dir": str(target_dir), "python": str(_venv_python(target_dir)),
                "base_python": info["real_path"], "version": info["version"]}
    except EnvFailure as exc:
        # 清理本次创建的环境目录（仅所有权明确的 staging / 已改名目录）
        if renamed and final_dir is not None:
            retire_owned_env(root, env_id, env_dir=final_dir)
        elif staging is not None and staging.exists():
            retire_owned_env(root, env_id, env_dir=staging)
        if exc.code == "cancelled":
            raise EnvError("已取消创建环境（未影响现有环境）") from exc
        raise EnvError(str(exc)) from exc
    except Exception:
        if renamed and final_dir is not None:
            retire_owned_env(root, env_id, env_dir=final_dir)
        elif staging is not None and staging.exists():
            retire_owned_env(root, env_id, env_dir=staging)
        raise
    finally:
        env_coord.release_operation(root, job_id)



# ── 技能环境说明与命令占用（F01/F03）────────────────────────────────────────────


def skill_env_hint(agent, skill_name: str) -> dict | None:
    """技能激活时返回其关联的受管环境信息；只有已确认关联（显式关联或声明 requires）才返回。

    仅声明 file_types 的技能不视为需要隔离环境；普通/日程命令环境由用户显式使用解释器绝对路径。
    """
    work_dir = getattr(agent, "_work_dir", None)
    if not work_dir:
        return None
    res = resolve_skill_env(work_dir, agent=agent)
    if res.get("state") != "ready" or not res.get("python"):
        return None
    linked = set(res.get("linked_skills") or [])
    loader = getattr(agent, "_skill_loader", None)
    manifest = None
    if loader is not None:
        try:
            manifest = loader.get(skill_name)
        except Exception:
            manifest = None
    associated = skill_name in linked or bool(manifest is not None and getattr(manifest, "requires", None))
    if not associated:
        return None
    return {
        "env_dir": res["env_dir"],
        "python": res["python"],
        "env_id": res.get("env_id", ""),
        "owner_project": res.get("owner_project") or str(Path(work_dir).resolve()),
        "workspace": res.get("workspace") or str(Path(work_dir).resolve()),
        "inherited": bool(res.get("inherited")),
        "config_rev": res.get("config_rev", 0),
    }


def env_for_skill_injection(agent, skill_name: str) -> str | None:
    hint = skill_env_hint(agent, skill_name)
    return hint["python"] if hint else None


def _lock_root_candidate(work_dir: Path, agent) -> Path:
    """在取得项目锁前确定环境所属项目候选（仅做路径/配置存在性判断，不读父目录）。"""
    root = Path(work_dir).resolve()
    try:
        if _config_file(root).exists():
            return root
    except Exception:
        return root
    owner = _explicit_worktree_owner(agent, root)
    return owner if owner is not None else root


def begin_command_env_usage(agent, fallback_work_dir: str | Path | None = None) -> list[str]:
    """命令启动前解析环境并登记占用（解析 + 占用在同一项目锁临界区内，避免清理空窗）。

    不修改宿主环境/子进程 env：适用技能通过 SOP 中的绝对解释器路径使用受管环境。
    返回占用键列表，调用方在进程真正退出（前台 finally / 后台进程退出 finally）后 release。
    """
    work_dir = getattr(agent, "_work_dir", None) or fallback_work_dir
    if not work_dir:
        return []
    work_path = Path(work_dir)
    lock_root = _lock_root_candidate(work_path, agent)
    keys: list[str] = []

    def _collect_targets() -> list[str]:
        targets: list[str] = []
        res = resolve_skill_env(work_path, agent=agent)
        if res.get("state") == "ready" and res.get("env_dir"):
            targets.append(str(res["env_dir"]))
        for d in (getattr(agent, "_active_skill_env_dirs", {}) or {}).values():
            if d and str(d) not in targets:
                targets.append(str(d))
        return targets

    try:
        with env_coord.project_env_lock(lock_root):
            # 在锁内重新解析，保证与清理的“复核→改名”互斥
            for d in _collect_targets():
                keys.append(env_usage_begin(d))
    except Exception:
        end_command_env_usage(keys)
        raise
    return keys


_EXIT_WATCHERS: set[asyncio.Task] = set()


def end_command_env_usage(keys: list[str] | None, proc=None) -> None:
    if keys and proc is not None and proc.returncode is None:
        # 停止超时不代表进程已退出。等待失败时保留占用。
        async def release_after_exit():
            await proc.wait()
            end_command_env_usage(keys)

        task = asyncio.create_task(release_after_exit())
        _EXIT_WATCHERS.add(task)
        task.add_done_callback(_EXIT_WATCHERS.discard)
        return
    for k in keys or []:
        try:
            env_usage_end(k)
        except Exception:
            pass


# ── 环境使用计数（防止运行中/占用中的环境被清理删除）────────────────────────
_USAGE_LOCK = threading.Lock()
_ENV_USAGE: dict[str, int] = {}
_LEASES: dict[str, Path] = {}
_LEASE_INSTANCE = uuid.uuid4().hex[:12]


def env_usage_begin(env_dir: str | Path) -> str:
    key = os.path.normcase(str(Path(env_dir).resolve()))
    with _USAGE_LOCK:
        if key not in _ENV_USAGE and read_marker(Path(key)):
            # 其他 Web/TUI 进程也必须看到本进程的占用。只创建独占文件。
            path = Path(key)
            lease = path.parent / f".use-{os.getpid()}-{_LEASE_INSTANCE}-{path.name}"
            lease.touch(exist_ok=False)
            _LEASES[key] = lease
        _ENV_USAGE[key] = _ENV_USAGE.get(key, 0) + 1
    return key


def env_usage_end(key: str) -> None:
    with _USAGE_LOCK:
        n = _ENV_USAGE.get(key, 0) - 1
        if n <= 0:
            _ENV_USAGE.pop(key, None)
            lease = _LEASES.pop(key, None)
            if lease:
                lease.unlink(missing_ok=True)
        else:
            _ENV_USAGE[key] = n


def env_in_use_ids(work_dir: str | Path) -> set[str]:
    try:
        root_key = os.path.normcase(str(_env_root(work_dir).resolve()))
    except Exception:
        return set()
    out = set()
    with _USAGE_LOCK:
        for key, n in _ENV_USAGE.items():
            if n > 0 and os.path.normcase(os.path.dirname(key)) == root_key:
                out.add(os.path.basename(key).lower())
        root = Path(root_key)
        if root.is_dir():
            for lease in root.iterdir():
                if lease.name.startswith(".use-"):
                    pid, _, suffix = lease.name[5:].partition("-")
                    _, _, name = suffix.partition("-")
                    if name and pid.isdecimal() and env_coord._pid_alive(int(pid)):
                        out.add(name.lower())
    return out


def env_in_use_paths() -> set[str]:
    with _USAGE_LOCK:
        return {k for k, n in _ENV_USAGE.items() if n > 0}
