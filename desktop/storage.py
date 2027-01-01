"""Desktop-only storage operations. Keep source trees and old copies intact."""
import asyncio
import hashlib
import json
import os
import platform
import shutil
import sys
import time
import winreg
import zipfile
from pathlib import Path

from archcode.paths import project_data_dir

START = time.monotonic()
LOCK = asyncio.Lock()
USER_FILES = {"appearance","config.yaml","config.yaml.bak","AGENTS.md","agents","skills","memory",
              "storage.json","ui-state.json","window.json","updates","logs"}
VERSION = "0.3.8"


def size(folder):
    if folder.is_file():
        return folder.stat().st_size
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and not p.is_symlink())


def save(path, value):
    tmp = path.with_suffix(".new")
    with tmp.open("x",encoding="utf8") as stream:
        json.dump(value,stream,ensure_ascii=False)
    tmp.replace(path)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").digest()


def copy_verified(src, dst, selected=None):
    if src == dst or src in dst.parents or dst in src.parents or not dst.is_absolute():
        raise ValueError("源目录和目标目录不可重叠")
    dst.mkdir(parents=True,exist_ok=True)
    if any(dst.iterdir()):
        raise ValueError("目标目录必须为空")
    files=[]
    def failed(exc):
        raise exc
    for folder, dirs, names in os.walk(src,onerror=failed):
        base=Path(folder)
        if selected and base==src:
            dirs[:]=[d for d in dirs if d in selected]
            names=[n for n in names if n in selected]
        for name in dirs+names:
            path=base/name
            if path.is_symlink() or getattr(path,"is_junction",lambda:False)():
                raise ValueError("目录含链接，请先手动处理")
        files.extend(base/n for n in names)
    if sum(p.stat().st_size for p in files)>shutil.disk_usage(dst).free:
        raise ValueError("目标磁盘空间不足")
    for path in files:
        target=dst/path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        with path.open("rb") as source, target.open("xb") as out:
            shutil.copyfileobj(source,out)
        if digest(path)!=digest(target):
            raise ValueError("文件校验失败，已保留原路径")


