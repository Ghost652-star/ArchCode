"""权限判定引擎 —— 4 层判定 + plan 模式专用路径。

调用链：
    Agent._execute_tool → PermissionChecker.check(tool_name, category, arguments)
    → Decision(effect, reason)

effect="deny" 时，Agent 把 reason 包装进 ToolResult 返回给 LLM，
让 LLM 看到被拦截原因并自动调整行为（而不是直接弹窗给用户）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from archcode.permissions.dangerous import DangerousCommandDetector, is_safe_command
from archcode.permissions.modes import DecisionEffect, PermissionMode, mode_decide
from archcode.permissions.sandbox import PathSandbox


# 工具参数中承载"操作对象"的字段名（用于提取 content）
_CONTENT_FIELDS: dict[str, str] = {
    "Bash": "command",
    "ReadFile": "file_path",
    "WriteFile": "file_path",
    "EditFile": "file_path",
    "Glob": "path",
    "Grep": "path",
}


def extract_content(tool_name: str, arguments: dict[str, Any]) -> str:
    """从工具参数中提取"操作对象"字符串（路径或命令）。"""
    field = _CONTENT_FIELDS.get(tool_name)
    if field is None:
        return ""
    return str(arguments.get(field, "." if tool_name in ("Grep", "Glob") else ""))


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------


@dataclass
class Decision:
    effect: DecisionEffect  # allow / deny / ask
    reason: str = ""
    layer: str = ""  # 诊断用：判定层级/规则来源代码


# ---------------------------------------------------------------------------
# PermissionChecker
# ---------------------------------------------------------------------------


class PermissionChecker:
    """4 层判定 + plan 模式专用路径的权限引擎。

    Layers:
        0. Plan 模式专用路径（允许 plan 相关工具和 plan 文件写入）
        1. 安全命令自动放行 + 危险命令黑名单拒绝
        2. 路径沙箱（文件工具必须在白名单目录内）
        3. 权限模式矩阵兜底（mode_decide）
        4. HITL —— 返回 "ask" 触发人工确认

    Plan mode 不进普通 mode 矩阵，有独立判定逻辑。
    """

    def __init__(
        self,
        detector: DangerousCommandDetector | None = None,
        sandbox: PathSandbox | None = None,
        mode: PermissionMode = PermissionMode.DEFAULT,
    ) -> None:
        self.detector = detector or DangerousCommandDetector()
        self.sandbox = sandbox
        self.mode = mode
        self.plan_file_path: str = ""

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------

    def with_sandbox(self, sandbox):
        from copy import copy
        checker = copy(self)
        checker.sandbox = sandbox
        return checker

    def check(
        self,
        tool_name: str,
        category: str,
        arguments: dict[str, Any] | None = None,
    ) -> Decision:
        """判定工具调用是否允许执行。

        Args:
            tool_name: 工具名（"Bash", "ReadFile", ...）
            category: 工具类别（"read", "write", "command"）
            arguments: 工具参数字典

        Returns:
            Decision with effect="allow" / "deny" / "ask"
        """
        args = arguments or {}
        content = extract_content(tool_name, args)

        # ── Layer 0: AskUserQuestion 永远走 HITL 路径 ─────────────
        # AskUserQuestion 是交互工具，无论任何模式都触发弹窗让用户选择
        if tool_name == "AskUserQuestion":
            return Decision(effect="ask", reason="AskUserQuestion: 需要用户选择", layer="ask_user")

        if tool_name in ("Grep", "Glob"):
            content = content or "."
        if category in ("read", "write") and content and self.sandbox is not None:
            ok, reason = self.sandbox.check(content, read_result=tool_name == "ReadFile")
            if not ok:
                return Decision(effect="deny", reason=f"路径沙箱拦截: {reason}", layer="sandbox")

        if self.mode == PermissionMode.PLAN:
            return self._check_plan_mode(tool_name, category, content, args)

        # ── Layer 1: 安全命令放行 / 危险命令拒绝 ──────────────────
        if category == "command" and content:
            if is_safe_command(content):
                return Decision(effect="allow", reason="安全只读命令，自动放行", layer="safe_command")

            hit, reason = self.detector.detect(content)
            if hit:
                return Decision(
                    effect="deny",
                    reason=f"危险命令拦截: {reason}",
                    layer="dangerous",
                )

        # ── Layer 3: 规则引擎（暂未实现，留位） ──────────────────────
        # TODO: 未来加入 RuleEngine 后在这里插入规则匹配
        # rule_result = self.rule_engine.evaluate(tool_name, content)
        # if rule_result == "allow":
        #     return Decision(effect="allow", reason="规则允许")
        # if rule_result == "deny":
        #     return Decision(effect="deny", reason="规则拒绝")

        # ── Layer 4: 权限模式矩阵 ─────────────────────────────────
        effect = mode_decide(self.mode, category)
        if effect in ("allow", "deny"):
            return Decision(
                effect=effect,
                reason=f"权限模式 {self.mode.value} → {effect}",
                layer=f"mode_{self.mode.value}",
            )

        # ── Layer 5: HITL 人工确认 ────────────────────────────────
        return Decision(effect="ask", reason="需要用户确认此操作", layer="hitl")

    # ------------------------------------------------------------------
    # Plan mode
    # ------------------------------------------------------------------

    # M6 AC-23: strict read-only allowlist. Third-party tools (MCP / skill
    # tools / unknown extensions) are never allowed just because they declare
    # category="read".
    PLAN_READONLY_TOOLS = frozenset({
        "ReadFile", "Grep", "Glob", "TodoWrite", "AskUserQuestion",
        "TaskList", "TaskGet", "ToolSearch", "LoadSkill", "SessionSearch",
        "SubmitPlan",
    })
    PLAN_WRITE_TOOLS = frozenset({"WriteFile", "EditFile"})
    PLAN_READONLY_SUBAGENTS = frozenset({"Explore", "Plan"})

    def _check_plan_mode(
        self, tool_name: str, category: str, content: str, args: dict[str, Any] | None = None
    ) -> Decision:
        """Plan mode 严格只读判定。

        只允许：内置只读工具、更新指定计划文件、只读探索子 Agent、
        提交计划、以及明确授权的 SessionSearch。其余一律拒绝，不提供审批放行。
        """
        args = args or {}
        if tool_name in self.PLAN_WRITE_TOOLS:
            if content and self._is_plan_file(content):
                return Decision(effect="allow", reason="Plan mode: 写入本次计划文件", layer="plan_file")
            return Decision(
                effect="deny",
                reason="Plan 模式严格只读：只能修改当前指定计划文件",
                layer="plan_deny",
            )
        if tool_name in self.PLAN_READONLY_TOOLS:
            return Decision(effect="allow", reason="Plan mode: 只读工具放行", layer="plan_read")
        if tool_name == "Agent":
            sub = str(args.get("subagent_type") or "")
            if (
                sub in self.PLAN_READONLY_SUBAGENTS
                and not args.get("run_in_background")
                and not args.get("team_name")
                and not args.get("isolation")
            ):
                return Decision(effect="allow", reason="Plan mode: 只读探索子 Agent", layer="plan_subagent")
            return Decision(
                effect="deny",
                reason="Plan 模式严格只读：仅允许只读探索子 Agent（Explore / Plan），不允许写入型或团队子 Agent",
                layer="plan_deny",
            )
        return Decision(
            effect="deny",
            reason=f"Plan 模式严格只读：工具 '{tool_name}' 在计划阶段不可用（仅允许读取、更新计划文件与提交计划）",
            layer="plan_deny",
        )

    def _is_plan_file(self, target_path: str) -> bool:
        """判断目标路径是否等于本次授权的计划文件（大小写/短路径/链接规范化后）。"""
        if not self.plan_file_path or not target_path:
            return False
        try:
            root = self.sandbox.project_root if self.sandbox else Path.cwd()
            target = Path(target_path).expanduser()
            if not target.is_absolute():
                target = root / target
            left = os.path.normcase(str(target.resolve()))
            right = os.path.normcase(str(Path(self.plan_file_path).expanduser().resolve()))
            return left == right
        except (OSError, ValueError, RuntimeError):
            return False
