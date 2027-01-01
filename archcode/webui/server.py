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
import hashlib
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
from archcode.webui.registry import EventChannel, RuntimeRegistry, SessionRuntime, _bind_command_manager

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


def _raw_mcp_saved(work_dir: Path) -> dict[str, dict]:
    """直接读三层原始 config.yaml 合并 mcp_servers（不要求 providers 存在）。"""
    from archcode.paths import application_data_dir, project_data_dir

    merged: dict[str, dict] = {}
    for path in (
        application_data_dir() / "config.yaml",
        project_data_dir(work_dir) / "config.yaml",
        project_data_dir(work_dir) / "config.local.yaml",
    ):
        if not path.exists():
            continue
        try:
            data = _yaml.load(path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        raw_list = data.get("mcp_servers")
        if isinstance(raw_list, list) and raw_list:
            merged = {
                str(x["name"]): dict(x)
                for x in raw_list
                if isinstance(x, dict) and x.get("name")
            }
    return merged


def _mcp_signature(cfg) -> tuple:
    return (
        getattr(cfg, "command", None) or None,
        tuple(getattr(cfg, "args", None) or ()),
        tuple(sorted((getattr(cfg, "env", None) or {}).items())),
        getattr(cfg, "url", None) or None,
        tuple(sorted((getattr(cfg, "headers", None) or {}).items())),
        bool(getattr(cfg, "enabled", True)),
    )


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


@app.get("/api/mcp/details")
async def api_mcp_details(workspace: str, refresh: int = 0):
    from archcode.config import MCPServerConfig, _parse_mcp_server

    ws = _registered_workspace(workspace)
    if refresh and ws.mcp_manager is not None:
        await ws.mcp_manager.check_liveness()
    mgr_rows = {r["name"]: r for r in ws.mcp_manager.detail_rows()} if ws.mcp_manager is not None else {}
    active = {s.name: s for s in ws.config.mcp_servers}
    active_names = list(active.keys())
    servers = []
    for s in ws.config.mcp_servers:
        row = mgr_rows.get(s.name) or {}
        enabled = bool(getattr(s, "enabled", True))
        st = row.get("status") or ("idle" if enabled else "disabled")
        servers.append({
            "name": s.name,
            "status": st,
            "tools": int(row.get("tools") or 0),
            "tool_names": row.get("tool_names") or [],
            "error": row.get("error") or "",
            "enabled": enabled,
            "transport": "stdio" if s.command else "http",
            "pending": False,
        })
    try:
        saved_raw = _raw_mcp_saved(ws.work_dir)
        saved = {k: _parse_mcp_server(v) for k, v in saved_raw.items()}
    except Exception as exc:
        raise HTTPException(400, "配置文件中的 mcp_servers 格式无效") from exc
    changed = sorted(
        k for k in active.keys() | saved.keys()
        if (active.get(k) and _mcp_signature(active[k])) != (saved.get(k) and _mcp_signature(saved[k]))
    )
    for row in servers:
        row["pending"] = row["name"] in changed
    # 磁盘已配置但当前运行态尚未加载（例如禁用后重启前）的服务也列出
    for k, cfg in saved.items():
        if k not in active_names:
            servers.append({
                "name": k,
                "status": "disabled" if not cfg.enabled else "idle",
                "tools": 0, "tool_names": [], "error": "",
                "enabled": cfg.enabled, "transport": "stdio" if cfg.command else "http",
                "pending": True,
            })
    return {"servers": servers, "pending_restart": changed}


def _session_or_error(session_id: str) -> SessionRuntime:
    rt = _registry().session(session_id)
    if rt is None:
        raise HTTPException(404, f"会话未打开或不存在: {session_id}")
    return rt


# ── M6 AC-23/24: plan flow helpers ──────────────────────────────────────


def _plan_payload(rt) -> dict:
    agent = rt.agent
    if hasattr(agent, "plan_info"):
        info = agent.plan_info()
    else:
        info = {
            "active": bool(getattr(agent, "_plan_mode", False)),
            "state": "inactive",
            "plan_id": "",
            "plan_path": str(getattr(agent, "_plan_path", "") or ""),
            "previous_permission_mode": "",
            "permission_mode": "",
            "record": None,
        }
    rec = info.pop("record", None) or {}
    payload = {
        "session_id": rt.session_id,
        "active": bool(info.get("active")),
        "state": str(info.get("state") or "inactive"),
        "plan_id": str(info.get("plan_id") or ""),
        "plan_path": str(info.get("plan_path") or ""),
        "previous_permission_mode": str(info.get("previous_permission_mode") or ""),
        "permission_mode": str(info.get("permission_mode") or ""),
    }
    for key in ("title", "revision", "status", "steps", "acceptance", "summary",
                "content_hash", "created_at", "updated_at", "approved_at",
                "execution_turn_ids", "decision"):
        if key in rec:
            payload[key] = rec[key]
    return payload


def _publish_plan(rt, kind: str = "plan_mode_changed", **extra) -> None:
    channel = getattr(rt, "events", None)
    if channel is not None and not channel.done:
        try:
            channel.publish({"type": kind, **_plan_payload(rt), **extra})
        except Exception:
            pass


def _persist_plan(rt) -> None:
    payload = _plan_payload(rt)
    # M7 AC-35: 计划进入审阅时产生待处理活动（幂等去重）
    if payload.get("state") == "review":
        hub = getattr(_registry(), "activity_hub", None)
        if hub is not None:
            try:
                store = hub.store_for(rt.workspace.work_dir)
                row = store.record(
                    workspace_id=str(rt.workspace.work_dir), session_id=rt.session_id,
                    kind="plan", status="review", task_id=payload.get("plan_id") or "",
                    turn_id=rt.turn_id or "", title="计划等待批准",
                    summary=str(payload.get("title") or "")[:120],
                    target=f"/api/sessions/{rt.session_id}/plan",
                )
                if row is not None:
                    hub.broadcast(row)
            except Exception:
                logger.warning("plan activity record failed", exc_info=True)
    session = getattr(rt, "session", None)
    if session is not None:
        meta = session.meta
        meta.plan_mode = payload["active"]
        meta.plan_id = payload["plan_id"]
        meta.plan_state = payload["state"]
        meta.plan_previous_mode = payload["previous_permission_mode"]
        preference = payload.get("previous_permission_mode") or ""
        if payload["active"] and preference in ("default", "accept", "bypass"):
            meta.permission_mode = preference
        try:
            meta.save(session.path.with_suffix(".meta"))
        except OSError:
            pass
    _publish_plan(rt)


def _has_running_background_write(rt) -> bool:
    """AC-27: active background commands block entering plan mode."""
    manager = getattr(getattr(rt, "agent", None), "_command_tasks", None)
    if manager is not None:
        try:
            return bool(manager.has_active())
        except Exception:
            return False
    return False


def _handle_plan_command(rt, name: str, task: str = "") -> dict:
    from archcode.permissions import PermissionMode
    agent = rt.agent
    if name == "/plan":
        if getattr(agent, "_plan_mode", False):
            payload = _plan_payload(rt)
            return {"ok": True, "command": "plan", "started": False,
                    "message": "当前已处于计划模式；退出计划或输入 /exit-plan 退出后再开始普通任务。",
                    "plan_mode": True, "mode": "plan", "plan": payload}
        if rt.running or getattr(rt, "busy", False):
            raise HTTPException(409, "当前任务正在执行，请先停止或等待结束后再进入计划模式")
        if _has_running_background_write(rt):
            raise HTTPException(409, "存在运行中的后台任务，请先停止后再进入计划模式")
        try:
            agent.enter_plan(session_id=rt.session_id)
        except Exception as exc:
            raise HTTPException(500, f"无法创建计划文件：{exc}") from exc
        _persist_plan(rt)
        payload = _plan_payload(rt)
        return {"ok": True, "command": "plan", "started": False,
                "message": "已进入计划模式：只读调查项目，计划经批准后才会修改代码。",
                "plan_mode": True, "mode": "plan", "plan": payload}
    if name == "/exit-plan":
        payload = _plan_payload(rt)
        if not payload["active"]:
            return {"ok": True, "command": "exit-plan", "started": False,
                    "message": "当前不在计划模式。", "plan_mode": False,
                    "mode": payload["permission_mode"] or "default", "plan": payload}
        agent.exit_plan(status="cancelled")
        _persist_plan(rt)
        payload = _plan_payload(rt)
        return {"ok": True, "command": "exit-plan", "started": False,
                "message": "已退出计划模式，计划文件已保留。", "plan_mode": False,
                "mode": payload["permission_mode"] or "default", "plan": payload}
    raise HTTPException(400, "未知计划命令")


def _plan_store_for(rt):
    from archcode.plans import PlanStore
    return PlanStore(rt.workspace.work_dir)


def _active_plan_record(rt):
    agent = rt.agent
    pid = getattr(agent, "_plan_id", "") or ""
    if not pid:
        return None
    try:
        return _plan_store_for(rt).load(pid)
    except Exception:
        return None


def _plan_step_progress(rt, rec) -> tuple[int, int]:
    """Compare plan steps with TodoWrite items (numbering/label tolerant)."""
    import re as _re
    try:
        todos = rt.todo_snapshot()
    except Exception:
        todos = []
    completed = 0
    for idx, step in enumerate(rec.steps, 1):
        target = str(step).strip()
        if not target:
            continue
        for todo in todos:
            if str(todo.get("status") or "") != "completed":
                continue
            content = str(todo.get("content") or "").strip()
            cleaned = _re.sub(r"^\s*\d+\s*[.、)）]\s*", "", content).strip()
            if cleaned == target or target in content or (len(target) >= 4 and cleaned and cleaned in target):
                completed += 1
                break
    return completed, len(rec.steps)


def _begin_plan_turn(rt, turn_id: str) -> None:
    """Mark the approved plan as executing when its implementation turn starts."""
    rec = _active_plan_record(rt)
    if rec is None or getattr(rt.agent, "_plan_mode", False):
        return
    if rec.status != "approved":
        return
    rec.status = "executing"
    if turn_id and turn_id not in rec.execution_turn_ids:
        rec.execution_turn_ids.append(turn_id)
    _plan_store_for(rt).save(rec)
    _publish_plan(rt, "plan_progress", progress={"done": 0, "total": len(rec.steps)})


def _end_plan_turn(rt, *, aborted: bool, failed: bool) -> None:
    """Update execution turns, progress and pause/completion after a turn."""
    rec = _active_plan_record(rt)
    if rec is None:
        return
    store = _plan_store_for(rt)
    changed = False
    if (
        rt.turn_id
        and rt.turn_id not in rec.execution_turn_ids
        and rec.status in ("approved", "executing", "paused", "completed")
    ):
        # Plans approved inside the turn (SubmitPlan) belong to this turn too.
        rec.execution_turn_ids.append(rt.turn_id)
        changed = True
    if aborted and rec.status in ("approved", "executing"):
        rec.status = "paused"
        store.save(rec)
        _publish_plan(rt, "plan_paused")
        return
    if rec.status == "executing":
        done, total = _plan_step_progress(rt, rec)
        if total and done >= total and not failed:
            rec.status = "completed"
            store.save(rec)
            _publish_plan(rt, "plan_completed", progress={"done": done, "total": total})
        else:
            if changed:
                store.save(rec)
            _publish_plan(rt, "plan_progress", progress={"done": done, "total": total})
    elif changed:
        store.save(rec)


def _start_plan_run(rt, text: str) -> str:
    """Start a new agent run for an approved/revised plan without a user chat."""
    reg = _registry()
    if reg.writes_frozen:
        raise HTTPException(409, "数据目录正在迁移或即将重启")
    if rt.running or getattr(rt, "busy", False):
        raise HTTPException(409, "当前任务正在执行，请先停止或等待结束后再操作")
    if getattr(rt.agent._client, "_client", True) is None:
        raise HTTPException(422, "未配置 API Key，请在设置 → 模型中编辑当前供应商并保存")
    if reg.running_count() >= reg.max_concurrent_runs:
        raise HTTPException(429, f"并发运行已达上限({reg.max_concurrent_runs})")
    _materialize_session(rt)
    if rt.events is None or rt.events.done:
        rt.events = EventChannel()
    rt.events.base_history = api_history(rt.session_id)
    rt.agent._abort_event.clear()
    rt.run_task = asyncio.create_task(
        _run_session_message(rt, PendingInput(text, [], [], "", "")),
        name=f"run-{rt.session_id}",
    )
    return rt.events.run_id


def _find_plan_permission(rt, plan_id: str):
    channel = getattr(rt, "events", None)
    if channel is None:
        return None
    for rid, payload in list(channel.permissions.items()):
        if payload.get("tool_name") == "SubmitPlan" and (payload.get("plan") or {}).get("plan_id") == plan_id:
            return rid, payload
    return None


def _plan_execution_message(rec, *, resume: bool, changed: bool) -> str:
    lines = []
    if resume:
        lines.append(
            f"用户要求继续实施已批准计划《{rec.title}》（plan_id: {rec.plan_id}，revision: {rec.revision}）。"
            "请先核对当前计划文件与工作区状态，再继续未完成的步骤，并用 TodoWrite 跟踪进度"
            "（步骤内容以「1. 」「2. 」编号对应计划步骤）。"
        )
    else:
        lines.append(
            f"用户已批准实施计划《{rec.title}》（plan_id: {rec.plan_id}，revision: {rec.revision}）。"
            "请先读取计划文件确认内容，再按步骤实施，并用 TodoWrite 跟踪进度"
            "（步骤内容以「1. 」「2. 」编号对应计划步骤）。修改文件与执行命令仍需遵守当前权限规则。"
        )
    if changed:
        lines.append("注意：计划文件在批准后发生了变化，请先重新核对受影响的步骤再继续。")
    return "\n".join(lines)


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
        if getattr(event, "plan", None) is not None:
            payload["plan"] = event.plan
        if channel is not None:
            channel.permissions[rid] = payload
        return payload
    if isinstance(event, ToolResultEvent):
        payload = {
            "type": "tool_result",
            "tool_id": event.tool_id,
            "tool_name": event.tool_name,
            "output": event.output,
            "is_error": event.is_error,
            "elapsed": event.elapsed,
        }
        if getattr(event, "status", ""):
            payload["status"] = event.status
        if getattr(event, "guard", None):
            payload["guard"] = event.guard
        return payload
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
    states = {sid: rt.execution_state() for sid, rt in list(reg.sessions.items())}
    return {
        "running_session_ids": reg.running_session_ids(),
        "occupied_session_ids": [sid for sid, st in states.items() if st.get("occupied")],
        "execution_states": states,
        "startup_workspace": str(STARTUP_WORK_DIR) if STARTUP_WORK_DIR else None,
        "runs": [
            {"session_id": rt.session_id, "run_id": rt.events.run_id,
             "waiting": bool(rt.events.permissions), "queued_count": len(rt.pending)}
            for rt in list(reg.sessions.values()) if rt.running and rt.events is not None
        ],
        "workspaces": reg.workspace_paths(),
        "max_concurrent_runs": reg.max_concurrent_runs,
    }


@app.get("/api/activities")
def api_activities(workspace: str | None = None, unread: bool = False,
                   limit: int = 100, before: int | None = None):
    """M7 AC-35: 跨工作区活动查询（按仓库持久化存储合并）。"""
    reg = _registry()
    hub = reg.activity_hub
    targets = []
    if workspace:
        ws = reg.workspaces.get(reg._key(workspace))
        if ws is None:
            raise HTTPException(404, "工作区未打开")
        targets.append(ws)
    else:
        targets = list(reg.workspaces.values())
    rows: list[dict] = []
    for ws in targets:
        try:
            store = hub.store_for(ws.work_dir)
            rows.extend(store.query(
                workspace_id=str(ws.work_dir), unread_only=unread,
                limit=max(1, min(limit, 500)), before=before))
        except Exception:
            logger.warning("activity query failed for %s", ws.work_dir, exc_info=True)
    rows.sort(key=lambda r: r.get("created_at", 0), reverse=True)
    return {"activities": rows[:max(1, min(limit, 500))],
            "unread": sum(1 for r in rows if r.get("read_at") is None)}


@app.post("/api/activities/read")
async def api_activities_read(body: dict):
    """标记已读；只改 read_at，不批准权限或计划，也不消费 Agent 通知队列。"""
    reg = _registry()
    body = body or {}
    ids = body.get("ids")
    all_flag = bool(body.get("all"))
    workspace = str(body.get("workspace") or "").strip() or None
    targets = []
    if workspace:
        ws = reg.workspaces.get(reg._key(workspace))
        if ws is None:
            raise HTTPException(404, "工作区未打开")
        targets.append(ws)
    else:
        targets = list(reg.workspaces.values())
    changed = 0
    for ws in targets:
        store = reg.activity_hub.store_for(ws.work_dir)
        changed += store.mark_read(ids=ids, workspace_id=str(ws.work_dir), all=all_flag)
    return {"ok": True, "changed": changed}


@app.get("/api/activities/stream")
async def api_activities_stream(request: Request):
    """M7 AC-35: 应用级活动事件流（SSE）。"""
    reg = _registry()
    queue = reg.activity_hub.subscribe()

    async def _stream():
        try:
            yield _sse({"type": "ready"})
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield _sse({"type": "ping"})
                    continue
                yield _sse({"type": "activity", **event})
        finally:
            reg.activity_hub.unsubscribe(queue)

    return StreamingResponse(
        _stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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

from archcode.webui import attachment_api
from archcode.attachments.store import Store
from archcode.attachments.vision import active as media_context, prepare as prepare_media
from typing import NamedTuple
import tempfile

attachment_api.register(app, _registry, _session_or_error, _registered_workspace)


class PendingInput(NamedTuple):
    text: str
    references: list
    attachments: list
    preflight: str
    message_id: str
    question: str = ""


def return_media(rt, request):
    if isinstance(request, PendingInput) and request.attachments:
        rt.events.publish({"type":"vision_failed","text":request.text,"attachments":request.attachments,
                           "client_message_id":request.message_id})
        try:
            Store(rt.workspace.work_dir).attach(rt.session_id,[r["id"] for r in request.attachments],"draft")
        except Exception:
            log.warning("Could not release queued attachments")


def clear_queue(rt):
    while rt.pending:
        return_media(rt,rt.pending.popleft())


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
        state = rt.execution_state()
        if state.get("occupied"):
            reasons = []
            if state.get("main_running"):
                reasons.append("主任务运行中")
            if state.get("background_agent_count"):
                reasons.append(f"后台子 Agent {state['background_agent_count']} 个")
            if state.get("background_command_count"):
                reasons.append(f"后台命令 {state['background_command_count']} 个")
            if state.get("memory_task_count"):
                reasons.append("记忆提取进行中")
            if state.get("active_upload_count"):
                reasons.append("附件上传中")
            if state.get("pending_approval_count") or state.get("pending_plan_count"):
                reasons.append("等待审批")
            raise HTTPException(409, "请先等待会话任务结束（" + "、".join(reasons) + "）")
        if rt.activity:
            rt.activity.close()
        if rt.session is not None:
            rt.session.close()  # 先关句柄,Windows 下不关无法删除
    try:
        if not ws.session_manager.delete(effective_id):
            raise HTTPException(404, f"session not found: {session_id}")
        if (ws.session_manager.sessions_dir.parent/"attachments/index.sqlite3").exists():
            Store(ws.work_dir).release(effective_id)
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
    old_sid = rt.session_id
    rt.materialize()
    _registry().materialize(rt)
    if (rt.workspace.session_manager.sessions_dir.parent / "attachments/index.sqlite3").is_file():
        Store(rt.workspace.work_dir).transfer(old_sid, rt.session_id)
    rt.bind_activity()
    _bind_command_manager(rt, rt.session_id)
    if rt.session is not None:
        # 草稿期间的会话级选择/权限模式落进 .meta(材料化后不丢)
        meta = rt.session.meta
        changed = False
        if rt.model_choice is not None:
            meta.choice_provider, meta.choice_model = rt.model_choice
            changed = True
        checker = getattr(rt.agent, "_permission_checker", None)
        if (
            checker is not None
            and checker.mode.value != "default"
            and not getattr(rt.agent, "_plan_mode", False)
        ):
            meta.permission_mode = checker.mode.value
            changed = True
        if changed:
            meta.save(rt.session.path.with_suffix(".meta"))
        if getattr(rt.agent, "_plan_mode", False):
            _persist_plan(rt)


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
    rt, turn = _turn(session_id, tid)
    events = turn.events()
    files = []
    for row in _turn_rows(turn):
        files.append({
            "path": row["path"],
            "rel": row.get("rel", ""),
            "tree": row.get("tree", ""),
            "writes": row.get("writes", 0),
            "conflict": bool(row.get("conflict")),
            "incomplete": bool(row.get("incomplete")),
            "created": row.get("before") is None,
            "added": row.get("added"),
            "removed": row.get("removed"),
        })
    events.append({"kind": "files", "ts": events[-1].get("ts", 0) if events else 0, "files": files})
    try:
        from archcode import verification as _verification
        vrep = _verification.report(turn.root, tid)
        plan = _active_plan_record(rt)
        plan_info = None
        if plan is not None:
            plan_info = {"plan_id": plan.plan_id, "title": plan.title,
                         "acceptance": list(plan.acceptance or []),
                         "steps": list(plan.steps or [])}
        events.append({
            "kind": "verifications",
            "ts": events[-1].get("ts", 0) if events else 0,
            "items": vrep["items"],
            "summary": vrep["summary"],
            "plan": plan_info,
        })
    except Exception:
        log.warning("verification report failed", exc_info=False)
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
    inherited = [r["id"] for m in prefix + [target] for r in m.get("attachments", [])]
    if inherited:
        Store(rt.workspace.work_dir).transfer(rt.session_id, child.id, inherited)
    return {"id": child.id, "text": str(target.get("content") or ""), "attachments":target.get("attachments",[])}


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
            request = text if isinstance(text, PendingInput) else PendingInput(text,references,[],"","")
            while True:
                cur, references, attachments, preflight, message_id, question = request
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
                try:
                    _begin_plan_turn(rt, rt.turn_id)
                except Exception:
                    log.warning("plan turn begin failed", exc_info=True)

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
                temp = media_token = None
                turn_usage = {
                    "input": 0, "output": 0, "cache_read": 0, "cache_creation": 0, "rounds": 0,
                }
                turn_failed = False
                try:
                    extra = {}
                    summary = ""
                    if attachments:
                        from archcode.attachments.store import checked
                        work = Path(rt.workspace.work_dir).resolve()
                        try:
                            if any(row["kind"] == "file" for row in attachments):
                                parent = checked(work, ".archcode", "attachment-work")
                                parent.mkdir(parents=True, exist_ok=True)
                                temp = tempfile.TemporaryDirectory(dir=parent, ignore_cleanup_errors=True)
                            ctx, summary = await prepare_media(
                                rt, attachments, preflight, question, temp.name if temp else None
                            )
                            if rt.agent._abort_event.is_set():
                                raise ValueError("已取消附件处理")
                            Store(work).attach(rt.session_id, [r["id"] for r in attachments])
                        except asyncio.CancelledError:
                            return_media(rt, request)
                            raise
                        except Exception:
                            return_media(rt, request)
                            raise ValueError("附件或图片识别失败，请检查模型、授权及文件后重试") from None
                        media_token = media_context.set(ctx)
                        extra = dict(attachments=attachments, vision_summary=summary)
                    rt.events.publish({
                        "type": "user_message", "text": cur, "ts": int(time.time() * 1000),
                        "queued_count": len(rt.pending), "attachments":attachments, "vision_summary":summary,
                    })
                    async with aclosing(rt.agent.run(cur, rt.conversation, **extra)) as events:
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
                            if event_type == "tool_result" and payload.get("guard"):
                                guard_info = dict(payload["guard"])
                                rt.events.publish({
                                    "type": "guard_warning",
                                    "turn_id": rt.turn_id,
                                    "tool_name": payload.get("tool_name"),
                                    "count": guard_info.get("count"),
                                    "level": guard_info.get("level"),
                                    "message": guard_info.get("message"),
                                })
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
                        clear_queue(rt)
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
                        if status == "finished":
                            try:
                                _collect_turn_artifacts(rt, turn)
                            except Exception:
                                log.warning("artifact collection failed", exc_info=False)
                    if media_token is not None:
                        media_context.reset(media_token)
                    if temp:
                        temp.cleanup()
                    current.reset(binding)
                    rt.agent._steering = None
                    for item in rt.steering.values():
                        if item["status"] == "pending":
                            _steer_status(rt, item, "undelivered")
                    try:
                        _end_plan_turn(rt, aborted=aborted, failed=turn_failed)
                    except Exception:
                        log.warning("plan turn end failed", exc_info=True)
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
                        clear_queue(rt)
                        rt.events.publish(
                            {"type": "notice", "text": f"已中止，队列剩余 {dropped} 条已放弃"}
                        )
                    break
                if rt.pending:
                    request = rt.pending.popleft()
                    if isinstance(request,str):
                        request=PendingInput(request,[],[],"","")
                    continue
                break
        except Exception as exc:
            log.exception("session run failed: %s", rt.session_id)
            rt.events.publish({"type": "error", "message": str(exc)})
        finally:
            clear_queue(rt)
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
    ids=body.get("attachment_ids", [])
    if not text and not ids:
        raise HTTPException(400, "text is required")
    rt = reg.session(sid)
    if rt is None:
        raise HTTPException(404, f"会话未打开: {sid}")
    # M6 AC-23: /plan and /exit-plan are handled by the server, never sent to
    # the model as ordinary text. Mode switches work without a model key.
    _head, _, _tail = text.partition(" ")
    if _head in ("/plan", "/exit-plan"):
        _outcome = _handle_plan_command(rt, _head, _tail.strip())
        text = _tail.strip()
        if not text:
            return _outcome
    message_id = str((body or {}).get("client_message_id") or "").strip()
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
        comment = clip.get("comment", "")
        review = clip.get("review", "")
        if not isinstance(comment, str) or len(comment)>1000 or not isinstance(review,str) or len(review)>128:
            raise HTTPException(400, "批注无效")
        length += len(content)
        if length > 32000:
            raise HTTPException(400, "引用总长度超过 32000 字符")
        import hashlib
        version = hashlib.sha256(content.encode()).hexdigest()[:12]
        label = path or "助手代码"
        if review.startswith("wt:"):
            label = f"[工作树 {review[3:]}] {label}"
        side = {"old": "旧版", "new": "新版", "": ""}[clip["side"]]
        text += f"\n\n引用 {label}:{start}-{end} {side} · {version}\n```\n{content}\n```"
        if comment.strip():
            text += f"\n用户批注：{comment}"
    # M6 AC-31: structured cross-session message references (snapshot embedded
    # as a clearly delimited historical reference, not current user instructions).
    history_refs = body.get("history_refs", [])
    if not isinstance(history_refs, list) or len(history_refs) > 10:
        raise HTTPException(400, "历史消息引用无效或超过 10 段")
    if history_refs:
        from archcode.history_search import append_reference_blocks, validate_reference
        normalized = []
        for item in history_refs:
            try:
                ref = validate_reference(rt.workspace.work_dir, item)
            except ValueError as exc:
                raise HTTPException(400, f"历史消息引用无效：{exc}") from None
            length += len(ref["content"])
            if length > 32000:
                raise HTTPException(400, "引用总长度超过 32000 字符")
            normalized.append(ref)
        text = append_reference_blocks(text, normalized)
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

    check=body.get("preflight_id","")
    rows=attachment_api.validate(rt, ids, check) if ids else []
    request=PendingInput(text,references,rows,check,message_id,str(body.get("text") or "").strip())
    was_draft = rt.session is None
    _materialize_session(rt)
    if rows:
        Store(rt.workspace.work_dir).attach(rt.session_id,ids,"queued")
    if rt.events is None or rt.events.done:
        rt.events = EventChannel()
    position = len(rt.pending) + 1 if running else 0
    _checker = getattr(rt.agent, "_permission_checker", None)
    result = {
        "ok": True, "session_id": rt.session_id, "run_id": rt.events.run_id,
        "queued": running, "position": position,
        "plan_mode": bool(getattr(rt.agent, "_plan_mode", False)),
        "mode": _checker.mode.value if _checker is not None else "default",
    }
    if message_id:
        record = getattr(rt.session, "record_acceptance", None)
        if record is not None:
            record(message_id, result)
        rt.accepted_messages[message_id] = result

    if running:
        rt.pending.append(request if rows or references else text)
        rt.events.publish({"type": "queued", "position": position, "text": text[:80]})
    else:
        rt.events.base_history = api_history(rt.session_id)
        if was_draft:
            rt.events.publish({"type": "session_renamed", "session_id": rt.session_id})
        rt.agent._abort_event.clear()
        rt.run_task = asyncio.create_task(
            _run_session_message(rt, request), name=f"run-{rt.session_id}"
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
        "plan": _plan_payload(rt),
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
        if m.attachments:
            entry.update(attachments=m.attachments, vision_summary=m.vision_summary)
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
        "artifacts": root / "artifacts",
        "jobs": root / "jobs",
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


@app.delete("/api/operations/commands")
async def clean_commands(workspace: str):
    """清理已结束的后台命令日志与记录（不触碰运行中任务与其他类型数据）."""
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    from archcode.command_tasks import cleanup_jobs
    ws = _registered_workspace(workspace)
    active: set[str] = set()
    for rt in _registry().sessions.values():
        if rt.workspace is not ws:
            continue
        manager = _command_manager(rt)
        if manager is not None:
            active.update(manager._active)
    result = cleanup_jobs(ws.work_dir, active_ids=active, all_finished=True)
    return {"ok": result["failed"] == 0, **result}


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


def _command_manager(rt):
    return getattr(getattr(rt, "agent", None), "_command_tasks", None)


def _command_rows(rt) -> list[dict]:
    manager = _command_manager(rt)
    if manager is None:
        return []
    try:
        return manager.list_summaries()
    except Exception:
        return []


@app.get("/api/session/activity")
async def session_activity(session_id: str):
    rt = _session_or_error(session_id)
    store = rt.activity
    if store:
        data = store.snapshot()
        data["tasks"] = list(data.get("tasks", [])) + _command_rows(rt)
        return data
    return {**api_tasks(session_id), "files": [], "compressions": []}


@app.get("/api/tasks/{task_id}")
async def task_detail(task_id: str, session_id: str):
    rt = _session_or_error(session_id)
    store = rt.activity
    task = store.detail(task_id) if store else None
    if task is not None:
        return task
    manager = _command_manager(rt)
    detail = manager.detail(task_id) if manager is not None else None
    if detail is None:
        raise HTTPException(404, "任务不存在或已清理")
    return detail


# ── M7 AC-38: 批量停止（逐项返回结果）──────────────────────────────────


@app.post("/api/tasks/cancel-batch")
async def cancel_tasks_batch(body: dict):
    """批量停止：scope=turn（本轮关联）或 session（当前会话全部）。

    逐项返回结果；部分失败时前端可精确定位。重复请求幂等。
    """
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    body = body or {}
    rt = _session_or_error(str(body.get("session_id") or ""))
    scope = str(body.get("scope") or "session")
    turn_id = str(body.get("turn_id") or rt.turn_id or "")
    if scope not in ("turn", "session"):
        raise HTTPException(400, "范围无效")
    results: list[dict] = []
    tm = getattr(rt.agent, "_task_manager", None)
    if tm is not None:
        for bg in tm.list_tasks():
            if scope == "turn" and getattr(bg, "turn_id", "") != turn_id:
                continue
            if str(getattr(bg, "status", "")) != "running":
                continue
            ok = tm.cancel(bg.id)
            results.append({"id": bg.id, "kind": "agent", "requested": bool(ok)})
    cm = _command_manager(rt)
    if cm is not None:
        from archcode.command_tasks import ACTIVE_STATES
        for rec in cm.list_records():
            if scope == "turn" and rec.turn_id != turn_id:
                continue
            if rec.status not in ACTIVE_STATES:
                continue
            try:
                stop_result = await cm.stop(rec.task_id)
                results.append({"id": rec.task_id, "kind": "command",
                                "requested": True, "stop_result": stop_result})
            except Exception as exc:
                results.append({"id": rec.task_id, "kind": "command",
                                "requested": False, "error": str(exc)})
    return {"ok": True, "scope": scope, "turn_id": turn_id, "results": results}


# ── M7 AC-39/42: Worktree 工作成果审查 ─────────────────────────────────


@app.get("/api/worktree-results")
def worktree_results(workspace: str):
    ws = _registered_workspace(workspace)
    manager = _workspace_worktree_manager(ws)
    from archcode.worktree.results import list_results, verification_summary
    rows = list_results(ws.work_dir, active=getattr(manager, "active", {}) or {})
    for row in rows:
        row["verification"] = verification_summary(ws.work_dir, row["name"]) if row["exists"] else {"state": "unverified"}
    return {"results": rows}


def _workspace_worktree_manager(ws) -> object | None:
    for rt in _registry().sessions.values():
        if rt.workspace is ws:
            manager = getattr(rt.agent, "_worktree_manager", None)
            if manager is not None:
                return manager
    return None


def _first_session_agent(ws):
    for rt in _registry().sessions.values():
        if rt.workspace is ws:
            return rt.agent
    return None


@app.get("/api/worktree-results/{name}")
def worktree_result_detail(name: str, workspace: str):
    ws = _registered_workspace(workspace)
    from archcode.worktree.results import result_detail, verification_summary
    manager = _workspace_worktree_manager(ws)
    detail = result_detail(ws.work_dir, name, active=getattr(manager, "active", {}) or {})
    if detail is None:
        raise HTTPException(404, "成果不存在")
    if not detail.get("missing") and detail.get("reliable_baseline"):
        detail["verification"] = verification_summary(ws.work_dir, name)
    return detail


@app.get("/api/worktree-results/{name}/diff")
def worktree_result_diff(name: str, workspace: str, path: str):
    from archcode.worktree.results import result_detail, _git
    from pathlib import Path
    ws = _registered_workspace(workspace)
    detail = result_detail(ws.work_dir, name)
    if not detail or not detail.get("reliable_baseline"):
        raise HTTPException(409, "工作树或基线不可用")
    root = Path(detail["path"])
    entry = next((f for f in detail["files"] if f["path"] == path), None)
    target = root / path
    if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
        raise HTTPException(400, "不支持此路径")
    if target.is_file() and target.stat().st_size > 2 * 1024 * 1024:
        raise HTTPException(413, "文件过大，请在工作树中查看")
    args = ["diff", "--no-ext-diff", "--no-textconv", "--no-color"]
    if entry:
        args.extend([detail["base_commit"], "--", path])
        if entry.get("old_path"):
            args.append(entry["old_path"])
        allowed = (0,)
    elif path in detail["untracked"] and target.is_file():
        from archcode.webui.git_review import _new_file
        return _new_file(root.resolve(), path)
    else:
        raise HTTPException(404, "文件不在当前成果中")
    patch = _git(root, *args)
    if patch.returncode not in allowed:
        raise HTTPException(409, "差异读取失败，请刷新")
    return {"diff": patch.stdout[:200000], "truncated": len(patch.stdout) > 200000,
            "binary": "Binary files " in patch.stdout}


@app.post("/api/worktree-results/{name}/retain")
async def worktree_result_retain(name: str, workspace: str):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    ws = _registered_workspace(workspace)
    from archcode.worktree.results import retain
    if not retain(ws.work_dir, name):
        raise HTTPException(404, "成果不存在或缺少基线记录")
    return {"ok": True, "retained": True}


@app.post("/api/worktree-results/{name}/cleanup-preview")
def worktree_result_cleanup_preview(name: str, workspace: str):
    ws = _registered_workspace(workspace)
    from archcode.worktree.results import cleanup_preview
    return cleanup_preview(ws.work_dir, name, manager=_workspace_worktree_manager(ws))


@app.post("/api/worktree-results/{name}/cleanup")
async def worktree_result_cleanup(name: str, workspace: str):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    ws = _registered_workspace(workspace)
    manager = _workspace_worktree_manager(ws)
    if manager is None:
        raise HTTPException(409, "工作树管理器未装配")
    if _workspace_busy(ws):
        raise HTTPException(409, "请等待关联任务结束")
    from archcode.worktree.results import cleanup
    outcome = await cleanup(ws.work_dir, name, manager)
    if not outcome.get("ok"):
        raise HTTPException(409, "；".join(outcome.get("reasons") or ["无法清理"]))
    return {"ok": True}


# ── M7 AC-41: 多 Agent 文件修改冲突预警 ────────────────────────────────


@app.get("/api/conflicts")
def file_conflicts(workspace: str):
    """按登记的会话文件访问 + 工作树成果计算潜在重叠（只提醒，不阻断）。"""
    ws = _registered_workspace(workspace)
    from archcode.worktree.results import result_detail, list_results
    # 会话 → 受控写入/删除的文件集合
    session_files: dict[str, list[str]] = {}
    for rt in _registry().sessions.values():
        if rt.workspace is not ws or rt.activity is None:
            continue
        paths = []
        try:
            for f in rt.activity.snapshot().get("files", []):
                kind = str(f.get("kind") or "")
                if kind in ("write", "delete", "deleted", "removed", "edit"):
                    paths.append(str(f.get("path") or ""))
        except Exception:
            continue
        if paths:
            session_files[rt.session_id] = sorted(set(paths))
    # 工作树成果的修改文件
    wt_files: dict[str, list[str]] = {}
    for row in list_results(ws.work_dir, active=None):
        if not row.get("exists"):
            continue
        detail = result_detail(ws.work_dir, row["name"])
        if detail and detail.get("reliable_baseline"):
            paths = [f["path"] for f in detail.get("files", [])] + list(detail.get("untracked", []))
            if paths:
                wt_files[row["name"]] = sorted(set(paths))
    # 交叉计算重叠
    groups: dict[str, list[dict]] = {}
    owners: list[tuple[str, list[str]]] = [
        *[(f"session:{sid}", paths) for sid, paths in session_files.items()],
        *[(f"worktree:{name}", paths) for name, paths in wt_files.items()],
    ]
    from collections import defaultdict
    by_path: dict[str, list[str]] = defaultdict(list)
    for owner, paths in owners:
        for path in paths:
            by_path[path].append(owner)
    for path, who in by_path.items():
        uniq = sorted(set(who))
        if len(uniq) < 2:
            continue
        deleted = any("session:" in o for o in uniq)  # 文件级提示：删除/修改关系需人工确认
        groups[path] = [{"owner": o, "label": o.split(":", 1)[1]} for o in uniq]
    conflicts = [
        {"path": path, "owners": owners_list,
         "level": "file",
         "note": "潜在重叠：不同任务的修改范围交叉；以实际 Git 状态为准，未确认为 Git 冲突"}
        for path, owners_list in sorted(groups.items())
    ]
    return {"conflicts": conflicts}


# ── M7 AC-45: 任务意外中断与恢复提示 ───────────────────────────────────


@app.get("/api/sessions/{session_id}/recovery")
def session_recovery(session_id: str):
    """会话恢复摘要：最近轮次状态、文件改动、未结束任务与验证状态。"""
    rt = _session_or_error(session_id)
    out: dict = {"session_id": session_id, "needs_attention": False, "items": []}
    try:
        turns = session_turns(session_id)
    except HTTPException:
        turns = []
    if turns:
        try:
            events = turn_report(turns[0], session_id)
            start = next((e for e in events if e.get("kind") == "start"), None)
            end = next((e for e in events if e.get("kind") == "end"), None)
            files_event = next((e for e in events if e.get("kind") == "files"), None)
            status = (end or {}).get("status", "unknown")
            files = (files_event or {}).get("files", [])
            out["last_turn"] = {
                "id": turns[0], "status": status,
                "started_at": (start or {}).get("ts"),
                "files_changed": len(files),
                "aborted": bool((end or {}).get("aborted")),
            }
            if status in ("failed", "cancelled", "interrupted", "unknown") or (end or {}).get("aborted"):
                out["needs_attention"] = True
                out["items"].append({
                    "kind": "turn", "status": status,
                    "text": f"最近一轮执行未正常结束（{status}），涉及 {len(files)} 个文件改动",
                })
            # 外部改动检测：冲突文件提示
            conflicted = [f["path"] for f in files if f.get("conflict")]
            if conflicted:
                out["needs_attention"] = True
                out["items"].append({
                    "kind": "conflict", "status": "conflict",
                    "text": f"{len(conflicted)} 个文件在执行后被外部修改，撤销不可用",
                })
        except Exception:
            logger.warning("recovery turn inspect failed", exc_info=True)
    # 未结束任务（中断的子任务 / 未知结果命令）
    if rt.activity is not None:
        try:
            for t in rt.activity.tasks():
                if t.get("status") in ("interrupted", "running", "queued"):
                    out["needs_attention"] = True
                    out["items"].append({
                        "kind": "task", "status": t.get("status"),
                        "text": f"子任务「{t.get('name') or t.get('id')}」上次未正常结束",
                    })
        except Exception:
            pass
    cm = _command_manager(rt)
    if cm is not None:
        try:
            for rec in cm.list_records():
                if rec.status in ("outcome_unknown", "interrupted", "cancelling"):
                    out["needs_attention"] = True
                    out["items"].append({
                        "kind": "command", "status": rec.status,
                        "text": f"后台命令 {rec.task_id} 结果未知或未结束，不自动重放",
                    })
        except Exception:
            pass
    return out


# ── M7 AC-43: 运行资源监测与手动释放 ───────────────────────────────────


@app.get("/api/runtime/resources")
def runtime_resources():
    reg = _registry()
    rows = []
    for key, ws in reg.workspaces.items():
        sessions = []
        for rt in reg.sessions.values():
            if rt.workspace is not ws:
                continue
            sessions.append({
                "id": rt.session_id, "running": rt.running,
                "occupied": rt.execution_state().get("occupied", False),
            })
        mcp_count = len(getattr(ws.mcp_manager, "_clients", {}) or {}) if ws.mcp_manager else 0
        rows.append({
            "key": key, "workspace": str(ws.work_dir),
            "sessions": sessions,
            "session_count": len(sessions),
            "busy_count": sum(1 for s in sessions if s["occupied"]),
            "mcp_count": mcp_count,
        })
    return {
        "workspaces": rows,
        "workspace_count": len(rows),
        "session_count": sum(r["session_count"] for r in rows),
        "max_concurrent_runs": reg.max_concurrent_runs,
    }


@app.post("/api/runtime/release-preview")
def runtime_release_preview(body: dict):
    """释放预览：逐会话/工作区核对占用，列出可释放项与受保护项。"""
    reg = _registry()
    body = body or {}
    workspace = str(body.get("workspace") or "").strip()
    session_id = str(body.get("session_id") or "").strip()
    items = []
    if session_id:
        rt = reg.session(session_id)
        if rt is None:
            raise HTTPException(404, "会话未打开")
        items.append(_release_item(rt))
    elif workspace:
        key = reg._key(workspace)
        ws = reg.workspaces.get(key)
        if ws is None:
            raise HTTPException(404, "工作区未打开")
        for rt in list(reg.sessions.values()):
            if rt.workspace is ws:
                items.append(_release_item(rt))
    return {"items": items,
            "releasable": [i for i in items if i["releasable"]],
            "protected": [i for i in items if not i["releasable"]]}


def _release_item(rt) -> dict:
    state = rt.execution_state()
    releasable = not state.get("occupied")
    reasons = []
    if state.get("main_running"):
        reasons.append("主任务运行中")
    if state.get("background_agent_count"):
        reasons.append("后台子 Agent 运行中")
    if state.get("background_command_count"):
        reasons.append("后台命令运行中")
    if state.get("memory_task_count"):
        reasons.append("记忆提取进行中")
    if state.get("active_upload_count"):
        reasons.append("附件上传中")
    if state.get("pending_approval_count") or state.get("pending_plan_count"):
        reasons.append("等待审批/计划决定")
    if state.get("queued_message_count"):
        reasons.append("有排队消息")
    if state.get("uncertain_task_count"):
        reasons.append("存在结果未知任务")
    return {"session_id": rt.session_id, "releasable": releasable, "reasons": reasons}


@app.post("/api/runtime/release")
async def runtime_release(body: dict):
    """释放空闲运行时：仅空闲会话；工作区空闲时同时关闭 MCP 连接。"""
    reg = _registry()
    if reg.writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    body = body or {}
    workspace = str(body.get("workspace") or "").strip()
    session_id = str(body.get("session_id") or "").strip()
    released_sessions = 0
    if session_id:
        rt = reg.session(session_id)
        if rt is None:
            raise HTTPException(404, "会话未打开")
        if not _release_item(rt)["releasable"]:
            raise HTTPException(409, "会话仍有任务占用，拒绝释放")
        await _release_session(rt)
        released_sessions = 1
    elif workspace:
        key = reg._key(workspace)
        ws = reg.workspaces.get(key)
        if ws is None:
            raise HTTPException(404, "工作区未打开")
        for rt in list(reg.sessions.values()):
            if rt.workspace is ws and _release_item(rt)["releasable"]:
                await _release_session(rt)
                released_sessions += 1
        busy = any(rt.workspace is ws and not _release_item(rt)["releasable"]
                   for rt in reg.sessions.values())
        if not busy and ws.mcp_manager is not None:
            try:
                await ws.mcp_manager.shutdown()
            except Exception:
                logger.warning("MCP shutdown on release failed", exc_info=True)
            ws.mcp_manager = None
    return {"ok": True, "released_sessions": released_sessions}


async def _release_session(rt) -> None:
    """关闭一个空闲会话的运行实例（保留全部磁盘历史，下次惰性重开）。"""
    try:
        if rt.events is not None and not rt.events.done:
            rt.events.close()
    except Exception:
        pass
    rt.events = None
    rt.run_task = None
    _registry().sessions.pop(rt.session_id, None)
    for alias, target in list(_registry()._aliases.items()):
        if target == rt.session_id:
            _registry()._aliases.pop(alias, None)
    if rt.activity is not None:
        try:
            rt.activity.close()
        except Exception:
            pass
        rt.activity = None


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, session_id: str):
    rt = _session_or_error(session_id)
    store = rt.activity
    if store is not None and store.cancel(task_id):
        return {"ok": True, "kind": "agent"}
    manager = _command_manager(rt)
    if manager is not None and manager.get(task_id) is not None:
        try:
            stop_result = await manager.stop(task_id)
        except KeyError:
            raise HTTPException(404, "任务不存在或已清理") from None
        rec = manager.get(task_id)
        status = rec.status if rec else "unknown"
        if status == "cancelling" and stop_result == "unknown":
            status = "outcome_unknown"
        return {"ok": True, "kind": "command", "status": status,
                "stop_result": stop_result}
    raise HTTPException(409, "任务已结束或不支持单独停止")


@app.get("/api/tasks/{task_id}/output")
async def task_output(task_id: str, session_id: str, cursor: int | None = None,
                      limit: int | None = None):
    rt = _session_or_error(session_id)
    manager = _command_manager(rt)
    if manager is None or manager.get(task_id) is None:
        raise HTTPException(404, "任务不存在或已清理")
    return manager.read_output(task_id, cursor=cursor, limit=limit)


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
    commands = _command_rows(rt)
    if rt.activity:
        return {"tasks": list(rt.activity.tasks()) + commands}
    manager = getattr(rt.agent, "_task_manager", None)
    if manager is None:
        return {"tasks": commands}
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
    return {"tasks": tasks + commands}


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
    plan = _plan_payload(rt)
    preference = plan.get("previous_permission_mode") or ""
    if not preference:
        preference = checker.mode.value if checker else "default"
        if preference == "plan":
            preference = "default"
    return {
        "mode": checker.mode.value if checker else "default",
        "plan_mode": bool(getattr(rt.agent, "_plan_mode", False)),
        "preference": preference,
        "plan": plan,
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
    # 权限偏好持久化(.meta):重启/恢复后各会话仍记得自己的选择
    if rt.session is not None:
        rt.session.meta.permission_mode = mode
        rt.workspace.session_manager.set_permission_mode(rt.session_id, mode)
    if getattr(rt.agent, "_plan_mode", False):
        # 计划阶段只更新普通权限偏好，不覆盖严格只读状态
        rt.agent._plan_previous_mode = PermissionMode(mode)
        store = rt.agent._get_plan_store() if hasattr(rt.agent, "_get_plan_store") else None
        if store is not None and rt.agent._plan_id:
            rec = store.load(rt.agent._plan_id)
            if rec is not None:
                rec.previous_permission_mode = mode
                store.save(rec)
        _persist_plan(rt)
        return {"ok": True, "mode": "plan", "plan_mode": True, "preference": mode}
    if checker is not None:
        checker.mode = PermissionMode(mode)
    return {"ok": True, "mode": mode, "plan_mode": False, "preference": mode}


@app.get("/api/sessions/{session_id}/plan")
def plan_state(session_id: str):
    return _plan_payload(_session_or_error(session_id))


@app.post("/api/sessions/{session_id}/plan/enter")
def plan_enter(session_id: str):
    return _handle_plan_command(_session_or_error(session_id), "/plan", "")


@app.post("/api/sessions/{session_id}/plan/exit")
def plan_exit(session_id: str):
    return _handle_plan_command(_session_or_error(session_id), "/exit-plan", "")


@app.get("/api/sessions/{session_id}/plans")
def plan_history(session_id: str):
    rt = _session_or_error(session_id)
    from archcode.plans import PlanStore
    workspace = rt.workspace
    if getattr(workspace, "session_manager", None) is None:
        return {"plans": []}
    store = PlanStore(workspace.work_dir)
    return {"plans": [rec.to_dict() for rec in store.list(session_id)]}


@app.get("/api/sessions/{session_id}/plans/{plan_id}")
def plan_detail(session_id: str, plan_id: str):
    rt = _session_or_error(session_id)
    store = _plan_store_for(rt)
    rec = store.load(plan_id)
    if rec is None or (rec.session_id and rec.session_id != rt.session_id):
        raise HTTPException(404, "计划不存在")
    data = rec.to_dict()
    data["body"] = store.read_body(plan_id) or ""
    data["plan_path"] = str(store.body_path(plan_id))
    return data


def _record_body_valid(store, rec) -> tuple[str, str]:
    """Return (current body, current hash) for the submitted record."""
    from archcode.plans import plan_content_hash
    body = store.read_body(rec.plan_id)
    if body is None:
        return "", ""
    return body, plan_content_hash(body, rec)


@app.post("/api/sessions/{session_id}/plan/decision")
async def plan_decision(session_id: str, body: dict):
    """Approve / request revision / defer a submitted plan.

    With an in-flight SubmitPlan HITL request the decision resolves the wait;
    after a restart or abort (no waiting tool call) the server applies the
    decision itself and starts a new run for approve/revise actions.
    """
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt = _session_or_error(session_id)
    from archcode.plans import APPROVED, DRAFTING, PAUSED, REVIEW, now_ms
    action = str((body or {}).get("action") or "").strip().lower()
    feedback = str((body or {}).get("feedback") or "").strip()
    if action not in ("approve", "revise", "defer"):
        raise HTTPException(400, "未知计划决定")
    if len(feedback) > 4000:
        raise HTTPException(400, "反馈内容过长")
    payload = _plan_payload(rt)
    plan_id = str((body or {}).get("plan_id") or payload.get("plan_id") or "")
    store = _plan_store_for(rt)
    rec = store.load(plan_id)
    if rec is None or (rec.session_id and rec.session_id != rt.session_id):
        raise HTTPException(404, "计划不存在")
    revision = (body or {}).get("revision")
    if revision is not None:
        try:
            revision = int(revision)
        except (TypeError, ValueError):
            raise HTTPException(400, "计划修订号无效") from None
        if revision != rec.revision:
            raise HTTPException(409, "计划已更新，请刷新后重新审阅")
    agent = rt.agent
    pending = _find_plan_permission(rt, plan_id)
    stamp = now_ms()
    if pending is not None:
        rid, perm_payload = pending
        if action == "approve":
            _, current_hash = _record_body_valid(store, rec)
            if not rec.content_hash or current_hash != rec.content_hash:
                raise HTTPException(409, "计划文件在提交后已被修改，旧批准请求已失效，请重新提交计划")
        if not rt.running:
            raise HTTPException(409, "计划审阅请求已失效")
        STATE.resolve_permission(rid, {"action": action, "feedback": feedback})
        return {"ok": True, "action": action, "mode": "resolved", "pending": True,
                "plan": _plan_payload(rt)}

    # No in-flight HITL request: apply the decision directly (restart / abort path).
    # While a run is active the decision must go through the waiting tool call;
    # this also prevents double approval from starting two implementations.
    if rt.running:
        raise HTTPException(409, "计划审阅正在处理或当前任务正在执行，请稍候")
    if rec.status not in ("review", "drafting", "paused"):
        raise HTTPException(409, "当前计划没有待处理的审阅请求")
    body_text, current_hash = _record_body_valid(store, rec)
    if action == "approve":
        if rec.status != "review" or not rec.content_hash or current_hash != rec.content_hash:
            raise HTTPException(409, "计划内容已变化或尚未提交，请重新提交计划后再批准")
        if getattr(agent, "_plan_mode", False) and getattr(agent, "_plan_id", "") != plan_id:
            raise HTTPException(409, "当前计划与活动计划不一致")
        rec.status = APPROVED
        rec.approved_at = stamp
        rec.decision = {"action": "approve", "feedback": feedback, "at": stamp}
        store.save(rec)
        if getattr(agent, "_plan_mode", False):
            agent.exit_plan(status="approved")
        else:
            agent._plan_id = plan_id
            agent._plan_path = store.body_path(plan_id)
            agent._plan_state = "approved"
        _persist_plan(rt)
        run_id = _start_plan_run(rt, _plan_execution_message(rec, resume=False, changed=False))
        return {"ok": True, "action": "approve", "started": True, "mode": "started",
                "run_id": run_id, "session_id": rt.session_id, "plan": _plan_payload(rt)}
    if action == "revise":
        if rec.status == "drafting":
            raise HTTPException(409, "计划正在修改中，请等待模型重新提交")
        rec.status = DRAFTING
        rec.decision = {"action": "revise", "feedback": feedback, "at": stamp}
        store.save(rec)
        if not getattr(agent, "_plan_mode", False):
            agent.enter_plan(session_id=rt.session_id, plan_id=plan_id, state="review")
        agent._plan_state = DRAFTING
        _persist_plan(rt)
        if feedback:
            text = (
                f"用户对计划的修改意见：\n{feedback}\n\n"
                f"请保持计划模式只读，修改计划文件 {store.body_path(plan_id)}，"
                "完成后再次调用 SubmitPlan 提交审阅。"
            )
        else:
            text = ("用户希望修改计划。请先询问具体修改意见，然后在计划模式下修改计划文件并再次调用 SubmitPlan 提交审阅。")
        run_id = _start_plan_run(rt, text)
        return {"ok": True, "action": "revise", "started": True, "mode": "started",
                "run_id": run_id, "session_id": rt.session_id, "plan": _plan_payload(rt)}
    # defer
    rec.status = PAUSED
    rec.decision = {"action": "defer", "feedback": feedback, "at": stamp}
    store.save(rec)
    if getattr(agent, "_plan_mode", False):
        agent.exit_plan(status="paused")
    else:
        agent._plan_state = "paused"
    _persist_plan(rt)
    return {"ok": True, "action": "defer", "started": False, "mode": "deferred",
            "plan": _plan_payload(rt)}


@app.post("/api/sessions/{session_id}/plans/{plan_id}/resume")
async def plan_resume(session_id: str, plan_id: str):
    """Resume a paused plan: deferred plans return to review; interrupted
    executions continue implementation after re-checking the plan file."""
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt = _session_or_error(session_id)
    from archcode.plans import EXECUTING, REVIEW
    store = _plan_store_for(rt)
    rec = store.load(plan_id)
    if rec is None or (rec.session_id and rec.session_id != rt.session_id):
        raise HTTPException(404, "计划不存在")
    if rec.status != "paused":
        raise HTTPException(409, "只有已暂停的计划可以继续")
    agent = rt.agent
    if rec.approved_at is None:
        # Deferred before approval: reopen review in read-only plan mode.
        rec.status = REVIEW
        rec.decision = None
        store.save(rec)
        if not getattr(agent, "_plan_mode", False):
            agent.enter_plan(session_id=rt.session_id, plan_id=plan_id, state="review")
        else:
            agent._plan_state = REVIEW
        _persist_plan(rt)
        return {"ok": True, "resumed": "review", "started": False, "plan": _plan_payload(rt)}
    if rt.running:
        raise HTTPException(409, "当前任务正在执行，请先停止或等待结束后再操作")
    _, current_hash = _record_body_valid(store, rec)
    changed = bool(rec.content_hash) and current_hash != rec.content_hash
    rec.status = EXECUTING
    store.save(rec)
    if getattr(agent, "_plan_mode", False):
        agent.exit_plan(status="executing")
    agent._plan_id = plan_id
    agent._plan_path = store.body_path(plan_id)
    agent._plan_state = "executing"
    _persist_plan(rt)
    run_id = _start_plan_run(rt, _plan_execution_message(rec, resume=True, changed=changed))
    return {"ok": True, "resumed": "executing", "started": True, "changed": changed,
            "run_id": run_id, "session_id": rt.session_id, "plan": _plan_payload(rt)}


# ── M6 AC-29: deliverables / artifacts ────────────────────────────────


def _artifact_store(rt):
    from archcode.artifacts import ArtifactStore
    return ArtifactStore(rt.workspace.work_dir)


def _collect_turn_artifacts(rt, turn) -> None:
    """Collect declared deliverables after a successful user turn."""
    from archcode.artifacts import ArtifactStore
    events = turn.events()
    if any(e.get("kind") == "start" and e.get("restore") for e in events):
        return
    if getattr(rt, "session", None) is None:
        return
    store = ArtifactStore(rt.workspace.work_dir)
    added: list[dict] = []
    final_text = ""
    for message in reversed(getattr(rt.conversation, "history", [])):
        if getattr(message, "role", "") == "assistant" and (message.content or "").strip():
            final_text = message.content or ""
            break
    added += store.collect_from_reply(rt.session_id, final_text, turn_id=turn.id)
    starts = [e.get("ts") for e in events
              if e.get("kind") == "start" and isinstance(e.get("ts"), (int, float))]
    since = float(starts[0]) if starts else time.time()
    added += store.collect_build_outputs(rt.session_id, turn.changes(), since, turn_id=turn.id)
    if added and rt.events is not None and not rt.events.done:
        try:
            rt.events.publish({"type": "artifact_added", "count": len(added)})
        except Exception:
            pass


@app.get("/api/sessions/{session_id}/artifacts")
def session_artifacts(session_id: str):
    rt = _session_or_error(session_id)
    return {"artifacts": _artifact_store(rt).list(rt.session_id)}


@app.get("/api/turns/{tid}/artifacts")
def turn_artifacts(tid: str, session_id: str):
    rt, _ = _turn(session_id, tid)
    rows = [r for r in _artifact_store(rt).list(rt.session_id) if r.get("turn_id") == tid]
    return {"artifacts": rows}


@app.post("/api/turns/{tid}/artifacts")
async def add_turn_artifact(tid: str, session_id: str, body: dict):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt, _ = _turn(session_id, tid)
    path = str((body or {}).get("path") or "").strip()
    worktree = str((body or {}).get("worktree") or "").strip()
    if not path:
        raise HTTPException(400, "缺少文件路径")
    rec = _artifact_store(rt).add(rt.session_id, path, turn_id=tid, source="user", worktree=worktree)
    if rec is None:
        raise HTTPException(400, "无法添加：文件不存在、不在当前工作区内或属于敏感目录")
    return {"ok": True, "artifact": rec}


@app.get("/api/artifacts/{artifact_id}/content")
def artifact_content(artifact_id: str, session_id: str, download: bool = False):
    rt = _session_or_error(session_id)
    found = _artifact_store(rt).resolve(rt.session_id, artifact_id)
    if found is None:
        raise HTTPException(404, "交付物不存在、已失效或工作树不可用")
    target, rec, _status = found
    from fastapi.responses import FileResponse
    from archcode.artifacts import media_type
    ext = target.suffix.lower()
    media = media_type(ext, download=download)
    headers = {
        "X-Content-Type-Options": "nosniff",
        # 静态预览统一限制为无脚本沙箱
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; sandbox",
        "Cache-Control": "no-store",
    }
    try:
        return FileResponse(str(target), media_type=media, headers=headers,
                            filename=rec.get("name") if download else None,
                            content_disposition_type="attachment" if download else "inline")
    except TypeError:
        return FileResponse(str(target), media_type=media, headers=headers)


@app.delete("/api/artifacts/{artifact_id}")
async def remove_artifact(artifact_id: str, session_id: str):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    rt = _session_or_error(session_id)
    if not _artifact_store(rt).remove(rt.session_id, artifact_id):
        raise HTTPException(404, "交付物记录不存在")
    return {"ok": True}


@app.get("/api/history-ref/status")
def history_ref_status(session_id: str, source: str, offset: int):
    """Check whether a previously sent history reference's source still exists."""
    rt = _session_or_error(session_id)
    from archcode.history_search import reference_status
    return reference_status(rt.workspace.work_dir, source, offset)


# ── M6 AC-30: per-project history search authorization ─────────────────


@app.get("/api/settings/history-search")
def history_search_get(workspace: str):
    ws = _registered_workspace(workspace)
    from archcode.history_search import is_authorized
    return {"enabled": is_authorized(ws.work_dir), "workspace": str(ws.work_dir)}


@app.put("/api/settings/history-search")
async def history_search_put(body: dict):
    if _registry().writes_frozen:
        raise HTTPException(409, "数据迁移期间无法修改")
    ws = _registered_workspace(str((body or {}).get("workspace") or ""))
    enabled = bool((body or {}).get("enabled"))
    from archcode.history_search import set_authorized
    if not set_authorized(ws.work_dir, enabled):
        raise HTTPException(500, "无法保存历史会话检索授权")
    return {"ok": True, "enabled": enabled}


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
            "role_model": __import__("archcode.operations", fromlist=["role_model"]).role_model(ws.work_dir, d.agent_type),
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
    return {"ok": True, "path": str(path), "restart_required": False}


@app.delete("/api/agents/{scope}/{agent_type}")
async def api_agents_delete(scope: str, agent_type: str, workspace: str | None = None):
    if not _AGENT_NAME_RE.match(agent_type or ""):
        raise HTTPException(400, "名称不合法")
    _workspace_or_error(workspace)
    scope_dir = _agents_dir_for(workspace, scope).resolve()
    target = (scope_dir / f"{agent_type}.md").resolve()
    if not target.is_relative_to(scope_dir):
        raise HTTPException(400, "只能删除当前作用域目录内的定义")
    if not target.is_file():
        raise HTTPException(404, f"当前作用域内未找到定义（内置或被上层遮蔽的定义不可在此删除）: {agent_type}")
    target.unlink()
    log.info("agent definition deleted: %s", target)
    return {"ok": True, "restart_required": False}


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


def _file_version(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "missing"


def _valid_http_url(value: object) -> bool:
    from urllib.parse import urlparse

    try:
        u = urlparse(str(value or ""))
        return u.scheme in ("http", "https") and bool(u.netloc) and not u.username and not u.password
    except ValueError:
        return False


def _validate_mcp_items(items: list) -> None:
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise HTTPException(400, "mcp_servers 条目必须是对象")
        name = str(item.get("name") or "").strip()
        if not name or any(ch.isspace() for ch in name) or len(name) > 64:
            raise HTTPException(400, "MCP 名称不能为空、含空白或超过 64 字符")
        if name in seen:
            raise HTTPException(400, f"mcp_servers 名称重复: {name}")
        seen.add(name)
        command = item.get("command")
        url = item.get("url")
        if bool(command) == bool(url):
            raise HTTPException(400, f"{name}: 必须且只能配置 command(stdio) 或 url(HTTP) 之一")
        if url and not _valid_http_url(url):
            raise HTTPException(400, f"{name}: url 必须是不含账号密码的 http/https 地址")
        args = item.get("args")
        if args is not None and (not isinstance(args, list) or any(not isinstance(a, str) for a in args)):
            raise HTTPException(400, f"{name}: args 必须是字符串数组")
        for field_name in ("env", "headers"):
            val = item.get(field_name)
            if val is not None and (
                not isinstance(val, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in val.items())
            ):
                raise HTTPException(400, f"{name}: {field_name} 必须是字符串键值对象")
        if "enabled" in item and not isinstance(item["enabled"], bool):
            raise HTTPException(400, f"{name}: enabled 必须是布尔值")


@app.get("/api/settings/{scope}")
def api_settings_get(scope: str, workspace: str | None = None):
    path = _scope_path(scope, Path.cwd() if scope == "user" else _settings_workspace(workspace))
    if not path.exists():
        return {"path": str(path), "data": {}, "exists": False, "version": "missing"}
    try:
        data = _yaml.load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(400, "config.yaml 解析失败，请检查 YAML 格式") from exc
    return {"path": str(path), "data": data if data is not None else {}, "exists": True, "version": _file_version(path)}


@app.put("/api/settings/{scope}")
def api_settings_put(scope: str, body: dict, workspace: str | None = None):
    path = _scope_path(scope, Path.cwd() if scope == "user" else _settings_workspace(workspace))
    key = (body or {}).get("key")
    items = (body or {}).get("items")
    if key not in ("providers", "mcp_servers", "hooks") or not isinstance(items, list):
        raise HTTPException(400, "body must be {key, items}")
    expected_version = (body or {}).get("version")
    current_version = _file_version(path)
    if expected_version and expected_version != current_version:
        raise HTTPException(409, "配置已被其他窗口修改，请重新加载最新配置后合并草稿（草稿未写入）")
    if key == "mcp_servers":
        _validate_mcp_items(items)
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
    tmp_path = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        tmp_path.write_text(buf.getvalue(), encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    new_version = _file_version(path)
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
    return {"ok": True, "path": str(path), "version": new_version, "restart_required": restart_required}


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
        if sk is not None and getattr(rt, "running", False):
            sk._pending_scan = True
        elif sk is not None:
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


# ── 设置中心扩展：技能管理/导入、MCP 预览测试、Hook 模拟、项目指令只读 ────────


@app.get("/api/skills/manage")
def api_skills_manage(workspace: str):
    from archcode.skills.manage import scan_inventory

    ws = _workspace_or_error(workspace)
    items, diagnostics = scan_inventory(ws.work_dir)
    return {"items": items, "diagnostics": diagnostics, "project_name": Path(ws.work_dir).name}


@app.get("/api/skills/detail")
def api_skills_detail(workspace: str, id: str):
    from archcode.skills.manage import get_detail

    ws = _workspace_or_error(workspace)
    try:
        return get_detail(ws.work_dir, id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


@app.get("/api/skills/preview")
def api_skills_preview(workspace: str, id: str, file: str = ""):
    from archcode.skills.manage import preview_file

    ws = _workspace_or_error(workspace)
    try:
        return preview_file(ws.work_dir, id, file)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


@app.put("/api/skills/enabled")
def api_skills_enabled(workspace: str, body: dict):
    from archcode.skills.manage import change_enabled

    ws = _workspace_or_error(workspace)
    sid = str((body or {}).get("id") or "")
    try:
        result = change_enabled(ws.work_dir, sid, bool((body or {}).get("enabled")),
                                project_only=body.get("project_only") is True)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    # 每轮开始时检查状态，避免在后台线程改写运行中的工具表与对话。

    return result


@app.post("/api/skills/import/preview")
async def api_skills_import_preview(workspace: str, request: Request):
    from archcode.skills.importing import ImportValidationError, preview_import

    ws = _workspace_or_error(workspace)
    form = await request.form()
    uploads = [v for v in form.getlist("files") if hasattr(v, "read")]
    raw_paths = [str(v) for v in form.getlist("paths")]
    scope = str(form.get("scope") or "project")
    if not uploads:
        raise HTTPException(400, "未选择导入文件")
    if len(uploads) > 500:
        raise HTTPException(400, "单次导入文件数量不能超过 500")
    payloads: list[bytes] = []
    for upload in uploads:
        data = await upload.read(32 * 1024 * 1024 + 1)
        if len(data) > 32 * 1024 * 1024:
            raise HTTPException(400, "文件超过大小上限")
        payloads.append(data)
    try:
        return preview_import(ws.work_dir, payloads, raw_paths, scope)
    except ImportValidationError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/skills/import/confirm")
def api_skills_import_confirm(workspace: str, body: dict):
    from archcode.skills.importing import (
        ImportConflictError,
        ImportValidationError,
        confirm_import,
    )

    ws = _workspace_or_error(workspace)
    try:
        return confirm_import(
            ws.work_dir,
            str((body or {}).get("token") or ""),
            str((body or {}).get("scope") or "project"),
            bool((body or {}).get("overwrite")),
        )
    except ImportConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ImportValidationError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/skills/import/cancel")
def api_skills_import_cancel(workspace: str, body: dict):
    from archcode.skills.importing import cancel_import

    ws = _workspace_or_error(workspace)
    cancel_import(ws.work_dir, str((body or {}).get("token") or ""))
    return {"ok": True}


@app.get("/api/skills/attachment-match")
def api_skills_attachment_match(workspace: str, ext: str, attachment_id: str = "", session_id: str = ""):
    from archcode.skills.manage import attachment_match

    ws = _workspace_or_error(workspace)
    try:
        return attachment_match(ws.work_dir, ext, attachment_id=attachment_id or None, session_id=session_id or None)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _check_not_migrating():
    if _registry().writes_frozen:
        raise HTTPException(409, "数据目录正在迁移或即将重启，暂不能修改运行环境或绑定")


@app.get("/api/skills/bindings")
def api_skills_bindings_get(workspace: str):
    from archcode.skills.bindings import get_bindings, BindingError

    ws = _workspace_or_error(workspace)
    try:
        return get_bindings(ws.work_dir)
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.put("/api/skills/bindings")
def api_skills_bindings_put(workspace: str, body: dict):
    from archcode.skills.bindings import set_binding, BindingConflict, BindingError, entry_identity
    from archcode.skills.manage import decode_skill_id

    ws = _workspace_or_error(workspace)
    body = body or {}
    ext = str(body.get("ext") or "")
    source = str(body.get("source") or "")
    entry = str(body.get("entry") or "")
    skill_id = str(body.get("skill_id") or "")
    if skill_id:
        try:
            path = decode_skill_id(ws.work_dir, skill_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        found_src = ""
        for s, d in SkillLoader(ws.work_dir)._layer_dirs():
            if path.is_relative_to(d.resolve()):
                found_src = s
                break
        if not found_src:
            raise HTTPException(400, "技能来源目录无效")
        source = found_src
        entry = entry_identity(ws.work_dir, path, source)
    expected_sha = body.get("sha256")
    if not expected_sha and skill_id:
        import hashlib as _hl
        expected_sha = _hl.sha256(path.read_bytes()).hexdigest()
    try:
        rev = int(body.get("revision", 0))
        res = set_binding(
            ws.work_dir, ext, source, entry,
            expected_revision=rev, expected_sha256=expected_sha,
            confirm_changed=bool(body.get("confirm_changed")),
        )
        from archcode.skills.runtime_env import link_skills_to_env
        b_rec = (res.get("bindings") or {}).get(ext)
        if b_rec and b_rec.get("name"):
            link_skills_to_env(ws.work_dir, [b_rec["name"]])
        return res
    except BindingConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/skills/bindings")
def api_skills_bindings_delete(workspace: str, ext: str, revision: int = 0):
    from archcode.skills.bindings import remove_binding, BindingConflict, BindingError

    ws = _workspace_or_error(workspace)
    try:
        return remove_binding(ws.work_dir, ext, revision)
    except BindingConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/sessions/{session_id}/attachment-skill-choice")
def api_attachment_skill_choice(session_id: str, body: dict):
    from archcode.attachments.store import Store
    from archcode.skills.bindings import set_session_choice, BindingError, entry_identity
    from archcode.skills.manage import decode_skill_id

    rt = _session_or_error(session_id)
    body = body or {}
    att_id = str(body.get("attachment_id") or "")
    action = str(body.get("action") or "")
    try:
        Store(rt.workspace.work_dir).resolve(rt.session_id, [att_id])
    except ValueError:
        raise HTTPException(400, "附件不属于该会话或已失效") from None
    target = None
    if action == "choose":
        sid = str(body.get("skill_id") or "")
        try:
            path = decode_skill_id(rt.workspace.work_dir, sid)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        from archcode.skills.loader import SkillLoader
        src = ""
        for s, d in SkillLoader(rt.workspace.work_dir)._layer_dirs():
            if path.is_relative_to(d.resolve()):
                src = s
                break
        target = {"source": src, "entry": entry_identity(rt.workspace.work_dir, path, src), "name": path.stem if path.name != "SKILL.md" else path.parent.name}
    try:
        set_session_choice(session_id, att_id, action, target)
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "choice": action, "target": target}


# ── 技能隔离运行环境与依赖检测/受控安装 ─────────────────────────────


@app.get("/api/skill-envs/interpreters")
def api_skill_envs_interpreters():
    from archcode.skills.runtime_env import discover_interpreters

    return {"interpreters": discover_interpreters()}


@app.post("/api/skill-envs/validate-interpreter")
def api_skill_envs_validate(body: dict):
    from archcode.skills.runtime_env import validate_interpreter, EnvError

    try:
        return {"ok": True, "interpreter": validate_interpreter(str((body or {}).get("path") or ""))}
    except EnvError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/skill-envs/status")
def api_skill_envs_status(workspace: str):
    from archcode.skills.runtime_env import get_env_status, EnvError

    ws = _workspace_or_error(workspace)
    try:
        return get_env_status(ws.work_dir)
    except EnvError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/skill-envs/recipes")
def api_skill_envs_recipes():
    from archcode.skills.deps import RECIPES

    return {"recipes": [
        {k: r.get(k) for k in ("id", "title", "installable", "formats", "packages", "scope")}
        for r in RECIPES.values()
    ]}


@app.post("/api/skill-envs/prepare")
async def api_skill_envs_prepare(body: dict):
    from archcode.skills.runtime_env import create_isolated_env, link_skills_to_env, get_env_status, EnvError
    from archcode.skills.bindings import get_bindings
    from archcode.skills.installer import rebuild_environment

    _check_not_migrating()
    body = body or {}
    workspace = str(body.get("workspace") or "")
    ws = _workspace_or_error(workspace)
    try:
        if body.get("rebuild"):
            return await asyncio.to_thread(rebuild_environment, ws.work_dir)
        interpreter = str(body.get("interpreter") or "")
        result = await asyncio.to_thread(create_isolated_env, ws.work_dir, interpreter)
        # 已绑定的技能自动关联到环境
        b = get_bindings(ws.work_dir).get("bindings") or {}
        names = [v["name"] for v in b.values() if v.get("name")]
        if names:
            link_skills_to_env(ws.work_dir, names)
        return {"ok": True, **result, "status": get_env_status(ws.work_dir)}
    except EnvError as exc:
        msg = str(exc)
        status = 409 if ("正在执行" in msg or "并发" in msg or "已变化" in msg or "过期" in msg) else 400
        raise HTTPException(status, msg) from exc


@app.post("/api/skill-envs/link-skill")
def api_skill_envs_link(body: dict):
    from archcode.skills.runtime_env import link_skills_to_env

    _check_not_migrating()
    body = body or {}
    ws = _workspace_or_error(str(body.get("workspace") or ""))
    name = str(body.get("skill_name") or "").strip()
    if name:
        link_skills_to_env(ws.work_dir, [name])
    return {"ok": True}


@app.post("/api/skills/deps-check")
def api_skills_deps_check(workspace: str, body: dict):
    from archcode.skills.deps import requirements_from_names, requirements_for_recipe, summary_for_environment, RECIPES
    from archcode.skills.manage import _parse_at, decode_skill_id

    ws = _workspace_or_error(workspace)
    body = body or {}
    sid = str(body.get("skill_id") or "")
    try:
        path = decode_skill_id(ws.work_dir, sid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    m, _ = _parse_at(path, ws.work_dir)
    reqs = requirements_from_names(list(m.requires) if m else [])
    req_keys = {r["key"] for r in reqs}
    selected_recipes = []
    for rid in body.get("recipe_ids") or []:
        if rid not in RECIPES:
            raise HTTPException(400, f"未知配方: {rid}")
        selected_recipes.append(rid)
        for r in requirements_for_recipe(rid):
            if r["key"] not in req_keys:
                reqs.append(r)
                req_keys.add(r["key"])
    return {
        "skill_name": m.name if m else "",
        "skill_sha256": m.checksum if m else "",
        "recipes_checked": selected_recipes,
        "env": summary_for_environment(ws.work_dir, reqs),
    }


@app.post("/api/skill-envs/install/preview")
def api_skill_envs_install_preview(body: dict):
    from archcode.skills.installer import preview_install
    from archcode.skills.runtime_env import EnvError

    ws = _workspace_or_error(str((body or {}).get("workspace") or ""))
    try:
        return preview_install(ws.work_dir, str((body or {}).get("recipe_id") or ""))
    except EnvError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/skill-envs/install")
def api_skill_envs_install_start(body: dict):
    from archcode.skills.installer import confirm_and_start_install
    from archcode.skills.runtime_env import EnvError

    _check_not_migrating()
    ws = _workspace_or_error(str((body or {}).get("workspace") or ""))
    try:
        return confirm_and_start_install(ws.work_dir, str((body or {}).get("token") or ""))
    except EnvError as exc:
        msg = str(exc)
        status = 409 if ("并发" in msg or "已变化" in msg or "过期" in msg or "正在执行" in msg) else 400
        raise HTTPException(status, msg) from exc


@app.get("/api/skill-envs/install/status")
def api_skill_envs_install_status(workspace: str):
    from archcode.skills.installer import get_install_status

    ws = _workspace_or_error(workspace)
    return get_install_status(ws.work_dir)


@app.post("/api/skill-envs/install/cancel")
def api_skill_envs_install_cancel(body: dict):
    from archcode.skills.installer import cancel_install

    ws = _workspace_or_error(str((body or {}).get("workspace") or ""))
    return cancel_install(ws.work_dir, str((body or {}).get("job_id") or "") or None)


@app.post("/api/skill-envs/cleanup")
def api_skill_envs_cleanup(body: dict):
    from archcode.skills.installer import cleanup_inactive_envs
    from archcode.skills.runtime_env import EnvError

    _check_not_migrating()
    body = body or {}
    ws = _workspace_or_error(str(body.get("workspace") or ""))
    try:
        return cleanup_inactive_envs(
            ws.work_dir, confirm=bool(body.get("confirm")),
            preview_token=body.get("token"), ids=body.get("ids"),
        )
    except EnvError as exc:
        msg = str(exc)
        status = 409 if ("过期" in msg or "变化" in msg or "正在执行" in msg) else 400
        raise HTTPException(status, msg) from exc


# 供绑定端点使用的 loader 导入
from archcode.skills.loader import SkillLoader  # noqa: E402


def _mcp_import_object_pairs(pairs):
    seen = {}
    for k, v in pairs:
        if k in seen:
            seen[f"__dup__{k}"] = v
        else:
            seen[k] = v
    return seen


@app.post("/api/mcp/import-preview")
def api_mcp_import_preview(body: dict):
    from urllib.parse import urlparse

    text = str((body or {}).get("text") or "")
    scope = str((body or {}).get("scope") or "project")
    workspace = str((body or {}).get("workspace") or "")
    if len(text) > 256 * 1024:
        raise HTTPException(400, "JSON 文本过大")
    if scope not in ("user", "project"):
        raise HTTPException(400, "作用域只能是 user 或 project")
    existing_names: set[str] = set()
    if workspace:
        ws = _workspace_or_error(workspace)
        p = _scope_path(scope, ws.work_dir)
        if p.exists():
            data = _yaml.load(p.read_text(encoding="utf-8")) or {}
            for item in (data.get("mcp_servers") or []):
                if isinstance(item, dict) and item.get("name"):
                    existing_names.add(str(item["name"]))

    try:
        parsed = json.loads(text, object_pairs_hook=_mcp_import_object_pairs)
    except ValueError:
        raise HTTPException(400, "JSON 格式无效，请检查语法") from None

    if not isinstance(parsed, dict):
        raise HTTPException(400, "需要 JSON 对象，如 {\"mcpServers\": {...}}")
    servers = parsed.get("mcpServers") if "mcpServers" in parsed else parsed
    if not isinstance(servers, dict) or not servers:
        raise HTTPException(400, "未找到非空的 mcpServers 对象")

    items: list[dict] = []
    errors: list[dict] = []
    warnings: list[str] = []
    seen_names: set[str] = set()
    allowed_common = {"type", "transport", "command", "args", "env", "url", "headers", "enabled", "disabled"}

    for raw_name, cfg in servers.items():
        name = str(raw_name)
        item_errors: list[str] = []
        item_warnings: list[str] = []
        if name.startswith("__dup__"):
            clean = name[len("__dup__"):]
            item_errors.append(f"JSON 中服务名重复: {clean}")
            name = clean
        elif name in seen_names:
            item_errors.append(f"服务名重复: {name}")
        seen_names.add(name)
        if not name.strip() or any(c.isspace() for c in name) or len(name) > 64:
            item_errors.append("名称不能为空、含空白或超过 64 字符")
        if not isinstance(cfg, dict):
            item_errors.append("服务配置必须是 JSON 对象")
            errors.append({"name": name, "message": "；".join(item_errors)})
            continue

        unsupported = sorted(k for k in cfg.keys() if k not in allowed_common and not k.startswith("__dup__"))
        if unsupported:
            item_errors.append("不支持的字段: " + "、".join(unsupported) + "（请删除后重试）")

        t = cfg.get("type", cfg.get("transport"))
        if t is not None and str(t).lower() not in ("stdio", "http", "streamable-http", "streamable_http"):
            item_errors.append(f"不支持的传输类型: {t}（仅支持 stdio 与 streamable http）")

        command = cfg.get("command")
        url = cfg.get("url")
        args = cfg.get("args")
        env = cfg.get("env")
        headers = cfg.get("headers")

        if command and url:
            item_errors.append("不能同时配置 command 与 url")
        entry: dict = {"name": name.strip(), "enabled": False}
        if command:
            if not isinstance(command, str) or not command.strip():
                item_errors.append("command 必须是非空字符串")
            else:
                entry["command"] = command
            if args is not None:
                if not isinstance(args, list) or any(not isinstance(a, str) for a in args):
                    item_errors.append("args 必须是字符串数组")
                else:
                    entry["args"] = list(args)
            if env is not None:
                if not isinstance(env, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in env.items()):
                    item_errors.append("env 必须是字符串键值对象")
                else:
                    entry["env"] = dict(env)
        elif url:
            u = urlparse(str(url))
            if u.scheme not in ("http", "https") or not u.netloc or u.username or u.password:
                item_errors.append("url 必须是不含账号密码的 http/https 地址")
            else:
                entry["url"] = str(url)
            if headers is not None:
                if not isinstance(headers, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
                    item_errors.append("headers 必须是字符串键值对象")
                else:
                    entry["headers"] = dict(headers)
        else:
            item_errors.append("缺少 command(stdio) 或 url(HTTP)")

        if "disabled" in cfg and not isinstance(cfg["disabled"], bool):
            item_errors.append("disabled 必须是布尔值")
        if name in existing_names:
            item_errors.append(f"当前作用域已存在同名服务 {name}（导入默认新建禁用项，请先重命名或移除原有项）")

        items.append({"config": entry, "transport": "stdio" if command else "http", "errors": item_errors})
        for m in item_errors:
            errors.append({"name": name, "message": m})
        warnings.extend(f"{name}: {w}" for w in item_warnings)

    return {"ok": not errors, "items": items, "errors": errors, "warnings": warnings}


@app.post("/api/mcp/test")
async def api_mcp_test(body: dict):
    from archcode.config import _parse_mcp_server
    from archcode.mcp.client import MCPClient
    from archcode.mcp.manager import sanitize_mcp_error

    raw = (body or {}).get("config") or {}
    if not isinstance(raw, dict):
        raise HTTPException(400, "缺少 config")
    try:
        cfg = _parse_mcp_server(raw)
        _validate_mcp_items([raw])
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, "MCP 配置格式无效") from exc

    async def probe():
        client = MCPClient(cfg)
        try:
            await client.connect()
            tools = await client.list_tools()
            return {"ok": True, "tools": [str(getattr(t, "name", "")) for t in tools], "error": ""}
        except Exception as exc:
            return {"ok": False, "tools": [], "error": sanitize_mcp_error(exc, cfg)}
        finally:
            await client.close()

    try:
        return await asyncio.wait_for(probe(), timeout=15)
    except asyncio.TimeoutError:
        return {"ok": False, "tools": [], "error": "连接超时（15 秒），资源已回收"}


@app.post("/api/hooks/simulate")
def api_hooks_simulate(body: dict):
    from archcode.hooks.conditions import ConditionGroup
    from archcode.hooks.models import HookContext

    cond_text = str((body or {}).get("condition") or "").strip()
    event = str((body or {}).get("event") or "").strip()[:64]
    tool_name = str((body or {}).get("tool_name") or "").strip()[:128]
    raw_args = (body or {}).get("args")
    tool_args = {str(k)[:64]: str(v)[:200] for k, v in list(raw_args.items())[:20]} if isinstance(raw_args, dict) else {}
    file_path = str((body or {}).get("file_path") or "")[:400]
    if not cond_text:
        return {"status": "matched", "detail": "条件留空：每次事件都会触发（仅条件判断，未执行任何动作）"}
    if len(cond_text) > 2000:
        return {"status": "error", "detail": "条件表达式过长"}
    try:
        group = ConditionGroup.parse(cond_text)
        ctx = HookContext(event_name=event, tool_name=tool_name, tool_args=tool_args, file_path=file_path)
        ok = group.evaluate(ctx)
        return {
            "status": "matched" if ok else "not_matched",
            "detail": ("匹配成功 · 满足触发条件" if ok else "未匹配 · 不会触发") + "（仅模拟条件，未执行命令/HTTP/模型）",
        }
    except ValueError as exc:
        return {"status": "error", "detail": f"表达式错误: {exc}"}


def _instruction_candidates(work_dir: Path) -> list[dict]:
    from archcode.paths import application_data_dir

    return [
        {"priority": 1, "label": "项目共享指令 AGENTS.md", "path": work_dir / "AGENTS.md", "origin": "项目根目录"},
        {"priority": 2, "label": "项目本地指令 .archcode/AGENTS.md", "path": work_dir / ".archcode" / "AGENTS.md", "origin": "项目 .archcode"},
        {"priority": 3, "label": "用户级指令 AGENTS.md", "path": application_data_dir() / "AGENTS.md", "origin": "用户级（所有项目）"},
    ]


@app.get("/api/instructions")
def api_instructions(workspace: str):
    from archcode.memory.instructions import InstructionDocumentLoader

    ws = _workspace_or_error(workspace)
    candidates = _instruction_candidates(ws.work_dir)
    try:
        result = InstructionDocumentLoader().load(Path(ws.work_dir))
        compile_error = ""
    except Exception as exc:
        result = None
        compile_error = f"指令编译失败: {type(exc).__name__}"
    loaded_paths = {s.path.resolve() for s in result.loaded_sources} if result else set()
    diags = list(result.diagnostics) if result else []
    rows = []
    for c in candidates:
        p = c["path"].resolve()
        exists = p.is_file()
        included = p in loaded_paths
        own_diags = [d for d in diags if d.source_path.resolve() == p]
        reason = ""
        if included:
            reason = "已纳入上下文"
        elif own_diags:
            reason = own_diags[0].message
        elif not exists:
            reason = "文件不存在"
        elif compile_error:
            reason = compile_error
        else:
            reason = "未确认纳入原因"
        rows.append({
            "priority": c["priority"],
            "label": c["label"],
            "origin": c["origin"],
            "path": str(p),
            "exists": exists,
            "loaded": included,
            "in_context": included if exists else False,
            "reason": reason,
        })
    return {
        "items": rows,
        "compiled": bool(result and result.compiled_text.strip()),
        "diagnostics": [d.message for d in diags][:20],
    }


@app.get("/api/instructions/content")
def api_instructions_content(workspace: str, index: int):
    ws = _workspace_or_error(workspace)
    candidates = _instruction_candidates(ws.work_dir)
    if index < 0 or index >= len(candidates):
        raise HTTPException(400, "无效的指令序号")
    p = candidates[index]["path"].resolve()
    if not p.is_file():
        raise HTTPException(404, "文件不存在")
    if p.stat().st_size > 256 * 1024:
        raise HTTPException(400, "文件过大，请在编辑器中查看")
    return {"path": str(p), "label": candidates[index]["label"], "content": p.read_text(encoding="utf-8-sig", errors="replace")}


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
    from archcode.skills import env_coord as _env_coord
    _env_coord.set_frozen_check(lambda: bool(STATE is not None and STATE.registry.writes_frozen))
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
