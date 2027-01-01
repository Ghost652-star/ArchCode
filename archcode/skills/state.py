"""Skill 启停状态持久化（独立于 SKILL.md 内容，按作用域文件原子写入）。"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from archcode.paths import application_data_dir, project_data_dir

state_lock = threading.RLock()


def _state_path(work_dir: str | Path | None, scope: str) -> Path:
    if scope == "user":
        return application_data_dir() / "skills-state.json"
    if work_dir is None:
        return application_data_dir() / "skills-state.json"
    return project_data_dir(work_dir) / "skills-state.json"


def read_disabled(work_dir: str | Path | None, scope: str) -> set[str]:
    try:
        data = json.loads(_state_path(work_dir, scope).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    raw = data.get("disabled") if isinstance(data, dict) else None
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError("技能启停状态损坏，请恢复 skills-state.json")
    return set(raw)


def state_version(work_dir: str | Path | None) -> tuple:
    """Atomic replacement changes file identity even after disable → enable."""
    result = []
    for scope in ("project", "user"):
        try:
            stat = _state_path(work_dir, scope).stat()
            result.append((stat.st_ino, stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            result.append(None)
    return tuple(result)


def set_disabled(work_dir: str | Path | None, name: str, enabled: bool, scope: str = "project") -> set[str]:
    with state_lock:
        path = _state_path(work_dir, scope)
        items = read_disabled(work_dir, scope)
        if enabled:
            items.discard(name)
        else:
            items.add(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(
            json.dumps({"version": 1, "disabled": sorted(items)}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, path)
        return items

def disabled_names(work_dir: str | Path | None) -> set[str]:
    """Compatibility summary only. Runtime resolution also considers source."""
    return {name.removeprefix("user:") for name in
            read_disabled(work_dir, "project") | read_disabled(work_dir, "user")}
