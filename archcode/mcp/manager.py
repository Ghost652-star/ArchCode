"""MCPManager:多 server 管理 + 注册到 ToolRegistry。

启动时串行 connect + register;某个 server 失败不影响其他。
shutdown 关闭所有 client。
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from archcode.mcp.client import MCPClient
from archcode.mcp.tool_wrapper import MCPToolWrapper

if TYPE_CHECKING:
    from archcode.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|token=[^\s&]+)", re.IGNORECASE)


def sanitize_mcp_error(message: object, config: object | None = None) -> str:
    text = str(message or "连接失败")
    secrets_to_mask: list[str] = []
    for attr in ("env", "headers"):
        mapping = getattr(config, attr, None)
        if isinstance(mapping, dict):
            secrets_to_mask.extend(str(v) for v in mapping.values() if str(v))
    for value in sorted(secrets_to_mask, key=len, reverse=True):
        if len(value) >= 2:
            text = text.replace(value, "***")
    text = _SECRET_RE.sub("***", text)
    text = text.replace("\n", " ").strip()
    return text[:400]


class MCPManager:
    """MCP server 列表的管理器。"""

    def __init__(self) -> None:
        self._configs: dict[str, object] = {}
        self._clients: dict[str, MCPClient] = {}
        self._counts: dict[str, int] = {}
        self._tool_names: dict[str, list[str]] = {}
        self._errors: dict[str, str] = {}
        self._failed: set[str] = set()

    def status(self) -> list[dict]:
        """Snapshot only. Never start a server or query the transport here."""
        return [
            {"name": r["name"], "status": r["status"], "tools": r["tools"]}
            for r in self.detail_rows()
        ]

    def detail_rows(self) -> list[dict]:
        """设置中心用的扩展快照：额外包含启用状态、工具名与脱敏错误（不触发连接）。"""
        rows = []
        for name, cfg in self._configs.items():
            enabled = bool(getattr(cfg, "enabled", True))
            client = self._clients.get(name)
            state = "idle"
            if not enabled:
                state = "disabled"
            elif name in self._failed or (client and not client.is_alive):
                state = "failed"
            elif client and name in self._counts:
                state = "connected"
            rows.append({
                "name": name,
                "status": state,
                "tools": self._counts.get(name, 0) if state == "connected" else 0,
                "tool_names": list(self._tool_names.get(name, [])) if state == "connected" else [],
                "error": self._errors.get(name, "") if state == "failed" else "",
                "enabled": enabled,
                "transport": "stdio" if getattr(cfg, "command", None) else "http",
            })
        return rows

    def load_configs(self, configs: list) -> None:
        """按 name 缓存 MCPServerConfig 列表。"""
        for cfg in configs:
            self._configs[cfg.name] = cfg

    async def register_all_tools(
        self, registry: "ToolRegistry"
    ) -> tuple[list[str], list[tuple[str, int]]]:
        """对每个 server 串行 connect + list_tools + 注册 wrapper。

        失败 server:warning + 跳过,其他继续。
        返回 (errors, successes):
          - errors:    失败列表,每条 "MCP server 'name': <error>"
          - successes: 成功列表,每条 (name, tool_count)
        """
        await self.ensure_connected()
        return self.register_into(registry)

    async def ensure_connected(self) -> tuple[list[str], list[tuple[str, int]]]:
        """幂等连接全部配置的 server(已连接的跳过)。

        连接层与注册层分离:多会话并行时,同工作区共享同一批连接/子进程,
        各自的 registry 通过 register_into 挂共享 client 的工具包装。
        返回 (errors, successes),含义同 register_all_tools。
        """
        errors: list[str] = []
        successes: list[tuple[str, int]] = []
        for name, config in self._configs.items():
            if not getattr(config, "enabled", True):
                continue
            if name in self._clients and self._clients[name].is_alive:
                continue
            try:
                client = MCPClient(config)
                await client.connect()
                self._clients[name] = client

                tools = await client.list_tools()
                self._counts[name] = len(tools)
                self._tool_names[name] = [str(getattr(t, "name", "")) for t in tools]
                self._errors.pop(name, None)
                self._failed.discard(name)
                successes.append((name, len(tools)))
            except Exception as e:
                self._failed.add(name)
                clean = sanitize_mcp_error(e, config)
                self._errors[name] = clean
                msg = f"MCP server '{name}': {clean}"
                logger.warning(msg)
                errors.append(msg)

        return errors, successes

    async def register_into(self, registry: "ToolRegistry") -> None:
        """把已连接 client 的全部工具包装注册进指定 registry(轻量,可重复调用)。

        多会话并行设计(§多会话):每个对话一份 registry,包装指向共享的
        client/子进程——连接层共享,注册层按对话隔离。

        所有权治理(deferred #2 关联发现落地):注册带 owner=f"mcp:{server}",
        与已注册工具重名时不覆盖——既有 owner 是别的 server 或未标记
        (内置/技能工具)则警告跳过;仅允许覆盖自己(重复调用幂等刷新)。
        """
        for name, client in self._clients.items():
            if not client.is_alive:
                continue
            try:
                tools = await client.list_tools()
                self._counts[name] = len(tools)
                self._tool_names[name] = [str(getattr(t, "name", "")) for t in tools]
                self._errors.pop(name, None)
                self._failed.discard(name)
                existing = {t.name for t in registry.list_tools()}
                for tool_def in tools:
                    wrapper = MCPToolWrapper(name, tool_def, client)
                    if wrapper.name in existing:
                        owner = registry.owner_of(wrapper.name)
                        if owner == f"mcp:{name}":
                            registry.register(wrapper, owner=owner)  # 幂等刷新
                            continue
                        logger.warning(
                            "MCP 工具 '%s' 与既有注册冲突(owner=%s),跳过不覆盖",
                            wrapper.name,
                            owner or "(未标记)",
                        )
                        continue
                    registry.register(wrapper, owner=f"mcp:{name}")
            except Exception as e:
                self._failed.add(name)
                clean = sanitize_mcp_error(e, self._configs.get(name))
                self._errors[name] = clean
                logger.warning("MCP server '%s' 注册工具失败: %s", name, clean)

    async def check_liveness(self) -> None:
        """仅在用户显式刷新状态时调用：对已连接 server 做有界 ping，识别进程/服务中断。"""
        import asyncio

        targets = [(name, client) for name, client in list(self._clients.items()) if client.is_alive and name in self._configs]
        if not targets:
            return
        results = await asyncio.gather(*(client.ping() for _name, client in targets))
        for (name, _client), ok in zip(targets, results):
            if not ok:
                self._failed.add(name)
                self._errors[name] = "连接已断开或无响应（服务可能已停止）"

    async def shutdown(self) -> None:
        """关闭所有 client,清理 _clients。"""
        # 快照迭代:client.close() 可能回写 _clients(移除自身),直迭代会 RuntimeError
        for name, client in list(self._clients.items()):
            try:
                await client.close()
            except Exception:
                logger.debug("Error closing MCP server '%s'", name, exc_info=True)
        self._clients.clear()
        self._counts.clear()
        self._failed.clear()
        self._errors.clear()