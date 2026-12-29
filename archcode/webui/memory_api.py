"""Memory management uses registered workspaces and opaque entry IDs only."""
from contextlib import contextmanager
from typing import Literal

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field

from archcode.memory.long_term import MemoryConflict, MemoryManager, MemoryScope, MemoryType


class NewEntry(BaseModel):
    type: MemoryType
    content: str = Field(min_length=1, max_length=8192)


class EditEntry(BaseModel):
    version: str
    content: str = Field(min_length=1, max_length=8192)


def register_memory(app, registry, registered, owned):
    @contextmanager
    def access(scope, workspace, *, write=False):
        if write and registry().writes_frozen:
            raise HTTPException(409, "工作区正在关闭或迁移")
        if scope == "project" and not workspace:
            raise HTTPException(400, "请先打开项目")
        root = registered(workspace).work_dir if workspace else "."
        try:
            yield MemoryManager(root)
        except MemoryConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, "记忆不存在或已删除") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(400, "请检查记忆内容、目录权限或文件状态") from exc

    @app.get("/api/memory-status")
    def status(session_id: str, workspace: str):
        rt = owned(session_id, registered(workspace).work_dir)
        if not rt:
            raise HTTPException(404, "会话未打开")
        manager = rt.agent.memory_manager
        return dict(manager.status) if manager else {"state": "idle"}

    @app.get("/api/memory/{scope}")
    def listing(scope: MemoryScope, workspace: str = "", q: str = "", kind: str = "",
                source: str = "", order: Literal["asc", "desc"] = "desc",
                offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=200)):
        with access(scope, workspace) as manager:
            entries = manager.list_entries(scope)
            rows = [e for e in entries if (not kind or kind == e.memory_type)
                    and (not source or source == e.source)
                    and q.casefold() in (e.name + " " + e.description).casefold()]
            rows.sort(key=lambda e: e.updated_at, reverse=order == "desc")
            return {"items": [manager.describe(e) for e in rows[offset:offset+limit]],
                    "total": len(rows), "count": len(entries)}

    @app.get("/api/memory/{scope}/{entry_id}")
    def detail(scope: MemoryScope, entry_id: str, workspace: str = ""):
        with access(scope, workspace) as manager:
            return manager.detail(scope, entry_id)

    @app.post("/api/memory/{scope}")
    def create(scope: MemoryScope, body: NewEntry, workspace: str = ""):
        with access(scope, workspace, write=True) as manager:
            if not manager._type_matches_scope(body.type, scope):
                raise HTTPException(400, "类型与作用域不匹配")
            if not manager.create_manual(body.type, body.content):
                raise HTTPException(400, "记忆重复或内容无效")
            return {"ok": True}

    @app.put("/api/memory/{scope}/{entry_id}")
    def update(scope: MemoryScope, entry_id: str, body: EditEntry, workspace: str = ""):
        with access(scope, workspace, write=True) as manager:
            manager.change_manual(scope, entry_id, body.version, content=body.content)
            return {"ok": True}

    @app.delete("/api/memory/{scope}/{entry_id}")
    def delete(scope: MemoryScope, entry_id: str, version: str, workspace: str = ""):
        with access(scope, workspace, write=True) as manager:
            manager.change_manual(scope, entry_id, version)
            return {"ok": True}

    @app.post("/api/memory/{scope}/clear")
    def clear(scope: MemoryScope, confirm: bool = False, workspace: str = ""):
        if not confirm:
            raise HTTPException(400, "请确认清空")
        with access(scope, workspace, write=True) as manager:
            return manager.clear_report(scope)
