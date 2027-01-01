"""项目级附件格式与技能绑定（持久化）及会话级临时选择（内存态）。

持久绑定只存来源、相对条目标识与 SKILL.md sha256 版本指纹（不存临时 HMAC skill_id），
写入经 paths.py 定位项目数据目录并复核 revision 防并发覆盖；技能被外部替换/修改后提示重确认。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from archcode.paths import application_skills_dir, project_data_dir
from archcode.skills.state import state_lock

SUPPORTED_BIND_EXTS = ("pdf", "docx")
_EXT_RE = re.compile(r"^[a-z0-9]{1,16}$")

_session_lock = threading.Lock()
_session_choices: dict[str, dict[str, dict]] = {}  # session_id -> {attachment_id: {...}}


class BindingConflict(Exception):
    pass


class BindingError(Exception):
    pass


def _file(work_dir: str | Path) -> Path:
    return project_data_dir(work_dir) / "skill-bindings.json"


def normalize_ext(ext: str) -> str:
    clean = (ext or "").strip().lower().lstrip(".")
    if not _EXT_RE.match(clean):
        raise BindingError("格式扩展名无效")
    return clean


def _read_raw(work_dir: str | Path) -> tuple[dict, int]:
    path = _file(work_dir)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, 0
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("bindings", {}), dict):
        raise BindingError("绑定文件格式损坏，请备份后恢复")
    return dict(data.get("bindings") or {}), int(data.get("revision", 0))


def _write_raw(work_dir: str | Path, bindings: dict, revision: int) -> int:
    path = _file(work_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    new_rev = revision + 1
    payload = json.dumps({"version": 1, "revision": new_rev, "bindings": bindings}, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
    return new_rev


def entry_identity(work_dir: str | Path, path: str | Path, source: str) -> str:
    p = Path(path).resolve()
    root = _layer_root(work_dir, source)
    return p.relative_to(root).as_posix()


def _layer_root(work_dir: str | Path, source: str) -> Path:
    from archcode.skills.loader import SkillLoader

    for src, d in SkillLoader(work_dir)._layer_dirs():
        if src == source:
            return d.resolve()
    # builtin 可能不在自定义 layers 中时也兜底
    if source == "builtin":
        from archcode.skills.loader import SkillLoader as _SL
        for src, d in _SL(work_dir)._layer_dirs():
            if src == "builtin":
                return d.resolve()
    raise BindingError(f"不支持的来源: {source}")


def resolve_entry_path(work_dir: str | Path, source: str, entry: str) -> Path:
    if not entry or "\\" in entry or entry.startswith("/") or ".." in entry.split("/"):
        raise BindingError("绑定相对路径非法")
    root = _layer_root(work_dir, source)
    p = (root / entry).resolve()
    if not p.is_relative_to(root):
        raise BindingError("绑定路径越界")
    return p


def _sha256_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _status_for_item(item: dict | None, reason_missing: str = "binding_missing") -> dict:
    if item is None:
        return {"valid": False, "reason_code": reason_missing, "reason_text": "绑定的技能条目已不存在"}
    if not item["enabled"]:
        return {"valid": False, "reason_code": "binding_disabled", "reason_text": "绑定的技能已禁用"}
    if item.get("shadowed_by"):
        return {"valid": False, "reason_code": "binding_shadowed", "reason_text": f"绑定的条目被{item['shadowed_by']}级同名技能覆盖"}
    if not item.get("active"):
        return {"valid": False, "reason_code": "binding_inactive", "reason_text": "绑定的技能当前未生效"}
    return {"valid": True, "reason_code": "bound", "reason_text": "当前项目人工绑定"}


def get_bindings(work_dir: str | Path) -> dict:
    from archcode.skills.manage import scan_inventory

    root = Path(work_dir).resolve()
    with state_lock:
        raw, rev = _read_raw(root)
    items, _ = scan_inventory(root)
    by_key = {(i["source"], _safe_entry_key(root, i)): i for i in items}
    out = {}
    for ext, rec in raw.items():
        source = str(rec.get("source") or "")
        entry = str(rec.get("entry") or "")
        item = by_key.get((source, entry))
        state = _status_for_item(item)
        if item is not None:
            cur_sha = _sha256_file(Path(item["path"]))
            if state["valid"] and cur_sha != rec.get("sha256"):
                state = {"valid": False, "reason_code": "binding_changed", "reason_text": "技能文件已被外部修改或替换，需重新确认"}
        out[ext] = {
            "ext": ext,
            "source": source,
            "entry": entry,
            "name": str(rec.get("name") or (item["name"] if item else "")),
            "sha256": rec.get("sha256"),
            "updated_at": rec.get("updated_at"),
            **state,
            "skill_id": item["id"] if item else None,
            "skill_enabled": item["enabled"] if item else None,
            "skill_active": item["active"] if item else None,
        }
    return {"revision": rev, "bindings": out}


def _safe_entry_key(work_dir: str | Path, item: dict) -> str:
    try:
        return entry_identity(work_dir, item["path"], item["source"])
    except Exception:
        return item["relative_path"]


def set_binding(
    work_dir: str | Path,
    ext: str,
    source: str,
    entry: str,
    *,
    expected_revision: int,
    expected_sha256: str | None = None,
    confirm_changed: bool = False,
) -> dict:
    from archcode.skills.manage import scan_inventory

    root = Path(work_dir).resolve()
    clean = normalize_ext(ext)
    if clean not in SUPPORTED_BIND_EXTS:
        raise BindingError(f"首版持久绑定仅支持 {', '.join(SUPPORTED_BIND_EXTS)}")
    p = resolve_entry_path(root, source, entry)  # 先校验来源与路径合法
    if not p.is_file():
        raise BindingError("绑定目标技能文件不存在")
    cur_sha = _sha256_file(p)

    with state_lock:
        raw, rev = _read_raw(root)
        if rev != expected_revision:
            raise BindingConflict(f"绑定已被其他窗口修改（当前版本 {rev}），请重新加载后合并")
        if expected_sha256 and expected_sha256 != cur_sha and not confirm_changed:
            raise BindingConflict("技能文件在确认前已被修改，请重新预览确认")
        name = p.stem if p.name != "SKILL.md" else p.parent.name
        items, _ = scan_inventory(root)
        for it in items:
            if it["source"] == source and _safe_entry_key(root, it) == entry:
                name = it["name"]
                break
        rec = {"source": source, "entry": entry, "name": name, "sha256": cur_sha, "updated_at": int(time.time())}
        raw[clean] = rec
        new_rev = _write_raw(root, raw, rev)
    return get_bindings(root) | {"revision": new_rev}


def remove_binding(work_dir: str | Path, ext: str, expected_revision: int) -> dict:
    root = Path(work_dir).resolve()
    clean = normalize_ext(ext)
    with state_lock:
        raw, rev = _read_raw(root)
        if rev != expected_revision:
            raise BindingConflict(f"绑定已被其他窗口修改（当前版本 {rev}），请重新加载")
        raw.pop(clean, None)
        new_rev = _write_raw(root, raw, rev)
    return get_bindings(root) | {"revision": new_rev}


# ── 会话级「仅本次选择 / 按普通文件发送」覆盖（内存态，不写盘）──────────────────


def set_session_choice(session_id: str, attachment_id: str, action: str, target: dict | None = None) -> None:
    if not session_id or not attachment_id:
        raise BindingError("缺少会话或附件标识")
    with _session_lock:
        box = _session_choices.setdefault(session_id, {})
        if action == "clear":
            box.pop(attachment_id, None)
        elif action == "plain":
            box[attachment_id] = {"mode": "plain"}
        elif action == "choose":
            if not target:
                raise BindingError("仅本次选择需要指定技能目标")
            box[attachment_id] = {"mode": "choose", **target}
        else:
            raise BindingError("未知选择动作")


def get_session_choice(session_id: str | None, attachment_id: str | None) -> dict | None:
    if not session_id or not attachment_id:
        return None
    with _session_lock:
        return dict(_session_choices.get(session_id, {}).get(attachment_id) or {}) or None
