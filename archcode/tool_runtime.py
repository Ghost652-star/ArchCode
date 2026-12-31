"""M6 AC-26: centralized tool time budgets and runtime outcome helpers."""
from __future__ import annotations

# Default time budgets (seconds). Kept in one place so tool policies agree.
DEFAULT_TOOL_TIMEOUTS: dict[str, float] = {
    "ReadFile": 30.0,
    "Glob": 60.0,
    "Grep": 60.0,
    "Bash": 120.0,
    "MCP": 120.0,
}

# Tools that must never be interrupted inside the commit critical section and
# therefore do not get a wall-clock wait_for budget (cancellation is checked
# cooperatively before the write commits).
NO_BUDGET_TOOLS = frozenset({
    "WriteFile", "EditFile", "TodoWrite", "AskUserQuestion", "SubmitPlan",
    "TaskList", "TaskGet", "TaskStop", "ToolSearch", "LoadSkill",
    "TaskCreate", "TaskUpdate", "TeamCreate", "TeamDelete", "SendMessage",
})


def budget_for(tool_name: str, category: str = "") -> float | None:
    """Return the execution time budget for a tool, or None when unbounded."""
    if tool_name in NO_BUDGET_TOOLS:
        return None
    if tool_name.startswith("mcp_"):
        return DEFAULT_TOOL_TIMEOUTS["MCP"]
    return DEFAULT_TOOL_TIMEOUTS.get(tool_name)
