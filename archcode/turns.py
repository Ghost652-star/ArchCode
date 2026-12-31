"""Execution evidence. Async tasks inherit the creating turn via contextvars.

一个 Turn 对应一条执行轮次清单（checkpoints/manifests/<session>/<turn>.jsonl）。
写入前保存原始字节与目标字节的快照对象，恢复前重新校验当前文件摘要，
任何不一致都拒绝覆盖用户文件。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import time
import uuid
from contextvars import ContextVar
from pathlib import Path

from archcode.logctx import get_task_id

current = ContextVar("archcode_turn", default=None)

MAX_FILE_BYTES = 10 * 1024**2
DEFAULT_DAYS = 30
DEFAULT_GIB = 1.0
_HEX = frozenset("0123456789abcdef")
_DIFF_LIMIT = 256 * 1024


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _project_settings(base: Path) -> dict:
    try:
        data = json.loads((Path(base) / "operations.json").read_text("utf8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def limits(base: Path) -> tuple[int, float]:
    """(保留天数, 项目快照容量 GiB)。非法值回落默认。"""
    data = _project_settings(base)
    days = data.get("checkpoint_days", DEFAULT_DAYS)
    gib = data.get("checkpoint_gib", DEFAULT_GIB)
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 3650:
        days = DEFAULT_DAYS
    if not isinstance(gib, (int, float)) or isinstance(gib, bool) or not 0.05 <= gib <= 1024:
        gib = DEFAULT_GIB
    return days, float(gib)


def record(kind, **fields):
    turn = current.get()
    if turn:
        try:
            turn.add(kind, **fields)
            if kind == "usage":
                from archcode.operations import account

                try:
                    account(turn, **fields)
                except Exception:
                    turn.incomplete = True
        except Exception:
            turn.incomplete = True
    return turn


def record_client_usage(client, event, role: str = "main") -> None:
    """Record one completed model request from a concrete client/response object."""
    provider = getattr(getattr(client, "_provider", None), "name", "")
    record(
        "usage",
        model=getattr(client, "model", "") or "",
        provider=provider or "",
        role=role,
        inputs=int(getattr(event, "input_tokens", 0) or 0),
        outputs=int(getattr(event, "output_tokens", 0) or 0),
        read=int(getattr(event, "cache_read", 0) or 0),
        write=int(getattr(event, "cache_creation", 0) or 0),
        cache_known=bool(getattr(event, "cache_known", True)),
    )


class Turn:
    def __init__(self, rt, tid: str):
        self.id = tid
        self.root = Path(rt.workspace.work_dir).resolve()
        manager = getattr(getattr(rt, "agent", None), "_worktree_manager", None)
        fallback = self.root / ".archcode" / "worktrees"
        worktrees = getattr(manager, "worktree_dir", fallback)
        try:
            self.worktrees = Path(worktrees).resolve()
        except (OSError, RuntimeError):
            self.worktrees = fallback.resolve()
        # 项目数据目录下独立存放（sessions 的兄弟目录）
        self.base = Path(rt.workspace.session_manager.sessions_dir).resolve().parent / "checkpoints"
        self.objects = self.base / "objects"
        self.folder = self.base / "manifests" / rt.session_id
        self.path = self.folder / (tid + ".jsonl")
        self.incomplete = False

    # ── 事件记录 ────────────────────────────────────────────────

    def add(self, kind, **fields):
        self.folder.mkdir(parents=True, exist_ok=True)
        event = dict(kind=kind, ts=round(time.time(), 3), task=get_task_id(), **fields)
        with self.path.open("a", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
            if kind == "prepare":
                f.flush()
                os.fsync(f.fileno())

    def events(self) -> list[dict]:
        if not self.path.is_file() or self.path.is_symlink():
            return []
        out = []
        try:
            with self.path.open(encoding="utf8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and isinstance(row.get("kind"), str):
                        out.append(row)
        except OSError:
            pass
        return out

    # ── 快照对象 ────────────────────────────────────────────────

    def label(self, path: Path) -> str:
        """相对路径标签（仅本地报告用，不泄露绝对路径）。"""
        path = Path(path)
        for root, prefix in ((self.worktrees, ""), (self.root, "")):
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                continue
            return (prefix + rel)[:200] if rel else path.name[:200]
        return path.name[:200]

    def save(self, data: bytes | None) -> str | None:
        if data is None:
            return None
        if len(data) > MAX_FILE_BYTES:
            raise OSError("single file limit")
        self.objects.mkdir(parents=True, exist_ok=True)
        key = digest(data)
        target = self.objects / key
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file():
                raise OSError("invalid snapshot")
            try:
                valid = target.stat().st_size == len(data) and digest(target.read_bytes()) == key
            except OSError:
                valid = False
            if not valid:
                raise OSError("invalid snapshot")
            return key
        _, gib = limits(self.base.parent)
        total = 0
        for item in self.objects.iterdir():
            try:
                if item.is_file() and not item.is_symlink():
                    total += item.stat().st_size
            except OSError:
                continue
        if total + len(data) > int(gib * 1024**3):
            raise OSError("project quota")
        tmp = self.objects / f".{key}.{uuid.uuid4().hex}.tmp"
        try:
            with tmp.open("xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, target)
            except FileExistsError:
                pass
            except OSError:
                # 文件系统不支持硬链接时退化为排他创建
                try:
                    with target.open("xb") as f:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                except FileExistsError:
                    pass
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        if target.is_symlink() or not target.is_file() or digest(target.read_bytes()) != key:
            raise OSError("invalid snapshot")
        return key

    # ── 写入登记 ────────────────────────────────────────────────

    def prepare(self, path: Path, before: bytes | None, after: bytes) -> str:
        path = Path(path)
        root = self.root
        worktree = ""
        if path.is_relative_to(self.worktrees):
            worktree = path.relative_to(self.worktrees).parts[0]
            root = self.tree(worktree)
        relative = path.relative_to(root).as_posix()
        if not relative or any(part in (".archcode", ".git") for part in relative.lower().split("/")):
            raise ValueError("internal file")
        uid = uuid.uuid4().hex
        before_key = self.save(before)
        after_key = self.save(after)
        self.add(
            "prepare", uid=uid, tree=worktree, path=relative,
            before=before_key, after=after_key,
        )
        return uid

    def tree(self, name: str) -> Path:
        if not name:
            return self.root
        if Path(name).name != name or name in (".", ".."):
            raise ValueError("invalid worktree")
        root = self.worktrees / name
        try:
            resolved = root.resolve()
        except (OSError, RuntimeError):
            raise ValueError("worktree removed")
        if resolved != root or not (root / ".git").is_file():
            raise ValueError("worktree removed")
        return root

    # ── 变更汇总 ────────────────────────────────────────────────

    def changes(self) -> list[dict]:
        events = self.events()
        done = {e.get("uid") for e in events if e.get("kind") == "written"}
        changes: dict[tuple[str, str], dict] = {}
        for e in events:
            if e.get("kind") != "prepare":
                continue
            tree = e.get("tree", "") or ""
            rel = e.get("path")
            if not isinstance(rel, str) or not rel:
                continue
            key = (tree, rel)
            label = ("[" + tree + "] " if tree else "") + rel
            row = changes.get(key)
            if row is None:
                row = changes[key] = dict(
                    path=label, rel=rel, tree=tree,
                    before=e.get("before"), after=e.get("before"),
                    conflict=False, incomplete=False, writes=0,
                )
            if row["after"] != e.get("before"):
                row["conflict"] = True
            if e.get("uid") not in done:
                row["conflict"] = True
                row["incomplete"] = True
            row["after"] = e.get("after")
            row["writes"] += 1
        return list(changes.values())

    def _blob(self, key: str | None) -> bytes | None:
        if key is None:
            return None
        data = (self.objects / key).read_bytes()
        if digest(data) != key:
            raise ValueError("damaged")
        return data

    def diff_stat(self, row: dict) -> tuple[int, int] | None:
        """可计算的增删行数；非文本或过大文件返回 None。"""
        try:
            before = self._blob(row.get("before"))
            after = self._blob(row.get("after"))
        except (OSError, ValueError):
            return None
        if (before and len(before) > _DIFF_LIMIT) or (after and len(after) > _DIFF_LIMIT):
            return None
        if (before and b"\0" in before[:8192]) or (after and b"\0" in after[:8192]):
            return None
        try:
            left = before.decode("utf-8-sig").splitlines() if before is not None else []
            right = after.decode("utf-8-sig").splitlines() if after is not None else []
        except (UnicodeDecodeError, AttributeError):
            return None
        added = removed = 0
        for line in difflib.unified_diff(left, right, lineterm="", n=0):
            if line.startswith("+++") or line.startswith("---"):
                continue
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1
        return added, removed

    # ── 校验与恢复 ──────────────────────────────────────────────

    def _target(self, row: dict) -> Path:
        from archcode.permissions.sandbox import PathSandbox

        rel = row.get("rel")
        if not isinstance(rel, str) or not rel:
            raise ValueError("conflict")
        root = self.tree(row.get("tree", ""))
        path = PathSandbox(str(root)).target(rel)
        if (not path.is_relative_to(root) or path.is_symlink()
                or path.relative_to(root).as_posix() != rel
                or any(part in (".archcode", ".git") for part in rel.lower().split("/"))):
            raise ValueError("conflict")
        return path

    def check(self, row: dict):
        rel = row.get("rel")
        if not isinstance(rel, str) or not rel:
            raise ValueError("conflict")
        root = self.tree(row.get("tree", ""))
        path = self._target(row)
        if row.get("conflict") or not path.is_relative_to(root):
            raise ValueError("conflict")
        if path.exists():
            if not path.is_file():
                raise ValueError("unsafe target")
            try:
                if path.stat().st_nlink != 1:
                    raise ValueError("unsafe target")
            except OSError:
                raise ValueError("changed")
        try:
            now = path.read_bytes() if path.exists() else None
        except OSError:
            raise ValueError("changed")
        current_key = digest(now) if now is not None else None
        if current_key != row.get("after"):
            raise ValueError("changed")
        key = row.get("before")
        data = None
        if key is not None:
            if not isinstance(key, str) or len(key) != 64 or any(c not in _HEX for c in key):
                raise ValueError("invalid snapshot")
            target = self.objects / key
            if target.is_symlink() or not target.is_file():
                raise ValueError("damaged")
            try:
                data = target.read_bytes()
            except OSError:
                raise ValueError("damaged")
            if digest(data) != key:
                raise ValueError("damaged")
        return path, now, data

    def restore(self, row: dict, inverse: "Turn") -> None:
        from archcode.tools.file_io import Document, commit_raw, writing

        with writing(self._target(row)):
            path, now, data = self.check(row)
            if path.resolve() != path:
                raise ValueError("changed")
            old = None
            if now is not None:
                old = Document.load(path)
                if old is None or old.raw != now or path.stat().st_nlink != 1:
                    raise ValueError("changed")
            elif path.exists() or path.is_symlink():
                raise ValueError("changed")
            # 先保存反向快照（失败则不触碰磁盘），再执行恢复
            uid = inverse.prepare(path, now, data)
            if data is None:
                path.unlink()
            else:
                commit_raw(path, old, data)
            inverse.add("written", uid=uid)
            try:
                from archcode.verification import bump_sequence, tree_for_path
                bump_sequence(self.root, tree_for_path(path, self.root))
            except Exception:
                pass


def prune(base: Path, *, clear: bool = False, days: int | None = None, now: float | None = None) -> dict:
    """Delete old manifests and unreferenced snapshot objects. Never touches source files.

    ``base`` may be the project data directory (``.archcode``) or its ``checkpoints`` folder.
    """
    base = Path(base)
    if (base / "checkpoints" / "manifests").exists() or (base / "sessions").exists():
        project = base
        base = base / "checkpoints"
    else:
        project = base.parent
    manifests = base / "manifests"
    objects = base / "objects"
    now = time.time() if now is None else now
    limit_days, _ = limits(project)
    days = limit_days if days is None else days
    cutoff = now - max(1, int(days)) * 86400
    removed_manifests = 0
    kept: list[Path] = []
    if manifests.is_dir():
        for folder in manifests.iterdir():
            try:
                if folder.is_symlink() or not folder.is_dir():
                    continue
            except OSError:
                continue
            for file in folder.glob("*.jsonl"):
                try:
                    if file.is_symlink() or not file.is_file():
                        continue
                    stale = clear or file.stat().st_mtime < cutoff
                except OSError:
                    continue
                if stale:
                    try:
                        file.unlink()
                        removed_manifests += 1
                    except OSError:
                        pass
                else:
                    kept.append(file)
            try:
                if not any(folder.iterdir()):
                    folder.rmdir()
            except OSError:
                pass
    referenced: set[str] = set()
    for file in kept:
        try:
            with file.open(encoding="utf8", errors="replace") as f:
                for line in f:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    for field in ("before", "after"):
                        value = event.get(field)
                        if isinstance(value, str) and len(value) == 64:
                            referenced.add(value)
        except OSError:
            continue
    removed_objects = 0
    freed = 0
    if objects.is_dir():
        for obj in objects.iterdir():
            try:
                if obj.is_symlink() or not obj.is_file() or obj.name in referenced:
                    continue
                stat = obj.stat()
            except OSError:
                continue
            # 保护最近一小时的新对象，避免与正在进行的写入竞争
            if stat.st_mtime > now - 3600:
                continue
            try:
                obj.unlink()
                removed_objects += 1
                freed += stat.st_size
            except OSError:
                pass
    return {
        "manifests": removed_manifests,
        "objects": removed_objects,
        "freed": freed,
        "kept_manifests": len(kept),
        "referenced_objects": len(referenced),
    }
