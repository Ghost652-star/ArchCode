"""M7 AC-39/42: Worktree 工作成果审查与验证关联。

只读审查 + 受保护的保留/清理，不自动合并、提交、重置或应用补丁。
所有目标均按登记对象（基线记录 / worktree 账本）识别，不信任任意路径。
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

_GIT_TIMEOUT = 30


def _git(repo: str | Path, *args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "--literal-pathspecs", *args], cwd=str(cwd or repo), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=_GIT_TIMEOUT, stdin=subprocess.DEVNULL,
    )


def _baseline_path(work_dir: Path, name: str) -> Path:
    from archcode.worktree.slug import flatten_slug

    from archcode.worktree.slug import validate_slug
    if validate_slug(name):
        raise ValueError("工作树名称无效")
    return Path(work_dir) / ".archcode" / "worktrees" / f"{flatten_slug(name)}.baseline.json"


def load_baseline(work_dir: str | Path, name: str) -> dict | None:
    try:
        return json.loads(_baseline_path(Path(work_dir), name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_baseline(work_dir: str | Path, name: str, data: dict) -> bool:
    try:
        path = _baseline_path(Path(work_dir), name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return True
    except OSError:
        return False


def list_results(work_dir: str | Path, active: dict | None = None) -> list[dict]:
    """登记的工作成果：基线记录 ∪ 账本条目，附带存在状态。"""
    work_dir = Path(work_dir)
    names: dict[str, dict] = {}
    for baseline_file in (work_dir / ".archcode" / "worktrees").glob("*.baseline.json"):
        try:
            data = json.loads(baseline_file.read_text(encoding="utf-8"))
            name = str(data.get("name") or baseline_file.stem.replace(".baseline", ""))
        except (OSError, ValueError):
            continue
        from archcode.worktree.slug import validate_slug, flatten_slug
        if validate_slug(name) or baseline_file != _baseline_path(work_dir, name):
            continue
        expected = baseline_file.parent / flatten_slug(name)
        if (Path(data.get("path") or "").resolve() != expected.resolve()
                or expected.resolve().parent != baseline_file.parent.resolve()):
            continue
        names[name] = {"name": name, **data, "_from": "baseline"}
    for name, wt in (active or {}).items():
        entry = names.setdefault(name, {"name": name, "path": getattr(wt, "path", ""),
                                        "branch": getattr(wt, "branch", ""),
                                        "base_commit": "", "retained": False,
                                        "_from": "ledger"})
        entry.setdefault("path", getattr(wt, "path", ""))
    rows = []
    for name, data in names.items():
        path = data.get("path") or ""
        exists = bool(path) and (Path(path) / ".git").is_file()
        rows.append({
            "name": name,
            "path": path,
            "branch": data.get("branch") or "",
            "base_commit": data.get("base_commit") or "",
            "created_by": data.get("created_by") or "",
            "created_at_ms": data.get("created_at_ms") or 0,
            "retained": bool(data.get("retained")),
            "exists": exists,
            "has_baseline": True,
        })
    rows.sort(key=lambda r: r.get("created_at_ms") or 0, reverse=True)
    return rows


def result_detail(work_dir: str | Path, name: str, active: dict | None = None) -> dict | None:
    """成果详情：基线后提交、暂存/未暂存修改、未跟踪文件与净增删行。"""
    work_dir = Path(work_dir)
    row = next((r for r in list_results(work_dir, active) if r["name"] == name), None)
    if row is None:
        return None
    path = row["path"]
    if not row["exists"]:
        return {**row, "missing": True,
                "reason": "工作树目录缺失，无法读取实际修改（不会误读主工作区）"}
    base = row["base_commit"]
    import re
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base or ""):
        return {**row, "missing": False, "reliable_baseline": False,
                "reason": "旧记录缺少可靠基线，无法计算净变化；可查看分支当前状态"}

    # 基线后提交
    log = _git(path, "log", "--oneline", f"{base}..HEAD")
    commits = [ln.strip() for ln in log.stdout.splitlines() if ln.strip()] if log.returncode == 0 else []

    # 基线 → 当前 的名称状态与增删行（含已提交 + 未暂存；不含未跟踪）
    numstat = _git(path, "diff", "--numstat", "--find-renames", base)
    namestat = _git(path, "diff", "--name-status", "--find-renames", base)
    if log.returncode or numstat.returncode or namestat.returncode:
        return {**row, "reliable_baseline": False, "reason": "无法验证 Git 基线"}
    files: dict[str, dict] = {}
    if namestat.returncode == 0:
        for line in namestat.stdout.splitlines():
            parts = line.split("\t")
            if not parts or not parts[0]:
                continue
            status = parts[0][0]
            if status == "R" and len(parts) >= 3:
                files[parts[2]] = {"path": parts[2], "old_path": parts[1], "status": "R"}
            elif len(parts) >= 2:
                files[parts[1]] = {"path": parts[1], "old_path": "", "status": status}
    if numstat.returncode == 0:
        for line in numstat.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            added, removed, fpath = parts[0], parts[1], parts[2]
            entry = files.get(fpath)
            if entry is None:
                continue
            binary = added == "-" or removed == "-"
            entry["binary"] = binary
            entry["added"] = None if binary else int(added)
            entry["removed"] = None if binary else int(removed)
    for entry in files.values():
        entry.setdefault("binary", False)
        entry.setdefault("added", None)
        entry.setdefault("removed", None)

    # 未跟踪文件
    st = _git(path, "status", "--porcelain", "--untracked-files=all")
    untracked: list[str] = []
    if st.returncode == 0:
        for line in st.stdout.splitlines():
            if line.startswith("?? "):
                untracked.append(line[3:].strip())
    staged = [ln for ln in (st.stdout.splitlines() if st.returncode == 0 else [])
              if ln and ln[0] not in (" ", "?", "!!")]

    net_added = sum(f["added"] or 0 for f in files.values())
    net_removed = sum(f["removed"] or 0 for f in files.values())
    return {
        **row,
        "missing": False,
        "reliable_baseline": True,
        "commits": commits,
        "files": sorted(files.values(), key=lambda f: f["path"]),
        "untracked": untracked,
        "staged_rows": staged[:50],
        "net_added": net_added,
        "net_removed": net_removed,
    }


def verification_summary(work_dir: str | Path, name: str) -> dict:
    """AC-42: 该工作树的验证状态（tree = wt:<name>；与主工作区隔离）。"""
    from archcode import verification

    try:
        report = verification.report(Path(work_dir), f"wt:{name}")
    except Exception:
        return {"state": "unverified"}
    summary = report.get("summary") if isinstance(report, dict) else None
    if not isinstance(summary, dict):
        return {"state": "unverified"}
    if summary.get("failed"):
        return {"state": "failed", **summary}
    if summary.get("stale"):
        return {"state": "stale", **summary}
    if summary.get("verified"):
        return {"state": "verified", **summary}
    return {"state": "unverified", **summary}


def retain(work_dir: str | Path, name: str) -> bool:
    data = load_baseline(work_dir, name)
    if data is None:
        return False
    data["retained"] = True
    return save_baseline(work_dir, name, data)


def cleanup_preview(work_dir: str | Path, name: str, manager=None) -> dict:
    """清理预览：列出保护性检查结果，不执行删除。"""
    work_dir = Path(work_dir)
    reasons: list[str] = []
    data = load_baseline(work_dir, name)
    if data is None:
        reasons.append("缺少基线记录（旧记录），保守起见不自动清理")
    if data and data.get("retained"):
        reasons.append("已被用户标记保留")
    row = next((r for r in list_results(work_dir) if r["name"] == name), None)
    path = (row or {}).get("path") or ""
    if row is None:
        reasons.append("未在登记中找到该工作树")
    elif row.get("exists"):
        detail = result_detail(work_dir, name)
        if not detail or not detail.get("reliable_baseline"):
            reasons.append("无法验证基线")
        else:
            if detail.get("files") or detail.get("untracked"):
                reasons.append("存在未合并的实际修改（宁多保留，不丢工作）")
            if detail.get("commits"):
                reasons.append(f"基线后有 {len(detail['commits'])} 个提交")
    if manager is not None:
        users = getattr(getattr(manager, "resources", None), "users_of", lambda _: set())(name)
        if users:
            reasons.append(f"仍被使用: {','.join(sorted(users))}")
        busy = getattr(manager, "busy_check", None)
        if callable(busy):
            try:
                if busy(name):
                    reasons.append("有后台任务在该工作树运行")
            except Exception:
                pass
    if not row or not row.get("exists") or not row.get("base_commit"):
        reasons.append("缺少工作树或可靠基线")
    elif manager:
        from archcode.worktree.slug import flatten_slug
        if Path(path).resolve() != (manager.worktree_dir / flatten_slug(name)).resolve():
            reasons.append("路径不匹配")
        if manager.resources and manager.resources.any_busy(name):
            reasons.append("工作树仍被占用")
    return {"name": name, "allowed": not reasons, "reasons": reasons}


async def cleanup(work_dir: str | Path, name: str, manager) -> dict:
    from archcode.worktree.models import Worktree, WorktreeError
    async with manager.lock:
        preview = cleanup_preview(work_dir, name, manager)
        if not preview["allowed"]:
            return {"ok": False, "reasons": preview["reasons"]}
        record = manager.load_baseline(name)
        if not record:
            return {"ok": False, "reasons": ["基线不可用"]}
        wt = manager.active.get(name) or Worktree(name, record["path"], record["branch"], "HEAD", record["base_commit"])
        try:
            await manager._remove_worktree(name, wt)
        except WorktreeError as exc:
            return {"ok": False, "reasons": [str(exc)]}
        if manager.load_baseline(name):
            return {"ok": False, "reasons": ["目录已移除，分支或基线未清理"]}
        return {"ok": True}
