"""Bounded, deterministic facts carried across repeated compactions."""
import hashlib
import json

from archcode.conversation.models import Message


def normalize(snapshot: object) -> dict:
    state = {"version": 2, "requests": [], "failed": {}, "files": []}
    if not isinstance(snapshot, dict) or snapshot.get("version") != 2:
        return state
    for key, limit, size in (("requests", 4, 640), ("files", 5, 256)):
        items = snapshot.get(key)
        if isinstance(items, list):
            state[key] = [v[:size] for v in items if isinstance(v, str)][-limit:]
    failed = snapshot.get("failed")
    if isinstance(failed, dict):
        state["failed"] = {k: v[:80] for k, v in list(failed.items())[-6:]
                           if isinstance(k, str) and len(k) == 32 and isinstance(v, str)}
    return state


def collect(messages: list[Message]) -> dict:
    state = normalize(None)
    calls = {}
    for msg in messages:
        if msg.source == "summary":
            state = normalize(msg.task_snapshot)
        elif msg.role == "user" and msg.source in ("user", "delegated") and msg.content.strip():
            text = msg.content.strip()
            excerpt = text if len(text) <= 640 else text[:315] + " … " + text[-315:]
            requests = state["requests"]
            requests.append(excerpt)
            if len(requests) > 4:
                del requests[1]
        for call in msg.tool_uses:
            calls[call.tool_use_id] = call
        for result in msg.tool_results:
            call = calls.pop(result.tool_use_id, None)
            if not call:
                continue
            payload = json.dumps([call.tool_name, call.arguments], sort_keys=True, default=str)
            key = hashlib.sha256(payload.encode()).hexdigest()[:32]
            failed = state["failed"]
            failed.pop(key, None)
            if result.is_error:
                failed[key] = call.tool_name[:80]
                if len(failed) > 6:
                    del failed[next(iter(failed))]
            elif call.tool_name in ("ReadFile", "EditFile", "WriteFile"):
                path = call.arguments.get("file_path")
                if isinstance(path, str):
                    files = state["files"]
                    entry = f"{call.tool_name} {path}"[:256]
                    if entry in files:
                        files.remove(entry)
                    files.append(entry)
                    del files[:-5]
    return state


def render(state: dict) -> str:
    lines = []
    if state["requests"]:
        lines.append("历史任务摘录（新到旧，以最新指示为准）")
        lines.extend(reversed(state["requests"]))
    if state["failed"]:
        lines.append("未见同参数成功重试的工具：" + "、".join(state["failed"].values()))
    if state["files"]:
        lines.append("历史文件操作（当前内容须重新读取）")
        lines.extend(state["files"])
    return "\n".join(lines)
