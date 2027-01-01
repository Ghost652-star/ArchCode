"""受控补齐依赖安装器（R06 + F02/F04/F05/F06 修复）。

安全边界：
- 客户端只能传 recipe_id 与预览 token；包名、版本、URL/目录来源全部由服务端配方与受信配置决定。
- 默认官方 PyPI 源（可用服务端环境变量 ARCHCODE_SKILL_PKG_INDEX_URL 或本地离线包目录
  ARCHCODE_SKILL_PKG_SOURCE_DIR 覆盖，绝不接受请求参数中的源或任意 URL）。
- 每个 wheel 校验官方 PyPI JSON SHA256（在线源）或受信哈希清单（本地源）；只装 wheel 不跑 sdist setup。
- 在全新临时 venv 中安装并严格校验全部计划包后，在项目级协调锁的提交临界区原子切换 active_env 指针；
  提交前接受取消绝不切换；提交段内取消接口明确返回已进入提交。失败时保留旧环境，
  新目录仅在确认归属且不被占用时回收，否则登记待处理。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from archcode.skills import deps, env_coord
from archcode.skills.env_errors import (
    EnvCancelled,
    EnvError,
    EnvFailure,
    EnvOperationBusy,
    EnvTimeout,
)
from archcode.skills.runtime_env import (
    CREATE_NO_WINDOW,
    EnvProcessFailed,
    _config_file,
    _delete_tree_strict,
    _env_root,
    _is_link_like,
    _retire_path,
    _run_subprocess,
    _venv_python,
    _write_env_config,
    create_isolated_env,
    env_in_use_ids,
    expected_env_id,
    get_env_status,
    read_env_config,
    read_marker,
    register_owned_env,
    rename_owned_env,
    retire_owned_env,
    update_owned_env,
    verify_owned_env,
    write_marker_file,
)

log = logging.getLogger(__name__)

MIN_FREE_BYTES = 300 * 1024 * 1024
DEFAULT_INDEX_URL = "https://pypi.org/simple"

_LOCK = threading.Lock()
_PREVIEWS: dict[str, dict] = {}
_COMPLETED: dict[str, dict] = {}
_JOBS: dict[str, dict] = {}  # key = str(Path(work_dir).resolve())
_JOB_BY_ID: dict[str, dict] = {}
_CLEANUP_PREVIEWS: dict[str, dict] = {}


def _work_key(work_dir: str | Path) -> str:
    # 与既有 _JOBS 键及测试兼容：保留 Path.resolve() 的原始大小写
    return str(Path(work_dir).resolve())


def _package_source() -> dict:
    local_dir = os.environ.get("ARCHCODE_SKILL_PKG_SOURCE_DIR", "").strip()
    if local_dir:
        return {"kind": "local_dir", "path": str(Path(local_dir).resolve()), "label": "本地离线包目录（服务端配置）"}
    url = os.environ.get("ARCHCODE_SKILL_PKG_INDEX_URL", "").strip() or DEFAULT_INDEX_URL
    return {"kind": "pypi", "index_url": url, "label": "PyPI 兼容源（服务端配置）"}


def _sanitize_line(line: str, source: dict) -> str:
    s = str(line)
    if source.get("kind") == "pypi":
        url = str(source.get("index_url") or "")
        if url:
            s = s.replace(url, "<服务端配置的包源>")
    else:
        path = str(source.get("path") or "")
        if path:
            s = s.replace(path, "<服务端配置的离线包源>")
    s = re.sub(r"(https?://[^\s/@]+:)[^\s/@]+@", r"\1***@", s)
    return s


def _load_trusted_hashes() -> dict[str, str] | None:
    raw = os.environ.get("ARCHCODE_SKILL_PKG_HASHES", "").strip()
    if not raw:
        return None
    p = Path(raw)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return json.loads(raw)


def _plan_packages(cfg: dict | None, recipe: dict) -> tuple[list[dict], list[str]]:
    """合并当前环境已记录的配方包集合与新配方包；同名包不同锁定版本视为冲突。"""
    recipe_ids = list((cfg or {}).get("recipes") or [])
    if recipe["id"] not in recipe_ids:
        recipe_ids.append(recipe["id"])
    by_dist: dict[str, dict] = {}
    conflicts: list[str] = []
    for rid in recipe_ids:
        r = deps.RECIPES.get(rid)
        if not r or not r.get("installable"):
            continue
        for p in r["packages"]:
            prev = by_dist.get(p["dist"])
            if prev and prev["version"] != p["version"]:
                conflicts.append(f"{p['dist']}: 需要 {prev['version']} 与 {p['version']} 两个版本")
            else:
                by_dist[p["dist"]] = dict(p)
    ordered = sorted(by_dist.values(), key=lambda x: (0 if x["dist"] == "lxml" else 1, x["dist"]))
    return ordered, conflicts


def preview_install(work_dir: str | Path, recipe_id: str) -> dict:
    rec = deps.RECIPES.get(recipe_id)
    if not rec:
        raise EnvError("未知的安装配方（仅支持服务端内置配方）")
    env_coord.recover_project_env(work_dir)
    st = get_env_status(work_dir)
    source = _package_source()
    if not rec["installable"]:
        return {
            "ok": False, "installable": False, "recipe": _public_recipe(rec),
            "manual_instructions": rec["scope"], "env": st, "reason_code": "manual_required",
            "message": rec["scope"],
        }
    if st.get("state") == "invalid_config":
        return {"ok": False, "installable": True, "recipe": _public_recipe(rec), "env": st,
                "reason_code": "invalid_config",
                "message": st.get("state_reason") or "技能环境配置文件损坏"}
    cfg = read_env_config(work_dir)
    base = st if st.get("state") == "ready" else None
    if st.get("state") == "needs_rebuild":
        return {"ok": False, "installable": True, "recipe": _public_recipe(rec), "env": st, "reason_code": "needs_rebuild",
                "message": "环境迁移后需先重建再安装，请点击重建环境"}
    if not base:
        return {"ok": False, "installable": True, "recipe": _public_recipe(rec), "env": st, "reason_code": "no_environment",
                "message": "请先选择 Python 解释器并创建项目隔离环境，再安装依赖"}

    packages, conflicts = _plan_packages(cfg, rec)
    env_root = Path(st["envs_root"])
    free = shutil.disk_usage(str(env_root.parent if not env_root.exists() else env_root)).free if (env_root.exists() or env_root.parent.exists()) else 0
    reqs = [{"key": p["dist"], "dist": p["dist"], "module": p["module"], "kind": "python"} for p in packages]
    check = deps.probe_python_env(st["python"], reqs) if reqs else {"results": []}
    probe_map = {r["key"]: r for r in check.get("results", [])}

    items = []
    for p in packages:
        cur = probe_map.get(p["dist"]) or {}
        items.append({
            "dist": p["dist"], "version": p["version"], "module": p["module"],
            "currently_installed": cur.get("status") == "installed" and cur.get("version") == p["version"],
            "current_version": cur.get("version"),
        })

    linked_skills: list[str] = []
    try:
        from archcode.skills.bindings import get_bindings
        for ext, b in (get_bindings(work_dir).get("bindings") or {}).items():
            if ext in rec.get("formats", []) and b.get("name"):
                linked_skills.append(b["name"])
    except Exception:
        pass

    ok = not conflicts
    token = uuid.uuid4().hex
    with _LOCK:
        _PREVIEWS[token] = {
            "work_dir": _work_key(work_dir), "recipe_id": recipe_id, "env_id": st["env_id"],
            "config_rev": st["config_rev"], "packages": packages,
            "recipe_ids": list(dict.fromkeys((cfg or {}).get("recipes", []) + [recipe_id])),
            "source": source, "linked_skills": linked_skills, "expires_at": time.time() + 600, "ok": ok,
            "python_version": st.get("python_version") or "",
        }
        for k in [k for k, v in _PREVIEWS.items() if v["expires_at"] < time.time()]:
            _PREVIEWS.pop(k, None)

    return {
        "ok": ok, "installable": True, "token": token, "recipe": _public_recipe(rec),
        "env": {k: st.get(k) for k in ("state", "env_id", "env_dir", "python", "base_python", "python_version")},
        "packages": items,
        # 不向客户端暴露私有包源地址/路径/查询参数；仅显示种类与固定标签
        "source": {"kind": source["kind"], "label": source["label"]},
        "impacts": {
            "network": source["kind"] == "pypi",
            "disk_free_bytes": free,
            "estimated_install_bytes": 80 * 1024 * 1024,
            "system_python_modified": False,
            "main_project_venv_modified": False,
            "strategy": "在独立临时虚拟环境中安装全部锁定版本，验证包元数据通过后在提交临界区原子切换；旧环境保留可回退，不影响正在运行的任务。",
        },
        "version_conflicts": conflicts,
        "reason_code": "version_conflict" if conflicts else "preview_ready",
        "message": "版本冲突：" + "；".join(conflicts) if conflicts else rec["scope"],
    }


def _public_recipe(rec: dict) -> dict:
    return {k: rec.get(k) for k in ("id", "title", "installable", "formats", "scope")}


def _job_public(job: dict | None) -> dict | None:
    if not job:
        return None
    return {k: job.get(k) for k in (
        "job_id", "kind", "recipe_id", "state", "step", "stage", "reason_code", "error",
        "result", "started_at", "finished_at", "cancel_requested", "committing", "old_env_usable",
        "log",
    )}


def _terminal(job: dict, state: str, *, reason_code: str, step: str, error: str = "", result: dict | None = None) -> bool:
    """写入唯一终态：只允许第一次写入；迟到取消/异常不得覆盖。"""
    with job["_lock"]:
        if job.get("_terminal_written"):
            return False
        job["_terminal_written"] = True
        job["_final_state"] = state
        job["reason_code"] = reason_code
        job["step"] = step
        job["error"] = error
        job["result"] = result
        job["finished_at"] = time.time()
        job["committing"] = False
    if job.get("old_env_id"):
        job["old_env_usable"] = _old_env_usable(job.get("work_dir"), job["old_env_id"])
    return True


def _old_env_usable(work_dir: str | Path | None, old_id: str) -> bool:
    if not work_dir:
        return False
    try:
        st = get_env_status(work_dir)
    except Exception:
        return False
    if st.get("state") == "ready" and (not old_id or st.get("env_id") == old_id):
        return True
    if old_id:
        try:
            return _venv_python(Path(st.get("envs_root")) / old_id).is_file()
        except Exception:
            return False
    return False


def cancel_install(work_dir: str | Path, job_id: str | None = None) -> dict:
    root = Path(work_dir).resolve()
    with _LOCK:
        job = _JOBS.get(_work_key(root))
    if not job or (job_id and job.get("job_id") != job_id):
        last = env_coord.get_last_job(root)
        return {
            "ok": True, "cancel_requested": False,
            "job_id": job_id or ((last or {}).get("job_id") if last else None),
            "state": (last or {}).get("state") if last else None,
            "committing": False,
            "message": "没有正在运行的安装任务，取消请求未生效",
        }
    with job["_lock"]:
        if job.get("_terminal_written") or job.get("state") != "running":
            return {
                "ok": True, "cancel_requested": False, "job_id": job["job_id"],
                "state": job.get("_final_state", job.get("state")), "reason_code": job.get("reason_code", ""),
                "committing": False,
                "message": f"任务已结束（{job.get('state')}），取消请求未生效，终态保持不变",
            }
        if job.get("committing"):
            return {
                "ok": True, "cancel_requested": False, "job_id": job["job_id"],
                "state": "running", "committing": True, "reason_code": "committing",
                "message": "任务已进入不可中断的提交阶段，无法取消；将完成切换或在失败时安全回滚，原环境不会被破坏",
            }
        if job.get("cancel_requested"):
            return {
                "ok": True, "cancel_requested": True, "job_id": job["job_id"],
                "state": "running", "committing": False,
                "message": "已请求取消，任务将在提交前安全终止，原环境保持不变",
            }
        job["cancel_requested"] = True
        job["cancel_event"].set()
        job["step"] = "已请求取消，等待在提交前安全终止…"
        return {
            "ok": True, "cancel_requested": True, "job_id": job["job_id"],
            "state": "running", "committing": False,
            "message": "已请求取消，任务将在提交前安全终止，原环境保持不变",
        }


def get_install_status(work_dir: str | Path) -> dict:
    root = Path(work_dir).resolve()
    env_coord.recover_project_env(root)
    with _LOCK:
        job = _JOBS.get(_work_key(root))
    public = None
    if job:
        with job["_lock"]:
            public = _job_public(job)
    if public is None:
        last = env_coord.get_last_job(root)
        if last:
            public = {
                "log": [], "result": None, "step": "", "stage": "", "reason_code": "", "error": "",
                "cancel_requested": False, "committing": False, "old_env_usable": None,
                **{k: v for k, v in last.items() if k != "log"},
                "log": list(last.get("log") or []),
            }
            public.setdefault("kind", "install")
    return {"job": public, "env": get_env_status(work_dir), "operation": env_coord.current_operation(root)}


def confirm_and_start_install(work_dir: str | Path, token: str) -> dict:
    root = Path(work_dir).resolve()
    key = _work_key(root)
    with _LOCK:
        done = _COMPLETED.get(token)
        if done and done.get("work_dir") == str(root):
            return {**done, "duplicate": True}

    def _validate(_reg: dict) -> None:
        with _LOCK:
            prev_l = _PREVIEWS.get(token or "")
        if not prev_l or prev_l["work_dir"] != key:
            raise EnvError("安装预览 token 无效，请重新查看安装内容")
        if prev_l["expires_at"] < time.time():
            with _LOCK:
                _PREVIEWS.pop(token, None)
            raise EnvError("安装预览已过期（超过 10 分钟），请重新查看安装内容")
        if not prev_l.get("ok"):
            with _LOCK:
                _PREVIEWS.pop(token, None)
            raise EnvError("安装预览存在版本冲突或未通过校验，禁止确认安装，请重新调整")
        st = get_env_status(root)
        if st.get("state") == "invalid_config":
            raise EnvError(st.get("state_reason") or "技能环境配置文件损坏")
        if st.get("state") != "ready" or st.get("env_id") != prev_l["env_id"] or st.get("config_rev") != prev_l["config_rev"]:
            with _LOCK:
                _PREVIEWS.pop(token, None)
            raise EnvError("目标环境在预览后已变化，请重新检查并预览安装内容")

    job_id = uuid.uuid4().hex[:12]
    # 原子取得写操作资格（同项目已有安装/重建/创建操作时拒绝）
    env_coord.claim_operation(root, "install", job_id, validate=_validate)
    with _LOCK:
        prev = _PREVIEWS.pop(token, None)
        if prev is None:
            env_coord.release_operation(root, job_id)
            done = _COMPLETED.get(token)
            if done and done.get("work_dir") == str(root):
                return {**done, "duplicate": True}
            raise EnvError("安装预览 token 无效，请重新查看安装内容")
        cancel_evt = threading.Event()
        job = {
            "job_id": job_id, "kind": "install", "work_dir": str(root), "recipe_id": prev["recipe_id"],
            "state": "running", "step": "准备临时环境…", "stage": "prepare", "reason_code": "",
            "log": [], "error": "", "result": None, "started_at": time.time(), "finished_at": None,
            "cancel_event": cancel_evt, "cancel_requested": False, "committing": False,
            "old_env_id": prev.get("env_id") or "", "old_env_usable": None,
            "_lock": threading.RLock(), "_terminal_written": False,
        }
        _JOBS[key] = job
        _JOB_BY_ID[job_id] = job
    t = threading.Thread(target=_run_install_job, args=(job, prev, token), daemon=True, name=f"skill-env-install-{job_id}")
    job["thread"] = t
    try:
        t.start()
    except Exception:
        _terminal(job, "failed", reason_code="start_failed", step="安装线程启动失败")
        job["state"] = "failed"
        env_coord.release_operation(root, job_id, last_job=_job_public(job))
        raise EnvError("安装线程启动失败") from None
    return {"ok": True, "started": True, "job_id": job_id}


def _build_clean_env(env_root: Path) -> tuple[dict, Path]:
    tmp_dir = env_root / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    for k in list(env.keys()):
        if k.upper() in ("PYTHONPATH", "PYTHONHOME"):
            env.pop(k, None)
    env["TEMP"] = env["TMP"] = str(tmp_dir)
    env["PIP_CACHE_DIR"] = str(env_root / ".pip-cache")
    return env, tmp_dir


def _staging_setup(root: Path, env_root: Path, env_id: str, base_py: str, build_env: dict, job: dict, log: list[str], cancel_evt: threading.Event, sanitize) -> tuple[Path, Path, Path]:
    staging = env_root / f".staging-{env_id}"
    final_dir = (env_root / env_id).resolve()
    if not final_dir.is_relative_to(env_root):
        raise EnvFailure("create_failed", "环境路径越界，已停止")
    staging.mkdir(parents=False, exist_ok=False)
    registered = False
    try:
        try:
            register_owned_env(root, env_id, staging, kind="staging", lifecycle="staging", job_id=job["job_id"])
            registered = True
        except Exception:
            raise EnvFailure("create_failed", "无法登记新环境归属，已停止")
        try:
            _run_subprocess(
                [base_py, "-m", "venv", str(staging)],
                env=build_env, timeout=180, log_lines=log, cancel_event=cancel_evt, sanitize=sanitize,
            )
        except EnvCancelled:
            raise
        except EnvTimeout:
            raise EnvFailure("timeout", "创建临时虚拟环境超时（原环境未修改）")
        except EnvProcessFailed:
            raise EnvFailure("create_failed", "创建临时虚拟环境失败（原环境未修改）")
        py_exe = _venv_python(staging)
        if not py_exe.is_file():
            raise EnvFailure("create_failed", "临时虚拟环境未生成解释器")
        return staging, final_dir, py_exe
    except Exception:
        # 暂存目录在本函数内创建：失败/取消时立即按归属回收，避免遗留 .staging-* 被误当作可清理或长期占用
        if staging.exists():
            if registered:
                try:
                    retire_owned_env(root, env_id, env_dir=staging)
                except Exception:
                    pass
            else:
                try:
                    staging.rmdir()
                except OSError:
                    pass
        raise


def _validate_packages(py_exe: Path, packages: list[dict]) -> None:
    """严格校验计划内每个包与版本；结果缺项判失败。"""
    reqs = [{"key": p["dist"], "dist": p["dist"], "module": p["module"], "kind": "python"} for p in packages]
    expect = {p["dist"]: p["version"] for p in packages}
    probe = deps.probe_python_env(str(py_exe), reqs, timeout=8)
    deps.invalidate_cache()
    if not probe.get("ok"):
        raise EnvFailure("verify_failed", "临时环境包验证查询失败，原环境未修改")
    got = {r.get("key"): r for r in probe.get("results") or [] if isinstance(r, dict)}
    missing = [k for k in expect if k not in got]
    if missing:
        raise EnvFailure("verify_incomplete", "临时环境依赖校验结果缺项：" + "、".join(sorted(missing)) + "（未切换，原环境未修改）")
    bad = []
    for k, want in expect.items():
        r = got[k]
        if r.get("status") != "installed" or r.get("version") != want:
            bad.append(f"{k} 期望 {want} 实得 {r.get('version') or r.get('status')}")
    if bad:
        raise EnvFailure("verify_failed", "临时环境依赖校验未通过：" + "；".join(bad))


def _retire_safely(root: Path, env_id: str | None, env_dir: Path | None) -> tuple[str, str]:
    if not env_id or env_dir is None or not env_dir.exists():
        return "gone", ""
    try:
        return retire_owned_env(root, env_id, env_dir=env_dir)
    except Exception:
        return "failed", "清理新目录时出现异常"


def _rollback_new_dir(root: Path, env_id: str, final_dir: Path) -> str:
    """提交失败后回收本次新建环境（仅确认归属且非使用中）；无法回收时登记待处理并返回原因。"""
    status, detail = _retire_safely(root, env_id, final_dir)
    if status == "deleted":
        return ""
    if status == "retired":
        try:
            update_owned_env(root, env_id, kind="retired",
                             lifecycle="retired", note="提交失败后物理清理未完成：" + detail)
        except Exception:
            pass
        return "已移出活动路径但物理清理未完成（" + detail + "）"
    try:
        update_owned_env(root, env_id, env_dir=final_dir, kind="env", lifecycle="pending_cleanup",
                         note="提交失败后无法安全回收：" + (detail or status))
    except Exception:
        pass
    return "无法安全回收（" + (detail or status) + "），已登记待处理"


def _commit_env(root: Path, env_root: Path, job: dict, prev: dict, env_id: str, staging: Path, final_dir: Path, base_py: str) -> dict:
    """安装与重建共用的提交段（F05）：短临界区内复核 → 改名 → 写配置 → 校验成功判据。"""
    job_lock = job["_lock"]
    cancel_evt = job["cancel_event"]
    old_active = str(prev.get("env_id") or "")
    old_rev = int(prev.get("config_rev") or 0)
    expect = {p["dist"]: p["version"] for p in prev["packages"]}
    recipe_ids = list(prev.get("recipe_ids") or [])

    with env_coord.project_env_lock(root):
        # 1) 进入提交段前最后一次接受取消；此后取消接口明确返回 committing
        with job_lock:
            if job.get("cancel_requested") or cancel_evt.is_set():
                raise EnvCancelled("cancelled")
            if job.get("_terminal_written"):
                raise EnvFailure("cancelled_after_terminal", "任务已结束，未提交")
            job["committing"] = True
        try:
            # 2) 复核配置版本与暂存目录归属
            cfg, err = env_coord.read_config_safe(root)
            if err or cfg is None:
                raise EnvFailure("config_changed", "环境配置无法读取或已损坏，未切换（原环境保持不变）")
            if str(cfg.get("active_env_id") or "") != old_active or int(cfg.get("config_rev") or 0) != old_rev:
                raise EnvFailure("config_changed", "目标环境配置在安装期间已变化，未切换（请重新预览）")
            ok, reason, _entry = verify_owned_env(root, env_root, staging)
            if not ok:
                raise EnvFailure("ownership_lost", "临时环境归属复核失败，未切换（" + reason + "）")

            journal = {
                "job_id": job["job_id"], "env_id": env_id, "staging_dir": str(staging),
                "final_dir": str(final_dir), "old_active_env_id": old_active, "old_config_rev": old_rev,
                "old_config_snapshot": cfg, "packages": expect, "recipes": recipe_ids,
                "state": "renaming", "started_at": time.time(),
            }
            try:
                env_coord.write_journal(root, journal)
            except OSError:
                raise EnvFailure("journal_write_failed", "无法记录提交日志，未切换（原环境保持不变）")
            # 3) 标记为提交中（登记与目录标记同步）
            try:
                register_owned_env(root, env_id, staging, kind="env", lifecycle="committing", job_id=job["job_id"])
            except Exception:
                env_coord.clear_journal(root)
                raise EnvFailure("metadata_write_failed", "写入新环境归属元数据失败，原环境未修改")
            # 4) 目录改名
            try:
                staging.rename(final_dir)
            except OSError:
                env_coord.clear_journal(root)
                raise EnvFailure("rename_failed", "切换失败：无法将新环境移动到最终位置（原环境未修改）")
            if not rename_owned_env(root, env_id, final_dir, lifecycle="committing"):
                try:
                    final_dir.rename(staging)
                except OSError:
                    pass
                env_coord.clear_journal(root)
                raise EnvFailure("rename_failed", "切换失败：环境归属登记同步失败（原环境未修改）")
            try:
                env_coord.write_journal(root, {**journal, "state": "renamed"})
            except OSError:
                pass
            env_coord.update_operation(root, job["job_id"], phase="committing")
            # 5) 写配置（原子替换；失败保留旧配置）
            new_cfg = {
                "version": 1,
                "active_env_id": env_id,
                "base_python": base_py,
                "python_version": prev.get("python_version") or "",
                "created_env_path": str(final_dir),
                "packages": expect,
                "recipes": recipe_ids,
                "linked_skills": sorted(set((cfg.get("linked_skills") or []) + (prev.get("linked_skills") or []))),
                "previous_env_ids": list(dict.fromkeys([x for x in (cfg.get("previous_env_ids") or []) if isinstance(x, str)] + ([old_active] if old_active and old_active != env_id else []))),
                "config_rev": int(cfg.get("config_rev") or 0) + 1,
            }
            try:
                _write_env_config(root, new_cfg)
            except Exception:
                try:
                    env_coord.update_journal(root, state="config_failed")
                except Exception:
                    pass
                pending = _rollback_new_dir(root, env_id, final_dir)
                env_coord.clear_journal(root)
                msg = "写入环境配置失败，原环境保持不变" + (("；新环境目录待处理：" + pending) if pending else "；已回收本次新建目录")
                raise EnvFailure("config_write_failed", msg)
            # 6) 成功判据：最终路径可用 + 配置可读且指向新环境
            verified = False
            try:
                readback = read_env_config(root)
                verified = bool(readback and readback.get("active_env_id") == env_id and _venv_python(final_dir).is_file())
            except Exception:
                verified = False
            metadata_failed = False
            if verified:
                try:
                    metadata_failed = not update_owned_env(
                        root, env_id, env_dir=final_dir, kind="env", lifecycle="active"
                    )
                except Exception:
                    metadata_failed = True
            if not verified or metadata_failed:
                restore_ok = True
                try:
                    _write_env_config(root, cfg)
                except Exception:
                    restore_ok = False
                pending = "保留提交日志与新目录等待恢复"
                if restore_ok:
                    pending = _rollback_new_dir(root, env_id, final_dir)
                    env_coord.clear_journal(root)
                msg = "新环境归属更新失败" if metadata_failed else "新环境配置校验失败"
                msg += "，旧配置恢复失败，请检查配置文件" if not restore_ok else "，已恢复原配置"
                if pending:
                    msg += "；新环境目录待处理：" + pending
                raise EnvFailure("metadata_write_failed" if metadata_failed else "config_verify_failed", msg)
            # 7) 归属生命周期
            if old_active and old_active != env_id:
                try:
                    if old_active in env_coord.read_registry(root).get("envs", {}):
                        update_owned_env(root, old_active, kind="env", lifecycle="previous")
                except Exception:
                    pass
            try:
                env_coord.write_journal(root, {**journal, "state": "committed", "committed_at": time.time()})
            except OSError:
                pass
            return {"env_id": env_id, "python": str(_venv_python(final_dir)), "packages": expect}
        except EnvCancelled:
            with job_lock:
                job["committing"] = False
            raise
        except EnvFailure:
            with job_lock:
                job["committing"] = False
            raise


def _run_install_job(job: dict, prev: dict, token: str) -> None:
    root = Path(job["work_dir"])
    log_lines: list[str] = job["log"]
    cancel_evt: threading.Event = job["cancel_event"]
    env_id: str | None = None
    staging: Path | None = None
    source = prev.get("source") or {}
    sanitize = lambda line: _sanitize_line(line, source)  # noqa: E731
    try:
        st0 = get_env_status(root)
        if st0.get("state") != "ready":
            raise EnvFailure("config_changed", "目标环境在安装前已不可用，未修改任何环境")
        env_root = Path(st0["envs_root"]).resolve()
        env_root.mkdir(parents=True, exist_ok=True)
        job["stage"] = "prepare"
        probe_path = env_root / f".write-probe-{job['job_id']}"
        try:
            probe_path.write_bytes(b"ok")
            probe_path.unlink(missing_ok=True)
        except OSError:
            raise EnvFailure("permission_denied", "目标环境目录不可写，请检查磁盘权限或路径只读属性")
        try:
            free = shutil.disk_usage(str(env_root)).free
        except OSError:
            raise EnvFailure("disk_error", "磁盘状态查询失败，未修改现有环境")
        if free < MIN_FREE_BYTES:
            raise EnvFailure("disk_full", f"磁盘剩余空间不足（剩余 {free // (1024 * 1024)} MiB），未修改现有环境")
        base_py = prev_env_base_python(root)
        build_env, tmp_dir = _build_clean_env(env_root)
        job["stage"] = "create"
        job["step"] = "创建独立临时虚拟环境…"
        env_coord.update_operation(root, job["job_id"], phase="create")
        env_id = "env-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        staging, final_dir, py_exe = _staging_setup(root, env_root, env_id, base_py, build_env, job, log_lines, cancel_evt, sanitize)

        job["stage"] = "download"
        job["step"] = "下载锁定版本 wheel…"
        env_coord.update_operation(root, job["job_id"], phase="download")
        wheel_dir = staging.parent / f".wheels-{env_id}"
        wheel_dir.mkdir(parents=True, exist_ok=True)
        try:
            _fetch_and_install(job, py_exe, prev, wheel_dir, tmp_dir, build_env, sanitize=sanitize)
        finally:
            _retire_path(wheel_dir)
        if cancel_evt.is_set():
            raise EnvCancelled("cancelled")

        job["stage"] = "verify"
        job["step"] = "验证临时环境包元数据（不导入目标包）…"
        env_coord.update_operation(root, job["job_id"], phase="verify")
        _validate_packages(py_exe, prev["packages"])

        job["stage"] = "metadata"
        job["step"] = "写入新环境元数据…"
        try:
            recipe_meta = {
                "env_id": env_id, "base_python": base_py,
                "python_version": prev.get("python_version") or st_version(root),
                "created_env_path": str(final_dir),
                "installed": {p["dist"]: p["version"] for p in prev["packages"]},
                "recipes": list(prev.get("recipe_ids") or []),
            }
            (staging / "recipe.json").write_text(json.dumps(recipe_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            raise EnvFailure("metadata_write_failed", "写入新环境元数据失败，原环境未修改")
        if cancel_evt.is_set() or job.get("cancel_requested"):
            raise EnvCancelled("cancelled")

        job["stage"] = "commit"
        job["step"] = "提交并切换环境…"
        result = _commit_env(root, env_root, job, prev, env_id, staging, final_dir, base_py)
        deps.invalidate_cache()
        if _terminal(job, "done", reason_code="installed", step="安装并切换完成", result=result):
            with _LOCK:
                _COMPLETED[token] = {"ok": True, "work_dir": str(root), **result}
    except EnvCancelled:
        pending = ""
        if staging is not None and staging.exists():
            status, detail = _retire_safely(root, env_id, staging)
            if status in ("retired", "failed"):
                pending = "；本次新建临时目录待处理：" + detail
        _terminal(job, "cancelled", reason_code="cancelled_before_commit",
                  step="已取消安装；原环境保持可用且未修改", error=("已取消安装" + pending))
    except EnvFailure as exc:
        pending = ""
        if staging is not None and staging.exists():
            status, detail = _retire_safely(root, env_id, staging)
            if status in ("retired", "failed"):
                pending = "；本次新建临时目录待处理：" + detail
        _terminal(job, "failed", reason_code=exc.code, step="安装失败，原环境保持可用",
                  error=(str(exc) + pending)[:400])
    except EnvTimeout as exc:
        _cleanup_staging_quiet(root, env_id, staging)
        _terminal(job, "failed", reason_code="timeout", step="安装超时，原环境保持可用",
                  error=(str(exc) + "；原环境未修改")[:400])
    except EnvProcessFailed as exc:
        _cleanup_staging_quiet(root, env_id, staging)
        code = {"create": "create_failed", "download": "download_failed", "install": "install_failed"}.get(job.get("stage", ""), "install_failed")
        _terminal(job, "failed", reason_code=code, step="安装失败，原环境保持可用",
                  error="子进程执行失败，原环境未修改")
    except EnvError as exc:
        _cleanup_staging_quiet(root, env_id, staging)
        _terminal(job, "failed", reason_code="prepare_failed", step="安装失败，原环境保持可用",
                  error=str(exc)[:400])
    except Exception as exc:  # noqa: BLE001
        _cleanup_staging_quiet(root, env_id, staging)
        log_lines.append("ERROR: 内部错误类型 " + type(exc).__name__)
        _terminal(job, "failed", reason_code="internal_error", step="安装失败，原环境保持可用",
                  error="发生未预期错误，原环境未修改（详情已隐藏）")
    finally:
        final_state = job.get("_final_state", "failed")
        snapshot = _job_public(job)
        if snapshot is not None:
            snapshot = {**snapshot, "kind": "install", "state": final_state}
            snapshot.pop("log", None)
        try:
            with env_coord.project_env_lock(root):
                env_coord.release_operation(root, job["job_id"], last_job=snapshot)
                j = env_coord.read_journal(root)
                if j and j.get("state") == "committed" and j.get("job_id") == job["job_id"]:
                    env_coord.clear_journal(root)
        except Exception:
            log.warning("release env operation failed", exc_info=False)
        finally:
            # 轮询读到终态时，旧环境检查与写操作释放已结束。
            with job["_lock"]:
                job["state"] = final_state


def _cleanup_staging_quiet(root: Path, env_id: str | None, staging: Path | None) -> None:
    if staging is not None and staging.exists() and env_id:
        try:
            retire_owned_env(root, env_id, env_dir=staging)
        except Exception:
            pass


def st_version(root: Path) -> str:
    return get_env_status(root).get("python_version", "")


def prev_env_base_python(root: Path) -> str:
    st = get_env_status(root)
    bp = st.get("base_python")
    if not bp or not Path(bp).is_file():
        raise EnvFailure("base_python_missing", "基础解释器不可用，请重新选择解释器")
    return bp


def _fetch_and_install(job: dict, py_exe: Path, prev: dict, wheel_dir: Path, tmp_dir: Path, build_env: dict, sanitize=None) -> None:
    source = prev["source"]
    cancel_evt: threading.Event = job["cancel_event"]
    log_lines: list[str] = job["log"]
    wheels: list[Path] = []

    for idx, pkg in enumerate(prev["packages"]):
        if cancel_evt.is_set():
            raise EnvCancelled("cancelled")
        dist, ver = pkg["dist"], pkg["version"]
        pkg_dl = wheel_dir / f"p{idx}"
        pkg_dl.mkdir(parents=True, exist_ok=True)
        job["stage"] = "download"
        job["step"] = f"获取 {dist}=={ver}（仅 wheel，不构建源码包）…"
        if source["kind"] == "local_dir":
            argv = [
                str(py_exe), "-m", "pip", "download", "--disable-pip-version-check", "--no-input",
                "--no-index", "--find-links", source["path"], "--only-binary=:all:", "--no-deps",
                "--dest", str(pkg_dl), f"{dist}=={ver}",
            ]
            timeout = 120
        else:
            argv = [
                str(py_exe), "-m", "pip", "download", "--disable-pip-version-check", "--no-input",
                "--only-binary=:all:", "--no-deps", "--dest", str(pkg_dl), f"{dist}=={ver}",
            ] + ([] if source["index_url"] == DEFAULT_INDEX_URL else ["--index-url", source["index_url"]])
            timeout = 180
        try:
            _run_subprocess(argv, env=build_env, timeout=timeout, log_lines=log_lines, cancel_event=cancel_evt, sanitize=sanitize)
        except EnvCancelled:
            raise
        except EnvTimeout:
            raise EnvFailure("timeout", f"获取 {dist}=={ver} 超时（已停止，原环境未修改）")
        except EnvProcessFailed:
            if source["kind"] == "local_dir":
                raise EnvFailure("download_failed", f"离线包源缺少兼容的 {dist}=={ver} wheel（或无对应 Python 平台包），已停止")
            raise EnvFailure("download_failed", f"下载 {dist}=={ver} 失败（请检查网络或离线包源配置）")
        found = _find_local_wheel(pkg_dl, dist, ver)
        _verify_wheel_hash(dist, ver, found, source)
        wheels.append(found)

    job["stage"] = "install"
    job["step"] = "安装已校验 wheel 到临时环境（--no-index --no-deps）…"
    for w in wheels:
        if cancel_evt.is_set():
            raise EnvCancelled("cancelled")
        try:
            _run_subprocess(
                [str(py_exe), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                 "--no-index", "--no-deps", str(w)],
                env=build_env, timeout=180, log_lines=log_lines, cancel_event=cancel_evt, sanitize=sanitize,
            )
        except EnvCancelled:
            raise
        except EnvTimeout:
            raise EnvFailure("timeout", f"安装 {w.name} 超时（原环境未修改）")
        except EnvProcessFailed:
            raise EnvFailure("install_failed", f"安装 {w.name} 失败（原环境未修改）")


def _wheel_name_version_ok(filename: str, dist: str, version: str) -> bool:
    stem = filename[:-4] if filename.endswith(".whl") else ""
    parts = stem.split("-")
    if len(parts) < 5:
        return False
    wname = parts[0].replace("_", "-").lower()
    expected = dist.replace("_", "-").lower()
    return wname == expected and parts[1] == version


def _find_local_wheel(directory: Path, dist: str, version: str) -> Path:
    if not directory.is_dir():
        raise EnvFailure("download_failed", f"离线包目录不存在，无法获取 {dist}=={version}")
    matches = sorted(p for p in directory.glob("*.whl") if _wheel_name_version_ok(p.name, dist, version))
    if not matches:
        raise EnvFailure("download_failed", f"包源中缺少锁定版本的 wheel：{dist}=={version}（无兼容二进制包，已停止，不使用源码构建）")
    return matches[0]


def _verify_wheel_hash(dist: str, ver: str, path: Path, source: dict) -> None:
    if not _wheel_name_version_ok(path.name, dist, ver):
        raise EnvFailure("checksum_failed", f"下载文件名与锁定包版本不符: {path.name}（期望 {dist}=={ver}）")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if source["kind"] == "local_dir":
        expected_map = _load_trusted_hashes()
        if expected_map is not None:
            expected = expected_map.get(path.name)
            if expected != digest:
                raise EnvFailure("checksum_failed", f"{path.name} SHA256 校验失败（受信清单不匹配），已拒绝安装")
        return
    url = f"https://pypi.org/pypi/{dist}/{ver}/json"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            meta = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise EnvFailure("checksum_failed", f"无法获取 PyPI 官方哈希元数据进行校验: {type(exc).__name__}") from exc
    expected = {u.get("digests", {}).get("sha256"): u.get("filename") for u in meta.get("urls", [])}
    if digest not in expected or expected[digest] != path.name:
        raise EnvFailure("checksum_failed", f"{path.name} SHA256 与 PyPI 官方记录不一致，已拒绝安装")


# ── 清理（F02 / F06）───────────────────────────────────────────────────────────


def _scan_cleanup(root: Path, env_root: Path) -> dict:
    """计算清理预览（只读，不修改任何目录或登记）。"""
    try:
        cfg = read_env_config(root)
        cfg_err = ""
    except EnvError as exc:
        cfg = None
        cfg_err = str(exc)
    try:
        reg = env_coord.read_registry(root)
        reg_err = ""
    except env_coord.RegistryCorrupt as exc:
        reg = None
        reg_err = str(exc)
    active_id = str((cfg or {}).get("active_env_id") or "")
    in_use = env_in_use_ids(root)
    removable: list[dict] = []
    protected: list[dict] = []
    skipped: list[dict] = []
    if env_root.is_dir():
        for child in sorted(env_root.iterdir()):
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            name = child.name
            if name in (".pip-cache", ".tmp") or name.startswith(".wheels"):
                continue
            low = name.lower()
            if not (low.startswith("env-") or low.startswith(".retired-") or low.startswith(".staging-") or low.startswith(".building-")):
                continue
            if _is_link_like(child):
                protected.append({"id": name, "reason": "链接或联接点目录，不处理"})
                continue
            if cfg_err:
                skipped.append({"id": name, "reason": "环境配置不可用，无法确认活动环境，已跳过"})
                continue
            if reg_err:
                skipped.append({"id": name, "reason": "未确认归属，已跳过（项目归属登记不可用）"})
                continue
            if active_id and low == active_id.lower():
                protected.append({"id": name, "reason": "当前活动环境"})
                continue
            if low in in_use:
                protected.append({"id": name, "reason": "使用中（存在运行中的命令占用）"})
                continue
            ok, reason, entry = verify_owned_env(root, env_root, child, reg=reg)
            if not ok or entry is None:
                skipped.append({"id": name, "reason": reason or "未确认归属，已跳过"})
                continue
            if low.startswith(".building-") or low.startswith(".staging-"):
                protected.append({"id": name, "reason": "已确认归属但处于暂存/构建阶段，不自动清理"})
                continue
            if entry.get("lifecycle") == "active":
                protected.append({"id": name, "reason": "当前活动环境"})
                continue
            if entry.get("kind") in ("staging", "building") or entry.get("lifecycle") in ("building", "staging", "committing"):
                protected.append({"id": name, "reason": "正在构建或提交中的环境"})
                continue
            item = {
                "id": name, "env_id": entry.get("env_id"), "kind": entry.get("kind"),
                "lifecycle": entry.get("lifecycle"), "path": str(child),
            }
            if entry.get("note"):
                item["note"] = entry.get("note")
            removable.append(item)
    return {
        "removable": removable, "protected": protected, "skipped": skipped,
        "config_rev": int((cfg or {}).get("config_rev") or 0),
        "registry_revision": int((reg or {}).get("revision") or 0),
        "config_error": cfg_err, "registry_error": reg_err,
    }


def cleanup_inactive_envs(
    work_dir: str | Path,
    confirm: bool = False,
    *,
    preview_token: str | None = None,
    ids: list[str] | None = None,
) -> dict:
    root = Path(work_dir).resolve()
    try:
        env_coord.recover_project_env(root)
    except Exception:
        pass
    env_root = _env_root(root).resolve()

    # 统一拒绝：安装/重建/创建进行中，或存在活动写操作
    install_running = False
    op = env_coord.current_operation(root)
    with _LOCK:
        j = _JOBS.get(_work_key(root))
        if j and j.get("state") == "running":
            install_running = True
    if op is not None or install_running:
        return {
            "confirm_required": True, "removable": [], "protected": [{"id": "*", "reason": "安装任务进行中，禁止清理任何环境目录"}],
            "skipped": [], "deleted": [], "retired": [], "failed": [],
            "reason": "安装任务进行中，禁止清理",
        }

    if not confirm:
        scan = _scan_cleanup(root, env_root)
        token = uuid.uuid4().hex
        with _LOCK:
            _CLEANUP_PREVIEWS[token] = {
                "work_dir": _work_key(root),
                "items": {
                    it["id"]: {"env_id": it["env_id"], "nonce": None}
                    for it in scan["removable"]
                },
                "config_rev": scan["config_rev"], "registry_revision": scan["registry_revision"],
                "expires_at": time.time() + 600,
            }
            # 记录每个可清理项的 nonce（用于确认时校验目录身份）
            try:
                reg = env_coord.read_registry(root)
                for it in scan["removable"]:
                    e = reg.get("envs", {}).get(it["env_id"]) or {}
                    _CLEANUP_PREVIEWS[token]["items"][it["id"]]["nonce"] = e.get("nonce")
            except Exception:
                pass
            for k in [k for k, v in _CLEANUP_PREVIEWS.items() if v["expires_at"] < time.time()]:
                _CLEANUP_PREVIEWS.pop(k, None)
        return {
            "confirm_required": True, "token": token,
            "removable": scan["removable"], "protected": scan["protected"], "skipped": scan["skipped"],
            "deleted": [], "retired": [], "failed": [],
            "config_rev": scan["config_rev"], "registry_revision": scan["registry_revision"],
        }

    if not isinstance(ids, list):
        raise EnvError("确认清理必须提供预览中选中的环境 ID 列表")
    with _LOCK:
        pv = _CLEANUP_PREVIEWS.get(preview_token or "")
        if pv is not None and pv["work_dir"] == _work_key(root):
            pv = dict(pv)
            pv["items"] = dict(pv["items"])
        else:
            pv = None
    if pv is None:
        raise EnvError("清理预览已过期或无效，请重新预览后再确认")
    if pv["expires_at"] < time.time():
        with _LOCK:
            _CLEANUP_PREVIEWS.pop(preview_token or "", None)
        raise EnvError("清理预览已过期，请重新预览后再确认")

    cleanup_id = uuid.uuid4().hex
    env_coord.claim_operation(root, "cleanup", cleanup_id)
    try:
        return _cleanup_selected(root, env_root, pv, ids, cleanup_id)
    finally:
        env_coord.release_operation(root, cleanup_id)


def _cleanup_selected(root, env_root, pv, ids, cleanup_id):
    revision = pv["registry_revision"]
    deleted: list[dict] = []
    retired: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    protected: list[dict] = []
    selected = [str(x) for x in ids]
    for sid in selected:
        meta = pv["items"].get(sid)
        if meta is None:
            skipped.append({"id": sid, "reason": "不在预览可清理列表中，已跳过"})
            continue
        res = _cleanup_one(root, env_root, sid, meta, pv["config_rev"], revision, cleanup_id)
        if res.get("result") in ("deleted", "retired"):
            revision = env_coord.read_registry(root)["revision"]
        kind = res.get("result")
        if kind == "deleted":
            deleted.append({"id": sid})
        elif kind == "retired":
            retired.append({"id": sid, "reason": res.get("reason", "")})
        elif kind == "failed":
            failed.append({"id": sid, "reason": res.get("reason", "")})
        else:
            skipped.append({"id": sid, "reason": res.get("reason", "")})
    # 仅当确有移出/删除时精简 previous_env_ids
    if deleted or retired:
        try:
            with state_lock:
                cfg_now = read_env_config(root)
                if cfg_now and cfg_now.get("previous_env_ids"):
                    kept = [eid for eid in cfg_now["previous_env_ids"] if (env_root / eid).is_dir()]
                    if kept != cfg_now["previous_env_ids"]:
                        cfg_now["previous_env_ids"] = kept
                        cfg_now["config_rev"] = int(cfg_now.get("config_rev") or 0) + 1
                        _write_env_config(root, cfg_now)
        except Exception:
            pass
    return {
        "ok": True, "deleted": deleted, "retired": retired,
        "skipped": skipped, "failed": failed, "protected": protected,
    }


def _cleanup_one(root: Path, env_root: Path, sid: str, meta: dict, expected_cfg_rev: int, expected_reg_rev: int, cleanup_id: str) -> dict:
    """确认清理单项：在项目锁内复核身份/归属/配置版本/占用/安装状态，改名后锁外删除。"""
    target_to_delete: Path | None = None
    with env_coord.project_env_lock(root):
        try:
            reg = env_coord.read_registry(root)
        except env_coord.RegistryCorrupt:
            return {"result": "skipped", "reason": "项目归属登记不可用，已跳过"}
        op = reg.get("operation")
        if not op or op.get("job_id") != cleanup_id or op.get("kind") != "cleanup":
            return {"result": "skipped", "reason": "安装或重建任务进行中，禁止清理"}
        with _LOCK:
            j = _JOBS.get(_work_key(root))
            install_running = bool(j and j.get("state") == "running")
        if install_running:
            return {"result": "skipped", "reason": "安装任务进行中，禁止清理"}
        if int(reg.get("revision") or 0) != int(expected_reg_rev):
            return {"result": "skipped", "reason": "归属登记在预览后已变化，请重新预览"}
        try:
            cfg = read_env_config(root)
        except EnvError:
            return {"result": "skipped", "reason": "环境配置不可用，无法确认活动环境"}
        if cfg is None:
            return {"result": "skipped", "reason": "环境配置不存在，无法确认活动环境"}
        if int(cfg.get("config_rev") or 0) != int(expected_cfg_rev):
            return {"result": "skipped", "reason": "环境配置在预览后已变化，请重新预览"}
        active_id = str(cfg.get("active_env_id") or "")
        if sid.lower() == active_id.lower():
            return {"result": "skipped", "reason": "当前活动环境，已跳过"}
        in_use = env_in_use_ids(root)
        if sid.lower() in in_use:
            return {"result": "skipped", "reason": "环境使用中，已跳过"}
        p = env_root / sid
        if not p.exists():
            return {"result": "skipped", "reason": "目录已不存在"}
        if _is_link_like(p):
            return {"result": "skipped", "reason": "链接或联接点目录，已跳过"}
        resolved = p.resolve()
        if resolved.parent != env_root or resolved == env_root:
            return {"result": "failed", "reason": "规范路径越界，拒绝处理"}
        ok, reason, entry = verify_owned_env(root, env_root, p, reg=reg)
        if not ok or entry is None:
            return {"result": "skipped", "reason": reason or "未确认归属，已跳过"}
        if entry.get("env_id") != meta.get("env_id") or entry.get("nonce") != meta.get("nonce"):
            return {"result": "skipped", "reason": "目录身份与预览不一致，已跳过"}
        if entry.get("lifecycle") in ("active", "committing", "staging", "building"):
            return {"result": "skipped", "reason": "环境状态已变化，已跳过"}
        if sid.startswith(".retired-"):
            target_to_delete = p
            # 仍保持登记；删除成功后移除
        else:
            target = p.with_name(f".retired-{sid[:48]}-{uuid.uuid4().hex[:8]}")
            try:
                p.rename(target)
            except OSError:
                return {"result": "failed", "reason": "无法移出活动路径（可能被占用或权限不足）"}
            entry.update({"kind": "retired", "lifecycle": "retired", "name": target.name})
            reg["revision"] = int(reg.get("revision") or 0) + 1
            try:
                env_coord.write_registry(root, reg)
            except OSError:
                try:
                    target.rename(p)
                except OSError:
                    pass
                return {"result": "failed", "reason": "更新归属登记失败，已放弃清理该目录"}
            try:
                mk = read_marker(target) or {}
                mk.update(kind="retired", lifecycle="retired")
                write_marker_file(target, mk)
            except OSError:
                # 标记未能同步时保持目录为待处理状态（后续校验会保守跳过）
                pass
            target_to_delete = target
    if target_to_delete is None:
        return {"result": "failed", "reason": "内部状态异常"}
    try:
        _delete_tree_strict(target_to_delete)
    except OSError:
        env_id = meta.get("env_id") or ""
        if env_id:
            try:
                # 记录在登记中已为 retired；补充说明
                with env_coord.project_env_lock(root):
                    reg2 = env_coord.read_registry(root)
                    e2 = reg2.get("envs", {}).get(env_id)
                    if isinstance(e2, dict):
                        e2["note"] = "已移出活动路径，物理清理未完成（文件可能被占用或受保护）"
                        env_coord.write_registry(root, reg2)
            except Exception:
                pass
        return {"result": "retired", "reason": "已移出活动路径，物理清理未完成（文件可能被占用或受保护）"}
    env_id = meta.get("env_id") or ""
    if env_id:
        try:
            with env_coord.project_env_lock(root):
                reg2 = env_coord.read_registry(root)
                if env_id in reg2.get("envs", {}):
                    reg2["envs"].pop(env_id, None)
                    reg2["revision"] = int(reg2.get("revision") or 0) + 1
                    env_coord.write_registry(root, reg2)
        except Exception:
            pass
    return {"result": "deleted"}


# ── 迁移后按保存配方重建（与安装共用提交段与互斥）──────────────────────────────


def rebuild_environment(work_dir: str | Path) -> dict:
    """迁移后按保存配方在全新临时 venv 重建（不下载 Python），验证通过后在提交段切换。

    仅使用白名单内可安装配方的锁定包；旧配置中出现配方之外的包或版本不一致时拒绝重建。
    """
    root = Path(work_dir).resolve()
    env_coord.recover_project_env(root)
    cfg = read_env_config(root)
    if not cfg:
        raise EnvError("当前没有已保存的环境配方，请先选择解释器创建环境")
    base_py = str(cfg.get("base_python") or "")
    if not base_py or not Path(base_py).is_file():
        raise EnvError("原基础解释器已不存在，请重新选择解释器创建新环境")
    recipe_ids = [r for r in (cfg.get("recipes") or []) if r in deps.RECIPES and deps.RECIPES[r].get("installable")]
    packages_map: dict[str, dict] = {}
    for rid in recipe_ids:
        for p in deps.RECIPES[rid]["packages"]:
            prev_p = packages_map.get(p["dist"])
            if prev_p and prev_p["version"] != p["version"]:
                raise EnvFailure("version_conflict", f"保存的配方版本冲突: {p['dist']}")
            packages_map[p["dist"]] = dict(p)
    packages = sorted(packages_map.values(), key=lambda x: (0 if x["dist"] == "lxml" else 1, x["dist"]))
    recipe_pkgs = {p["dist"]: p["version"] for p in packages}
    cfg_pkgs = {str(k): str(v) for k, v in (cfg.get("packages") or {}).items()}
    if cfg_pkgs != recipe_pkgs:
        raise EnvFailure(
            "recipe_invalid",
            "保存的环境配置与实际锁定配方不一致（可能包含配方外的包或旧版本），已拒绝按旧配置重建；请重新创建环境",
        )
    old_active = str(cfg.get("active_env_id") or "")
    old_rev = int(cfg.get("config_rev") or 0)
    job_id = "rebuild-" + uuid.uuid4().hex[:10]
    env_coord.claim_operation(root, "rebuild", job_id)
    job = {
        "job_id": job_id, "kind": "rebuild", "work_dir": str(root), "recipe_id": "",
        "state": "running", "step": "创建临时环境…", "stage": "prepare", "reason_code": "",
        "log": [], "error": "", "result": None, "started_at": time.time(), "finished_at": None,
        "cancel_event": threading.Event(), "cancel_requested": False, "committing": False,
        "old_env_id": old_active, "_lock": threading.RLock(), "_terminal_written": False,
    }
    log_lines = job["log"]
    cancel_evt: threading.Event = job["cancel_event"]
    source = _package_source()
    sanitize = lambda line: _sanitize_line(line, source)  # noqa: E731
    env_id: str | None = None
    staging: Path | None = None
    try:
        st = get_env_status(root)
        env_root = Path(st["envs_root"]).resolve()
        env_root.mkdir(parents=True, exist_ok=True)
        build_env, tmp_dir = _build_clean_env(env_root)
        env_id = "env-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        job["stage"] = "create"
        env_coord.update_operation(root, job_id, phase="create")
        staging, final_dir, py_exe = _staging_setup(root, env_root, env_id, base_py, build_env, job, log_lines, cancel_evt, sanitize)
        prev = {
            "env_id": old_active, "config_rev": old_rev, "packages": packages, "source": source,
            "recipe_ids": recipe_ids, "python_version": cfg.get("python_version") or "",
            "linked_skills": cfg.get("linked_skills") or [],
        }
        if packages:
            job["stage"] = "download"
            job["step"] = "下载锁定版本 wheel…"
            env_coord.update_operation(root, job_id, phase="download")
            wheel_dir = staging.parent / f".wheels-{env_id}"
            wheel_dir.mkdir(parents=True, exist_ok=True)
            try:
                _fetch_and_install(job, py_exe, prev, wheel_dir, tmp_dir, build_env, sanitize=sanitize)
            finally:
                _retire_path(wheel_dir)
            job["stage"] = "verify"
            job["step"] = "验证临时环境包元数据（不导入目标包）…"
            env_coord.update_operation(root, job_id, phase="verify")
            _validate_packages(py_exe, packages)
        job["stage"] = "metadata"
        job["step"] = "写入新环境元数据…"
        try:
            recipe_meta = {
                "env_id": env_id, "base_python": base_py,
                "python_version": prev["python_version"], "created_env_path": str(final_dir),
                "installed": recipe_pkgs, "recipes": recipe_ids,
            }
            (staging / "recipe.json").write_text(json.dumps(recipe_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            raise EnvFailure("metadata_write_failed", "写入新环境元数据失败，原环境未修改")
        job["stage"] = "commit"
        job["step"] = "提交并切换环境…"
        result = _commit_env(root, env_root, job, prev, env_id, staging, final_dir, base_py)
        deps.invalidate_cache()
        return {"ok": True, **result, "installed": result["packages"]}
    except EnvFailure as exc:
        if staging is not None and staging.exists() and env_id:
            try:
                retire_owned_env(root, env_id, env_dir=staging)
            except Exception:
                pass
        raise
    except Exception:
        if staging is not None and staging.exists() and env_id:
            try:
                retire_owned_env(root, env_id, env_dir=staging)
            except Exception:
                pass
        raise
    finally:
        env_coord.release_operation(root, job_id)
        try:
            j = env_coord.read_journal(root)
            if j and j.get("state") == "committed":
                env_coord.clear_journal(root)
        except Exception:
            pass
