"""无副作用依赖检测与有限安装配方目录（R05 / R06 共用数据源）。

- 只通过目标解释器的 -I 隔离子进程调用 stdlib importlib.metadata 与 PathFinder（顶层）及文件存在性检查；
  绝不 import 第三方包，绝不执行包 __init__、脚本或包内命令，也不联网。
- 区分发行包名（python-docx）与导入名（docx）；区分明确缺失（missing）与未核实（unknown）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 有限、可复现的产品维护配方（只声明锁定版本，不含任意命令）
RECIPES: dict[str, dict] = {
    "pdf-text-pypdf": {
        "id": "pdf-text-pypdf",
        "title": "PDF 文本提取基础配方（pypdf）",
        "installable": True,
        "formats": ["pdf"],
        "packages": [
            {"dist": "pypdf", "version": "7.4.2", "module": "pypdf"},
        ],
        "scope": "支持文本型 PDF 按页提取文字；不覆盖扫描件 OCR、复杂表单填写或 PDF 合并等原版技能全部工作流。",
    },
    "docx-text-python-docx": {
        "id": "docx-text-python-docx",
        "title": "Word 文本与表格读取基础配方（python-docx）",
        "installable": True,
        "formats": ["docx"],
        "packages": [
            {"dist": "python-docx", "version": "1.2.0", "module": "docx"},
            {"dist": "lxml", "version": "6.2.1", "module": "lxml"},
            {"dist": "typing_extensions", "version": "4.16.0", "module": "typing_extensions"},
        ],
        "scope": "支持读取 DOCX 段落与表格文本；不覆盖修订批注、宏、复杂版式渲染或 PDF 转换（LibreOffice 需手动准备）。",
    },
    "pdf-ocr-manual": {
        "id": "pdf-ocr-manual",
        "title": "扫描件 OCR（手动准备说明）",
        "installable": False,
        "formats": ["pdf"],
        "packages": [],
        "scope": "扫描件文字识别需要外部 OCR 引擎（如 Tesseract 与中文语言包）。首版不提供自动下载或静默安装，请自行安装并确认 PATH 后再使用。",
    },
}

DIST_MODULE_ALIASES = {
    "python-docx": "docx",
    "pillow": "PIL",
    "pypdf": "pypdf",
}

_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 20.0


def _parse_dep_name(raw: str) -> tuple[str | None, str | None]:
    text = str(raw or "").strip()
    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)", text)
    if not m:
        return None, None
    token = m.group(1)
    dist = token
    module = DIST_MODULE_ALIASES.get(token.lower()) or token.replace("-", "_")
    # 点分子模块：发行包归属顶层包名，模块保留完整点分路径用于文件级存在性核对
    if "." in token and token.lower() not in DIST_MODULE_ALIASES:
        module = token
        dist = token.split(".")[0]
    return dist, module


def requirements_from_names(names: list[str]) -> list[dict]:
    out = []
    seen = set()
    for n in names or []:
        dist, mod = _parse_dep_name(n)
        key = str(n).strip() or dist or str(n)
        if key in seen:
            continue
        seen.add(key)
        out.append({"key": key, "dist": dist, "module": mod, "kind": "python", "raw": str(n)})
    return out


def requirements_for_recipe(recipe_id: str) -> list[dict]:
    rec = RECIPES.get(recipe_id)
    if not rec:
        return []
    return [
        {"key": p["dist"], "dist": p["dist"], "module": p["module"], "kind": "python", "raw": p["dist"]}
        for p in rec["packages"]
    ]


_PROBE_SCRIPT = r"""
import sys, json
import importlib.metadata as md
import importlib.machinery
from pathlib import Path

reqs = json.load(sys.stdin)
results = []
for r in reqs:
    dist = r.get("dist")
    mod = r.get("module") or ""
    version = None
    if dist:
        for cand in dict.fromkeys([dist, dist.replace("-", "_"), dist.replace("_", "-")]):
            try:
                version = md.version(cand)
                break
            except Exception:
                continue
    mod_status = None
    top = mod.split(".")[0] if mod else ""
    if top and top.isidentifier():
        try:
            spec = importlib.machinery.PathFinder.find_spec(top, sys.path)
            if spec is None:
                mod_status = False
            else:
                if mod == top:
                    mod_status = True
                elif spec.origin and spec.origin != "namespace":
                    pkg_dir = Path(spec.origin).resolve().parent
                    rel = mod.split(".")[1:]
                    mod_status = (pkg_dir.joinpath(*rel).with_suffix(".py").is_file()
                                  or pkg_dir.joinpath(*rel, "__init__.py").is_file())
                else:
                    mod_status = True
        except Exception:
            mod_status = None
    if mod and mod != top and mod_status is False:
        status = "missing"
        detail = "顶层包存在但声明的子模块文件不存在"
    elif mod and mod != top and mod_status is None and version is None:
        status = "unknown"
        detail = "子模块存在性未核实"
    elif version is not None:
        status = "installed"
        detail = "包元数据已安装"
    elif mod_status is True:
        status = "installed"
        detail = "模块文件存在（未获取发行包版本元数据）"
    elif mod_status is False:
        status = "missing"
        detail = "未找到对应包元数据或模块文件"
    else:
        status = "unknown"
        detail = "无法核实（非标准标识或查询受限）"
    results.append({"key": r.get("key"), "dist": dist, "module": mod, "status": status, "version": version, "detail": detail})
