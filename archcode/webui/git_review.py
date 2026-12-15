"""Read-only Git inspection scoped to the selected workspace."""

import os
import subprocess
from pathlib import Path
from threading import Event, Timer
from typing import Literal

from fastapi import FastAPI, HTTPException

_LIMIT = 512 * 1024
_MAX_FILES = 2000
_DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--relative",
         "--ignore-submodules=all", "--find-renames", "--no-indent-heuristic")


def _git(root: Path, *args: str, probe=False, patch=False):
    # Disable index refresh, fsmonitor, external diff helpers and lazy fetching.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    cmd = ["git", "--no-optional-locks", "--literal-pathspecs", "--no-pager",
           "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", *args]
    if args[0] == "diff":
        # Git can run a repository's clean/process filters even for a read-only diff.
        keys = _git(root, "config", "--list", "--name-only", "-z")
        overrides = []
        for key in set(keys.split(b"\0")):
            if key.startswith(b"filter.") and key.endswith((b".clean", b".process", b".required")):
                if b"=" in key or b"\n" in key:
                    raise HTTPException(409, "无法安全禁用此仓库的 Git 过滤器")
                try:
                    overrides.extend(["-c", key.decode() + ("=false" if key.endswith(b".required") else "=")])
                except UnicodeDecodeError:
                    raise HTTPException(409, "无法读取 Git 过滤器配置") from None
        cmd[1:1] = overrides
    try:
        proc = subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        raise HTTPException(503, "未找到 Git 或工作区已不存在") from None
    except OSError:
        raise HTTPException(503, "无法启动 Git") from None
    with proc:
        expired = Event()

        def timeout():
            expired.set()
            proc.kill()

        timer = Timer(8, timeout)
        timer.start()
        try:
            limit = _LIMIT if patch else _LIMIT * 4
            data = proc.stdout.read(limit + 1)
            if len(data) > limit:
                proc.kill()
                if patch:
                    return data
                raise HTTPException(413, "变更列表过大，请打开较小的工作区")
            code = proc.wait()
            if expired.is_set():
                raise HTTPException(504, "Git 操作超时，请刷新重试")
            if code and not (probe and code in (1, 128)):
                raise HTTPException(409, "Git 无法读取当前变更，请检查仓库状态后刷新")
            return data
        finally:
            timer.cancel()


def _tracked(root, staged):
    """Parse NUL-delimited raw records followed by numstat, preserving path whitespace."""
    opts = ("--cached",) if staged else ()
    raw = _git(root, *_DIFF, *opts, "--raw", "--numstat", "-z", "--", ".")
    records = iter(raw.decode("utf-8", "replace").split("\0"))
    entries = {}
    for record in records:
        if not record:
            continue
        if record.startswith(":"):
            status = record.split()[-1][0]
            path = next(records)
            old = None
            if status == "R":
                old, path = path, next(records)
            if path in entries and entries[path]["status"] == "U":
                continue
            entries[path] = dict(path=path, oldPath=old, status=status,
                                 group="staged" if staged else "unstaged")
        else:
            plus, minus, path = record.split("\t", 2)
            if not path:
                next(records)
                path = next(records)
            if path in entries and plus.isdigit() and minus.isdigit():
                entries[path].update(added=int(plus), removed=int(minus))
    return entries


def _untracked(root):
    data = _git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", ".")
    return [p for p in data.decode("utf-8", "replace").split("\0") if p and not p.endswith("/")]


def _new_file(root, path):
    target = root / path
    try:
        if not target.resolve().is_relative_to(root) or target.is_symlink() or not target.is_file():
            raise HTTPException(403, "无法预览此文件类型")
        with target.open("rb") as stream:
            data = stream.read(_LIMIT + 1)
    except OSError:
        raise HTTPException(404, "文件不可用，请刷新") from None
    if b"\0" in data[:8192]:
        return dict(diff="", binary=True, truncated=False)
    lines = data[:_LIMIT].decode("utf-8", "replace").splitlines()
    text = ""
    if lines:
        text = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
        text += "".join("+" + line + "\n" for line in lines[:2000])
        if not data.endswith(b"\n") and len(data) <= _LIMIT and len(lines) <= 2000:
            text += "\\ No newline at end of file\n"
    return dict(diff=text, binary=False, truncated=len(data) > _LIMIT or len(lines) > 2000)


def register_git_review(app: FastAPI, workspace_or_error):
    @app.get("/api/git/status")
    def git_status(workspace: str):
        root = workspace_or_error(workspace).work_dir.resolve()
        if _git(root, "rev-parse", "--is-inside-work-tree", probe=True).strip() != b"true":
            return dict(repository=False, files=[], branch="", truncated=False)
        branch = _git(root, "symbolic-ref", "-q", "--short", "HEAD", probe=True)
        if not branch:
            branch = b"HEAD @ " + _git(root, "rev-parse", "--short", "HEAD")
        unstaged = _tracked(root, False)
        staged = _tracked(root, True)
        for path, row in unstaged.items():
            if row["status"] == "U":
                staged.pop(path, None)
        files = [*unstaged.values(), *staged.values()]
        files.extend(dict(path=p, status="?", group="untracked") for p in _untracked(root))
        return dict(repository=True, branch=branch.decode("utf-8", "replace").strip(),
                    files=files[:_MAX_FILES], truncated=len(files) > _MAX_FILES)

    @app.get("/api/git/diff")
    def git_diff(workspace: str, path: str, group: Literal["staged", "unstaged", "untracked"]):
        root = workspace_or_error(workspace).work_dir.resolve()
        # Match exact paths from Git, including deleted files and both sides of renames.
        if group == "untracked" and path in _untracked(root):
            return _new_file(root, path)
        staged = group == "staged"
        row = None if group == "untracked" else _tracked(root, staged).get(path)
        if not row:
            raise HTTPException(404, "此变更已不存在，请刷新")
        opts = ["--cached"] if staged else []
        if row["status"] == "U":
            opts.append("--ours")
        paths = [row["oldPath"], path] if row["oldPath"] else [path]
        raw = _git(root, *_DIFF, *opts, "--patch", "--", *paths, patch=True)
        lines = raw[:_LIMIT].decode("utf-8", "replace").split("\n")
        return dict(diff="\n".join(lines[:2000]),
                    binary=any(line.startswith("Binary files ") for line in lines),
                    truncated=len(raw) > _LIMIT or len(lines) > 2000)