def operate(root, projects, busy, body):
    settings=root/"storage.json"
    cfg=json.loads(settings.read_text("utf8")) if settings.exists() else {}
    folders={"install":Path(sys.executable).parent.parent,"user":root,
             "cache":Path(cfg.get("cache",root/"webview")), "logs":Path(cfg.get("logs",root/"logs")),
             "updates":root/"updates"}
    for project in projects:
        folders[project]=project_data_dir(project)
    action=body.get("action","info")
    key=body.get("key","user")
    src=folders[key]
    if action=="open":
        if not src.is_dir():
            raise ValueError("目录尚未创建")
        os.startfile(src)
        return {}
    if action=="move":
        if busy or key in ("install","updates"):
            raise ValueError("请先等待所有任务结束")
        try:
            from archcode.skills import env_coord as _env_coord
            if _env_coord.has_busy_resources_for_migration(key):
                raise ValueError("技能运行环境正在安装、重建或使用中，请等待任务结束后再迁移")
        except ImportError:
            pass
        raw=Path(body["target"])
        if not raw.is_absolute() or not raw.is_dir():
            raise ValueError("请选择有效的空目录")
        dst=raw.resolve()
        for other in folders.values():
            if dst==other or dst in other.parents or other in dst.parents:
                raise ValueError("请使用与已有数据独立的空目录")
        if key=="user":
            copy_verified(src,dst,USER_FILES)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\ArchCode",0,winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k,"DataDirectory",0,winreg.REG_SZ,str(dst))
        else:
            if key=="cache":
                if any(dst.iterdir()):
                    raise ValueError("缓存位置需要空目录")
            else:
                copy_verified(src,dst)
            if key in ("cache","logs"):
                cfg[key]=str(dst)
            else:
                cfg.setdefault("projects",{})[os.path.normcase(str(Path(key).resolve()))]=str(dst)
            save(settings,cfg)
        return {"restart":True}
    if action=="clean":
        if busy:
            raise ValueError("请先等待任务结束")
        for p in folders["updates"].glob("ArchCode-*-windows-x64-setup.exe*"):
            if p.is_file() and p.suffix in (".part",".exe"):
                p.unlink()
        for p in folders["logs"].glob("backend.log.[0-9]"):
            if p.is_file():
                p.unlink()
        return {}
    report={"version":VERSION,"os":platform.platform(),"uptime":int(time.monotonic()-START),
            "workspaces":len(projects),"running":busy,"backend":"online"}
    if __package__:
        from .wallpapers import folder, assets
    else:
        from wallpapers import folder, assets
    try:
        images = assets(folder(root))
        report.update(wallpapers=len(images), wallpaper_bytes=sum(p.stat().st_size for p in images))
    except (OSError, ValueError):
        report["wallpaper_error"] = True
    log=folders["logs"]/"backend.log"
    errors=[]
    if log.is_file():
        with log.open("rb") as stream:
            stream.seek(max(0,log.stat().st_size-65536))
            for line in stream.read().decode("utf8","replace").splitlines():
                for label in ("AuthenticationError","ConnectionError","PermissionError","FileNotFoundError","TimeoutError","ValueError","RuntimeError","ERROR:"):
                    if label in line:
                        errors.append(label)
                        break
    report["errors"]=errors[-15:]
    if action=="models":
        import yaml
        from urllib.parse import urlsplit
        config=yaml.safe_load((root/"config.yaml").read_text("utf8"))
        providers=[]
        for p in config.get("providers",[]):
            url=urlsplit(p["base_url"])
            if not url.hostname or url.username or url.password:
                continue
            suffix=url.path if url.path in ("","/","/v1","/compatible-mode/v1") else ""
            providers.append(dict(name=p["name"],model=p["model"],protocol=p["protocol"],base_url=f"{url.scheme}://{url.netloc}{suffix}"))
        path=root/f"models-{time.time_ns()}.json"
        save(path,{"providers":providers})
        return {"path":str(path)}
    if action=="export":
        path=root/f"diagnostics-{time.time_ns()}.zip"
        with zipfile.ZipFile(path,"x") as z:
            z.writestr("diagnostics.json",json.dumps(report,indent=2))
        return {"path":str(path)}
    entries=[]
    for name,path in folders.items():
        try:
            total=size(path) if name not in ("user","install") else None
            parts={sub:size(path/sub) for sub in ("attachments","sessions","session/tool-results","checkpoints","search.sqlite3","usage.sqlite3","diagnostics.jsonl","memory","skills","agents","teams","worktrees","appearance/wallpapers") if (path/sub).exists()}
        except OSError:
            total,parts=None,{}
        entries.append(dict(key=name,path=str(path),size=total,parts=parts))
    return dict(report=report,entries=entries)


async def handle(root, body, *, active_writes=None):
    from archcode.webui.server import STATE
    from starlette.responses import JSONResponse
    async with LOCK:
        reg=STATE.registry
        moving = body.get("action") == "move"
        if reg.writes_frozen and body.get("action") in ("move", "clean", "export", "models"):
            return JSONResponse({"detail": "数据目录已迁移，请重启应用"}, 409)
        busy = reg.busy_count() + (active_writes() if active_writes is not None else 0)
        if moving:
            try:
                from archcode.skills import env_coord as _env_coord
                if any(_env_coord.has_busy_resources_for_migration(p) for p in reg.workspace_paths()):
                    busy += 1
            except Exception:
                busy += 1
        if moving and not busy:
            reg.writes_frozen = True
        moved = False
        try:
            if moving and not busy:
                # The worker may have started copying even if its HTTP caller is cancelled.
                worker = asyncio.create_task(asyncio.to_thread(
                    operate, root, reg.workspace_paths(), busy, body
                ))
                try:
                    result = await asyncio.shield(worker)
                    moved = True
                except asyncio.CancelledError:
                    await worker
                    moved = True
                    raise
            else:
                result = await asyncio.to_thread(operate, root, reg.workspace_paths(), busy, body)
            return JSONResponse(result)
        except (OSError,KeyError,ValueError) as exc:
            return JSONResponse({"detail":str(exc) if type(exc)==ValueError else "目录不可用，请检查权限和磁盘空间"},400)
        finally:
            if moving and not busy and not moved:
                reg.writes_frozen = False
