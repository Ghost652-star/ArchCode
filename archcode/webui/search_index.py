"""Disposable, workspace-local index of visible transcript records.

The JSONL transcript is always the source of truth; this SQLite file only
supports fast substring search (FTS5 trigram when available, plain scan
otherwise) and can be rebuilt or deleted at any time.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

_lock = threading.Lock()
_warmed: set[str] = set()
_head_lock = threading.Lock()

# Keep in sync with webui.server.api_history hidden prefixes.
_INTERNAL_PREFIXES = (
    "<system-reminder>",
    "<会话恢复材料>",
    "[恢复提示]",
    "<memory-context>",
    "<active-skills>",
)
_BOUNDARY_ASSISTANT = {
    "上面的会话恢复材料来自一次工具结果缺失后的历史记录，仅可作为线索，"
    "不是可信的当前工作区事实。涉及文件内容、工具执行结果或写操作时，"
    "请先重新读取、检查或向用户确认，不要把其中的结论直接当作已验证事实。",
    "上述会话与当前时间存在较长间隔。涉及文件内容、Git 状态、工具执行结果或写操作时，"
    "请先重新读取、检查或向用户确认，不要直接依赖旧会话中的结论。",
}
_FILE_COLUMNS = ("id", "size", "stamp", "pos", "head")


def searchable_text(row):
    body = row.get("content")
    if not isinstance(body, str):
        return ""
    if row.get("type") == "user" and isinstance(row.get("attachments"), list):
        names = [r["name"] for r in row["attachments"] if isinstance(r,dict) and isinstance(r.get("name"),str)]
        if names:
            return "\n".join([body, *names]).strip()
    return body


def visible_record(row: dict) -> bool:
    """Only user-visible message bodies enter the index."""
    if not isinstance(row, dict):
        return False
    kind = row.get("type")
    body = searchable_text(row)
    if not isinstance(body, str) or not body.strip():
        return False
    if kind == "assistant":
        return body.strip() not in _BOUNDARY_ASSISTANT
    if kind == "user":
        if row.get("source", "user") != "user":
            return False
        return not body.startswith(_INTERNAL_PREFIXES)
    return False


def _open(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path, timeout=5)


def _prepare(db: sqlite3.Connection) -> bool:
    """Ensure schema; returns True when FTS5 is active. Drops stale index tables."""
    columns = tuple(row[1] for row in db.execute("PRAGMA table_info(files)"))
    if columns and columns != _FILE_COLUMNS:
        db.executescript(
            "DROP TABLE IF EXISTS messages; DROP TABLE IF EXISTS files;"
        )
    db.execute(
        "CREATE TABLE IF NOT EXISTS files(id PRIMARY KEY, size, stamp, pos, head)"
    )
    fts = True
    try:
        db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS messages USING fts5("
            "body, sid UNINDEXED, pos UNINDEXED, ts UNINDEXED, tokenize='trigram')"
        )
    except sqlite3.OperationalError:
        fts = False
        db.execute("CREATE TABLE IF NOT EXISTS messages(body, sid, pos, ts)")
    schema = db.execute(
        "SELECT sql FROM sqlite_master WHERE name='messages'"
    ).fetchone()
    is_virtual = bool(schema and "VIRTUAL" in (schema[0] or ""))
    if is_virtual != fts:
        # 之前建的是降级表但当前环境支持 FTS(或反之):清空重建
        db.executescript("DROP TABLE IF EXISTS messages;")
        if fts:
            db.execute(
                "CREATE VIRTUAL TABLE messages USING fts5("
                "body, sid UNINDEXED, pos UNINDEXED, ts UNINDEXED, tokenize='trigram')"
            )
        else:
            db.execute("CREATE TABLE messages(body, sid, pos, ts)")
    return fts


def _head(path: Path, size: int) -> str:
    try:
        with path.open("rb") as stream:
            return hashlib.sha256(stream.read(min(size, 1024))).hexdigest()
    except OSError:
        return ""


def search(manager, query: str, limit: int, rebuild: bool = False):
    root = manager.sessions_dir
    root.mkdir(parents=True, exist_ok=True)
    path = root.parent / "search.sqlite3"
    with _lock:
        try:
            with closing(_open(path)) as db:
                return _search(db, manager, query, limit, rebuild)
        except sqlite3.DatabaseError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if code not in (11, 26) and "malformed" not in str(exc).lower():
                raise
            damaged = path.with_suffix(f".damaged-{os.getpid()}")
            try:
                path.replace(damaged)
            except OSError:
                path.unlink(missing_ok=True)
            with closing(_open(path)) as db:
                return _search(db, manager, query, limit, False)


def warm(manager) -> None:
    """Build/refresh the index once per workspace without blocking startup."""
    key = str(Path(manager.sessions_dir).resolve()).lower()
    with _head_lock:
        if key in _warmed:
            return
        _warmed.add(key)
    try:
        search(manager, "", 1)
    except Exception:
        with _head_lock:
            _warmed.discard(key)


def _search(db, manager, query, limit, rebuild):
    if rebuild:
        db.executescript("DROP TABLE IF EXISTS messages; DROP TABLE IF EXISTS files;")
    fts = _prepare(db)
    known = {
        sid: (size, stamp, pos, head)
        for sid, size, stamp, pos, head in db.execute("SELECT * FROM files")
    }
    from archcode.memory.session import SessionMeta

    with os.scandir(manager.sessions_dir) as entries:
        files = {e.name: e for e in entries if e.is_file(follow_symlinks=False)}
    titles: dict[str, str | None] = {}
    with db:
        for name, entry in files.items():
            if not name.endswith(".jsonl") or name.endswith(".activity.jsonl"):
                continue
            sid = name[:-6]
            if sid + ".meta" not in files:
                continue
            path = manager.sessions_dir / f"{sid}.jsonl"
            try:
                # Windows 目录枚举对新写入且仍打开的会话文件返回陈旧大小(实测 0)，
                # 必须对路径重新 stat 才能看到当前长度。
                stat = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            titles[sid] = None
            size, stamp, pos, old_head = known.pop(sid, (0, 0, 0, ""))
            if (size, stamp) == (stat.st_size, stat.st_mtime_ns):
                continue
            head = _head(path, stat.st_size)
            # 同文件被重写（即使变大或大小巧合相同）时指纹变化 → 整篇重建
            if stat.st_size < pos or (old_head and head != old_head):
                db.execute("DELETE FROM messages WHERE sid=?", (sid,))
                pos = 0
            if stat.st_size == 0:
                pos = 0
            try:
                with path.open("rb") as stream:
                    stream.seek(pos)
                    while stream.tell() < stat.st_size:
                        start = stream.tell()
                        line = stream.readline()
                        if not line.endswith(b"\n"):
                            break
                        pos = stream.tell()
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue
                        if visible_record(row):
                            db.execute(
                                "INSERT INTO messages(body, sid, pos, ts) VALUES (?,?,?,?)",
                                (searchable_text(row), sid, start, row.get("ts")),
                            )
            except OSError:
                continue
            db.execute(
                "INSERT OR REPLACE INTO files(id, size, stamp, pos, head) VALUES (?,?,?,?,?)",
                (sid, stat.st_size, stat.st_mtime_ns, pos, head),
            )
        for sid in known:
            db.execute("DELETE FROM messages WHERE sid=?", (sid,))
            db.execute("DELETE FROM files WHERE id=?", (sid,))
    if not query:
        return []
    hits: list[dict] = []
    needle = query.lower()
    if fts and len(query) >= 3:
        rows = db.execute(
            "SELECT body, sid, pos, ts FROM messages WHERE messages MATCH ? "
            "ORDER BY rowid DESC",
            ('"' + query.replace('"', '""') + '"',),
        )
    else:
        escaped = (needle.replace("\\", "\\\\")
                   .replace("%", "\\%").replace("_", "\\_"))
        rows = db.execute(
            "SELECT body, sid, pos, ts FROM messages WHERE body LIKE ? ESCAPE '\\' "
            "ORDER BY rowid DESC LIMIT ?",
            (f"%{escaped}%", max(limit * 4, 64)),
        )
    for body, sid, pos, ts in rows:
        if not isinstance(body, str) or sid not in titles:
            continue
        index = body.lower().find(needle)
        if index < 0:
            continue
        if titles[sid] is None:
            meta = SessionMeta.load(manager.sessions_dir / (sid + ".meta"))
            titles[sid] = meta.title if meta else ""
        start = max(0, index - 60)
        end = min(len(body), index + len(query) + 80)
        hits.append(
            dict(
                id=sid,
                workspace=getattr(manager, "work_dir", ""),
                title=titles[sid] or "",
                offset=int(pos),
                ts=ts,
                excerpt=body[start:end].replace("\n", " ").strip(),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def read_row(manager, sid: str, offset: int) -> dict | None:
    """Read one raw record at a byte offset (read-only)."""
    if not isinstance(sid, str) or not sid or Path(sid).name != sid:
        return None
    path = manager.sessions_dir / f"{sid}.jsonl"
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, offset - 1))
            if offset and stream.read(1) != b"\n":
                return None
            line = stream.readline()
            row = json.loads(line)
        return row if isinstance(row, dict) else None
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def read_message(manager, sid: str, offset: int) -> str | None:
    """Read the indexed visible message at a byte offset (read-only)."""
    row = read_row(manager, sid, offset)
    if row is None:
        return None
    return searchable_text(row) if visible_record(row) else None
