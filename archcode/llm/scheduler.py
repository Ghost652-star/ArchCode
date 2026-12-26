"""Share model request slots within one asyncio loop, across workspaces."""
import asyncio
import hashlib
import random
import time
from collections import deque
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from functools import wraps
from contextlib import aclosing

child = ContextVar("child", default=False)
report = ContextVar("report", default=None)
DEFAULTS = dict(max_concurrent=2, requests_per_minute=0, max_retries=5,
                retry_initial_seconds=2, retry_max_seconds=60,
                prioritize_main_agent=True, retry_enabled=True)


def policy(raw):
    result = DEFAULTS.copy()
    for k, default in DEFAULTS.items():
        v = raw.get(k, default)
        minimum = 0 if k in ("max_retries", "requests_per_minute") else 1
        if type(v) is not type(default) or (type(v) is int and not minimum <= v <= 100000):
            raise ValueError(f"Invalid request_policy.{k}")
        result[k] = v
    return result


def retry_after(value):
    try:
        return max(0, float(value))
    except (TypeError, ValueError):
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError, AttributeError):
            return None


class Gate:
    def __init__(self):
        self.active = 0
        self.cooldown = 0
        self.starts = deque()
        self.queue = []
        self.changed = asyncio.Event()

    async def enter(self, p, notify):
        item = (time.monotonic() + (2 if child.get() and p["prioritize_main_agent"] else 0), object())
        self.queue.append(item)
        previous = None
        try:
            while True:
                now = time.monotonic()
                while self.starts and self.starts[0] <= now - 60:
                    self.starts.popleft()
                wait = self.cooldown - now
                rpm = p["requests_per_minute"]
                if rpm and len(self.starts) >= rpm:
                    wait = max(wait, self.starts[-rpm] + 60 - now)
                ordered = sorted(self.queue, key=lambda x: x[0])
                if wait <= 0 and ordered[0] is item and self.active < p["max_concurrent"]:
                    self.active += 1
                    self.starts.append(now)
                    return
                state = ("模型限流" if self.cooldown > now else "等待模型请求", ordered.index(item))
                if state != previous:
                    notify(f"{state[0]}，前方 {state[1]} 个请求", max(0,wait))
                    previous = state
                self.changed.clear()
                try:
                    await asyncio.wait_for(self.changed.wait(), wait if wait > 0 else None)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.queue.remove(item)
            self.changed.set()


def scheduled(fn):
    @wraps(fn)
    async def stream(self, *args, **kwargs):
        from .client import AuthenticationError, RateLimitError, NetworkError, TemporaryError
        cfg = self._provider
        key = cfg.resolve_api_key()
        if not key or key.startswith("$"+"{") or self._client is None:
            raise AuthenticationError("请在设置 → 模型中配置 API Key")
        group = (cfg.base_url.rstrip("/"), hashlib.sha256(key.encode()).digest())
        loop = asyncio.get_running_loop()
        gates = vars(loop).setdefault("_archcode_gates", {})
        gate = gates.setdefault(group, Gate())
        p = policy(cfg.request_policy)
        notify = report.get() or (lambda *_: None)
        emitted = False
        for attempt in range(p["max_retries"] + 1):
            await gate.enter(p, notify)
            try:
                if child.get() and report.get():
                    notify("", 0)
                async with aclosing(fn(self, *args, **kwargs)) as stream:
                    async for event in stream:
                        emitted = True
                        yield event
                return
            except (RateLimitError, NetworkError, TemporaryError) as error:
                delay = min(p["retry_max_seconds"], p["retry_initial_seconds"] * 2**min(attempt,20))
                delay = max(getattr(error,"retry_after",None) or 0, delay * random.uniform(.85,1))
                if isinstance(error, RateLimitError):
                    gate.cooldown = max(gate.cooldown, time.monotonic() + delay)
                if emitted or not p["retry_enabled"] or attempt >= p["max_retries"]:
                    raise
                notify(f"{error}，第 {attempt+1}/{p['max_retries']} 次重试",delay)
            finally:
                gate.active -= 1
                gate.changed.set()
            await asyncio.sleep(delay)
    return stream
