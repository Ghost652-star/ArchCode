"""M6 AC-29: task deliverables (records only; never delete real files).

Artifacts are references to files inside the project workspace (or a specific
worktree). Records are stored per session under ``<project data>/artifacts``.
The file itself is never copied and ``remove`` only removes the record.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
import uuid
from pathlib import Path

from archcode.paths import project_data_dir

MAX_RECORDS = 100
SENSITIVE_PARTS = {".archcode", ".git", ".ssh", ".aws", "node_modules", ".env", "id_rsa", "id_ed25519"}
SOURCE_EXT = {
    ".py", ".pyc", ".ts", ".tsx", ".js", ".jsx", ".css", ".scss", ".vue", ".svelte",
    ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php",
    ".swift", ".sh", ".bash", ".bat", ".ps1", ".cmd", ".toml", ".lock", ".yaml",
    ".yml", ".ini", ".cfg", ".env", ".sql",
}
TEXT_EXT = {".md", ".markdown", ".txt", ".log", ".json", ".csv", ".tsv", ".html",
            ".htm", ".xml", ".svg", ".yaml", ".yml", ".ini", ".toml", ".pdf"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
IMAGE_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}
_MEDIA = {**IMAGE_MEDIA, ".md": "text/markdown; charset=utf-8", ".txt": "text/plain; charset=utf-8",
          ".log": "text/plain; charset=utf-8", ".csv": "text/csv; charset=utf-8",
          ".html": "text/plain; charset=utf-8", ".htm": "text/plain; charset=utf-8",
          ".svg": "image/svg+xml", ".json": "application/json", ".pdf": "application/pdf",
          ".zip": "application/zip", ".exe": "application/octet-stream",
          ".msi": "application/octet-stream"}

_MD_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_CODE_PATH = re.compile(r"`([^`\n]{1,300}\.[A-Za-z0-9]{1,8})`")
_BUILD_RE = re.compile(
    r"(^|/)(desktop/out/[^/]+\.(exe|msi)|dist/[^/]+\.(exe|msi|dmg|appimage|whl|zip|tar\.gz|tgz)"
    r"|[^/]+\.(whl|msi|exe|dmg|appimage))$",
    re.IGNORECASE,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def media_type(ext: str, *, download: bool = False) -> str:
    if download:
        return _MEDIA.get(ext.lower(), "application/octet-stream")
    return _MEDIA.get(ext.lower(), "application/octet-stream")


def is_image(rec: dict) -> bool:
    return Path(str(rec.get("rel_path") or "")).suffix.lower() in IMAGE_EXT


class ArtifactStore:
    def __init__(self, work_dir: str | Path) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.dir = project_data_dir(self.work_dir) / "artifacts"

    @staticmethod
    def valid_session(session_id: str) -> bool:
        return bool(re.fullmatch(r"[\w.-]+", session_id or "")) and not session_id.lower().endswith(".activity")

    def _path(self, session_id: str) -> Path:
        if not self.valid_session(session_id):
            raise ValueError("invalid session id")
        return self.dir / f"{session_id}.json"

    def _load(self, session_id: str) -> list[dict]:
        try:
            data = json.loads(self._path(session_id).read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [r for r in data if isinstance(r, dict) and r.get("id")]
        except (OSError, ValueError):
            pass
        return []

    def _save(self, session_id: str, records: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self._path(session_id)
        records = records[-MAX_RECORDS:]
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False,
                                         dir=self.dir, suffix=".tmp") as handle:
            handle.write(json.dumps(records, ensure_ascii=False))
            temp = Path(handle.name)
        temp.replace(target)

    # ── validation / resolution ────────────────────────────────────
    def normalize(self, raw_path: str, worktree: str = "") -> tuple[str, Path, Path] | None:
        """Validate and resolve a workspace-relative path. Returns (rel, root, target)."""
        if not isinstance(raw_path, str):
            return None
        value = raw_path.strip().replace("\\", "/")
        if not value or len(value) > 1024 or "\x00" in value:
            return None
        if value.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", value):
            return None
        if "://" in value:
            return None
        parts = [p for p in value.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            return None
        if any(p in SENSITIVE_PARTS or p.startswith(".env.") for p in parts):
            return None
        root = self.work_dir
        if worktree:
            if not re.fullmatch(r"[\w.-]+", worktree):
                return None
            root = self.work_dir / ".archcode" / "worktrees" / worktree
            if not root.is_dir():
                return None
        try:
            resolved_root = root.resolve()
            target = (resolved_root / Path(*parts))
            # Reject symlinks anywhere along the relative path.
            cursor = resolved_root
            for part in parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    return None
            resolved = target.resolve()
            if resolved != resolved_root and resolved_root not in resolved.parents:
                return None
        except (OSError, ValueError, RuntimeError):
            return None
        rel = "/".join(parts)
        return rel, resolved_root, resolved

    def add(self, session_id: str, raw_path: str, *, turn_id: str = "", source: str = "user",
            worktree: str = "") -> dict | None:
        if not self.valid_session(session_id):
            return None
        norm = self.normalize(raw_path, worktree)
        if norm is None:
            return None
        rel, root, target = norm
        if not target.is_file():
            return None
        try:
            stat = target.stat()
            sha = sha256_file(target)
        except OSError:
            return None
        records = self._load(session_id)
        for rec in records:
            if rec.get("rel_path") == rel and (rec.get("worktree") or "") == (worktree or ""):
                if rec.get("sha256") == sha:
                    return rec
                rec.update(sha256=sha, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                           turn_id=turn_id or rec.get("turn_id", ""), source=source,
                           created_at=_now_ms(), status="available")
                self._save(session_id, records)
                return rec
        rec = {
            "id": "art_" + uuid.uuid4().hex[:10],
            "session_id": session_id,
            "turn_id": turn_id,
            "name": target.name,
            "rel_path": rel,
            "worktree": worktree or "",
            "sha256": sha,
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "source": source,
            "kind": target.suffix.lower().lstrip("."),
            "created_at": _now_ms(),
        }
        records.append(rec)
        self._save(session_id, records)
        return rec

    def remove(self, session_id: str, artifact_id: str) -> bool:
        records = self._load(session_id)
        kept = [r for r in records if r.get("id") != artifact_id]
        if len(kept) == len(records):
            return False
        self._save(session_id, kept)
        return True

    def inspect(self, rec: dict, worktree_missing: bool = False) -> dict:
        row = dict(rec)
        worktree = row.get("worktree") or ""
        rel = row.get("rel_path") or ""
        if worktree_missing:
            row["status"] = "unavailable"
            return row
        if worktree:
            root = self.work_dir / ".archcode" / "worktrees" / worktree
            if not root.is_dir():
                row["status"] = "unavailable"
                return row
        # Re-run validation to prevent symlink substitution after recording.
        norm = self.normalize(rel, worktree)
        if norm is None:
            row["status"] = "unavailable"
            return row
        _, _, target = norm
        if not target.is_file():
            row["status"] = "missing"
            return row
        try:
            stat = target.stat()
            if stat.st_size == row.get("size") and stat.st_mtime_ns == row.get("mtime_ns"):
                row["status"] = "available"
                return row
            if sha256_file(target) == row.get("sha256"):
                row["status"] = "available"
                return row
            row["status"] = "modified"
        except OSError:
            row["status"] = "missing"
        return row

    def list(self, session_id: str, worktree_missing: bool = False) -> list[dict]:
        return [self.inspect(rec, worktree_missing) for rec in reversed(self._load(session_id))]

    def resolve(self, session_id: str, artifact_id: str) -> tuple[Path, dict, str] | None:
        for rec in self._load(session_id):
            if rec.get("id") != artifact_id:
                continue
            row = self.inspect(rec)
            status = row["status"]
            if status in ("missing", "unavailable"):
                return None
            norm = self.normalize(row.get("rel_path") or "", row.get("worktree") or "")
            if norm is None:
                return None
            return norm[2], row, status
        return None

    # ── collection helpers ─────────────────────────────────────────
    def collect_from_reply(self, session_id: str, text: str, *, turn_id: str = "") -> list[dict]:
        added: list[dict] = []
        if not text:
            return added
        candidates: list[str] = []
        for match in _MD_LINK.finditer(text):
            candidates.append(match.group(1))
        for match in _CODE_PATH.finditer(text):
            candidates.append(match.group(1))
        seen: set[str] = set()
        for candidate in candidates:
            value = candidate.strip().strip("<>").split("#", 1)[0]
            if value.startswith("./"):
                value = value[2:]
            if not value or "://" in value or value in seen:
                continue
            seen.add(value)
            ext = Path(value).suffix.lower()
            if ext in SOURCE_EXT or not ext:
                continue
            rec = self.add(session_id, value, turn_id=turn_id, source="link")
            if rec is not None:
                added.append(rec)
        return added

    def collect_build_outputs(self, session_id: str, rows: list[dict], since: float,
                              *, turn_id: str = "") -> list[dict]:
        added: list[dict] = []
        for row in rows or []:
            rel = str(row.get("rel") or "")
            tree = str(row.get("tree") or "")
            if not rel or not _BUILD_RE.search(rel):
                continue
            if ".." in rel.split("/") or rel.startswith("/"):
                continue
            root = self.work_dir
            if tree:
                root = self.work_dir / ".archcode" / "worktrees" / tree
            try:
                target = root / rel
                if not target.is_file() or target.stat().st_mtime < since - 2:
                    continue
            except OSError:
                continue
            rec = self.add(session_id, rel, turn_id=turn_id, source="build", worktree=tree)
            if rec is not None:
                added.append(rec)
        return added
