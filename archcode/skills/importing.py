"""本地技能导入：临时区校验预览、确认写入、版本复核与失败回滚。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import time
import zipfile
from pathlib import Path

from archcode.paths import application_skills_dir, project_skills_dir, project_data_dir
from archcode.skills.loader import SkillLoader, parse_frontmatter
from archcode.skills.state import set_disabled, state_lock

MAX_FILES = 500
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ZIP_COMPRESSED_BYTES = 32 * 1024 * 1024
TTL_SECONDS = 1800

SCRIPT_SUFFIXES = {".py", ".pyw", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".js", ".mjs", ".cjs", ".ts", ".exe", ".psm1"}
_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")


class ImportValidationError(ValueError):
    pass


class ImportConflictError(Exception):
    def __init__(self, message: str, conflicts: list | None = None) -> None:
        self.conflicts = conflicts or []
        super().__init__(message)


def _temp_root(work_dir: str | Path) -> Path:
    return project_data_dir(work_dir) / "skill-import-tmp"


def cleanup_stale(work_dir: str | Path) -> None:
    root = _temp_root(work_dir)
    if not root.is_dir():
        return
    now = time.time()
    for child in root.iterdir():
        try:
            if child.is_dir() and now - child.stat().st_mtime > TTL_SECONDS:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass


def _safe_parts(raw: str) -> tuple[str, ...]:
    text = (raw or "").replace("\\", "/").strip()
    if not text or "\x00" in text:
        raise ImportValidationError("包含空的文件路径")
    if text.startswith("/") or text.startswith("//") or re.match(r"^[A-Za-z]:", text):
        raise ImportValidationError(f"拒绝绝对路径: {raw}")
    parts = tuple(p for p in text.split("/") if p not in ("", "."))
    if not parts or ".." in parts:
        raise ImportValidationError(f"拒绝越界路径: {raw}")
    if any(p in ("~",) for p in parts):
        raise ImportValidationError(f"拒绝可疑路径: {raw}")
    return parts


def _extract_zip(data: bytes, stage: Path) -> list[tuple[tuple[str, ...], Path]]:
    if len(data) > MAX_ZIP_COMPRESSED_BYTES:
        raise ImportValidationError("ZIP 压缩包超过 32 MiB 限制")
    out: list[tuple[tuple[str, ...], Path]] = []
    seen_lower: set[str] = set()
    total = 0
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ImportValidationError("ZIP 文件损坏或格式无效") from exc

    with zf:
        infos = zf.infolist()
        for info in infos:
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ImportValidationError(f"ZIP 内含符号链接，已拒绝: {info.filename}")
            if info.is_dir() or info.filename.endswith("/"):
                continue
            if info.flag_bits & 0x1:
                raise ImportValidationError("ZIP 加密压缩包不支持")
            parts = _safe_parts(info.filename)
            key = "/".join(parts).lower()
            if key in seen_lower:
                raise ImportValidationError(f"ZIP 内含大小写重名文件: {info.filename}")
            seen_lower.add(key)
            if len(out) >= MAX_FILES:
                raise ImportValidationError(f"文件数量超过 {MAX_FILES} 个上限")
            if info.file_size > MAX_FILE_BYTES:
                raise ImportValidationError(f"单文件超过 10 MiB 限制: {info.filename}")
            dest = stage.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            file_written = 0
            try:
                with zf.open(info, "r") as src, open(dest, "wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        file_written += len(chunk)
                        total += len(chunk)
                        if file_written > MAX_FILE_BYTES:
                            raise ImportValidationError(f"单文件解压后超过 10 MiB: {info.filename}")
                        if total > MAX_TOTAL_BYTES:
                            raise ImportValidationError("解压后总大小超过 32 MiB")
                        dst.write(chunk)
            except zipfile.BadZipFile as exc:
                raise ImportValidationError("ZIP 条目数据损坏") from exc
            out.append((parts, dest))
    return out


def _stage_plain(files: list[bytes], paths: list[str], stage: Path) -> list[tuple[tuple[str, ...], Path]]:
    out: list[tuple[tuple[str, ...], Path]] = []
    seen_lower: set[str] = set()
    total = 0
    if not files:
        raise ImportValidationError("未选择任何文件")
    if len(files) > MAX_FILES:
        raise ImportValidationError(f"文件数量超过 {MAX_FILES} 个上限")
    for i, data in enumerate(files):
        raw_name = paths[i] if i < len(paths) and paths[i] else f"file-{i}.md"
        parts = _safe_parts(raw_name)
        key = "/".join(parts).lower()
        if key in seen_lower:
            raise ImportValidationError(f"存在大小写重名文件: {raw_name}")
        seen_lower.add(key)
        size = len(data)
        total += size
        if size > MAX_FILE_BYTES:
            raise ImportValidationError(f"单文件超过 10 MiB 限制: {raw_name}")
        if total > MAX_TOTAL_BYTES:
            raise ImportValidationError("总大小超过 32 MiB")
        dest = stage.joinpath(*parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        out.append((parts, dest))
    return out


def _locate_skill_root(entries: list[tuple[tuple[str, ...], Path]], stage: Path) -> tuple[Path, Path]:
    """定位唯一 SKILL.md 入口，在临时区内归一化外层包装目录，返回 (技能根目录, SKILL.md 路径)。"""

    def _is_skill(name: str) -> bool:
        return name.lower() == "skill.md"

    common: list[str] = []
    first_dir = entries[0][0][:-1]
    for d in first_dir:
        if all(len(parts) > len(common) and parts[len(common)].lower() == d.lower() for parts, _ in entries):
            common.append(d)
        else:
            break

    # (相对技能根的路径, 原始文件路径)
    trimmed: list[tuple[tuple[str, ...], Path]] = []
    for parts, full in entries:
        rel = parts[len(common):] if len(parts) > len(common) else (parts[-1],)
        trimmed.append((rel, full))

    root_candidates = [(rel, full) for rel, full in trimmed if len(rel) == 1 and _is_skill(rel[0])]
    sub_candidates = [(rel, full) for rel, full in trimmed if len(rel) == 2 and _is_skill(rel[1])]

    if root_candidates:
        if sub_candidates:
            raise ImportValidationError("检测到多个技能入口（根目录与子目录均含 SKILL.md），请单独打包")
        inner = [(rel, full) for rel, full in trimmed]
    elif len(sub_candidates) == 1:
        top = sub_candidates[0][0][0].lower()
        if any(not r[0].lower() == top for r, _ in trimmed):
            raise ImportValidationError("目录内存在入口之外的散落文件，请仅选择单个技能目录")
        inner = [(rel[1:], full) for rel, full in trimmed]
    elif not root_candidates and not sub_candidates:
        raise ImportValidationError("未找到有效的 SKILL.md 入口文件")
    else:
        raise ImportValidationError("检测到多个技能目录，存在多入口歧义")

    target_root = stage / "_normalized"
    for rel, full in inner:
        if not rel or rel[0] == "_normalized":
            continue
        dest = target_root.joinpath(*rel)
        if dest.name.lower() == "skill.md":
            dest = dest.with_name("SKILL.md")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(full, dest)
    return target_root, target_root / "SKILL.md"


def _dir_fingerprint(path: Path, alt_md: Path | None = None) -> str:
    h = hashlib.sha256()
    found = False
    if path.is_dir():
        found = True
        for f in sorted(p for p in path.rglob("*") if p.is_file()):
            try:
                rel = f.relative_to(path).as_posix()
                h.update(rel.encode("utf-8"))
                h.update(hashlib.sha256(f.read_bytes()).digest())
            except OSError:
                h.update(b"unreadable")
    if alt_md is not None and alt_md.is_file():
        found = True
        h.update(alt_md.name.encode("utf-8"))
        h.update(hashlib.sha256(alt_md.read_bytes()).digest())
    return h.hexdigest() if found else "missing"


def _scope_dirs(work_dir: str | Path) -> dict[str, Path]:
    return {"project": project_skills_dir(work_dir), "user": application_skills_dir()}


def _scope_conflict(work_dir: str | Path, scope: str, name: str) -> dict:
    base = _scope_dirs(work_dir)[scope]
    target = base / name
    alt_md = base / f"{name}.md"
    version = _dir_fingerprint(target, alt_md)
    exists = target.exists() or alt_md.exists()
    display_path = str(target if target.exists() else (alt_md if alt_md.exists() else target))
    return {"scope": scope, "exists": exists, "version": version, "path": display_path}


def preview_import(work_dir: str | Path, files: list[bytes], paths: list[str], scope: str = "project") -> dict:
    if scope not in ("project", "user"):
        raise ImportValidationError("导入作用域只能是 project 或 user")
    cleanup_stale(work_dir)
    token = secrets.token_hex(16)
    root = _temp_root(work_dir) / token
    stage = root / "stage"
    stage.mkdir(parents=True, exist_ok=False)
    try:
        is_zip = len(files) == 1 and (paths[0].lower().endswith(".zip") or files[0][:4] == b"PK\x03\x04")
        entries = _extract_zip(files[0], stage / "raw") if is_zip else _stage_plain(files, paths, stage / "raw")
        skill_root, skill_md = _locate_skill_root(entries, stage)
        # 重新以最终归一化目录建立 manifest（校验 frontmatter 合法性）
        loader = SkillLoader.__new__(SkillLoader)
        loader._work_dir = Path(work_dir).resolve()
        loader.diagnostics = []
        loader._last_good = {}
        loader._last_good_bodies = {}
        m = loader._parse_file(skill_md, scope, skill_dir=skill_root)
        if m is None:
            raise ImportValidationError("SKILL.md 校验失败: " + "；".join(loader.diagnostics[:3]))

        # 移动归一化结果到独立的 payload 目录（避免 stage/raw 干扰文件清单）
        payload = root / "payload"
        shutil.move(str(skill_root), str(payload))

        final_files: list[dict] = []
        has_scripts = False
        script_files: list[str] = []
        for f in sorted(p for p in payload.rglob("*") if p.is_file()):
            rel = f.relative_to(payload).as_posix()
            size = f.stat().st_size
            final_files.append({"path": rel, "size": size})
            suffix = f.suffix.lower()
            if suffix in SCRIPT_SUFFIXES or rel.startswith("scripts/"):
                has_scripts = True
                script_files.append(rel)

        conflicts = [_scope_conflict(work_dir, sc, m.name) for sc in ("project", "user")]
        meta = {
            "name": m.name,
            "workspace": str(Path(work_dir).resolve()),
            "created_at": time.time(),
            "scope_hint": scope,
            "conflicts": {c["scope"]: c for c in conflicts},
        }
        (root / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.rmtree(stage, ignore_errors=True)
        return {
            "token": token,
            "name": m.name,
            "description": m.description,
            "total_bytes": sum(f["size"] for f in final_files),
            "files": final_files,
            "has_scripts": has_scripts,
            "script_files": script_files,
            "requires": list(m.requires),
            "file_types": list(m.file_types),
            "conflicts": conflicts,
        }
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise


def _staging_dir(work_dir: str | Path, token: str) -> Path:
    if not _TOKEN_RE.match(token or ""):
        raise ImportValidationError("导入预览已失效，请重新选择文件")
    root = _temp_root(work_dir)
    candidate = (root / token).resolve()
    if not candidate.is_relative_to(root.resolve()) or not (candidate / "meta.json").is_file():
        raise ImportValidationError("导入预览不存在或已过期，请重新预览")
    return candidate


def cancel_import(work_dir: str | Path, token: str) -> None:
    if not _TOKEN_RE.match(token or ""):
        return
    root = _temp_root(work_dir).resolve()
    target = (root / token).resolve()
    if target.is_relative_to(root) and target != root:
        shutil.rmtree(target, ignore_errors=True)


def confirm_import(work_dir: str | Path, token: str, scope: str, overwrite: bool) -> dict:
    if scope not in ("project", "user"):
        raise ImportValidationError("导入作用域只能是 project 或 user")
    with state_lock:
        return _commit_import(work_dir, token, scope, overwrite)


def _commit_import(work_dir, token, scope, overwrite):
    staging = _staging_dir(work_dir, token)
    meta = json.loads((staging / "meta.json").read_text(encoding="utf-8"))
    if meta.get("workspace") != str(Path(work_dir).resolve()):
        raise ImportValidationError("导入预览与当前工作区不匹配")

    name = meta["name"]
    base = _scope_dirs(work_dir)[scope]
    base.mkdir(parents=True, exist_ok=True)
    target = base / name
    alt_md = base / f"{name}.md"
    current_version = _dir_fingerprint(target, alt_md)
    preview_version = (meta["conflicts"].get(scope) or {}).get("version") or "missing"

    if current_version != preview_version:
        raise ImportConflictError("目标技能在预览后被外部修改，请重新预览确认最新内容", [_scope_conflict(work_dir, scope, name)])
    if current_version != "missing" and not overwrite:
        raise ImportConflictError(f"目标作用域已存在同名技能 {name}，可选择取消或显式替换", [_scope_conflict(work_dir, scope, name)])

    # Same volume as target. Never put recovery copies under expiring preview data.
    backup_dir = base / f".importing-backup-{token}"
    backup_dir.mkdir()
    installed = False
    moved_in = False
    moved_alt = False
    dest_tmp = base / f".importing-{token}"
    try:
        # 先在目标分区写完整副本，再原子换入
        shutil.copytree(staging / "payload", dest_tmp)
        if target.exists():
            os.replace(target, backup_dir / "old-dir")
            moved_in = True
        if alt_md.exists():
            os.replace(alt_md, backup_dir / "old.md")
            moved_alt = True
        os.replace(str(dest_tmp), str(target))
        installed = True
        set_disabled(work_dir, name, False, scope=scope)
    except Exception as exc:
        try:
            if installed:
                os.replace(target, dest_tmp)
            if moved_in:
                os.rename(backup_dir / "old-dir", target)
            if moved_alt:
                os.rename(backup_dir / "old.md", alt_md)
        except OSError as rollback:
            raise ImportValidationError(f"恢复未完成，请检查技能目录中的 {backup_dir.name} 备份") from rollback
        backup_dir.rmdir()
        raise ImportValidationError("写入失败，已恢复原技能内容: " + type(exc).__name__) from exc
    finally:
        shutil.rmtree(dest_tmp, ignore_errors=True)
        shutil.rmtree(staging, ignore_errors=True)

    shutil.rmtree(backup_dir, ignore_errors=True)
    return {"ok": True, "name": name, "enabled": False, "path": str(target)}
