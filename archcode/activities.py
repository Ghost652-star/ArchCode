"""M7 AC-35: 后台任务活动事件与可靠投递。

- ActivityStore：每项目一份 SQLite（项目数据目录 activities.sqlite3），
  稳定事件 ID 去重，持久化成功才算记录。
- ActivityHub：应用级订阅/广播（SSE 用），按仓库根缓存各项目的 store。
- 后台子 Agent / 后台命令进入终态时产生独立活动记录，主 Agent 结束后
  依然有效；不记录完整命令、密钥与记忆正文；不产生模型调用。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
import time
from pathlib import Path
from threading import RLock
from typing import Any, Callable

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
MAX_FINISHED = 5000

TERMINAL_STATUSES = {"completed", "failed", "cancelled", "interrupted", "outcome_unknown"}
PENDING_STATUSES = {"pending", "waiting_approval", "waiting_plan", "review"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id     TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    session_id   TEXT NOT NULL,
    turn_id      TEXT NOT NULL DEFAULT '',
    task_id      TEXT NOT NULL DEFAULT '',
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    created_at   INTEGER NOT NULL,
    read_at      INTEGER,
    target       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_unread ON events(read_at) WHERE read_at IS NULL;
"""


def make_event_id(session_id: str, task_id: str, kind: str, status: str) -> str:
    """稳定事件 ID：同一 (会话, 任务, 类别, 终态) 只通知一次。"""
    raw = f"{session_id}|{task_id}|{kind}|{status}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


