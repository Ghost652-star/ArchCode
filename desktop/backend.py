"""Private loopback server for the Windows desktop client."""
import asyncio
import json
import logging
import multiprocessing
import secrets
import socket
import sys
import threading


def main():
    from archcode.webui.server import create_web_server, _registry
    from starlette.responses import JSONResponse
    logging.basicConfig(level=logging.WARNING)
    import uvicorn
    import yaml
    from starlette.requests import Request
    from starlette.responses import RedirectResponse, Response
    from archcode.paths import application_data_dir
    from archcode.config import load_config

    from archcode.webui.server import _DIST
    import wallpapers
    root = application_data_dir()
    config = root / "config.yaml"
    if not config.exists():
        with config.open("x", encoding="utf8") as f:
            yaml.safe_dump({"providers": [dict(name="default", protocol="openai-compat",
                base_url="https://api.openai.com/v1", model="gpt-4o-mini",
                api_key="")]}, f)
    app = create_web_server(None, load_config(config))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    host = f"127.0.0.1:{sock.getsockname()[1]}"
    token = secrets.token_hex(32)
    ticket = secrets.token_hex(32)

    pending = None
    active_writes = 0
    state = root / "ui-state.json"

    async def guarded(scope, receive, send):
        nonlocal ticket, pending, active_writes
        if scope["type"] == "http":
            req = Request(scope, receive)
            if req.headers.get("host") != host or req.headers.get("origin", "http://"+host) != "http://"+host:
                return await Response(status_code=403)(scope, receive, send)
            if ticket and scope["path"] == "/start/"+ticket:
                ticket = None
                res = RedirectResponse("/", headers={"Referrer-Policy":"no-referrer"})
                res.set_cookie("archcode_session", token, httponly=True, samesite="strict")
                return await res(scope, receive, send)
            if req.cookies.get("archcode_session") != token:
                return await Response(status_code=403)(scope, receive, send)
            if req.url.path == "/api/workspace/pick" and req.method == "POST":
                if pending is not None and not pending.done():
                    return await JSONResponse({"detail":"已有目录选择窗口"},409)(scope,receive,send)
                pending = asyncio.get_running_loop().create_future()
                print("PICK", flush=True)
                path = await pending
                logging.warning("Directory picker: %s", "selected" if path else "cancelled")
                return await JSONResponse(dict(ok=bool(path), path=path))(scope,receive,send)
            if req.url.path == "/api/desktop/storage" and req.method == "POST":
                from storage import handle
                body = await req.json()
                response = await handle(root, body, active_writes=lambda: active_writes)
                return await response(scope,receive,send)
            mutating = req.method not in ("GET", "HEAD", "OPTIONS")
            if mutating and _registry().writes_frozen:
                return await JSONResponse(
                    {"detail": "数据目录正在迁移或即将重启"}, 409,
                )(scope, receive, send)
            if req.url.path == "/" and req.method == "GET" and (_DIST / "index.html").exists():
                html = (_DIST / "index.html").read_text("utf8")
                try:
                    saved = json.loads(state.read_bytes())
                    mode = saved.get("ac-theme")
                    skin = json.loads(saved.get("ac-appearance", "{}")).get("skin")
                    if mode in ("light", "dark", "system") and isinstance(mode, str):
                        html = html.replace("<html ", f'<html data-boot="{mode}" ', 1)
                    if skin in ("classic", "midnight", "graphite", "aurora", "forest"):
                        html = html.replace("<html ", f'<html data-skin="{skin}" ', 1)
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
                return await Response(html, media_type="text/html", headers={"Cache-Control":"no-store"})(scope, receive, send)
            if req.url.path.startswith(wallpapers.PREFIX):
                active_writes += int(mutating)
                try:
                    response = await wallpapers.handle(req, root)
                    return await response(scope, receive, send)
                finally:
                    active_writes -= int(mutating)
            if req.url.path == "/api/desktop/state":
                if req.method == "POST":
                    body = await req.body()
                    if len(body)>524288:
                        return await Response(status_code=413)(scope,receive,send)
                    values = json.loads(body)
                    if not isinstance(values,dict) or not all(k.startswith("ac-") and isinstance(v,str) for k,v in values.items()):
                        return await Response(status_code=400)(scope,receive,send)
                    temp = state.with_suffix(".tmp")
                    temp.write_bytes(body)
                    temp.replace(state)
                return await Response(state.read_bytes() if state.exists() else b"{}",media_type="application/json")(scope,receive,send)
            if mutating:
                active_writes += 1
                try:
                    return await app(scope, receive, send)
                finally:
                    active_writes -= 1
        await app(scope, receive, send)

    server = uvicorn.Server(uvicorn.Config(guarded, access_log=False, log_level="warning"))
    def complete(path):
        if pending and not pending.done():
            pending.set_result(path)

    async def stop_on_parent_exit():
        try:
            await _registry().stop_runs()
        finally:
            server.should_exit = True

    def watch_parent(loop):
        for line in sys.stdin.buffer:
            loop.call_soon_threadsafe(complete, json.loads(line))
        loop.call_soon_threadsafe(complete,None)
        loop.call_soon_threadsafe(lambda: asyncio.create_task(stop_on_parent_exit()))

    async def run():
        threading.Thread(target=watch_parent, args=(asyncio.get_running_loop(),), daemon=True).start()
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started and not task.done():
            await asyncio.sleep(.05)
        if server.started:
            print(f"http://{host}/start/{ticket}", flush=True)
        await task
    asyncio.run(run())


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
