"""权限判定引擎 —— 4 层判定 + plan 模式专用路径。

调用链：
    Agent._execute_tool → PermissionChecker.check(tool_name, category, arguments)
    → Decision(effect, reason)

effect="deny" 时，Agent 把 reason 包装进 ToolResult 返回给 LLM，
让 LLM 看到被拦截原因并自动调整行为（而不是直接弹窗给用户）。
"""

from __future__ import annotations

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
            return self._check_plan_mode(tool_name, category, content)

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

    def _check_plan_mode(
        self, tool_name: str, category: str, content: str
    ) -> Decision:
        """Plan 模式专用判定：写 plan 文件放行，其它走默认 ask/hitl 路径。

        理由：plan mode 的安全约束主要靠 system prompt 让 LLM 自觉只读，
        写/命令 类操作仍走 default 模式的 ask 路径（而不是 deny），
        这样和 default 行为一致，LLM 不会因为被强制 deny 而困惑。
        """
        # 写 plan 文件放行（突破 LLM 自觉不写的约束）
        if tool_name in ("WriteFile", "EditFile") and content:
            if self._is_plan_file(content):
                return Decision(effect="allow", reason="Plan mode: 写入 plan 文件", layer="plan_file")

        # 只读工具放行
        if category == "read":
            return Decision(effect="allow", reason="Plan mode: 只读放行", layer="plan_read")

        # 写/命令 走默认 ask（让用户确认）—— 不在这里 deny
        return Decision(
            effect="ask",
            reason=f"Plan mode: 工具 '{tool_name}' 需要用户确认",
            layer="plan_ask",
        )

    def _is_plan_file(self, target_path: str) -> bool:
        """判断目标路径是否是当前 plan 文件。"""
        if not self.plan_file_path or not target_path:
            return False
        try:
            root = self.sandbox.project_root if self.sandbox else Path.cwd()
            return (root / Path(target_path).expanduser()).resolve() == (root / self.plan_file_path).resolve()
        except (OSError, ValueError, RuntimeError):
            return False
