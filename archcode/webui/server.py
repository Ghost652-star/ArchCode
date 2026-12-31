"""ArchCode Web 服务(FastAPI):多会话并行 + SSE 订阅。

架构(webui-multi-session-design.md):
- RuntimeRegistry 管理工作区(每目录一份共享资源:MCP 连接/子进程、会话管理器)
  与会话运行实例(每对话一份:agent/对话/事件通道/逐会话状态);
- 对话运行由 asyncio 任务承载,不挂任何 HTTP 请求——浏览器断开不影响运行;
- 前端按会话订阅事件(GET /api/events/{sid},支持 seq 续传)。

装配与 TUI 同源:每对话运行时由 archcode/runtime.py 的工厂构建。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
import uuid
from contextlib import aclosing
from dataclasses import asdict
from pathlib import Path, PurePosixPath

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from archcode.agent import (
    CompactFinished,
    CompactProgress,
    CompactStarted,
    PermissionRequest,
    ToolResultEvent,
    UsageEvent,
)
from archcode.conversation.models import estimate_tokens
from archcode.llm.client import create_client
from archcode.logctx import set_session_id
from archcode.memory import SessionManager
from archcode.webui.memory_api import register_memory
from archcode.memory.session import (
    RECOVERY_BOUNDARY_MESSAGE,
    TIME_GAP_BOUNDARY_MESSAGE,
)
from archcode.runtime import build_agent_runtime
from archcode.webui.observations import relative_file
from archcode.webui.git_review import register_git_review
from archcode.webui.registry import EventChannel, RuntimeRegistry, SessionRuntime

log = logging.getLogger(__name__)


# ── 全局服务状态 ─────────────────────────────────────────────────────────


class ServerState:
    """Web 服务全局状态:运行注册表 + HITL 桥 + 默认供应商。"""

    def __init__(self, providers: list | None = None) -> None:
        self.providers = providers or []
        self.registry = RuntimeRegistry(max_concurrent_runs=4)
        self.registry.default_provider_name = (
            providers[0].name if providers else None
        )
        self._permissions: dict[str, tuple[asyncio.Future, EventChannel | None]] = {}

    def register_permission(self, req: PermissionRequest, channel: EventChannel | None) -> str:
        rid = uuid.uuid4().hex
        self._permissions[rid] = (req.future, channel)
        return rid

    def resolve_permission(self, request_id: str, value) -> None:
        entry = self._permissions.pop(request_id, None)
        if entry is None:
            raise HTTPException(404, f"unknown or resolved permission: {request_id}")
        future, channel = entry
        if channel is not None:
            channel.permissions.pop(request_id, None)
            channel.publish({"type": "permission_resolved", "request_id": request_id})
        if future.done():
            raise HTTPException(404, f"permission expired: {request_id}")
        future.set_result(value)

    def clear_permissions(self, channel: EventChannel) -> None:
        for rid in list(channel.permissions):
            future, _ = self._permissions.pop(rid)
            channel.permissions.pop(rid)
            channel.publish({"type": "permission_resolved", "request_id": rid})
            if not future.done():
                future.cancel()


STATE: ServerState | None = None
STARTUP_WORK_DIR: Path | None = None

app = FastAPI(title="ArchCode Web")


def _registry() -> RuntimeRegistry:
    assert STATE is not None
    return STATE.registry


def _workspace_or_error(workspace: str | None):
    """按路径取工作区运行时;缺省取第一个已注册的。"""
    reg = _registry()
    if workspace:
        return reg.workspace(workspace)
    paths = reg.workspace_paths()
    if not paths:
        raise HTTPException(400, "尚未注册任何工作区")
    return reg.workspace(paths[0])


def _registered_workspace(workspace: str):
    reg = _registry()
    ws = reg.workspaces.get(reg._key(workspace)) if workspace else None
    if ws is None:
        raise HTTPException(404, "工作区未注册")
    return ws


register_git_review(app, _registered_workspace)


@app.get("/api/mcp/status")
def api_mcp_status(workspace: str):
    from archcode.config import load_config

    ws = _registered_workspace(workspace)
    active = {s.name: s for s in ws.config.mcp_servers}
    servers = ws.mcp_manager.status() if ws.mcp_manager is not None else [
        {"name": name, "tools": 0, "status": "idle"} for name in active
    ]
    try:
        saved = {s.name: s for s in load_config(project_dir=ws.work_dir).mcp_servers}
    except Exception as exc:
        raise HTTPException(400, "配置读取失败，请检查配置文件") from exc
    changed = sorted(k for k in active.keys() | saved.keys() if active.get(k) != saved.get(k))
    return {"servers": servers, "pending_restart": changed}


def _session_or_error(session_id: str) -> SessionRuntime:
    rt = _registry().session(session_id)
    if rt is None:
        raise HTTPException(404, f"会话未打开或不存在: {session_id}")
    return rt


# ── 事件序列化(AgentEvent → wire JSON)──────────────────────────────────


_TYPE_MAP = {
    "StreamText": lambda e: {"text": e.text},
    "ThinkingText": lambda e: {"text": e.text},
    "ToolUseEvent": lambda e: {
        "tool_id": e.tool_id,
        "tool_name": e.tool_name,
        "arguments": e.arguments,
    },
    "TurnComplete": lambda e: {"turn": e.turn},
    "ErrorEvent": lambda e: {"message": e.message},
    "LoopComplete": lambda e: {"total_turns": e.total_turns, "text": e.text},
    "UsageEvent": lambda e: {
        "input_tokens": e.input_tokens,
        "output_tokens": e.output_tokens,
        "cache_read": e.cache_read,
        "cache_creation": e.cache_creation,
    },
    "RetryEvent": lambda e: {"reason": e.reason, "wait": e.wait},
    "CompactStarted": lambda e: {"mode": e.mode},
    "CompactProgress": lambda e: {"delta": e.delta, "total_chars": e.total_chars},
    "CompactFinished": lambda e: {
        "success": e.success,
        "error": e.error,
        "dropped": e.dropped,
        "summary_preview": e.summary_preview,
    },
    "InstructionDiagnosticsEvent": lambda e: {
        "diagnostics": [dict(asdict(d), source_path=str(d.source_path)) for d in e.diagnostics]
    },
}

# AgentEvent 类名 → wire type(与旧前端的 wire 协议一致)
_WIRE_NAMES = {
    "StreamText": "text",
    "ThinkingText": "thinking",
    "ToolUseEvent": "tool_use",
    "ToolResultEvent": "tool_result",
    "PermissionRequest": "permission_request",
    "TurnComplete": "turn_complete",
    "ErrorEvent": "error",
    "InstructionDiagnosticsEvent": "instruction_diagnostics",
    "LoopComplete": "loop_complete",
    "UsageEvent": "usage",
    "RetryEvent": "retry",
    "CompactStarted": "compact_started",
    "CompactProgress": "compact_progress",
    "CompactFinished": "compact_finished",
}


def serialize_event(event, channel: EventChannel | None = None) -> dict:
    """AgentEvent → wire JSON dict;HITL 权限请求注册进全局 future 桥。"""
    if isinstance(event, PermissionRequest):
        assert STATE is not None
        rid = STATE.register_permission(event, channel)
        payload = {
            "type": "permission_request",
            "request_id": rid,
            "tool_name": event.tool_name,
            "category": event.category,
            "target": event.target,
            "command": event.command,
            "reason": event.reason,
            "question": event.question,
            "options": event.options,
            "multi_select": event.multi_select,
        }
        if channel is not None:
            channel.permissions[rid] = payload
        return payload
    if isinstance(event, ToolResultEvent):
        return {
            "type": "tool_result",
            "tool_id": event.tool_id,
            "tool_name": event.tool_name,
            "output": event.output,
            "is_error": event.is_error,
            "elapsed": event.elapsed,
        }
    cls = type(event).__name__
    maker = _TYPE_MAP.get(cls)
    if maker is None:
        return {"type": "unknown", "repr": repr(event)}
    return {"type": _WIRE_NAMES[cls], **maker(event)}


def _sse(payload: dict) -> str:
    seq = payload.get("seq")
    id_line = f"id: {seq}\n" if isinstance(seq, int) else ""
    return f"{id_line}event: agent\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


# ── 端点:状态 / 工作区 ──────────────────────────────────────────────────


@app.get("/api/state")
def api_state():
    reg = _registry()
    return {
        "running_session_ids": reg.running_session_ids(),
        "startup_workspace": str(STARTUP_WORK_DIR) if STARTUP_WORK_DIR else None,
        "runs": [
            {"session_id": rt.session_id, "run_id": rt.events.run_id,
             "waiting": bool(rt.events.permissions), "queued_count": len(rt.pending)}
            for rt in list(reg.sessions.values()) if rt.running and rt.events is not None
        ],
        "workspaces": reg.workspace_paths(),
        "max_concurrent_runs": reg.max_concurrent_runs,
    }


@app.post("/api/workspaces")
def api_workspace_register(body: dict):
    """注册工作区(惰性创建运行时;幂等)。前端启动时同步 localStorage 清单。"""
    path = str((body or {}).get("path", "")).strip()
    if not path:
        raise HTTPException(400, "path is required")
    target = Path(path)
    if not target.exists() or not target.is_dir():
        raise HTTPException(400, f"目录不存在: {path}")
    ws = _registry().workspace(target)
    # 后台预热搜索索引（不阻塞注册请求；失败不影响服务）
    import threading
    from archcode.webui.search_index import warm

    manager = ws.session_manager
    threading.Thread(target=warm, args=(manager,), daemon=True).start()
    return {"ok": True, "workspaces": _registry().workspace_paths(), "work_dir": str(ws.work_dir)}


# ── 端点:会话管理 ───────────────────────────────────────────────────────


def _session_rows(workspace_runtime, running_ids: set[str]) -> list[dict]:
    reg = _registry()
    rows = []
    for s in workspace_runtime.session_manager.list_sessions():
        rt = reg.session(s.id)
        rows.append(
            {
                "id": s.id,
                "title": s.title,
                "message_count": s.message_count,
                "parent_session": s.parent_session,
                "last_active_ms": s.last_active_ms,
                "created": str(getattr(s, "created_at", "")),
                "running": s.id in running_ids,
                "workspace": str(workspace_runtime.work_dir),
            }
        )
    rows.sort(key=lambda r: r["last_active_ms"], reverse=True)
    return rows


@app.get("/api/sessions")
def api_sessions(workspace: str | None = None):
    """列出工作区的会话(running 标记来自注册表)。workspace 缺省 = 全部已注册工作区分组返回。"""
    reg = _registry()
    running_ids = set(reg.running_session_ids())
    if workspace:
        ws = reg.workspace(workspace)
        return {"workspace": str(ws.work_dir), "sessions": _session_rows(ws, running_ids)}
    grouped = [
        {"workspace": str(ws.work_dir), "sessions": _session_rows(ws, running_ids)}
        for ws in reg.workspaces.values()
    ]
    return {"groups": grouped}


@app.post("/api/sessions")
async def api_new_session(body: dict):
    """开新对话:创建草稿运行实例(不落盘,首条消息才创建会话文件)。"""
    path = str((body or {}).get("workspace", "")).strip()
    if not path:
        raise HTTPException(400, "workspace is required")
    ws = _registry().workspace(Path(path))
    rt = await ws.build_session_runtime()
    _registry().register_session(rt)
    return {"session_id": rt.session_id, "workspace": str(ws.work_dir)}


def _owned_session(session_id: str, workspace: str | None) -> SessionRuntime | None:
    rt = _registry().session(session_id)
    if rt and workspace and Path(workspace).resolve() != rt.workspace.work_dir:
        raise HTTPException(404, f"session not found in workspace: {session_id}")
    return rt


register_memory(app, _registry, _registered_workspace, _owned_session)


@app.post("/api/sessions/{session_id}/resume")
async def api_resume_session(session_id: str, workspace: str | None = None):
    """打开会话:确保其 SessionRuntime 存在(从磁盘恢复)。"""
    existing = _owned_session(session_id, workspace)
    if existing is not None:
        return {"ok": True, "session_id": existing.session_id}
    ws = _workspace_or_error(workspace)
    rt = await ws.build_session_runtime(resume_id=session_id)
    # 两个浏览器同时恢复同一会话时，保留先注册的运行时及其事件通道。
    existing = _registry().session(session_id)
    if existing is not None or rt.session is None or rt.session.id != session_id:
        if rt.session is not None:
            rt.session.close()
        manager = getattr(rt.agent, "_worktree_manager", None)
        if manager is not None:
            await manager.shutdown_cleanup_task()
        if existing is not None and existing.workspace is ws:
            return {"ok": True, "session_id": existing.session_id}
        raise HTTPException(404, f"session not found: {session_id}")
    _registry().register_session(rt)
    return {"ok": True, "session_id": session_id}


@app.post("/api/sessions/{session_id}/rename")
async def api_rename_session(session_id: str, body: dict, workspace: str | None = None):
    title = str((body or {}).get("title", "")).strip()
    if not title:
        raise HTTPException(400, "title is required")
    # 草稿 id 也要能用:注册表别名解析到落盘后的正式 id(.meta 按正式 id 命名)
    rt = _owned_session(session_id, workspace)
    ws = rt.workspace if rt else _workspace_or_error(workspace)
    effective_id = rt.session_id if rt is not None else session_id
    if not ws.session_manager.rename(effective_id, title):
        raise HTTPException(404, f"session not found: {session_id}")
    if rt is not None and rt.session is not None:
        rt.session.meta.title = title  # 同步内存态,防 _touch_meta 把旧名写回
    return {"ok": True}


@app.delete("/api/sessions/{session_id}")
async def api_delete_session(session_id: str, workspace: str | None = None):
    rt = _owned_session(session_id, workspace)
    ws = rt.workspace if rt else _workspace_or_error(workspace)
    effective_id = rt.session_id if rt is not None else session_id
    if rt is not None:
        if rt.busy:
            raise HTTPException(409, "请先等待会话中的任务结束")
        if rt.activity:
            rt.activity.close()
        if rt.session is not None:
            rt.session.close()  # 先关句柄,Windows 下不关无法删除
    try:
        if not ws.session_manager.delete(effective_id):
            raise HTTPException(404, f"session not found: {session_id}")
    except OSError as exc:
        raise HTTPException(409, f"删除会话失败: {exc}") from exc
    finally:
        # Windows 删除前必须释放句柄。失败后从磁盘重开，不能继续绑定已关闭的文件。
        if rt is not None and rt.session is not None:
            _registry().drop_session(effective_id)
            manager = getattr(rt.agent, "_worktree_manager", None)
            if manager is not None:
                await manager.shutdown_cleanup_task()
    return {"ok": True}


@app.get("/api/sessions/search")
def api_sessions_search(workspace: str | None = None, q: str = "", limit: int = 8):
    from archcode.webui.search_index import search
    ws = _workspace_or_error(workspace)
    results = search(ws.session_manager, q.strip(), max(1, min(limit, 50))) if q.strip() else []
    for row in results:
        row["workspace"] = str(ws.work_dir)
    return {"results": results}


@app.get("/api/sessions/search/message")
def search_message(workspace: str, sid: str, offset: int):
    from archcode.webui.search_index import read_message
    manager = _workspace_or_error(workspace).session_manager
    if offset < 0 or not any(m.id == sid for m in manager.list_sessions()):
        raise HTTPException(404, "会话不存在")
    text = read_message(manager, sid, offset)
    if text is not None:
        return {"text": text}
    raise HTTPException(404, "消息不存在，请重建索引")


@app.post("/api/sessions/search/rebuild")
def rebuild_search(workspace: str | None = None):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    from archcode.webui.search_index import search
    search(_workspace_or_error(workspace).session_manager, "", 1, True)
    return {"ok": True}


# ── 端点:对话运行(chat 启动式 + 事件订阅 + 中断)──────────────────────


def _refresh_model(rt):
    if rt.model_choice:
        try:
            rt.apply_model_choice()
            return
        except ValueError:
            rt.model_choice = None
    rt.agent._client = create_client(rt.workspace.resolve_provider())


def _materialize_session(rt: SessionRuntime) -> None:
    if rt.session is not None:
        return
    rt.materialize()
    _registry().materialize(rt)
    rt.bind_activity()
    if rt.session is not None:
        # 草稿期间的会话级选择/权限模式落进 .meta(材料化后不丢)
        meta = rt.session.meta
        changed = False
        if rt.model_choice is not None:
            meta.choice_provider, meta.choice_model = rt.model_choice
            changed = True
        checker = getattr(rt.agent, "_permission_checker", None)
        if checker is not None and checker.mode.value != "default":
            meta.permission_mode = checker.mode.value
            changed = True
        if changed:
            meta.save(rt.session.path.with_suffix(".meta"))


def _turn(session_id, tid):
    from archcode.turns import Turn
    if not isinstance(tid, str) or len(tid) != 32 or any(c not in "abcdef0123456789" for c in tid):
        raise HTTPException(404, "轮次无效")
    rt = _session_or_error(session_id)
    turn = Turn(rt, tid)
    if not turn.path.is_file():
        raise HTTPException(404, "轮次不存在")
    return rt, turn


@app.get("/api/sessions/{session_id}/turns")
def session_turns(session_id: str):
    from archcode.turns import Turn
    folder = Turn(_session_or_error(session_id), "").folder
    files = sorted(folder.glob("*.jsonl"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    return [p.stem for p in files]


def _turn_rows(turn):
    rows = turn.changes()
    for row in rows:
        try:
            turn.check(row)
        except (ValueError, OSError, RuntimeError):
            row["conflict"] = True
        try:
            stat = turn.diff_stat(row)
        except Exception:
            stat = None
        if stat is not None:
            row["added"], row["removed"] = stat
    return rows


@app.get("/api/turns/{tid}/report")
def turn_report(tid: str, session_id: str):
    _, turn = _turn(session_id, tid)
    events = turn.events()
    files = []
    for row in _turn_rows(turn):
        files.append({
            "path": row["path"],
            "writes": row.get("writes", 0),
            "conflict": bool(row.get("conflict")),
            "incomplete": bool(row.get("incomplete")),
            "created": row.get("before") is None,
            "added": row.get("added"),
            "removed": row.get("removed"),
        })
    events.append({"kind": "files", "ts": events[-1].get("ts", 0) if events else 0, "files": files})
    return events


def _preview(turn):
    import hashlib
    rows = _turn_rows(turn)
    token = hashlib.sha256(
        json.dumps([turn.id, str(turn.root), str(turn.folder), rows], sort_keys=True).encode()
    ).hexdigest()
    return {"rows": rows, "token": token}


@app.get("/api/turns/{tid}/changes")
@app.post("/api/turns/{tid}/restore/preview")
def turn_changes(tid: str, session_id: str):
    return _preview(_turn(session_id, tid)[1])


def _invalidate_workspace_reads(workspace) -> None:
    """恢复磁盘文件后撤销同工作区会话的读取证据，避免用过期版本编辑。"""
    for item in _registry().sessions.values():
        if item.workspace is not workspace:
            continue
        state = getattr(getattr(item, "agent", None), "_file_state", None)
        if state is not None:
            state.reads.clear()
            state.pending.clear()


@app.post("/api/turns/{tid}/restore")
async def turn_restore(tid: str, session_id: str, body: dict):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    from archcode.turns import Turn
    rt, turn = _turn(session_id, tid)
    if any(s.workspace is rt.workspace and s.busy for s in _registry().sessions.values()):
        raise HTTPException(409, "请等待关联任务结束")
    preview = _preview(turn)
    selected = body.get("paths")
    if (body.get("token") != preview["token"] or not isinstance(selected, list)
            or not selected or not all(isinstance(x, str) for x in selected)
            or len(selected) > 500
            or not set(selected) <= {r["path"] for r in preview["rows"] if not r["conflict"]}):
        raise HTTPException(409, "预览已失效，请重新检查文件")
    inverse = Turn(rt, uuid.uuid4().hex)
    inverse.add("start", restore=tid)
    failed: list[str] = []
    restored: list[str] = []
    try:
        for row in preview["rows"]:
            if row["path"] in selected:
                try:
                    turn.restore(row, inverse)
                    restored.append(row["path"])
                except (OSError, ValueError, RuntimeError):
                    failed.append(row["path"])
        inverse.add("end", status="partial" if failed else "finished")
    except Exception:
        try:
            inverse.add("end", status="interrupted")
        except Exception:
            pass
        raise
    if restored:
        _invalidate_workspace_reads(rt.workspace)
        if rt.events is not None and not rt.events.done:
            rt.events.publish({"type": "file_restored", "paths": restored})
    return {"inverse": inverse.id, "failed": failed, "restored": restored}


@app.post("/api/sessions/{session_id}/branch")
async def branch_session(session_id: str, body: dict):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt = _session_or_error(session_id)
    manager = rt.workspace.session_manager
    if not rt.session:
        raise HTTPException(409, "无法从草稿创建分支")
    offset = (body or {}).get("offset")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise HTTPException(400, "分支位置无效")
    prefix = []
    target = None
    with rt.session.path.open("rb") as f:
        while line := f.readline():
            start = f.tell() - len(line)
            if start > offset:
                break
            try:
                row = json.loads(line)
            except ValueError:
                break
            if (start == offset and row.get("type") == "user"
                    and row.get("source", "user") == "user"):
                target = row
                break
            if row.get("type") != "message_accepted":
                prefix.append(row)
    if target is None:
        raise HTTPException(409, "原消息已变化")
    child = manager.create()
    try:
        count = 0
        for record in prefix:
            child._append_record(record)
            if record.get("type") in ("user", "assistant", "system"):
                count += 1
        child.flush()
        child.meta.parent_session = session_id
        child.meta.message_count = count
        child.meta.title = "分支 · " + (rt.session.meta.title or session_id)[:45]
        child.meta.save(child.path.with_suffix(".meta"))
    finally:
        child.close()
    return {"id": child.id, "text": str(target.get("content") or "")}


def _steer_status(rt, item, status):
    item["status"] = status
    if rt.events is not None and not rt.events.done:
        rt.events.publish({"type": "steer_" + status, **item})


@app.get("/api/sessions/{session_id}/steer")
async def steering_status(session_id: str):
    rt = _session_or_error(session_id)
    return {"turn": rt.turn_id, "items": list(rt.steering.values())[-50:]}


@app.post("/api/sessions/{session_id}/steer")
async def steer(session_id: str, body: dict):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt = _session_or_error(session_id)
    key = body.get("id")
    text = body.get("text")
    if (not isinstance(key, str) or not 0 < len(key) <= 64
            or not isinstance(text, str) or not 0 < len(text.strip()) <= 32000):
        raise HTTPException(400, "补充指令无效")
    if key in rt.steering:
        return rt.steering[key]
    if not rt.turn_id or rt.turn_id != body.get("turn"):
        raise HTTPException(409, "本轮已结束，补充指令未发送")
    if sum(i["status"] == "pending" for i in rt.steering.values()) >= 10:
        raise HTTPException(429, "补充队列已满")
    item = rt.steering[key] = dict(id=key, text=text, turn=rt.turn_id, ts=int(time.time() * 1000))
    _steer_status(rt, item, "pending")
    settled = [k for k, v in rt.steering.items() if v["status"] not in ("pending", "undelivered")]
    for old in settled[:max(0, len(rt.steering) - 200)]:
        rt.steering.pop(old, None)
    return item


@app.delete("/api/sessions/{session_id}/steer/{key}")
async def cancel_steer(session_id: str, key: str):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt = _session_or_error(session_id)
    item = rt.steering.get(key)
    if not item or item["status"] != "pending":
        raise HTTPException(409, "指令已处理")
    _steer_status(rt, item, "cancelled")
    return item


async def _run_session_message(rt: SessionRuntime, text: str, references=()) -> None:
    """会话运行任务:事件进通道,浏览器断开不影响;结束自行收尾。

    批次语义(TUI 排队同款,app.py _drain_submitted_inputs):首条跑完后若
    rt.pending 有排队消息,FIFO 逐条继续,共用同一条事件通道(前端订阅
    不断线);出错或用户中止时放弃剩余队列。
    """
    assert STATE is not None
    from archcode.llm.scheduler import report
    channel = rt.events
    report.set(lambda reason, wait: channel.publish({"type":"retry","reason":reason,"wait":round(wait,1)}))
    async with rt.lock:
        assert rt.events is not None
        try:
            cur = text
            while True:
                # 会话级模型选择:每条消息开头对齐(空闲切换已在端点即时生效;
                # 运行中切换在这里落地——当前这条用原模型跑完,下一条换新)
                if rt.model_choice is not None:
                    pname, pmodel = rt.model_choice
                    if getattr(rt.agent._client, "model", "") != pmodel:
                        try:
                            rt.apply_model_choice()
                        except ValueError as e:
                            rt.model_choice = None
                            rt.events.publish({"type": "notice", "text": f"模型切换失败：{e}"})
                # 换脑通知:实际生成模型变了(会话级切换/重置)时,往对话注入
                # 一条持久化的 user 通知——LLM 知道上文换过脑,UI 渲染成
                # 分隔条;首条消息不发。
                if getattr(rt, "refresh_provider", False):
                    _refresh_model(rt)
                    rt.refresh_provider = False
                cur_model = getattr(rt.agent._client, "model", "") or ""
                if rt.last_used_model is not None and cur_model != rt.last_used_model:
                    rt.conversation.add_user(
                        f"<model-switch>模型已切换：{rt.last_used_model} → {cur_model}</model-switch>", source="internal"
                    )
                    rt.events.publish(
                        {
                            "type": "model_switched",
                            "from": rt.last_used_model,
                            "to": cur_model,
                        }
                    )
                rt.last_used_model = cur_model or rt.last_used_model
                if rt.observations:
                    for path in references:
                        rt.observations.file(path, "reference")
                from archcode.turns import Turn, current, record
                rt.turn_id = uuid.uuid4().hex
                offset = 0
                turn = None
                session = getattr(rt, "session", None)
                session_path = getattr(session, "path", None)
                manager = getattr(getattr(rt, "workspace", None), "session_manager", None)
                if session_path is not None and manager is not None and getattr(manager, "sessions_dir", None) is not None:
                    try:
                        if hasattr(session, "flush"):
                            session.flush()
                        offset = Path(session_path).stat().st_size
                        turn = Turn(rt, rt.turn_id)
                    except (OSError, ValueError, AttributeError):
                        turn = None
                        offset = 0
                binding = current.set(turn)
                if turn is not None:
                    record("start", model=cur_model, offset=offset)
                rt.events.publish({"type": "turn_started", "turn_id": rt.turn_id, "offset": offset})

                def drain(conv):
                    consumed = False
                    for item in rt.steering.values():
                        if item["status"] == "pending" and item["turn"] == rt.turn_id:
                            conv.add_user(item["text"])
                            _steer_status(rt, item, "consumed")
                            rt.events.publish({"type": "user_message", "text": item["text"],
                                               "ts": int(time.time()*1000), "queued_count": len(rt.pending)})
                            consumed = True
                    return consumed

                rt.agent._steering = drain
                rt.events.publish({
                    "type": "user_message", "text": cur, "ts": int(time.time() * 1000),
                    "queued_count": len(rt.pending),
                })
                turn_usage = {
                    "input": 0, "output": 0, "cache_read": 0, "cache_creation": 0, "rounds": 0,
                }
                turn_failed = False
                try:
                    async with aclosing(rt.agent.run(cur, rt.conversation)) as events:
                        async for event in events:
                            if isinstance(event, UsageEvent):
                                rt.record_usage(event)
                                turn_usage["input"] += int(event.input_tokens)
                                turn_usage["output"] += int(event.output_tokens)
                                turn_usage["cache_read"] += int(event.cache_read)
                                turn_usage["cache_creation"] += int(event.cache_creation)
                                turn_usage["rounds"] += 1
                            if rt.observations:
                                try:
                                    rt.observations.event(event)
                                except Exception:
                                    log.warning("Failed to record activity", exc_info=True)
                            payload = serialize_event(event, rt.events)
                            payload["turn_id"] = rt.turn_id
                            event_type = payload["type"]
                            if event_type in ("compact_started", "compact_finished"):
                                from archcode.operations import diagnostic
                                diagnostic("compression", event_type, str(payload.get("mode", "")))
                            elif event_type == "retry":
                                from archcode.operations import diagnostic
                                reason = str(payload.get("reason", ""))
                                state = ("cooldown" if "限流" in reason else
                                         "queue" if "等待模型请求" in reason else
                                         "retry" if "重试" in reason else "notice")
                                diagnostic("model", state, "", wait=payload.get("wait", 0))
                            elif event_type == "permission_resolved":
                                from archcode.operations import diagnostic
                                diagnostic("approval", "resolved", str(payload.get("tool_name", "")))
                            if event_type == "error":
                                turn_failed = True
                            if event_type == "text":
                                if not channel.text_parts:
                                    channel.text_anchor = _last_assistant(rt.conversation)
                                channel.text_parts.append(payload["text"])
                            if (
                                event_type in {"tool_use", "turn_complete", "loop_complete"}
                                or (event_type == "retry" and payload["reason"] == "max_tokens continuation")
                            ):
                                channel.text_parts.clear()
                                channel.text_anchor = None
                            if event_type == "tool_use":
                                channel.active_tool_ids.add(payload["tool_id"])
                            elif event_type == "tool_result":
                                channel.active_tool_ids.discard(payload["tool_id"])
                                channel.tool_results[payload["tool_id"]] = {
                                    "tool_use_id": payload["tool_id"],
                                    "content": payload["output"],
                                    "is_error": payload["is_error"],
                                }
                            elif event_type in {"turn_complete", "loop_complete"}:
                                channel.tool_results.clear()
                            if isinstance(event, ToolResultEvent) and event.tool_name == "TodoWrite":
                                payload["todos"] = rt.todo_snapshot()
                            rt.events.publish(payload)
                    if turn_usage["rounds"] > 0:
                        total = sum(
                            turn_usage[k]
                            for k in ("input", "output", "cache_read", "cache_creation")
                        )
                        rt.events.publish({"type": "turn_usage", **turn_usage, "total": total})
                except Exception as e:
                    turn_failed = True
                    rt.events.publish({"type": "error", "message": str(e)})
                    if rt.pending:
                        dropped = len(rt.pending)
                        rt.pending.clear()
                        rt.events.publish(
                            {"type": "notice", "text": f"本轮出错，队列剩余 {dropped} 条已放弃"}
                        )
                    break
                finally:
                    abort_event = getattr(rt.agent, "_abort_event", None)
                    aborted = bool(abort_event and abort_event.is_set())
                    status = "cancelled" if aborted else ("failed" if turn_failed else "finished")
                    if turn is not None:
                        record("end", status=status, aborted=aborted)
                    current.reset(binding)
                    rt.agent._steering = None
                    for item in rt.steering.values():
                        if item["status"] == "pending":
                            _steer_status(rt, item, "undelivered")
                    rt.events.publish({"type": "turn_completed", "turn_id": rt.turn_id, "status": status})
                    rt.turn_id = ""
                if turn_failed:
                    if rt.pending:
                        rt.events.publish({
                            "type": "notice", "text": f"本轮出错，队列剩余 {len(rt.pending)} 条已放弃",
                        })
                    break
                if rt.agent._abort_event.is_set():
                    # 用户按停止 = 整批停:清空剩余队列并告知
                    if rt.pending:
                        dropped = len(rt.pending)
                        rt.pending.clear()
                        rt.events.publish(
                            {"type": "notice", "text": f"已中止，队列剩余 {dropped} 条已放弃"}
                        )
                    break
                if rt.pending:
                    cur = rt.pending.popleft()
                    references = rt.pending_refs.popleft()
                    continue
                break
        except Exception as exc:
            log.exception("session run failed: %s", rt.session_id)
            rt.events.publish({"type": "error", "message": str(exc)})
        finally:
            rt.pending.clear()
            rt.pending_refs.clear()
            if rt.observations:
                try:
                    rt.observations.finish()
                except Exception:
                    log.warning("Failed to finalize session activity", exc_info=True)
            STATE.clear_permissions(rt.events)
            rt.events.base_history = []
            rt.events.finish()
            rt.run_task = None


@app.post("/api/chat")
async def api_chat(body: dict):
    """启动一次对话运行(立即返回);运行中再发=入队(FIFO,批尾逐条执行)。"""
    assert STATE is not None
    reg = _registry()
    if reg.writes_frozen:
        raise HTTPException(409, "数据目录正在迁移或即将重启")
    sid = str((body or {}).get("session_id", "")).strip()
    text = str((body or {}).get("text", "")).strip()
    if not text:
        raise HTTPException(400, "text is required")
    rt = reg.session(sid)
    if rt is None:
        raise HTTPException(404, f"会话未打开: {sid}")
    message_id = str(body.get("client_message_id") or "").strip()
    if len(message_id) > 128:
        raise HTTPException(400, "client_message_id is too long")
    if message_id and message_id in rt.accepted_messages:
        return {**rt.accepted_messages[message_id], "duplicate": True, "session_id": rt.session_id}
    if getattr(rt.agent._client, "_client", True) is None:
        raise HTTPException(422,"未配置 API Key，请在设置 → 模型中编辑当前供应商并保存")
    clips = body.get("clips", [])
    if not isinstance(clips, list) or len(clips) > 10:
        raise HTTPException(400, "最多引用 10 段代码")
    length = 0
    for clip in clips:
        if not isinstance(clip, dict):
            raise HTTPException(400, "引用无效")
        path, content = clip.get("path"), clip.get("content")
        start, end = clip.get("startLine"), clip.get("endLine")
        source = clip.get("source")
        if (not isinstance(path, str) or len(path) > 1024 or any(c in path for c in "\r\n:")
                or path.startswith(("/", "\\")) or ".." in path.replace("\\", "/").split("/")
                or not isinstance(content, str) or not content or "\x00" in content
                or not isinstance(start, int) or isinstance(start, bool)
                or not isinstance(end, int) or isinstance(end, bool) or not 1 <= start <= end
                or end - start > 10000
                or source not in ("file", "diff", "assistant")
                or clip.get("side") not in ("old", "new", "")
                or (source in ("file", "diff") and not path)
                or (source == "assistant" and (path or clip.get("side")))):
            raise HTTPException(400, "引用无效")
        length += len(content)
        if length > 32000:
            raise HTTPException(400, "引用总长度超过 32000 字符")
        import hashlib
        version = hashlib.sha256(content.encode()).hexdigest()[:12]
        label = path or "助手代码"
        side = {"old": "旧版", "new": "新版", "": ""}[clip["side"]]
        text += f"\n\n引用 {label}:{start}-{end} {side} · {version}\n```\n{content}\n```"
    refs = body.get("references", [])
    if not isinstance(refs, list) or len(refs) > 256:
        raise HTTPException(400, "引用文件列表无效或超过 256 项")
    references = []
    for path in refs:
        if not isinstance(path, str) or not path or path not in text or not relative_file(rt.workspace.work_dir, path):
            raise HTTPException(400, "引用文件必须位于当前工作区并出现在消息中")
        if path not in references:
            references.append(path)
    running = rt.running
    if running and len(rt.pending) >= 10:
        raise HTTPException(429, "队列已满(10 条),等当前任务完成后再发")
    if not running and reg.running_count() >= reg.max_concurrent_runs:
        raise HTTPException(429, f"并发运行已达上限({reg.max_concurrent_runs})")

    was_draft = rt.session is None
    _materialize_session(rt)
    if rt.events is None or rt.events.done:
        rt.events = EventChannel()
    position = len(rt.pending) + 1 if running else 0
    result = {
        "ok": True, "session_id": rt.session_id, "run_id": rt.events.run_id,
        "queued": running, "position": position,
    }
    if message_id:
        record = getattr(rt.session, "record_acceptance", None)
        if record is not None:
            record(message_id, result)
        rt.accepted_messages[message_id] = result

    if running:
        rt.pending.append(text)
        rt.pending_refs.append(references)
        rt.events.publish({"type": "queued", "position": position, "text": text[:80]})
    else:
        rt.events.base_history = api_history(rt.session_id)
        if was_draft:
            rt.events.publish({"type": "session_renamed", "session_id": rt.session_id})
        rt.agent._abort_event.clear()
        rt.run_task = asyncio.create_task(
            _run_session_message(rt, text, references), name=f"run-{rt.session_id}"
        )
    return result


def _default_model_pair() -> tuple[str, str]:
    """全局默认(供应商名, 模型名)。"""
    assert STATE is not None
    name = _registry().default_provider_name or ""
    provider = next((p for p in STATE.providers if p.name == name), None)
    return (name, provider.model if provider else "")


def _provider_or_404(rt: SessionRuntime, provider_name: str) -> None:
    provider = next(
        (p for p in rt.workspace.providers if p.name == provider_name), None
    )
    if provider is None and STATE is not None:
        provider = next((p for p in STATE.providers if p.name == provider_name), None)
    if provider is None:
        raise HTTPException(404, f"provider not found: {provider_name}")


def _persist_session_model(rt: SessionRuntime, provider_name: str, model: str) -> None:
    """把模型选择写进 .meta(内存对象同步,防 _touch_meta 写回旧值)。"""
    if rt.session is None:
        return
    rt.session.meta.choice_provider = provider_name
    rt.session.meta.choice_model = model
    rt.workspace.session_manager.set_model_choice(rt.session_id, provider_name, model)


@app.get("/api/sessions/{session_id}/model")
def api_session_model_get(session_id: str):
    """当前会话生效模型:会话级选择优先,否则跟随全局默认。"""
    rt = _session_or_error(session_id)
    default_pair = _default_model_pair()
    if rt.model_choice is not None:
        name, model = rt.model_choice
        return {
            "provider": name,
            "model": model,
            "override": (name, model) != default_pair,
        }
    return {
        "provider": default_pair[0],
        "model": getattr(rt.agent._client, "model", "") or default_pair[1],
        "override": False,
    }


@app.post("/api/sessions/{session_id}/model")
def api_session_model_set(session_id: str, body: dict):
    """切换本会话模型(不影响其他会话;provider 为空=重置回全局默认)。

    空闲会话立即重建 client;运行中的会话当前这条消息用原模型跑完,
    批次下一条消息开头生效。选择持久化到 .meta(重启/恢复后保留)。
    """
    assert STATE is not None
    rt = _session_or_error(session_id)
    provider_name = str((body or {}).get("provider", "")).strip()
    model = str((body or {}).get("model", "")).strip()
    if provider_name and not model:
        raise HTTPException(400, "model is required with provider")
    if provider_name:
        _provider_or_404(rt, provider_name)
        rt.model_choice = (provider_name, model)
        if not rt.running:
            rt.apply_model_choice()
    else:
        # 重置:空闲=立即换默认 client 并清除选择(后续全局切换继续生效);
        # 运行中=批次下一条对齐到当前默认(选择钉住,罕见边)
        dpair = _default_model_pair()
        if not rt.running:
            rt.model_choice = dpair
            rt.apply_model_choice()
            rt.model_choice = None
        else:
            rt.model_choice = dpair
        provider_name, model = dpair
    _persist_session_model(rt, provider_name if provider_name else "", model)
    return {
        "ok": True,
        "provider": provider_name,
        "model": model,
        "applied": not rt.running,
        "override": bool(provider_name) and (provider_name, model) != _default_model_pair(),
    }


@app.get("/api/events/{session_id}")
async def api_events(session_id: str, request: Request, after: int = -1, run_id: str | None = None):
    """订阅会话事件流(SSE):重放 after 之后的事件,实时跟随到运行结束。

    断线续传靠 Last-Event-ID 头(EventSource 自动带),查询参数 after 仅调试用。
    流末尾发 done 哨兵——浏览器 EventSource 对正常结束的流会自动重连
    (onerror 且 readyState=CONNECTING),没有 done 客户端就永远等不到结束。
    """
    rt = _registry().session(session_id)
    if rt is None or (run_id and (rt.events is None or rt.events.run_id != run_id)):

        async def _idle():
            yield _sse({"type": "stale" if run_id else "idle"})
            yield _sse({"type": "done"})

        return StreamingResponse(
            _idle(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )
    if rt.events is None:
        # 先于首条消息订阅:挂上空通道等运行开张(否则拿到即时 idle,订阅形同虚设)
        rt.events = EventChannel()
    channel = rt.events
    lei = request.headers.get("last-event-id", "")
    if lei.isdigit():
        after = int(lei)
    after = max(-1, after)

    async def _stream():
        async for ev in channel.stream(after):
            if ev["type"] == "permission_request" and ev["request_id"] not in channel.permissions:
                continue
            yield _sse(ev)
        yield _sse({"type": "done", "run_id": channel.run_id})

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/abort")
async def api_abort(body: dict):
    """中断指定会话的运行(协作式:设中断事件,运行任务自行收尾)。"""
    assert STATE is not None
    sid = str((body or {}).get("session_id", "")).strip()
    rt = _registry().session(sid)
    if rt is None:
        raise HTTPException(404, f"会话未打开: {sid}")
    if body.get("run_id") and (not rt.events or rt.events.run_id != body["run_id"]):
        raise HTTPException(409, "运行批次已变化")
    log.info("abort requested (web): session=%s", sid)
    rt.agent._abort_event.set()
    return {"ok": True}


def _last_assistant(conversation):
    return next((m for m in reversed(conversation.history) if m.role == "assistant"), None)


@app.get("/api/sessions/{session_id}/view")
async def api_session_view(session_id: str):
    """在同一事件循环切片内读取基线；正在运行时由 SSE 补齐整个批次。"""
    rt = _session_or_error(session_id)
    channel = rt.events if rt.running else None
    replay = channel is not None and channel.can_replay(-1)
    history = channel.base_history if replay else api_history(session_id)
    if channel and not replay:
        if channel.tool_results:
            history.append({
                "role": "user", "tool_results": list(channel.tool_results.values()),
            })
        if channel.text_parts and channel.text_anchor is _last_assistant(rt.conversation):
            history.append({
                "role": "assistant", "content": "".join(channel.text_parts), "running": True,
            })
    return {
        "session_id": rt.session_id,
        "running": rt.running,
        "run_id": channel.run_id if channel else None,
        "history": history,
        "after": channel.last_seq if channel and not replay else -1,
        "active_tool_ids": list(channel.active_tool_ids) if channel and not replay else [],
        "permissions": list(channel.permissions.values()) if channel else [],
        "queued_count": len(rt.pending),
        "parent_session": (getattr(getattr(rt.session, "meta", None), "parent_session", "") or ""),
    }


@app.get("/api/history")
def api_history(session_id: str):
    """该会话的全量历史(刷新恢复用);内部注入的提醒消息不进 UI。"""
    rt = _session_or_error(session_id)
    internal_prefixes = (
        "<system-reminder>",
        "<会话恢复材料>",
        "[恢复提示]",
        "<memory-context>",  # 长期记忆索引(非持久化注入段)
        "<active-skills>",  # 激活 Skill 钉住段(同上)
    )
    # 与上述 user 提醒配套的 assistant 边界说明也是内部注入的静态文本,
    # 只应进入模型上下文,不应渲染成"已完成"的助手回复(2026-10-19 显示修正)。
    internal_assistant = {
        RECOVERY_BOUNDARY_MESSAGE.strip(),
        TIME_GAP_BOUNDARY_MESSAGE.strip(),
    }
    out = []
    for m in rt.conversation.history:
        if m.role == "user" and m.content.startswith(internal_prefixes):
            if m.content.startswith("<会话恢复材料>"):
                out.append({
                    "role": "notice",
                    "content": "之前的工具执行结果未知。请核对文件和命令的实际状态，再决定是否重试。",
                })
            continue
        if m.role == "assistant" and m.content.strip() in internal_assistant:
            continue
        entry: dict = {"role": m.role, "content": m.content, "created_at": m.created_at}
        if m.tool_uses:
            entry["tool_uses"] = [asdict(u) for u in m.tool_uses]
        if m.tool_results:
            entry["tool_results"] = [asdict(r) for r in m.tool_results]
        out.append(entry)
    return out


@app.get("/api/context")
def api_context(session_id: str):
    """上下文占用(§13-A4):percent = 当前 token / 窗口(provider 可配,缺省 128k)。

    breakdown 为启发式分段估算,供 composer 旁的占用卡做分类着色:
    系统提示词 / 内建工具 schema / MCP(延迟)工具 schema / 激活 Skill 钉住段 /
    记忆索引段 / 消息(= 总量减去其余,保证闭合)。数字是估算值。
    """
    rt = _session_or_error(session_id)
    total = rt.conversation.current_tokens()
    provider = rt.workspace.resolve_provider()
    if rt.model_choice:
        provider = next((p for p in rt.workspace.providers if p.name == rt.model_choice[0]), provider)
    window = (
        getattr(getattr(rt.agent, "_client", None), "context_window", 0)
        or getattr(provider, "context_window", 0)
        or 131072
    )
    auto_threshold = getattr(rt.agent, "auto_compact_threshold", None)
    percent = min(1.0, total / window) if window > 0 else 0.0

    def _est(text: str | None) -> int:
        return int(len(text or "") / 3.5)

    system = _est(getattr(rt.agent, "_system_prompt", ""))
    tools_builtin = tools_mcp = 0
    tool_registry = getattr(rt.agent, "_tool_registry", None)
    if tool_registry is not None:
        for tool in getattr(tool_registry, "_tools", {}).values():
            try:
                est = _est(json.dumps(tool.get_schema(), ensure_ascii=False))
            except Exception:
                continue
            if getattr(tool, "should_defer", False):
                tools_mcp += est
            else:
                tools_builtin += est
    conversation = rt.conversation
    skills_msg = getattr(conversation, "_active_skills_message", None)
    memory_msg = getattr(conversation, "_memory_context_message", None)
    skills = _est(skills_msg.content if skills_msg is not None else None)
    memory = _est(memory_msg.content if memory_msg is not None else None)
    fixed = system + tools_builtin + tools_mcp + skills + memory
    if getattr(conversation, "baseline_tokens", 0) > 0 and fixed > 0:
        # 真值锚定(供应商回了 usage):分段启发式的字符密度与真实分词有偏差,
        # 直接做残差会把"消息"段永久钳到 0。按真值总量等比校准各固定段,
        # 消息段由真值减校准后固定段推出,保持六段闭合。
        pins = ("<memory-context>", "<active-skills>", "<system-reminder>")
        bare_msgs = estimate_tokens(
            [m for m in conversation.history if not m.content.startswith(pins)]
        )
        denom = fixed + bare_msgs
        if denom > 0:
            k = total / denom
            system = int(system * k)
            tools_builtin = int(tools_builtin * k)
            tools_mcp = int(tools_mcp * k)
            skills = int(skills * k)
            memory = int(memory * k)
            fixed = system + tools_builtin + tools_mcp + skills + memory
    messages = max(total - fixed, 0)
    return {
        "total_tokens": total,
        "percent": percent,
        "window": window,
        "auto_compact_at": auto_threshold(window) if auto_threshold else None,
        "estimated": True,
        "breakdown": {
            "messages": messages,
            "system": system,
            "tools_builtin": tools_builtin,
            "tools_mcp": tools_mcp,
            "skills": skills,
            "memory": memory,
        },
    }


@app.get("/api/diagnostics/events")
def operation_events(session_id: str):
    from archcode.operations import recent
    _session_or_error(session_id)
    return [row for row in list(recent) if row["session"] == session_id]


def _workspace_busy(ws) -> bool:
    return any(s.workspace is ws and s.busy for s in _registry().sessions.values())


def _dir_usage(path: Path) -> dict:
    if not path.exists() and not path.is_symlink():
        return {"bytes": 0, "files": 0}
    if path.is_file():
        try:
            if path.is_symlink():
                return {"bytes": 0, "files": 0}
            return {"bytes": path.stat().st_size, "files": 1}
        except OSError:
            return {"bytes": 0, "files": 0}
    size = files = 0
    try:
        for item in path.rglob("*"):
            try:
                if item.is_file() and not item.is_symlink():
                    size += item.stat().st_size
                    files += 1
            except OSError:
                continue
    except OSError:
        pass
    return {"bytes": size, "files": files}


def _storage_sizes(ws) -> dict:
    from archcode.paths import application_data_dir
    root = ws.session_manager.sessions_dir.parent
    mapping = {
        "sessions": root / "sessions",
        "checkpoints": root / "checkpoints",
        "search_index": root / "search.sqlite3",
        "usage": root / "usage.sqlite3",
        "tool_results": root / "session" / "tool-results",
        "diagnostics": root / "diagnostics.jsonl",
        "memory": root / "memory",
        "plans": root / "plans",
        "teams": root / "teams",
        "worktrees": root / "worktrees",
        "debug_log": root / "debug.log",
        "appearance": application_data_dir() / "appearance" / "wallpapers",
    }
    return {key: _dir_usage(path) for key, path in mapping.items()}


@app.get("/api/operations")
def operations(workspace: str, since: float = 0, until: float = 1e12, scope: str = "project"):
    from archcode.operations import DEFAULTS, stats, settings
    ws = _registered_workspace(workspace)
    root = ws.session_manager.sessions_dir.parent
    if scope not in ("project", "user"):
        raise HTTPException(400, "范围无效")
    scope_root = _scope_path(scope, ws.work_dir).parent
    merged = {**DEFAULTS, **settings(scope_root)}
    return {"usage": stats(root, since, until), "sizes": _storage_sizes(ws),
            "settings": merged, "scope": scope,
            "providers": [{"name": p.name, "model": p.model, "protocol": p.protocol} for p in ws.providers]}


@app.put("/api/operations")
async def save_operations(workspace: str, body: dict, scope: str = "project"):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    import math
    from archcode.operations import DEFAULTS, settings
    ws = _registered_workspace(workspace)
    if scope not in ("project", "user"):
        raise HTTPException(400, "范围无效")
    root = _scope_path(scope, ws.work_dir).parent
    current = {**DEFAULTS, **settings(root)}
    names = {p.name for p in ws.providers}
    roles = body.get("roles", current.get("roles", {}))
    prices = body.get("prices", current.get("prices", {}))
    presets = body.get("presets", current.get("presets", {}))
    if not isinstance(roles, dict) or not isinstance(prices, dict) or not isinstance(presets, dict):
        raise HTTPException(400, "格式无效")
    if len(roles) > 64 or len(prices) > 200 or len(presets) > 20:
        raise HTTPException(400, "配置项过多")
    for role, alias in roles.items():
        if not isinstance(role, str) or not 0 < len(role) <= 80 or not isinstance(alias, str)                 or (alias and alias not in names):
            raise HTTPException(400, "模型配置无效")
    for name, preset in presets.items():
        if (not isinstance(name, str) or not 0 < len(name) <= 60 or not isinstance(preset, dict)
                or len(preset) > 64 or not all(
                    isinstance(k, str) and isinstance(v, str) and (not v or v in names)
                    for k, v in preset.items())):
            raise HTTPException(400, "预设无效")
    for price in prices.values():
        if (not isinstance(price, list) or len(price) != 5 or price[0] not in ("CNY", "USD")
                or not all(isinstance(x, (int, float)) and not isinstance(x, bool)
                           and math.isfinite(x) and x >= 0 for x in price[1:])):
            raise HTTPException(400, "请填写四个非负单价")
    data = dict(roles=roles, prices=prices, presets=presets,
                checkpoint_days=body.get("checkpoint_days", current.get("checkpoint_days", 30)),
                checkpoint_gib=body.get("checkpoint_gib", current.get("checkpoint_gib", 1.0)),
                usage_days=body.get("usage_days", current.get("usage_days", 365)),
                diagnostics=body.get("diagnostics", current.get("diagnostics", False)))
    if (not isinstance(data["checkpoint_days"], int) or isinstance(data["checkpoint_days"], bool)
            or not 1 <= data["checkpoint_days"] <= 3650
            or not isinstance(data["checkpoint_gib"], (int, float)) or isinstance(data["checkpoint_gib"], bool)
            or not 0.05 <= data["checkpoint_gib"] <= 1024
            or not isinstance(data["usage_days"], int) or isinstance(data["usage_days"], bool)
            or not 1 <= data["usage_days"] <= 3650
            or not isinstance(data["diagnostics"], bool)):
        raise HTTPException(400, "保留策略无效")
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    tmp.replace(root / "operations.json")
    return {"ok": True}


@app.delete("/api/operations/usage")
async def clean_usage(workspace: str, before: float):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    from archcode.operations import cleanup_usage
    root = _registered_workspace(workspace).session_manager.sessions_dir.parent
    return {"ok": True, "removed": cleanup_usage(root, before)}


@app.post("/api/operations/checkpoints/clean")
async def clean_checkpoints(workspace: str, body: dict | None = None):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    ws = _registered_workspace(workspace)
    if _workspace_busy(ws):
        raise HTTPException(409, "请等待关联任务结束")
    from archcode.turns import prune
    root = ws.session_manager.sessions_dir.parent
    clear = bool((body or {}).get("clear"))
    return {"ok": True, **prune(root, clear=clear)}


@app.delete("/api/operations/tool-results")
async def clean_tool_results(workspace: str):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    ws = _registered_workspace(workspace)
    if _workspace_busy(ws):
        raise HTTPException(409, "请等待关联任务结束")
    root = ws.session_manager.sessions_dir.parent / "session" / "tool-results"
    removed = freed = failed = 0
    if root.is_dir():
        for item in sorted(root.rglob("*"), reverse=True):
            try:
                if item.is_symlink():
                    continue
                if item.is_file():
                    size = item.stat().st_size
                    item.unlink()
                    removed += 1
                    freed += size
                elif item.is_dir():
                    try:
                        item.rmdir()
                    except OSError:
                        pass
            except OSError:
                failed += 1
    return {"ok": failed == 0, "removed": removed, "freed": freed, "failed": failed}


@app.delete("/api/operations/diagnostics")
async def clean_diagnostics(workspace: str):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    from archcode.operations import clear_diagnostics
    ws = _registered_workspace(workspace)
    ok = clear_diagnostics(ws.session_manager.sessions_dir.parent)
    return {"ok": ok}


@app.get("/api/usage")
def api_usage(session_id: str):
    """会话累计 LLM 用量(.meta 索引持久化,resume 后可恢复)。"""
    rt = _session_or_error(session_id)
    u = rt.usage
    billed_input = u["input"] + u["cache_read"] + u["cache_creation"]
    return {
        "input_tokens": u["input"],
        "output_tokens": u["output"],
        "cache_read": u["cache_read"],
        "cache_creation": u["cache_creation"],
        "llm_rounds": u["rounds"],
        "total_tokens": billed_input + u["output"],
        "cache_hit": (u["cache_read"] / billed_input) if billed_input > 0 else None,
    }


@app.get("/api/todo")
def api_todo(session_id: str):
    """当前会话任务清单(TodoWrite store 快照)。"""
    rt = _session_or_error(session_id)
    return {"todos": rt.todo_snapshot()}


@app.get("/api/session/activity")
async def session_activity(session_id: str):
    store = _session_or_error(session_id).activity
    if store:
        return store.snapshot()
    return {**api_tasks(session_id), "files": [], "compressions": []}


@app.get("/api/tasks/{task_id}")
async def task_detail(task_id: str, session_id: str):
    store = _session_or_error(session_id).activity
    task = store.detail(task_id) if store else None
    if task is None:
        raise HTTPException(404, "任务不存在或已清理")
    return task


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, session_id: str):
    await task_detail(task_id, session_id)
    if not _session_or_error(session_id).activity.cancel(task_id):
        raise HTTPException(409, "任务已结束或不支持单独停止")
    return {"ok": True}


@app.get("/api/tasks")
async def list_session_tasks(session_id: str):
    return api_tasks(session_id)


@app.delete("/api/sessions/{session_id}/tasks")
async def clear_session_tasks(session_id: str):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt = _session_or_error(session_id)
    removed = rt.activity.clear_tasks() if rt.activity else 0
    return {"ok": True, "removed": removed}


def api_tasks(session_id: str):
    """后台任务清单(TaskManager 只读快照):状态/耗时/token/实时活动/结果预览。

    activity/tool_calls 来自 ProgressRecorder 的实时更新(队员与后台子 agent
    挂了 recorder;未挂的任务两字段为空/0)。
    """
    rt = _session_or_error(session_id)
    if rt.activity:
        return {"tasks": rt.activity.tasks()}
    manager = getattr(rt.agent, "_task_manager", None)
    if manager is None:
        return {"tasks": []}
    tasks = []
    for bg in manager.list_tasks():
        end = bg.end_time if bg.end_time is not None else time.monotonic()
        tasks.append(
            {
                "id": bg.id,
                "name": bg.name,
                "status": bg.status,
                "elapsed": max(end - bg.start_time, 0.0),
                "input_tokens": bg.progress.input_tokens,
                "output_tokens": bg.progress.output_tokens,
                "tool_calls": bg.progress.tool_call_count,
                "activity": bg.progress.last_activity,
                "result_preview": (bg.result or "")[:200],
                "phase": getattr(bg, "phase", ""),
                "retries": getattr(bg, "retries", 0),
                "waited": round(getattr(bg, "waited", 0), 2),
                "worktree": getattr(bg, "worktree", ""),
            }
        )
    return {"tasks": tasks}


# ── 端点:以下是模型/权限/技能/子Agent/设置/文件 ──


@app.post("/api/provider-test")
async def test_connection(body: dict):
    from archcode.config import _parse_provider, ConfigError
    from archcode.conversation.manager import ConversationManager
    from archcode.llm.client import LLMError
    try:
        p = _parse_provider({**body, "request_policy":{"retry_enabled":False}})
        p.max_output_tokens = 32
        conversation = ConversationManager()
        conversation.add_user("Reply OK")
        async with asyncio.timeout(30):
            async for _ in create_client(p).stream(conversation):
                pass
        return {"ok": True}
    except LLMError as exc:
        raise HTTPException(400, str(exc)[:150]) from None
    except TimeoutError:
        raise HTTPException(504, "连接超时") from None
    except (ConfigError, TypeError, ValueError):
        raise HTTPException(400, "请检查模型参数") from None


@app.get("/api/model")
def api_model():
    assert STATE is not None
    name = STATE.registry.default_provider_name
    provider = next((p for p in STATE.providers if p.name == name), None)
    if provider is None and STATE.providers:
        provider = STATE.providers[0]
        STATE.registry.default_provider_name = provider.name
    return {
        "configured": bool(provider and provider.resolve_api_key() and not provider.resolve_api_key().startswith("$"+"{")),
        "current": provider.model if provider else "",
        "providers": [
            {"name": p.name, "model": p.model, "protocol": p.protocol}
            for p in STATE.providers
        ],
    }


@app.post("/api/model")
def api_model_switch(body: dict):
    """切换全局默认供应商:新会话用它;空闲的已开会话立即重建 client。

    运行中的保持;有会话级模型选择(model_choice)的会话不动——那是它的选择。
    """
    assert STATE is not None
    name = str((body or {}).get("name", ""))
    provider = next((p for p in STATE.providers if p.name == name), None)
    if provider is None:
        raise HTTPException(404, f"provider not found: {name}")
    _registry().default_provider_name = name
    for rt in _registry().sessions.values():
        if rt.running or rt.model_choice is not None:
            continue
        rt.agent._client = create_client(provider)
    return {"ok": True, "model": provider.model}


@app.post("/api/permission/{request_id}")
async def api_permission(request_id: str, body: dict):
    assert STATE is not None
    allowed = bool((body or {}).get("allowed", False))
    answer = (body or {}).get("answer")
    value = answer if answer is not None else allowed
    STATE.resolve_permission(request_id, value)
    return {"ok": True}


@app.get("/api/permission-mode")
def api_permission_mode_get(session_id: str):
    rt = _session_or_error(session_id)
    checker = getattr(rt.agent, "_permission_checker", None)
    return {
        "mode": checker.mode.value if checker else "default",
        "plan_mode": bool(getattr(rt.agent, "_plan_mode", False)),
    }


@app.post("/api/permission-mode")
def api_permission_mode(body: dict):
    assert STATE is not None
    from archcode.permissions import PermissionMode

    sid = str((body or {}).get("session_id", "")).strip()
    mode = str((body or {}).get("mode", "")).strip()
    if mode not in ("default", "accept", "bypass"):
        raise HTTPException(400, f"unknown mode: {mode}")
    rt = _registry().session(sid)
    if rt is None:
        raise HTTPException(404, f"会话未打开: {sid}")
    checker = getattr(rt.agent, "_permission_checker", None)
    if checker is not None:
        checker.mode = PermissionMode(mode)
    # 权限模式持久化(.meta):重启/恢复后各会话仍记得自己的选择
    if rt.session is not None:
        rt.session.meta.permission_mode = mode
        rt.workspace.session_manager.set_permission_mode(rt.session_id, mode)
    return {"ok": True, "mode": mode}


# ── 端点:Skills / 子 Agent(按工作区)─────────────────────────────────


@app.get("/api/skills")
def api_skills(workspace: str | None = None):
    from archcode.skills import SkillLoader

    ws = _workspace_or_error(workspace)
    loader = SkillLoader(work_dir=ws.work_dir)
    return [
        {
            "name": m.name,
            "description": m.description,
            "source": m.source,
            "path": str(m.path),
            "is_directory": m.is_directory,
        }
        for m in loader.scan().values()
    ]


@app.get("/api/agents")
def api_agents(workspace: str | None = None):
    from archcode.agents.loader import AgentLoader

    ws = _workspace_or_error(workspace)
    loader = AgentLoader(work_dir=ws.work_dir)
    loader.load_all()
    return [
        {
            "agent_type": d.agent_type,
            "when_to_use": d.when_to_use,
            "source": d.source,
            "path": str(d.file_path) if d.file_path else "",
            "model": d.model,
            "max_turns": d.max_turns,
            "permission_mode": d.permission_mode,
            "background": d.background,
            "tools": d.tools,
            "disallowed_tools": d.disallowed_tools,
            "system_prompt": d.system_prompt,
        }
        for d in loader.manifests().values()
    ]


_AGENT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,63}$")


def _agents_dir_for(workspace: str, scope: str) -> Path:
    from archcode.paths import application_agents_dir, project_agents_dir

    if scope == "project":
        return project_agents_dir(_workspace_or_error(workspace).work_dir)
    if scope == "user":
        return application_agents_dir()
    raise HTTPException(400, f"unknown scope: {scope}")


def _yaml_str(v: str) -> str:
    return json.dumps(v, ensure_ascii=False)


@app.post("/api/agents/{scope}")
async def api_agents_save(scope: str, body: dict, workspace: str | None = None):
    """新建/覆盖一个子 agent 定义(渲染 frontmatter Markdown 写入作用域目录)。"""
    ws = _workspace_or_error(workspace)
    body = body or {}
    name = str(body.get("agent_type", "")).strip()
    if not _AGENT_NAME_RE.match(name):
        raise HTTPException(400, "名称必须以字母开头,仅含字母/数字/_/-")
    description = str(body.get("when_to_use", "")).strip()
    system_prompt = str(body.get("system_prompt", "")).strip()
    if not description:
        raise HTTPException(400, "描述(选用依据)必填")
    if not system_prompt:
        raise HTTPException(400, "系统提示词必填")
    tools = [str(t).strip() for t in (body.get("tools") or []) if str(t).strip()]
    disallowed = [
        str(t).strip() for t in (body.get("disallowed_tools") or []) if str(t).strip()
    ]
    model = str(body.get("model", "")).strip()
    try:
        max_turns = int(body.get("max_turns", 50))
    except (TypeError, ValueError):
        raise HTTPException(400, "轮次预算必须是正整数")
    if not 1 <= max_turns <= 500:
        raise HTTPException(400, "轮次预算取值 1~500")
    permission_mode = str(body.get("permission_mode", "default"))
    if permission_mode not in ("default", "acceptEdits", "dontAsk"):
        raise HTTPException(400, "权限模式非法")
    background = bool(body.get("background", False))

    lines = ["---", f"name: {_yaml_str(name)}", f"description: {_yaml_str(description)}"]
    if tools:
        lines.append("tools: [" + ", ".join(_yaml_str(t) for t in tools) + "]")
    if disallowed:
        lines.append(
            "disallowedTools: [" + ", ".join(_yaml_str(t) for t in disallowed) + "]"
        )
    if model and model != "inherit":
        lines.append(f"model: {_yaml_str(model)}")
    if max_turns != 50:
        lines.append(f"maxTurns: {max_turns}")
    if permission_mode != "default":
        lines.append(f"permissionMode: {permission_mode}")
    if background:
        lines.append("background: true")
    lines.append("---")
    md = "\n".join(lines) + "\n\n" + system_prompt + "\n"

    target_dir = _agents_dir_for(workspace, scope)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{name}.md"
    path.write_text(md, encoding="utf-8")
    log.info("agent definition saved: %s", path)
    return {"ok": True, "path": str(path), "restart_required": True}


@app.delete("/api/agents/{scope}/{agent_type}")
async def api_agents_delete(scope: str, agent_type: str, workspace: str | None = None):
    from archcode.agents.loader import AgentLoader

    ws = _workspace_or_error(workspace)
    loader = AgentLoader(work_dir=ws.work_dir)
    loader.load_all()
    defn = loader.get(agent_type)
    if defn is None:
        raise HTTPException(404, f"agent not found: {agent_type}")
    scope_dir = _agents_dir_for(workspace, scope).resolve()
    if defn.file_path is None or not defn.file_path.resolve().is_relative_to(scope_dir):
        raise HTTPException(400, "只能删除当前作用域目录内的定义(内置定义不可删)")
    defn.file_path.unlink()
    log.info("agent definition deleted: %s", defn.file_path)
    return {"ok": True, "restart_required": True}


# ── 端点:设置(config.yaml 读写,按工作区)────────────────────────────


from ruamel.yaml import YAML  # noqa: E402

_yaml = YAML()
_yaml.preserve_quotes = True


def _scope_path(scope: str, work_dir: Path) -> Path:
    from archcode.paths import application_data_dir, project_data_dir

    if scope == "user":
        return application_data_dir() / "config.yaml"
    if scope == "project":
        return project_data_dir(work_dir) / "config.yaml"
    if scope == "local":
        return project_data_dir(work_dir) / "config.local.yaml"
    raise HTTPException(400, f"unknown scope: {scope}")


def _settings_workspace(workspace: str | None) -> Path:
    return _workspace_or_error(workspace).work_dir


@app.get("/api/settings/{scope}")
def api_settings_get(scope: str, workspace: str | None = None):
    path = _scope_path(scope, Path.cwd() if scope == "user" else _settings_workspace(workspace))
    if not path.exists():
        return {"path": str(path), "data": {}, "exists": False}
    data = _yaml.load(path.read_text(encoding="utf-8"))
    return {"path": str(path), "data": data if data is not None else {}, "exists": True}


@app.put("/api/settings/{scope}")
def api_settings_put(scope: str, body: dict, workspace: str | None = None):
    path = _scope_path(scope, Path.cwd() if scope == "user" else _settings_workspace(workspace))
    key = (body or {}).get("key")
    items = (body or {}).get("items")
    if key not in ("providers", "mcp_servers", "hooks") or not isinstance(items, list):
        raise HTTPException(400, "body must be {key, items}")
    if key == "hooks":
        from archcode.hooks.engine import HookEngine

        try:
            _, diagnostics = HookEngine.from_config(items, work_dir=path.parent.parent)
        except (ValueError, TypeError, AttributeError, re.error) as exc:
            raise HTTPException(400, "钩子配置格式错误") from exc
        if diagnostics:
            raise HTTPException(400, diagnostics[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_suffix(".yaml.bak")
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        data = _yaml.load(path.read_text(encoding="utf-8")) or {}
    else:
        data = {}
    if key == "providers":
        if scope == "user" and not items:
            raise HTTPException(400,"请至少保留一个用户模型")
        from archcode.config import _parse_provider, ConfigError
        from archcode.llm.scheduler import policy
        try:
            for item in items:
                policy(_parse_provider(item).request_policy)
        except (ValueError, TypeError, AttributeError, ConfigError):
            raise HTTPException(400,"模型配置或并发参数无效")
    data[key] = items
    import io

    buf = io.StringIO()
    _yaml.dump(data, buf)
    path.write_text(buf.getvalue(), encoding="utf-8")
    if key == "providers":
        from archcode.config import load_config
        from archcode.paths import application_data_dir
        if path == application_data_dir() / "config.yaml":
            STATE.providers = load_config(path).providers
        for ws in _registry().workspaces.values():
            ws.providers = ws.config.providers = load_config(project_dir=ws.work_dir).providers
            ws.protocol = ws.providers[0].protocol
        for rt in _registry().sessions.values():
            if not rt.running:
                _refresh_model(rt)
            else:
                rt.refresh_provider = True
    restart_required = key == "mcp_servers"
    return {"ok": True, "restart_required": restart_required}


def _reload_configurable(sessions) -> dict:
    """skills/agents/hooks 热重载核心(deferred #6 第一阶段)。

    对每个会话的 agent 重挂三个可热部件:skill loader 重扫、agent loader
    重扫 + 双 catalog 刷新、HookEngine 按各工作区 config 重建。引用替换
    原子,运行中的会话下一轮生效;catalog 内容未变时不产生字节变化。
    MCP 需要重启。模型设置由保存端点更新，运行中的会话在下一条消息生效。
    """
    from archcode.hooks.engine import HookEngine

    counts = {"sessions": 0, "skills": 0, "agents": 0, "hooks": 0}
    diagnostics: list[str] = []
    seen_loaders: set[int] = set()
    for rt in sessions:
        agent = rt.agent
        counts["sessions"] += 1

        sk = getattr(agent, "_skill_loader", None)
        if sk is not None:
            counts["skills"] = max(counts["skills"], len(sk.scan()))

        al = getattr(agent, "_agent_loader", None)
        if al is not None and id(al) not in seen_loaders:
            seen_loaders.add(id(al))
            defs = al.load_all()
            counts["agents"] = max(counts["agents"], len(defs))
            diagnostics.extend(f"[agents] {d}" for d in al.diagnostics[:10])

        ws_config = getattr(rt.workspace, "config", None)
        if ws_config is not None:
            engine, hook_diags = HookEngine.from_config(
                ws_config.hooks, work_dir=rt.workspace.work_dir
            )
            agent._hook_engine = engine
            counts["hooks"] += 1
            diagnostics.extend(f"[hooks] {d}" for d in hook_diags[:10])

        agent._refresh_skill_catalog()
        agent._refresh_agent_catalog()

    deduped = list(dict.fromkeys(diagnostics))
    return {"ok": True, **counts, "diagnostics": deduped[:20]}


@app.post("/api/reload")
def api_reload():
    """POST /api/reload:重扫技能/子代理定义并重建 hooks(保存即生效)。"""
    from archcode.config import load_config
    from archcode.hooks.engine import HookEngine

    reg = _registry()
    diagnostics = []
    for ws in list(reg.workspaces.values()):
        try:
            hooks = load_config(project_dir=ws.work_dir).hooks
            _, errors = HookEngine.from_config(hooks, work_dir=ws.work_dir)
        except Exception:
            errors = ["配置读取失败"]
        if errors:
            diagnostics.extend(f"{ws.work_dir} · 保留原钩子 · {msg}" for msg in errors)
            continue
        # Only hooks are hot-reloadable. Preserve live providers and MCP clients.
        ws.config.hooks = hooks
    result = _reload_configurable(list(reg.sessions.values()))
    result["diagnostics"] = (diagnostics + result["diagnostics"])[:20]
    return result


# ── 端点:工作区文件(只读浏览,圈定在工作区内)────────────────────────


_MAX_ENTRIES = 2000
_MAX_LINES = 2000
_MAX_BYTES = 512 * 1024


def _confine(workspace: str | None, rel: str) -> Path:
    """相对路径 → 工作区内的绝对路径;越界 403、不存在 404。空串 = 根。"""
    ws = _workspace_or_error(workspace)
    rel = (rel or "").replace("\\", "/").strip("/")
    root = ws.work_dir.resolve()
    if not rel or rel == ".":
        return root
    if PurePosixPath(rel).is_absolute() or ".." in PurePosixPath(rel).parts:
        raise HTTPException(403, "path escapes the workspace")
    target = (root / rel).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(403, "path escapes the workspace")
    if not target.exists():
        raise HTTPException(404, f"not found: {rel}")
    return target


def _natural_key(name: str) -> list:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


@app.get("/api/files")
def api_files(workspace: str | None = None, path: str = ""):
    target = _confine(workspace, path)
    if not target.is_dir():
        raise HTTPException(400, f"not a directory: {path}")
    entries: list[dict] = []
    for child in target.iterdir():
        try:
            if child.is_dir():
                entries.append({"name": child.name, "type": "directory"})
            elif child.is_file():
                entries.append(
                    {"name": child.name, "type": "file", "size": child.stat().st_size}
                )
            else:
                entries.append({"name": child.name, "type": "other"})
        except OSError:
            entries.append({"name": child.name, "type": "other"})
    entries.sort(key=lambda e: (e["type"] != "directory", _natural_key(e["name"])))
    return {
        "path": path,
        "entries": entries[:_MAX_ENTRIES],
        "truncated": len(entries) > _MAX_ENTRIES,
    }


@app.get("/api/file")
def api_file(workspace: str | None = None, path: str = ""):
    target = _confine(workspace, path)
    if not target.is_file():
        raise HTTPException(400, f"not a regular file: {path}")
    size = target.stat().st_size
    with target.open("rb") as f:
        head = f.read(_MAX_BYTES)
    if b"\0" in head[:8192]:
        return {"text": "", "truncated": False, "size": size, "binary": True}
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError:
        text = head.decode("gbk", errors="replace")
    lines = text.split("\n")
    truncated = len(lines) > _MAX_LINES
    return {
        "text": "\n".join(lines[:_MAX_LINES]),
        "truncated": truncated,
        "size": size,
        "binary": False,
    }


_SEARCH_SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".archcode",
    ".pytest_cache", ".idea", ".cursor", ".codegraph", "dist", "build",
}
_SEARCH_SCAN_CAP = 20000


@app.get("/api/files/search")
def api_files_search(workspace: str | None = None, q: str = "", limit: int = 20):
    ws = _workspace_or_error(workspace)
    needle = q.strip().lower()
    if not needle:
        return {"results": []}
    root = ws.work_dir.resolve()
    results: list[str] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SEARCH_SKIP_DIRS]
        for name in filenames:
            scanned += 1
            if scanned > _SEARCH_SCAN_CAP:
                return {"results": results}
            if needle in name.lower():
                results.append(Path(dirpath, name).relative_to(root).as_posix())
                if len(results) >= max(1, min(limit, 50)):
                    return {"results": results}
    return {"results": results}


_PICK_DIRECTORY = """
import json
import tkinter as tk
from tkinter import filedialog

root = tk.Tk()
try:
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askdirectory(parent=root, title="选择工作区文件夹")
    print(json.dumps(path or ""))
finally:
    root.destroy()
"""


@app.post("/api/workspace/pick")
def api_workspace_pick():
    """独立进程的主线程持有 Tk，避免多个请求共享默认窗口。"""
    import subprocess

    try:
        result = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-c", _PICK_DIRECTORY],
            capture_output=True, encoding="utf-8", check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        path = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise HTTPException(500, "无法打开目录选择器，请手动输入工作区路径") from exc
    return {"ok": bool(path), "path": path or None}


# ── 装配入口 ─────────────────────────────────────────────────────────────

_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"


def create_web_server(work_dir: Path | None, config) -> FastAPI:
    """装配入口:注册启动工作区(work_dir=None = 空启动),清扫空会话,挂静态前端。"""
    global STATE, STARTUP_WORK_DIR
    STATE = ServerState(providers=config.providers)
    registry = STATE.registry
    if work_dir is not None:
        STARTUP_WORK_DIR = Path(work_dir).resolve()
        ws = registry.workspace(STARTUP_WORK_DIR)
        removed = ws.session_manager.sweep_empty()
        if removed:
            log.info("swept %d empty session file(s)", removed)
    else:
        # 空启动:工作区由前端注册(localStorage 清单 / 侧栏添加)
        STARTUP_WORK_DIR = None
        log.info("no startup workspace: waiting for frontend registration")
    if _DIST.exists():
        app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="static")

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        await registry.shutdown()

    return app


def run_web(work_dir: Path | None, config, port: int) -> None:
    """--web 路径:装配 + uvicorn 启动(仅 127.0.0.1)。work_dir=None = 空启动。"""
    import uvicorn

    create_web_server(work_dir=work_dir, config=config)
    log.info("web server starting: port=%d work_dir=%s", port, work_dir)
    print(f"ArchCode Web: http://127.0.0.1:{port}", file=sys.stderr)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
