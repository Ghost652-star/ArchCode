"""Local-only, content-addressed static WebP assets."""
import hashlib
import os
import re
import tempfile
from pathlib import Path

from starlette.responses import JSONResponse, Response

PREFIX = "/api/desktop/wallpapers"
LIMIT = 20 * 1024 * 1024


def folder(root: Path):
    directory = root / "appearance" / "wallpapers"
    if directory.resolve() != directory or directory.parent.is_symlink() or directory.is_symlink():
        raise ValueError
    return directory


def assets(directory):
    return sorted((p for p in directory.glob("*.webp")
                   if re.fullmatch(r"[0-9a-f]{64}\.webp", p.name)
                   and not p.is_symlink() and p.is_file()),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def check(data, bound):
    # Chromium may include its sRGB profile before the opaque VP8 frame.
    def number(offset, length=4):
        return int.from_bytes(data[offset:offset+length], "little")

    if (len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP"
            or number(4) != len(data)-8):
        raise ValueError
    pos = 12
    canvas = None
    if data[pos:pos+4] == b"VP8X":
        if number(16) != 10 or number(20) != 32 or data[30:34] != b"ICCP":
            raise ValueError
        canvas = (number(24, 3)+1, number(27, 3)+1)
        profile = number(34)
        if not 0 < profile <= 65536:
            raise ValueError
        pos = 38 + profile + profile % 2
    size = number(pos+4)
    if (data[pos:pos+4] != b"VP8 " or size < 10 or pos+8+size+size%2 != len(data)
            or data[pos+11:pos+14] != bytes([157,1,42]) or data[pos+8] & 1):
        raise ValueError
    shape = tuple(number(pos+i, 2) & 16383 for i in (14,16))
    if (canvas and canvas != shape) or min(shape)<1 or max(shape)>bound:
        raise ValueError


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


async def handle(req, root):
    try:
        d = folder(root)
        suffix = req.url.path[len(PREFIX):]
        if not suffix and req.method == "GET":
            return JSONResponse([p.stem for p in assets(d)])
        if not suffix and req.method == "POST":
            n = int(req.headers.get("x-thumbnail-size", "0"))
            if not 0 < n <= 262144:
                raise ValueError
            buf = bytearray()
            async for chunk in req.stream():
                if len(buf)+len(chunk) > LIMIT+n:
                    return Response(status_code=413)
                buf.extend(chunk)
            thumb, image = buf[:n], buf[n:]
            check(thumb, 256)
            check(image, 3840)
            key = hashlib.sha256(image).hexdigest()
            if not (d / (key+".webp")).exists() and len(assets(d)) >= 12:
                return JSONResponse({"detail": "图片库已满，请先删除一张图片"}, 409)
            d.mkdir(parents=True, exist_ok=True)
            write(d / (key+".thumb.webp"), thumb)
            write(d / (key+".webp"), image)
            return JSONResponse(key)
        if not re.fullmatch("/[0-9a-f]{64}", suffix):
            return Response(status_code=404)
        image = d / (suffix[1:]+".webp")
        thumb = image.with_suffix(".thumb.webp")
        if req.method == "DELETE":
            image.unlink(missing_ok=True)
            thumb.unlink(missing_ok=True)
            return Response(status_code=204)
        if req.method == "GET":
            path = thumb if req.query_params.get("thumb") else image
            if not path.is_file() or path.is_symlink() or path.stat().st_size > LIMIT:
                return Response(status_code=404)
            return Response(path.read_bytes(), media_type="image/webp",
                            headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
        return Response(status_code=405)
    except ValueError:
        return JSONResponse({"detail":"壁纸格式或尺寸无效"}, 400)
    except OSError:
        return JSONResponse({"detail":"无法访问壁纸目录，请检查权限和磁盘空间"}, 500)