print(json.dumps({"python_version": ".".join(map(str, sys.version_info[:3])), "results": results}))
"""

def probe_python_env(interpreter: str | Path | None, requirements: list[dict], timeout: float = 6.0) -> dict:
    """对指定解释器做只读元数据探测（结果按解释器与环境快照缓存，带超时上限）。"""
    req_key = tuple(sorted((r.get("dist") or "", r.get("module") or "") for r in requirements if r.get("kind", "python") == "python"))
    py_reqs = [r for r in requirements if r.get("kind", "python") == "python"]
    cache_key = (str(interpreter), req_key)
    now = time.monotonic()
    if interpreter:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit and now - hit[0] < _CACHE_TTL:
                return {**hit[1], "cached": True}

    if not interpreter or not Path(interpreter).is_file():
        return _failed_probe(interpreter, requirements, "解释器不存在或未配置")

    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")}
    try:
        cp = subprocess.run(
            [str(interpreter), "-I", "-c", _PROBE_SCRIPT],
            input=json.dumps(py_reqs), text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, env=env, creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return _failed_probe(interpreter, requirements, f"依赖检测超时（{timeout:g} 秒）")
    except OSError as exc:
        return _failed_probe(interpreter, requirements, "检测进程启动失败")
    if cp.returncode != 0:
        return _failed_probe(interpreter, requirements, "解释器检测返回错误")
    try:
        data = json.loads(cp.stdout.strip().splitlines()[-1])
        by_key = {r["key"]: r for r in data["results"]}
        merged = []
        for r in requirements:
            if r.get("kind") == "external":
                found = shutil.which(r.get("program") or r.get("module") or r["key"])
                merged.append({**r, "status": "unknown" if not found else "found_unverified", "version": None,
                               "detail": f"PATH 中找到可执行文件（未运行验证）: {found}" if found else "未在 PATH 找到（未执行探测），可能位于自定义路径"})
            else:
                item = by_key.get(r["key"])
                merged.append(item or {**r, "status": "unknown", "version": None, "detail": "未返回结果"})
        out = {"ok": True, "interpreter": str(interpreter), "python_version": data.get("python_version"), "results": merged, "error": "", "cached": False}
    except (ValueError, KeyError, IndexError):
        return _failed_probe(interpreter, requirements, "检测结果解析失败")

    with _CACHE_LOCK:
        if len(_CACHE) > 128:
            _CACHE.clear()
        _CACHE[cache_key] = (now, out)
    return out


def _failed_probe(interpreter, requirements: list[dict], reason: str) -> dict:
    return {
        "ok": False, "interpreter": str(interpreter or ""), "python_version": "", "cached": False, "error": reason,
        "results": [
            {**r, "status": "unknown", "version": None, "detail": reason}
            for r in requirements
        ],
    }


def invalidate_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def summary_for_environment(work_dir: str | Path, requirements: list[dict], interpreter_override: str | None = None, agent=None) -> dict:
    from archcode.skills.runtime_env import resolve_skill_env, default_python_path

    res = resolve_skill_env(work_dir, agent=agent)
    env_state = res.get("state")
    if interpreter_override:
        py = interpreter_override
        target = "explicit_interpreter"
    elif env_state == "ready":
        py = res["python"]
        target = "project_skill_env"
    elif env_state in ("not_configured",):
        py = default_python_path()
        target = "default_path_python"
    else:
        # 配置损坏/环境失效/需重建：明确不可用，不用默认解释器冒充项目环境
        py = None
        target = "unavailable"
    probe = probe_python_env(py, requirements) if py else None
    if target == "unavailable":
        why = res.get("state_reason") or "技能运行环境不可用"
        results = [{**r, "status": "unknown", "version": None, "detail": why} for r in requirements]
        ok = False
    else:
        results = probe["results"] if probe else []
        ok = bool(probe["ok"]) if probe else False
    return {
        "target": target,
        "env_state": env_state,
        "env_reason": res.get("state_reason", ""),
        "env_owner_project": res.get("owner_project"),
        "inherited": bool(res.get("inherited")),
        "interpreter": py,
        "ok": ok,
        "results": results,
        "missing": [r["key"] for r in results if r["status"] == "missing"],
        "unknown": [r["key"] for r in results if r["status"] == "unknown"],
    }
