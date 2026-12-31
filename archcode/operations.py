"""Local run metrics. Never store prompts, arguments or tool output here."""
from __future__ import annotations

import json
import sqlite3
import time
from collections import deque
from contextlib import closing
from pathlib import Path

from archcode.paths import project_data_dir, application_data_dir
from archcode.turns import current, get_task_id

recent = deque(maxlen=500)
DIAGNOSTIC_LIMIT = 50 * 1024 * 1024
DIAGNOSTIC_DAYS = 7
DEFAULTS = {
    "roles": {}, "prices": {}, "presets": {},
    "checkpoint_days": 30, "checkpoint_gib": 1.0,
    "usage_days": 365, "diagnostics": False,
}
_USAGE_COLUMNS = (
    "ts", "session", "turn", "task", "model", "provider", "role",
    "inputs", "outputs", "hits", "writes", "cache_known", "currency", "cost",
)


def settings(root) -> dict:
    try:
        data = json.loads((Path(root) / "operations.json").read_text("utf8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def role_model(work_dir, role):
    if not work_dir:
        return None
    for root in (project_data_dir(work_dir), application_data_dir()):
        roles = settings(root).get("roles")
        if isinstance(roles, dict) and isinstance(roles.get(role), str) and roles[role]:
            return roles[role]
    return None


def _diagnostic_log(root: Path, row: dict) -> None:
    """可选详细诊断日志：默认关闭，开启后单文件上限 50 MiB、保留 7 天。"""
    path = Path(root) / "diagnostics.jsonl"
    try:
        now = time.time()
        if path.exists():
            if path.is_symlink() or not path.is_file():
                return
            info = path.stat()
            if info.st_size > DIAGNOSTIC_LIMIT:
                return
            if info.st_mtime < now - DIAGNOSTIC_DAYS * 86400:
                path.unlink(missing_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        with path.open("a", encoding="utf8", newline="\n") as handle:
            handle.write(line)
    except OSError:
        pass


def diagnostic(category, state, name="", **detail):
    """Record a structured, redacted runtime event. Never raises into callers."""
    try:
        turn = current.get()
        if not turn:
            return
        row = dict(
            session=turn.folder.name, turn=turn.id, task=get_task_id() or "",
            category=str(category)[:32], state=str(state)[:48],
            name=str(name)[:120], ts=round(time.time(), 3),
        )
        for key, value in detail.items():
            if not isinstance(key, str) or not key.isidentifier() or key in row:
                continue
            if isinstance(value, bool):
                row[key] = value
            elif isinstance(value, (int, float)):
                row[key] = value if value == value and abs(value) != float("inf") else 0
            elif isinstance(value, str):
                row[key] = value[:160]
            else:
                continue
        recent.append(row)
        if settings(turn.base.parent).get("diagnostics") is True:
            _diagnostic_log(turn.base.parent, row)
    except Exception:
        pass


def connect(root):
    db = sqlite3.connect(Path(root) / "usage.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("""CREATE TABLE IF NOT EXISTS usage(
        ts, session, turn, task, model, provider, role,
        inputs, outputs, hits, writes, cache_known, currency, cost)""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(usage)")}
    for name, ddl in (("provider", "TEXT DEFAULT ''"), ("role", "TEXT DEFAULT 'main'"),
                      ("cache_known", "INTEGER DEFAULT 1")):
        if name not in columns:
            db.execute(f"ALTER TABLE usage ADD COLUMN {name} {ddl}")
    return db


def account(turn, model, inputs, outputs, read, write, **_extra):
    root = turn.base.parent
    price = settings(root).get("prices", {}).get(model)
    cost = currency = None
    if (isinstance(price, list) and len(price) == 5 and price[0] in ("CNY", "USD")
            and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                    and x == x and abs(x) != float("inf") and x >= 0 for x in price[1:])):
        currency = price[0]
        cost = sum(a * b for a, b in zip(price[1:], (inputs, outputs, read, write))) / 1e6
    provider = str(_extra.get("provider") or "")[:120]
    role = str(_extra.get("role") or "main")[:32]
    cache_known = 1 if _extra.get("cache_known", True) else 0
    with closing(connect(root)) as db, db:
        db.execute(
            "INSERT INTO usage(ts,session,turn,task,model,provider,role,inputs,outputs,"
            "hits,writes,cache_known,currency,cost) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), turn.folder.name, turn.id, get_task_id() or "",
             str(model or "")[:200], provider, role, int(inputs or 0), int(outputs or 0),
             int(read or 0), int(write or 0), cache_known, currency, cost),
        )


def stats(root, since, until):
    with closing(connect(root)) as db:
        return [dict(row) for row in db.execute("""
            SELECT date(ts,'unixepoch','localtime') day, model, provider, role, session, currency,
            count(*) requests, coalesce(sum(inputs),0) inputs, coalesce(sum(outputs),0) outputs,
            coalesce(sum(hits),0) hits, coalesce(sum(writes),0) writes,
            coalesce(sum(CASE WHEN coalesce(cache_known,1)=0 THEN 1 ELSE 0 END),0) unknown_cache,
            count(cost) priced, sum(cost) cost
            FROM usage WHERE ts BETWEEN ? AND ?
            GROUP BY day, model, provider, role, session, currency
            ORDER BY day DESC, requests DESC
        """, (since, until))]


def cleanup_usage(root, before):
    with closing(connect(root)) as db, db:
        cursor = db.execute("DELETE FROM usage WHERE ts < ?", (before,))
        return cursor.rowcount


def clear_diagnostics(root) -> bool:
    path = Path(root) / "diagnostics.jsonl"
    try:
        if path.is_symlink() or path.is_dir():
            return False
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False
