"""Plan flow state and plan files (M6 AC-23 / AC-24).

Storage layout (project data dir):
    plans/<plan_id>.md     plan body, edited through the normal file tools
    plans/<plan_id>.json   metadata: revision / status / steps / content hash ...

The plan flow state is separate from the ordinary permission preference:
``default`` / ``accept`` / ``bypass`` stays the user's preference while the
plan flow adds ``drafting`` / ``review`` / ``approved`` / ``executing`` ...
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from archcode.paths import project_data_dir

INACTIVE = "inactive"
DRAFTING = "drafting"
REVIEW = "review"
APPROVED = "approved"
EXECUTING = "executing"
PAUSED = "paused"
COMPLETED = "completed"
CANCELLED = "cancelled"

STATES = {
    INACTIVE, DRAFTING, REVIEW, APPROVED, EXECUTING, PAUSED, COMPLETED, CANCELLED,
}
# States in which the strict read-only plan constraint applies.
READONLY_STATES = {DRAFTING, REVIEW}
# States that are restored as an active read-only plan after a restart.
RESTORE_ACTIVE_STATES = {DRAFTING, REVIEW}

_PLAN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class PlanRecord:
    plan_id: str
    session_id: str = ""
    revision: int = 1
    title: str = ""
    status: str = DRAFTING
    previous_permission_mode: str = "default"
    steps: list[str] = field(default_factory=list)
    acceptance: list[str] = field(default_factory=list)
    summary: str = ""
    content_hash: str = ""
    created_at: int = 0
    updated_at: int = 0
    approved_at: int | None = None
    execution_turn_ids: list[str] = field(default_factory=list)
    decision: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "PlanRecord":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        if not isinstance(known.get("steps"), list):
            known["steps"] = []
        if not isinstance(known.get("acceptance"), list):
            known["acceptance"] = []
        if not isinstance(known.get("execution_turn_ids"), list):
            known["execution_turn_ids"] = []
        if not isinstance(known.get("previous_permission_mode"), str):
            known["previous_permission_mode"] = "default"
        if not isinstance(known.get("status"), str) or known["status"] not in STATES:
            known["status"] = DRAFTING
        return cls(**known)


def plan_content_hash(body: str, record: PlanRecord) -> str:
    """Digest binding the plan body to its structured submission fields."""
    payload = json.dumps(
        {
            "body": body,
            "title": record.title,
            "steps": record.steps,
            "acceptance": record.acceptance,
            "summary": record.summary,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def same_path(a: str | Path, b: str | Path) -> bool:
    """Case/8.3/short-name tolerant path comparison on Windows."""
    try:
        left = os.path.normcase(str(Path(a).expanduser().resolve()))
        right = os.path.normcase(str(Path(b).expanduser().resolve()))
        return left == right
    except (OSError, ValueError, RuntimeError):
        return False


class PlanStore:
    """Per-project store for plan bodies and their metadata."""

    def __init__(self, work_dir: str | Path) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.dir = project_data_dir(self.work_dir) / "plans"

    @staticmethod
    def valid_id(plan_id: str) -> bool:
        return isinstance(plan_id, str) and bool(_PLAN_ID_RE.match(plan_id))

    def body_path(self, plan_id: str) -> Path:
        if not self.valid_id(plan_id):
            raise ValueError("invalid plan id")
        return self.dir / f"{plan_id}.md"

    def meta_path(self, plan_id: str) -> Path:
        if not self.valid_id(plan_id):
            raise ValueError("invalid plan id")
        return self.dir / f"{plan_id}.json"

    def create(
        self,
        session_id: str = "",
        previous_permission_mode: str = "default",
        title: str = "",
        plan_id: str | None = None,
    ) -> PlanRecord:
        if plan_id is not None and not self.valid_id(plan_id):
            raise ValueError("invalid plan id")
        self.dir.mkdir(parents=True, exist_ok=True)
        pid = plan_id or f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        stamp = now_ms()
        rec = PlanRecord(
            plan_id=pid,
            session_id=session_id,
            revision=0,
            title=title or "实施计划",
            status=DRAFTING,
            previous_permission_mode=previous_permission_mode or "default",
            created_at=stamp,
            updated_at=stamp,
        )
        path = self.body_path(pid)
        if not path.exists():
            path.write_text(f"# {rec.title}\n", encoding="utf-8")
        self.save(rec)
        return rec

    def load(self, plan_id: str) -> PlanRecord | None:
        if not self.valid_id(plan_id):
            return None
        try:
            data = json.loads(self.meta_path(plan_id).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return None
            data.setdefault("plan_id", plan_id)
            return PlanRecord.from_dict(data)
        except (OSError, ValueError, TypeError):
            return None

    def save(self, record: PlanRecord) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        record.updated_at = now_ms()
        target = self.meta_path(record.plan_id)
        payload = json.dumps(record.to_dict(), ensure_ascii=False, indent=1)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", delete=False, dir=self.dir, suffix=".tmp"
        ) as handle:
            handle.write(payload)
            temp = Path(handle.name)
        temp.replace(target)

    def read_body(self, plan_id: str) -> str | None:
        try:
            return self.body_path(plan_id).read_text(encoding="utf-8")
        except (OSError, ValueError):
            return None

    def validate(self, plan_id: str) -> tuple[bool, str]:
        """A plan may be submitted only when the file exists and has content."""
        try:
            path = self.body_path(plan_id)
        except ValueError:
            return False, "计划标识无效"
        if not path.is_file():
            return False, "计划文件不存在"
        body = self.read_body(plan_id) or ""
        stripped = body.strip()
        if not stripped:
            return False, "计划内容为空"
        lines = [line.strip() for line in stripped.splitlines() if line.strip()]
        content = "".join(line for line in lines if not line.startswith("#")).strip()
        if len(content) < 4:
            return False, "计划内容过短或仅有标题，请补充具体步骤"
        return True, ""

    def refresh_hash(self, record: PlanRecord) -> str:
        body = self.read_body(record.plan_id)
        if body is None:
            return ""
        record.content_hash = plan_content_hash(body, record)
        return record.content_hash

    def list(self, session_id: str | None = None) -> list[PlanRecord]:
        records: list[PlanRecord] = []
        try:
            metas = list(self.dir.glob("*.json"))
        except OSError:
            return records
        for path in metas:
            if path.name.endswith(".tmp.json"):
                continue
            rec = self.load(path.stem)
            if rec is None:
                continue
            if session_id is not None and rec.session_id != session_id:
                continue
            records.append(rec)
        records.sort(key=lambda item: item.updated_at or item.created_at, reverse=True)
        return records
