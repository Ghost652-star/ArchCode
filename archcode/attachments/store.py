"""Project-local immutable objects and session-scoped references."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from archcode.paths import project_data_dir

MB = 1024**2
FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def safe_name(name):
    if (
        not name
        or name in (".", "..")
        or len(name) > 180
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or name.endswith((" ", "."))
        or re.match(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", name, re.I)
    ):
        raise ValueError("请使用不含路径的有效文件名（最多 180 字符）")
    return name


def checked(root, *parts):
    path = root.joinpath(*parts)
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("附件目录无效")
    return path


def image_info(path, name, size):
    try:
        with Image.open(path, formats=list(FORMATS)) as image:
            w, h = image.size
            if (
                size > 20 * MB
                or w * h > 40_000_000
                or getattr(image, "is_animated", False)
            ):
                raise ValueError("仅支持静态图片，最大 20 MiB、4000 万像素")
            if Path(name).suffix.lower() not in IMAGE_SUFFIXES:
                raise ValueError("请使用 PNG、JPEG 或 WebP 扩展名")
            image.load()
            return FORMATS[image.format], w, h
    except UnidentifiedImageError:
        if Path(name).suffix.lower() in IMAGE_SUFFIXES:
            raise ValueError("图片已损坏或格式不支持") from None
        return "application/octet-stream", 0, 0
    except (Image.DecompressionBombError, OSError, SyntaxError):
        raise ValueError("图片过大或解码失败") from None


class Store:
    def __init__(self, work_dir):
        self.root = checked(project_data_dir(work_dir).resolve(), "attachments")
        self.root.mkdir(parents=True, exist_ok=True)
        for folder in ("objects", "staging", "previews"):
            checked(self.root, folder).mkdir(exist_ok=True)
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS refs (
                sid TEXT, id TEXT, name TEXT, sha TEXT, size INTEGER, mime TEXT,
                width INTEGER, height INTEGER, state TEXT, created REAL,
                PRIMARY KEY(sid,id));
            CREATE INDEX IF NOT EXISTS hashes ON refs(sha);
            CREATE TABLE IF NOT EXISTS vision (key TEXT PRIMARY KEY, result TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS preferences (id INTEGER PRIMARY KEY, quota INTEGER);
            INSERT OR IGNORE INTO preferences VALUES(1,2048);
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(checked(self.root, "index.sqlite3"))) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def object(self, sha):
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise ValueError("无效的附件摘要")
        return checked(self.root, "objects", sha[:2], sha)

    def add(self, sid, name, tmp, sha, size):
        safe_name(name)
        mime, w, h = image_info(tmp, name, size)
        key = "att_" + uuid.uuid4().hex
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            path = self.object(sha)
            if not db.execute("SELECT 1 FROM refs WHERE sha=?", (sha,)).fetchone():
                used = db.execute(
                    "SELECT coalesce(sum(size),0) FROM (SELECT size FROM refs GROUP BY sha)"
                ).fetchone()[0]
                if (
                    used + size
                    > db.execute("SELECT quota FROM preferences").fetchone()[0] * MB
                ):
                    raise ValueError("项目附件空间已满，请清理或调整上限")
            if not path.exists():
                path.parent.mkdir(exist_ok=True)
                os.replace(tmp, path)
            db.execute(
                "INSERT INTO refs VALUES(?,?,?,?,?,?,?,?,?,?)",
                (sid, key, name, sha, size, mime, w, h, "draft", time.time()),
            )
        return self.get(sid, key)

    def get(self, sid, key):
        with self.db() as db:
            row = db.execute(
                "SELECT * FROM refs WHERE sid=? AND id=?", (sid, key)
            ).fetchone()
        if not row or not self.object(row["sha"]).is_file():
            raise ValueError("附件已失效，请重新上传")
        return dict(
            id=key,
            name=safe_name(row["name"]),
            size=row["size"],
            mime_type=row["mime"],
            kind="image" if row["width"] else "file",
            width=row["width"],
            height=row["height"],
            sha=row["sha"],
        )

    def resolve(self, sid, ids):
        if (
            not isinstance(ids, list)
            or len(ids) > 10
            or not all(isinstance(k, str) for k in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("每条消息最多 10 个不同附件")
        rows = [self.get(sid, key) for key in ids]
        if sum(r["size"] for r in rows) > 100 * MB:
            raise ValueError("每条消息附件总计不能超过 100 MiB")
        return rows

    def attach(self, sid, ids, state="attached"):
        with self.db() as db:
            db.executemany(
                "UPDATE refs SET state=? WHERE sid=? AND id=? AND state!='attached'",
                [(state, sid, key) for key in ids],
            )

    def transfer(self, sid, new, ids=None):
        with self.db() as db:
            if ids is None:
                db.execute("UPDATE refs SET sid=? WHERE sid=?", (new, sid))
            else:
                db.executemany(
                    """INSERT OR IGNORE INTO refs SELECT ?,id,name,sha,size,mime,width,height,
                    state,created FROM refs WHERE sid=? AND id=?""",
                    [(new, sid, key) for key in ids],
                )

    def release(self, sid, key=None):
        with self.db() as db:
            if key:
                db.execute(
                    "DELETE FROM refs WHERE sid=? AND id=? AND state='draft'",
                    (sid, key),
                )
            else:
                db.execute("DELETE FROM refs WHERE sid=?", (sid,))

    def preview(self, row, edge=512):
        dst = checked(self.root, "previews", row["sha"] + "-" + str(edge) + ".png")
        if not dst.exists():
            tmp = checked(self.root, "staging", uuid.uuid4().hex)
            try:
                with Image.open(self.object(row["sha"]), formats=list(FORMATS)) as img:
                    if img.width * img.height > 40_000_000:
                        raise ValueError("图片过大")
                    img.thumbnail((edge, edge))
                    clean = ImageOps.exif_transpose(img).convert("RGBA")
                    clean.info.clear()
                    clean.save(tmp, format="PNG")
                os.replace(tmp, dst)
            finally:
                tmp.unlink(missing_ok=True)
        return dst

    def space(self, clean=False, quota=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if quota is not None:
                if type(quota) is not int or not 1 <= quota <= 102400:
                    raise ValueError("容量上限无效")
                db.execute("UPDATE preferences SET quota=?", (quota,))
            cutoff = time.time() - 86400
            if clean:
                db.execute(
                    "DELETE FROM refs WHERE state='draft' AND created<?", (cutoff,)
                )
                db.execute(
                    "DELETE FROM vision WHERE created<?", (time.time() - 30 * 86400,)
                )
            keep = {
                r[0]
                for r in db.execute(
                    "SELECT sha FROM refs WHERE state!='draft' OR created>=?", (cutoff,)
                )
            }
            total = free = 0
            for folder, pattern in (
                ("objects", "*/*"),
                ("previews", "*.png"),
                ("staging", "*"),
            ):
                for p in checked(self.root, folder).glob(pattern):
                    if p.resolve() != p or not p.is_file():
                        continue
                    size = p.stat().st_size
                    eligible = (
                        folder == "previews"
                        or (folder == "objects" and p.name not in keep)
                        or (folder == "staging" and p.stat().st_mtime < cutoff)
                    )
                    if eligible and clean:
                        p.unlink()
                    else:
                        total += size
                        if eligible:
                            free += size
            return dict(
                bytes=total,
                reclaimable=free,
                quota=db.execute("SELECT quota FROM preferences").fetchone()[0],
            )
