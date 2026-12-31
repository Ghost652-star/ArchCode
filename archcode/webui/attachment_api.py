import asyncio
import sqlite3
import hashlib
import uuid
from contextlib import contextmanager

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from archcode.attachments.store import Store, safe_name, checked, MB
from archcode.attachments.vision import inspect_route, configure, describe


@contextmanager
def errors():
    try:
        yield
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except (OSError, sqlite3.Error):
        raise HTTPException(409, "附件存储不可用，请检查磁盘空间和权限") from None


def validate(rt, ids, check):
    with errors():
        rows = Store(rt.workspace.work_dir).resolve(rt.session_id, ids)
        route = inspect_route(rt, rows)
        if route["preflight_id"] != check:
            raise HTTPException(409, "图片接收模型或授权已变更，请重新确认")
        return rows


def register(app, registry, session, workspace):
    def writable():
        if registry().writes_frozen:
            raise HTTPException(409, "数据迁移中，暂时无法修改附件")

    @app.post("/api/attachments")
    async def upload(request: Request, session_id: str, name: str):
        writable()
        rt = session(session_id)
        with errors():
            safe_name(name)
            store = Store(rt.workspace.work_dir)
            tmp = checked(store.root, "staging", uuid.uuid4().hex)
            sha = hashlib.sha256()
            size = 0
            rt.uploads += 1
            try:
                with tmp.open("xb") as stream:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > 50 * MB:
                            raise HTTPException(413, "单个文件不能超过 50 MiB")
                        sha.update(chunk)
                        stream.write(chunk)
                writable()
                if registry().session(session_id) is not rt:
                    raise HTTPException(409, "会话已关闭")
                sid = rt.session_id
                result = await asyncio.to_thread(
                    store.add, sid, name, tmp, sha.hexdigest(), size
                )
                if rt.session_id != sid:
                    store.transfer(sid, rt.session_id)
                return result
            finally:
                rt.uploads -= 1
                tmp.unlink(missing_ok=True)

    @app.post("/api/attachments/preflight")
    async def preflight(body: dict):
        rt = session(body.get("session_id", ""))
        with errors():
            try:
                rows = Store(rt.workspace.work_dir).resolve(
                    rt.session_id, body.get("attachment_ids")
                )
                return inspect_route(rt, rows)
            except ValueError as exc:
                return dict(can_send=False, reason=str(exc))

    @app.get("/api/attachments/vision")
    async def vision(workspace_path: str):
        return describe(workspace(workspace_path))

    @app.put("/api/attachments/vision")
    async def save_vision(workspace_path: str, body: dict):
        writable()
        with errors():
            configure(workspace(workspace_path), body)
            return {"ok": True}

    @app.post("/api/attachments/storage")
    async def space(workspace_path: str, body: dict):
        writable()
        ws = workspace(workspace_path)
        if body.get("clean") and any(
            s.busy for s in registry().sessions.values() if s.workspace is ws
        ):
            raise HTTPException(409, "请等待当前项目的任务和上传结束")
        with errors():
            return Store(ws.work_dir).space(
                body.get("clean") is True, body.get("quota")
            )

    @app.get("/api/sessions/{session_id}/attachments")
    async def listing(session_id: str):
        rt = session(session_id)
        store = Store(rt.workspace.work_dir)
        with store.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT id,name,size,state,mime FROM refs WHERE sid=?",
                    (rt.session_id,),
                )
            ]

    @app.get("/api/attachments/{key}")
    @app.get("/api/attachments/{key}/{action}")
    async def download(key: str, session_id: str, action: str = "metadata"):
        rt = session(session_id)
        with errors():
            store = Store(rt.workspace.work_dir)
            row = store.get(rt.session_id, key)
            headers = {
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            }
            if action == "metadata":
                return row
            if action == "content":
                return FileResponse(
                    store.object(row["sha"]),
                    filename=row["name"],
                    media_type="application/octet-stream",
                    headers=headers,
                )
            if action in ("preview", "large") and row["kind"] == "image":
                path = await asyncio.to_thread(
                    store.preview, row, 512 if action == "preview" else 4096
                )
                return FileResponse(path, media_type="image/png", headers=headers)
            raise HTTPException(404, "附件不可预览")

    @app.delete("/api/attachments/{key}")
    async def remove(key: str, session_id: str):
        writable()
        rt = session(session_id)
        with errors():
            Store(rt.workspace.work_dir).release(rt.session_id, key)
        return {"ok": True}
