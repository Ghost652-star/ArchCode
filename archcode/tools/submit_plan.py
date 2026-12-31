"""SubmitPlan tool (M6 AC-24).

Only registered for the interactive main agent and exposed only while the
strict read-only plan flow is active. The agent handles execution of this
tool specially (see ``Agent._execute_tool``) so that the plan submission is
reviewed through the existing HITL mechanism.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from archcode.tools.base import Tool, ToolResult


class SubmitPlanTool(Tool):
    name = "SubmitPlan"
    description = (
        "Submit the current plan file for user review. Available only in plan mode. "
        "Fill title, summary, ordered steps and acceptance criteria; the plan body is the "
        "current plan markdown file. The user will approve, request revisions or defer."
    )
    category = "read"
    plan_only = True
    is_system_tool = True

    class Params(BaseModel):
        title: str = Field(description="Short plan title")
        summary: str = Field(default="", description="Short summary of the plan")
        steps: list[str] = Field(description="Ordered implementation steps")
        acceptance: list[str] = Field(default_factory=list, description="Acceptance criteria")

    params_model = Params

    async def execute(self, params: Params) -> ToolResult:
        # Normally intercepted in Agent._execute_tool; this fallback keeps the
        # registry contract valid for direct invocations.
        return ToolResult("Error: SubmitPlan 需要在计划模式的主 Agent 中执行。", is_error=True)
