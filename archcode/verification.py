"""M6 AC-28: verification records and freshness tracking.

A verification record is created when a recognised test/build command runs
(foreground Bash or managed background command). Validity is computed at read
time from two per-worktree counters:

* ``seq``     -- controlled file modifications (WriteFile/EditFile commits and
                 checkpoint restores);
* ``unknown`` -- other Bash commands whose file effects cannot be observed.

A passed result becomes ``possibly_stale`` when a controlled modification or an
unobservable command happens during or after it. No model claims are trusted.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from pathlib import Path

from archcode.paths import project_data_dir

MAX_RECORDS = 200


def tree_label(work_dir: str | Path, root: str | Path | None = None) -> str:
    """Stable worktree key: ``main`` or ``wt:<name>``."""
    p = Path(work_dir).resolve()
    if root is not None:
        try:
            base = Path(root).resolve() / ".archcode" / "worktrees"
            rel = p.relative_to(base)
            if rel.parts:
                return "wt:" + rel.parts[0]
        except (ValueError, OSError):
            pass
    try:
        if p.parent.name == "worktrees" and p.parent.parent.name == ".archcode":
            return "wt:" + p.name
    except (OSError, ValueError):
        pass
    return "main"


def tree_for_path(path: str | Path, root: str | Path) -> str:
    try:
        base = Path(root).resolve() / ".archcode" / "worktrees"
        rel = Path(path).resolve().relative_to(base)
        if rel.parts:
            return "wt:" + rel.parts[0]
    except (ValueError, OSError, RuntimeError):
        pass
    return "main"


def _state_path(work_dir: str | Path) -> Path:
    return project_data_dir(Path(work_dir).resolve()) / "verifications.json"


def _load(work_dir: str | Path) -> dict:
    try:
        data = json.loads(_state_path(work_dir).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        seq = data.get("seq") if isinstance(data.get("seq"), dict) else {}
        unknown = data.get("unknown") if isinstance(data.get("unknown"), dict) else {}
        records = data.get("records") if isinstance(data.get("records"), list) else []
        return {"seq": {str(k): int(v) for k, v in seq.items() if isinstance(v, (int, float))},
                "unknown": {str(k): int(v) for k, v in unknown.items() if isinstance(v, (int, float))},
                "records": [r for r in records if isinstance(r, dict)]}
    except (OSError, ValueError, TypeError):
        return {"seq": {}, "unknown": {}, "records": []}


def _save(work_dir: str | Path, state: dict) -> None:
    path = _state_path(work_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state, ensure_ascii=False)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False,
                                         dir=path.parent, suffix=".tmp") as handle:
            handle.write(payload)
            temp = Path(handle.name)
        temp.replace(path)
    except OSError:
        pass


def bump_sequence(work_dir: str | Path, tree: str = "main") -> int:
    state = _load(work_dir)
    value = int(state["seq"].get(tree, 0)) + 1
    state["seq"][tree] = value
    _save(work_dir, state)
    return value


def bump_unknown(work_dir: str | Path, tree: str = "main") -> int:
    state = _load(work_dir)
    value = int(state["unknown"].get(tree, 0)) + 1
    state["unknown"][tree] = value
    _save(work_dir, state)
    return value


def _now() -> float:
    return round(time.time(), 3)


def record_command(
    work_dir: str | Path,
    tree: str,
    name: str,
    *,
    status: str,
    exit_code: int | None,
    started_at: float | None = None,
    ended_at: float | None = None,
    turn_id: str = "",
    session_id: str = "",
    task_id: str = "",
) -> dict:
    state = _load(work_dir)
    rec = {
        "id": "v_" + uuid.uuid4().hex[:10],
        "name": name,
        "status": status,
        "exit_code": exit_code,
        "tree": tree,
        "started_at": round(float(started_at or _now()), 3),
        "ended_at": round(float(ended_at or _now()), 3),
        "turn_id": turn_id,
        "session_id": session_id,
        "task_id": task_id,
        "seq_start": int(state["seq"].get(tree, 0)),
        "seq_end": int(state["seq"].get(tree, 0)),
        "unknown_start": int(state["unknown"].get(tree, 0)),
        "unknown_end": int(state["unknown"].get(tree, 0)),
        "background": bool(task_id),
    }
    state["records"].append(rec)
    state["records"] = state["records"][-MAX_RECORDS:]
    _save(work_dir, state)
    return rec


def start_background(
    work_dir: str | Path,
    tree: str,
    name: str,
    task_id: str,
    *,
    started_at: float | None = None,
    turn_id: str = "",
    session_id: str = "",
) -> dict:
    state = _load(work_dir)
    rec = {
        "id": "v_" + uuid.uuid4().hex[:10],
        "name": name,
        "status": "running",
        "exit_code": None,
        "tree": tree,
        "started_at": round(float(started_at or _now()), 3),
        "ended_at": None,
        "turn_id": turn_id,
        "session_id": session_id,
        "task_id": task_id,
        "seq_start": int(state["seq"].get(tree, 0)),
        "seq_end": None,
        "unknown_start": int(state["unknown"].get(tree, 0)),
        "unknown_end": None,
        "background": True,
    }
    state["records"].append(rec)
    state["records"] = state["records"][-MAX_RECORDS:]
    _save(work_dir, state)
    return rec


def finish_background(
    work_dir: str | Path,
    tree: str,
    task_id: str,
    *,
    status: str,
    exit_code: int | None,
    ended_at: float | None = None,
) -> None:
    state = _load(work_dir)
    target = None
    for rec in reversed(state["records"]):
        if rec.get("task_id") == task_id and rec.get("status") == "running":
            target = rec
            break
    if target is None:
        return
    check_status = status
    if status == "completed":
        check_status = "passed"
    elif status == "failed":
        check_status = "failed"
    elif status in ("cancelled", "timed_out", "outcome_unknown", "interrupted"):
        check_status = status
    target.update(
        status=check_status,
        exit_code=exit_code,
        ended_at=round(float(ended_at or _now()), 3),
        seq_end=int(state["seq"].get(tree, 0)),
        unknown_end=int(state["unknown"].get(tree, 0)),
    )
    _save(work_dir, state)


def note_unknown(work_dir: str | Path, tree: str = "main") -> int:
    return bump_unknown(work_dir, tree)


def evaluate(rec: dict, seq: int, unknown: int) -> tuple[str, str]:
    """Return (validity, reason) for a verification record."""
    status = str(rec.get("status") or "")
    if status == "running":
        return "unknown", "验证仍在运行"
    if status in ("cancelled", "timed_out", "outcome_unknown", "interrupted"):
        return "unknown", "验证未正常完成"
    if status not in ("passed", "failed"):
        return "unknown", "缺少足够信息"
    tree = str(rec.get("tree") or "main")
    seq_start = rec.get("seq_start")
    seq_end = rec.get("seq_end")
    unknown_start = rec.get("unknown_start")
    unknown_end = rec.get("unknown_end")
    if not isinstance(seq_end, int) or not isinstance(unknown_end, int) or not isinstance(seq_start, int):
        return "unknown", "缺少修改序号信息"
    if tree != "main" and tree not in (rec.get("_trees") or {}):
        # the caller passes per-record seq/unknown via decorate(); direct calls
        # without a snapshot fall back to the passed values below.
        pass
    if seq_end > seq_start:
        return "possibly_stale", "验证期间源码发生受控修改"
    if seq > seq_end:
        return "possibly_stale", "验证完成后存在新的源码修改"
    if unknown_end > unknown_start:
        return "possibly_stale", "验证期间执行了无法确认影响的命令"
    if unknown > unknown_end:
        return "possibly_stale", "验证完成后执行了无法确认影响的命令或外部修改"
    return "current", "已观察范围内未发现后续修改"


def report(work_dir: str | Path, turn_id: str | None = None) -> dict:
    state = _load(work_dir)
    items: list[dict] = []
    records = state["records"]
    if turn_id is not None:
        # Show the full recent history, highlighting this turn's records.
        selected = records[-60:]
    else:
        selected = records[-60:]
    for rec in selected:
        tree = str(rec.get("tree") or "main")
        seq = int(state["seq"].get(tree, 0))
        unknown = int(state["unknown"].get(tree, 0))
        validity, reason = evaluate(rec, seq, unknown)
        row = dict(rec)
        row["validity"] = validity
        row["reason"] = reason
        row["from_turn"] = bool(turn_id and rec.get("turn_id") == turn_id)
        items.append(row)
    # summary over latest record per (name, tree)
    latest: dict[tuple[str, str], dict] = {}
    for item in items:
        latest[(str(item.get("name")), str(item.get("tree")))] = item
    values = list(latest.values())
    verified = sum(1 for x in values if x["validity"] == "current" and x["status"] == "passed")
    stale = sum(1 for x in values if x["validity"] == "possibly_stale")
    failed = sum(1 for x in values if x["status"] == "failed" and x["validity"] == "current")
    running = sum(1 for x in values if x["status"] == "running")
    if not items:
        state_name = "unverified"
    elif failed:
        state_name = "failed"
    elif running:
        state_name = "running"
    elif stale:
        state_name = "stale"
    elif verified:
        state_name = "verified"
    else:
        state_name = "unknown"
    summary = {
        "verified": verified, "stale": stale, "failed": failed,
        "running": running, "total": len(values), "state": state_name,
    }
    return {"items": items, "summary": summary,
            "seq": dict(state["seq"]), "unknown": dict(state["unknown"])}
