import json, os, sys, time, tempfile, subprocess, urllib.request, urllib.error, http.cookiejar
from pathlib import Path
from urllib.parse import urlencode

with tempfile.TemporaryDirectory(prefix="ArchCode 测试 ") as tmp:
    data = Path(tmp)/"data"
    data.mkdir()
    desktop_dir = Path(__file__).parent.resolve()
    backend = (
        [sys.executable, str(desktop_dir / "backend.py")]
        if "--source" in sys.argv[1:] else [desktop_dir / "out/backend/backend.exe"]
    )
    def start_backend():
        return subprocess.Popen(
            backend, cwd=data,
            env=dict(os.environ, OPENAI_API_KEY="", ARCHCODE_RUNTIME="desktop", ARCHCODE_DATA_DIR=str(data)),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )

    proc = start_backend()
    try:
        url = proc.stdout.readline().decode().strip()
        assert url.startswith("http://127.0.0.1:")
        base = url.split("/start/")[0]
        client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        try:
            client.open(base+"/api/state")
            raise AssertionError("missing authentication")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        assert b'<div id="root"' in client.open(url).read()
        assert client.open(base+"/api/state").status == 200
        assert (data/"config.yaml").exists()
        project = Path(tmp)/"项目"
        project.mkdir()
        def post(path, body, method="POST"):
            request = urllib.request.Request(base+path, json.dumps(body).encode(), {"Content-Type":"application/json"},method=method)
            try:
                return json.load(client.open(request,timeout=20))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                raise urllib.error.HTTPError(e.url, e.code, f"{detail} [request={str(body)[:200]}]", e.headers, None)
        def wait_idle(label):
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if post("/api/desktop/storage", {"action":"info"})["report"]["running"] == 0:
                    return
                time.sleep(.1)
            raise AssertionError(f"Backend still busy: {label}")
        session=post("/api/sessions",{"workspace":str(project)})
        assert session["session_id"]
        info=post("/api/desktop/storage",{})
        assert info["report"]["workspaces"]==1
        assert Path(post("/api/desktop/storage",{"action":"export"})["path"]).is_file()
        try:
            post("/api/chat", dict(session_id=session["session_id"],text="test"))
            raise AssertionError("Missing credentials not detected")
        except urllib.error.HTTPError as e:
            assert e.code==422
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Mock(BaseHTTPRequestHandler):
            count = 0
            def do_POST(self):
                type(self).count+=1
                body=self.rfile.read(int(self.headers["Content-Length"]))
                if self.count==1: type(self).first=body
                if self.count==2: type(self).same=body==self.first
                if self.count==1:
                    self.send_response(429)
                    self.send_header("Retry-After","1")
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"busy"}}')
                    return
                self.send_response(200)
                self.send_header("Content-Type","text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"index":0,"delta":{"content":"LOCAL_SUCCESS"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

        with HTTPServer(("127.0.0.1",0),Mock) as mock:
            threading.Thread(target=mock.serve_forever,daemon=True).start()
            provider=dict(name="default",model="demo",protocol="openai-compat",api_key="local-test",
                          base_url=f"http://127.0.0.1:{mock.server_port}/v1")
            post("/api/settings/user",dict(key="providers",items=[provider]),"PUT")
            post("/api/chat",dict(session_id=session["session_id"],text="test"))
            import time
            # The provider's request count advances before the SSE run finishes.
            # Wait for the backend to release the session before testing migration.
            view_url = base + f"/api/sessions/{session['session_id']}/view"
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                with client.open(view_url, timeout=3) as response:
                    view = json.load(response)
                if not view["running"]:
                    assert "LOCAL_SUCCESS" in json.dumps(view["history"])
                    saved_session_id = view["session_id"]
                    break
                time.sleep(.1)
            else:
                raise AssertionError("Session did not finish before storage migration")
            # Keep the mock server alive until background memory extraction finishes.
            wait_idle("before mock shutdown")
            mock.shutdown()
            assert Mock.count >= 2 and Mock.same, Mock.count

        assert json.load(client.open(base+"/api/settings/user"))["exists"]
        export = Path(post("/api/desktop/storage",{"action":"models"})["path"])
        assert "local-test" not in export.read_text("utf8")
        dest=Path(tmp)/"迁移"
        dest.mkdir()
        marker=project/".archcode"/"marker"
        marker.write_text("test")
        post("/api/desktop/state",{"ac-theme":"dark"})
        assert json.load(client.open(base+"/api/desktop/state"))["ac-theme"]=="dark"
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as pool:
            reply=pool.submit(post,"/api/workspace/pick",{})
            assert proc.stdout.readline().strip()==b"PICK"
            proc.stdin.write((json.dumps(str(project))+"\n").encode())
            proc.stdin.flush()
            assert reply.result()["path"]==str(project)
        wait_idle("before storage migration")
        entries = post("/api/desktop/storage", {"action":"info"})["entries"]
        proj_key = next(e["key"] for e in entries if Path(e["key"]).resolve() == project.resolve())
        assert post("/api/desktop/storage", {"action":"move","key":proj_key,"target":str(dest)})["restart"]
        assert marker.read_bytes() == (dest/"marker").read_bytes()
        try:
            post("/api/chat", dict(session_id=session["session_id"], text="after migration"))
            raise AssertionError("Writes must wait for restart")
        except urllib.error.HTTPError as e:
            assert e.code == 409
    finally:
        proc.stdin.close()
        assert proc.wait(timeout=20)==0
    proc = start_backend()
    try:
        url = proc.stdout.readline().decode().strip()
        assert url.startswith("http://127.0.0.1:")
        base = url.split("/start/")[0]
        client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        client.open(url, timeout=10).close()
        query = urlencode({"workspace": str(project)})
        restored = post(f"/api/sessions/{saved_session_id}/resume?{query}", {})
        assert restored["session_id"] == saved_session_id
        with client.open(f"{base}/api/sessions/{saved_session_id}/view", timeout=10) as response:
            assert "LOCAL_SUCCESS" in json.dumps(json.load(response)["history"])
    finally:
        proc.stdin.close()
        assert proc.wait(timeout=20) == 0
print("Desktop backend smoke passed")