class ActivityStore:
    """项目级活动摘要存储（SQLite）。"""

    def __init__(self, work_dir: str | Path) -> None:
        from archcode.paths import project_data_dir

        root = Path(work_dir).resolve()
        self.db_path = project_data_dir(root) / "activities.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._db.close()
            except sqlite3.Error:
                pass

    def record(
        self,
        *,
        workspace_id: str,
        session_id: str,
        kind: str,
        status: str,
        task_id: str = "",
        turn_id: str = "",
        title: str = "",
        summary: str = "",
        target: str = "",
        created_at: int | None = None,
    ) -> dict | None:
        """写入一条活动；重复终态返回 None（不重复通知）。"""
        event_id = make_event_id(session_id, task_id, kind, status)
        created = int(created_at if created_at is not None else time.time() * 1000)
        row = {
            "event_id": event_id, "workspace_id": workspace_id,
            "session_id": session_id, "turn_id": turn_id, "task_id": task_id,
            "kind": kind, "status": status, "title": title, "summary": summary,
            "created_at": created, "read_at": None, "target": target,
        }
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO events (event_id, workspace_id, session_id, turn_id,"
                " task_id, kind, status, title, summary, created_at, read_at, target)"
                " VALUES (:event_id, :workspace_id, :session_id, :turn_id, :task_id,"
                " :kind, :status, :title, :summary, :created_at, :read_at, :target)",
                row,
            )
            self._db.commit()
            if cur.rowcount == 0:
                return None
        return row

    def query(
        self,
        *,
        workspace_id: str | None = None,
        unread_only: bool = False,
        statuses: list[str] | None = None,
        kinds: list[str] | None = None,
        limit: int = 100,
        before: int | None = None,
    ) -> list[dict]:
        clauses, params = ["1=1"], []
        if workspace_id:
            clauses.append("workspace_id = ?")
            params.append(workspace_id)
        if unread_only:
            clauses.append("read_at IS NULL")
        if statuses:
            clauses.append(f"status IN ({','.join('?' * len(statuses))})")
            params.extend(statuses)
        if kinds:
            clauses.append(f"kind IN ({','.join('?' * len(kinds))})")
            params.extend(kinds)
        if before is not None:
            clauses.append("created_at < ?")
            params.append(int(before))
        sql = (
            "SELECT event_id, workspace_id, session_id, turn_id, task_id, kind, status,"
            " title, summary, created_at, read_at, target FROM events WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        keys = ("event_id", "workspace_id", "session_id", "turn_id", "task_id",
                "kind", "status", "title", "summary", "created_at", "read_at", "target")
        return [dict(zip(keys, r)) for r in rows]

    def unread_count(self, workspace_id: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM events WHERE read_at IS NULL"
        params: list = []
        if workspace_id:
            sql += " AND workspace_id = ?"
            params.append(workspace_id)
        with self._lock:
            return int(self._db.execute(sql, params).fetchone()[0])

    def mark_read(self, *, ids: list[str] | None = None, workspace_id: str | None = None,
                  all: bool = False) -> int:
        now = int(time.time() * 1000)
        with self._lock:
            if all:
                cur = self._db.execute(
                    "UPDATE events SET read_at = ? WHERE read_at IS NULL"
                    + (" AND workspace_id = ?" if workspace_id else ""),
                    (now, workspace_id) if workspace_id else (now,),
                )
            elif ids:
                marks = ",".join("?" * len(ids))
                sql = f"UPDATE events SET read_at = ? WHERE read_at IS NULL AND event_id IN ({marks})"
                params = [now, *ids]
                if workspace_id:
                    sql += " AND workspace_id = ?"
                    params.append(workspace_id)
                cur = self._db.execute(sql, params)
            else:
                return 0
            self._db.commit()
            return int(cur.rowcount or 0)

    def cleanup(self, *, days: int = RETENTION_DAYS, max_finished: int = MAX_FINISHED) -> int:
        """淘汰过期已结束活动；未处理事项与运行中任务不参与普通淘汰。"""
        cutoff = int((time.time() - days * 86400) * 1000)
        with self._lock:
            # 超量淘汰：只删已读的终态行，保留最近的 max_finished 条
            self._db.execute(
                "DELETE FROM events WHERE read_at IS NOT NULL AND status IN "
                f"({','.join('?' * len(TERMINAL_STATUSES))}) AND created_at < ?",
                (*TERMINAL_STATUSES, cutoff),
            )
            kept = self._db.execute(
                "SELECT created_at FROM events WHERE status IN "
                f"({','.join('?' * len(TERMINAL_STATUSES))}) ORDER BY created_at DESC"
                " LIMIT 1 OFFSET ?",
                (*TERMINAL_STATUSES, max_finished - 1),
            ).fetchone()
            removed = 0
            if kept is not None:
                cur = self._db.execute(
                    "DELETE FROM events WHERE status IN "
                    f"({','.join('?' * len(TERMINAL_STATUSES))}) AND created_at < ?",
                    (*TERMINAL_STATUSES, kept[0]),
                )
                removed = int(cur.rowcount or 0)
            self._db.commit()
        return removed

    def reconcile_tasks(self, workspace_id: str, session_id: str,
                        summaries: list[dict]) -> list[dict]:
        """启动/重连时核对缺失的任务终态活动（幂等，靠事件 ID 去重）。"""
        created = []
        for item in summaries:
            status = str(item.get("status") or "")
            if status not in TERMINAL_STATUSES:
                continue
            row = self.record(
                workspace_id=workspace_id, session_id=session_id,
                kind="task", status=status,
                task_id=str(item.get("id") or ""),
                title=str(item.get("name") or "子任务"),
                summary=str(item.get("result_preview") or "")[:160],
                created_at=item.get("ended_at_ms") or None,
            )
            if row is not None:
                created.append(row)
        return created


class ActivityHub:
    """应用级活动枢纽：持久化优先，成功后广播给订阅者（SSE）。"""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        self._stores: dict[str, ActivityStore] = {}
        self._store_lock = RLock()

    def store_for(self, work_dir: str | Path) -> ActivityStore:
        key = str(Path(work_dir).resolve()).lower()
        with self._store_lock:
            store = self._stores.get(key)
            if store is None:
                store = ActivityStore(work_dir)
                store.cleanup()
                self._stores[key] = store
            return store

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def broadcast(self, event: dict) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning("activity subscriber queue full; dropping event")

    def recorder(self, work_dir: str | Path, workspace_id: str, session_id: str) -> Callable:
        """生成写终态活动的回调：持久化成功后才广播。"""
        store = self.store_for(work_dir)

        def sink(*, kind: str, status: str, task_id: str = "", turn_id: str = "",
                 title: str = "", summary: str = "", target: str = "",
                 created_at: int | None = None, **_: Any) -> None:
            try:
                row = store.record(
                    workspace_id=workspace_id, session_id=session_id,
                    kind=kind, status=status, task_id=task_id, turn_id=turn_id,
                    title=title, summary=summary, target=target, created_at=created_at,
                )
            except sqlite3.Error:
                logger.warning("activity persist failed", exc_info=True)
                return
            if row is not None:
                self.broadcast(row)

        return sink

    def close_all(self) -> None:
        with self._store_lock:
            for store in self._stores.values():
                store.close()
            self._stores.clear()
