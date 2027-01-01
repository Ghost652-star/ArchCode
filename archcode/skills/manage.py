"""技能管理扫描、受限预览与附件能力预检（只读，不执行脚本，不发外部请求）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.machinery
import sys
import json
import os
import secrets
from pathlib import Path

from archcode.paths import project_data_dir
from archcode.skills.directory import parse_tool_json
from archcode.skills.loader import SkillLoader, parse_frontmatter
from archcode.skills.models import SkillManifest
from archcode.skills.state import read_disabled, set_disabled

_SECRET = secrets.token_bytes(32)
PREVIEW_MAX_BYTES = 256 * 1024
MAX_LIST_FILES = 200
MAX_LIST_DEPTH = 5

_BUILTIN_TOOLS = {
    "Bash", "ReadFile", "WriteFile", "EditFile", "Glob", "Grep", "TodoWrite",
    "LoadSkill", "Agent", "SubmitPlan", "TaskOutput", "TaskStop", "SessionSearch",
}


def _hash_workspace(work_dir: str | Path) -> str:
    return hashlib.sha256(str(Path(work_dir).resolve()).encode("utf-8")).hexdigest()[:24]


def encode_skill_id(work_dir: str | Path, path: Path, source: str) -> str:
    raw = json.dumps({"w": _hash_workspace(work_dir), "p": str(path.resolve()), "s": source}, ensure_ascii=False)
    payload = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_SECRET, payload.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{sig}"


def decode_skill_id(work_dir: str | Path, token: str) -> Path:
    try:
        payload, sig = token.split(".", 1)
        expected = hmac.new(_SECRET, payload.encode("ascii"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected):
            raise ValueError("bad signature")
        padded = payload + "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise LookupError("无效或已过期的技能标识") from exc
    if data.get("w") != _hash_workspace(work_dir):
        raise LookupError("该技能标识不属于当前工作区")
    path = Path(data["p"]).resolve()
    allowed_roots = [(project_data_dir(work_dir) / "skills").resolve()]
    for _src, d in SkillLoader(work_dir)._layer_dirs():
        allowed_roots.append(d.resolve())
    if not any(path.is_relative_to(root) for root in allowed_roots):
        raise LookupError("技能标识超出允许来源目录")
    if not path.is_file():
        raise LookupError("技能文件已不存在")
    return path


def _parse_at(path: Path, work_dir: Path) -> tuple[SkillManifest | None, str]:
    for source, directory in SkillLoader(work_dir)._layer_dirs():
        try:
            rel = path.resolve().relative_to(directory.resolve())
        except ValueError:
            continue
        is_dir = rel.parent != Path(".")
        skill_dir = path.resolve().parent if is_dir else None
        loader = SkillLoader.__new__(SkillLoader)
        loader._work_dir = work_dir
        loader.diagnostics = []
        loader._last_good = {}
        loader._last_good_bodies = {}
        m = loader._parse_file(path, source, skill_dir=skill_dir)
        return m, source
    return None, ""


def _rel_display(m: SkillManifest, work_dir: Path) -> str:
    try:
        if m.source == "project":
            return m.path.resolve().relative_to(work_dir.resolve()).as_posix()
    except ValueError:
        pass
    if m.is_directory and m.skill_dir is not None:
        return f"{m.skill_dir.name}/SKILL.md"
    return m.path.name


def scan_inventory(work_dir: str | Path) -> tuple[list[dict], list[str]]:
    root = Path(work_dir).resolve()
    base = SkillLoader(work_dir=root)
    active = base.manifests()
    project_disabled = read_disabled(root, "project")
    user_disabled = read_disabled(root, "user")

    items: list[dict] = []
    seen_paths: set[Path] = set()
    for source, directory in base._layer_dirs():
        if not directory.is_dir():
            continue
        candidates: list[tuple[Path, Path | None]] = [(p, None) for p in sorted(directory.glob("*.md"))]
        for sd in sorted(p for p in directory.iterdir() if p.is_dir()):
            if sd.name.startswith(".importing-"):
                continue
            # 不跟随指向目录外的符号链接目录
            if sd.is_symlink() and not sd.resolve().is_relative_to(directory.resolve()):
                continue
            if (sd / "SKILL.md").is_file():
                candidates.append((sd / "SKILL.md", sd))
        for file_path, skill_dir in candidates:
            resolved = file_path.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            m = base._parse_file(file_path, source, skill_dir=skill_dir)
            if m is None:
                continue
            winner = base.winners.get(m.name)
            local = m.name in project_disabled or (source == "user" and f"user:{m.name}" in project_disabled)
            is_disabled = local or (source == "user" and m.name in user_disabled)
            shadowed_by = None
            if winner is not None and winner.path.resolve() != resolved:
                shadowed_by = winner.source
            is_active = bool(m.name in active and active[m.name].path.resolve() == resolved)
            disable_scope = "project" if local else ("user" if source == "user" and m.name in user_disabled else None)
            items.append({
                "id": encode_skill_id(root, m.path, m.source),
                "name": m.name,
                "description": m.description,
                "source": m.source,
                "relative_path": _rel_display(m, root),
                "path": str(m.path),
                "is_directory": m.is_directory,
                "mode": m.mode,
                "context": m.context,
                "enabled": not is_disabled,
                "active": is_active,
                "shadowed_by": shadowed_by,
                "disable_scope": disable_scope,
                "file_types": list(m.file_types),
            })
    diagnostics = list(dict.fromkeys(base.diagnostics))[:30]
    return items, diagnostics


def _requirement_available(module: str) -> bool | None:
    # Never import a parent package to probe a dotted requirement.
    if not module.isidentifier():
        return None
    if module in sys.builtin_module_names or module in sys.modules:
        return True
    try:
        return importlib.machinery.PathFinder.find_spec(module) is not None
    except (ImportError, OSError, ValueError, AttributeError):
        return None


def get_detail(work_dir: str | Path, skill_id: str) -> dict:
    root = Path(work_dir).resolve()
    path = decode_skill_id(root, skill_id)
    m, source = _parse_at(path, root)
    if m is None:
        raise LookupError("技能定义解析失败或已失效")

    all_items, diagnostics = scan_inventory(root)
    meta = next((i for i in all_items if Path(i["path"]).resolve() == m.path.resolve()), None)
    if meta is None:
        meta = {
            "id": encode_skill_id(root, m.path, source), "name": m.name, "description": m.description,
            "source": source, "relative_path": _rel_display(m, root), "path": str(m.path),
            "is_directory": m.is_directory, "mode": m.mode, "enabled": True, "active": False,
            "shadowed_by": None, "disable_scope": None, "file_types": list(m.file_types),
        }

    try:
        raw_text = m.path.read_text(encoding="utf-8-sig")
        _fm, body, _err = parse_frontmatter(raw_text)
    except OSError:
        body = ""

    files: list[dict] = []
    total_count = 0
    skill_root = (m.skill_dir if m.is_directory and m.skill_dir else m.path.parent).resolve()
    if m.is_directory and m.skill_dir:
        for dirpath, dirnames, filenames in os.walk(skill_root, followlinks=False):
            rel_dir = Path(dirpath).relative_to(skill_root)
            depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
            dirnames[:] = sorted(d for d in dirnames if not Path(dirpath, d).is_symlink())
            if depth >= MAX_LIST_DEPTH:
                dirnames[:] = []
            for fn in sorted(filenames):
                total_count += 1
                if len(files) >= MAX_LIST_FILES:
                    continue
                full = Path(dirpath, fn)
                rel = full.relative_to(skill_root).as_posix()
                try:
                    size = full.lstat().st_size
                    with open(full, "rb") as fh:
                        head = fh.read(2048)
                    kind = "binary" if b"\x00" in head else "text"
                except OSError:
                    size, kind = 0, "binary"
                files.append({"path": rel, "size": size, "kind": kind, "is_link": full.is_symlink()})
    else:
        total_count = 1
        files.append({"path": m.path.name, "size": m.path.stat().st_size, "kind": "text"})

    tool_names: list[str] = []
    if m.is_directory and m.skill_dir and (m.skill_dir / "tool.json").is_file():
        schemas, err = parse_tool_json(m.skill_dir / "tool.json")
        if not err:
            tool_names = [str(s.get("name")) for s in schemas if s.get("name")]

    requires_state = [{"name": mod, "available": _requirement_available(mod)} for mod in m.requires]
    allowed_state = [
        {"name": t, "available": True if t in _BUILTIN_TOOLS else (True if t in tool_names else None)}
        for t in m.allowed_tools
    ]
    return {
        **meta,
        "body": body[:60_000],
        "allowed_tools": list(m.allowed_tools),
        "allowed_tools_state": allowed_state,
        "declared_requires": list(m.requires),
        "requires_state": requires_state,
        "tool_names": tool_names,
        "files": files,
        "file_count": total_count,
        "truncated_files": total_count > len(files),
        "candidate_formats": __import__("archcode.skills.discovery", fromlist=["skill_candidate_formats"]).skill_candidate_formats(m.name, m.description, list(m.file_types)),
        "diagnostics": diagnostics,
    }


def preview_file(work_dir: str | Path, skill_id: str, rel_file: str) -> dict:
    root_dir = Path(work_dir).resolve()
    path = decode_skill_id(root_dir, skill_id)
    m, _ = _parse_at(path, root_dir)
    if m is None:
        raise LookupError("技能不存在")

    if not m.is_directory or m.skill_dir is None:
        if rel_file not in ("", m.path.name, path.name):
            raise PermissionError("单文件技能仅可预览自身 SKILL.md")
        target = path
        display = m.path.name
    else:
        clean = (rel_file or "").replace("\\", "/").strip("/")
        parts = [p for p in clean.split("/") if p]
        if not parts or ".." in parts or Path(clean).is_absolute() or (len(clean) >= 2 and clean[1] == ":"):
            raise PermissionError("文件路径越界")
        skill_root = m.skill_dir.resolve()
        cursor = skill_root
        for part in parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise PermissionError("不允许预览符号链接文件")
        target = cursor.resolve()
        if not target.is_relative_to(skill_root):
            raise PermissionError("文件路径越界")
        display = "/".join(parts)

    if not target.is_file():
        raise LookupError("文件不存在")
    size = target.stat().st_size
    if size > PREVIEW_MAX_BYTES:
        return {"kind": "too_large", "content": "", "size": size, "truncated": False, "path": display}
    raw = target.read_bytes()
    if b"\x00" in raw[:8192]:
        return {"kind": "binary", "content": "", "size": size, "truncated": False, "path": display}
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return {"kind": "binary", "content": "", "size": size, "truncated": False, "path": display}
    return {"kind": "text", "content": content, "size": size, "truncated": False, "path": display}


def change_enabled(work_dir: str | Path, skill_id: str, enabled: bool, project_only: bool = False) -> dict:
    root = Path(work_dir).resolve()
    path = decode_skill_id(root, skill_id)
    m, _ = _parse_at(path, root)
    if m is None:
        raise LookupError("技能不存在")
    scope = "user" if m.source == "user" else "project"
    key = m.name
    local = read_disabled(root, "project")
    if scope == "user" and (project_only or key in local or f"user:{key}" in local):
        scope = "project"
        if key not in local:
            key = f"user:{key}"
    set_disabled(root, key, enabled, scope=scope)
    if m.source == "user" and m.name in read_disabled(root, "user"):
        enabled = False
    return {"ok": True, "name": m.name, "enabled": enabled, "restart_required": False}


def attachment_match(
    work_dir: str | Path,
    ext: str,
    attachment_id: str | None = None,
    session_id: str | None = None,
) -> dict:
    from archcode.skills.discovery import attachment_match as _discover

    return _discover(work_dir, ext, attachment_id=attachment_id, session_id=session_id)

