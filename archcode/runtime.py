"""运行时装配:按工作目录组装一整套可运行的 agent 运行时。

抽取自 __main__ 的三分支公共装配序列(registry → ToolSearch → agent →
hooks → skills → agents 接线 → MCP 连接)。三分支与 webui 的工作区切换
共用同一份装配代码,消除手抄漂移(web 分支漏 _wire_agents 的教训)。
"""

from __future__ import annotations

import sys
from pathlib import Path

from archcode.agent import Agent
from archcode.hooks import HookEngine
from archcode.llm.client import create_client
from archcode.mcp import MCPManager
from archcode.memory import InstructionDocumentLoader
from archcode.permissions import PathSandbox, PermissionChecker, PermissionMode
from archcode.prompts import build_system_prompt
from archcode.skills import SkillExecutor, SkillLoader
from archcode.tools import create_default_registry
from archcode.tools.tool_search import ToolSearchTool


def build_tool_registry(work_dir: Path, protocol: str):
    """默认工具注册中心 + ToolSearch(延迟工具搜索入口) + 计划期专用 SubmitPlan。"""
    from archcode.tools.submit_plan import SubmitPlanTool
    registry = create_default_registry(work_dir=work_dir)
    registry.register(ToolSearchTool(registry, protocol=protocol))
    # SubmitPlan 只注册在主 Agent 注册表中；schema 与执行仅在计划模式开放，
    # 不计入默认 15 个工具。
    registry.register(SubmitPlanTool())
    # M6 AC-30: 延迟发现工具；默认授权关闭不可见、不可调用。
    from archcode.tools.session_search import SessionSearchTool
    registry.register(SessionSearchTool(work_dir))
    return registry


def _wire_hooks(config, work_dir: Path, agent: Agent) -> None:
    """创建 HookEngine 并接线(hooks-design §8)。诊断打 stderr。"""
    engine, diagnostics = HookEngine.from_config(
        config.hooks, work_dir=work_dir,
    )
    agent._hook_engine = engine
    for diagnostic in diagnostics:
        print(diagnostic, file=sys.stderr)


def _wire_skills(agent: Agent, tool_registry, work_dir: Path) -> SkillExecutor:
    """创建 SkillLoader / SkillExecutor 并接线(skills-design.md 7)。

    - loader 扫描三层目录,诊断打 stderr(遮蔽/解析失败);
    - LoadSkill 工具经 set_executor 接线(注册发生在 create_default_registry);
    - agent._skill_loader 供 Task 边界刷新 catalog。
    """
    loader = SkillLoader(work_dir=work_dir)
    executor = SkillExecutor(
        agent=agent,
        loader=loader,
        recovery=getattr(agent, "_recovery_state", None),
    )
    agent._skill_loader = loader
    tool = tool_registry.get("LoadSkill")
    if tool is not None and hasattr(tool, "set_executor"):
        tool.set_executor(executor)
    for diagnostic in loader.diagnostics:
        print(diagnostic, file=sys.stderr)
    return executor


def _wire_agents(config, agent: Agent, tool_registry, work_dir: Path, skill_executor=None, command_manager=None, resources=None) -> None:
    """创建 AgentLoader / TaskManager / AgentTool 并接线(sub-agent-design §11/§13)。

    - loader 扫描三层 agent 定义,诊断打 stderr;
    - AgentTool / TaskList / TaskGet 注册进主注册表;
    - agent._background_notifier 接后台通知 drain(§9.2),agent._agent_loader 供
      Task 边界刷新 <agent-catalog>(§2.5);
    - skill_executor.task_manager 供 skill fork 后台启动(§13);
    - WorktreeManager 单例 + restore_session(worktree-design §4/§2.7)。
    """
    from archcode.agents.loader import AgentLoader
    from archcode.agents.notification import make_background_notifier
    from archcode.agents.task_manager import TaskManager
    from archcode.paths import teams_dir
    from archcode.tools.agent_tool import AgentTool
    from archcode.tools.task_tools import register_task_tools
    from archcode.tools.team_tools import TeamCreateTool, TeamDeleteTool
    from archcode.worktree import WorktreeManager

    loader = AgentLoader(work_dir=work_dir)
    loader.load_all()
    for diagnostic in loader.diagnostics:
        print(diagnostic, file=sys.stderr)

    task_manager = TaskManager()
    # worktree 隔离:per work_dir 单例,启动时捡回未结束的会话(§2.7);
    # 后台清理任务由事件循环就绪处惰性启动(manager.ensure_cleanup_task)
    # M7 AC-32: 共享仓库级资源协调（锁/账本/清理任务/Team 写协调）
    if resources is None:
        from archcode.workspace_resources import resources_for
        resources = resources_for(work_dir)
    worktree_manager = WorktreeManager(work_dir, resources=resources)
    worktree_manager.restore_session()
    worktree_config = getattr(config, "worktree", None)
    if worktree_config is not None:
        worktree_manager._cleanup_interval = worktree_config.stale_cleanup_interval
        worktree_manager._cleanup_cutoff = worktree_config.stale_cutoff_hours
    agent._worktree_manager = worktree_manager

    # teams:per work_dir 单例(落点项目级,agent-teams-design §4.1)
    from archcode.teams import TeamManager

    team_manager = TeamManager(teams_dir(work_dir), worktree_manager=worktree_manager,
                               write_lock=resources.team_lock)
    agent._team_manager = team_manager
    teams_config = getattr(config, "teams", None)

    def child_client(alias):
        candidates = [p for p in config.providers if p.name == alias]
        if not candidates:
            candidates = [p for p in config.providers if p.model == alias]
        if len(candidates) != 1 or not candidates[0].resolve_api_key():
            raise ValueError("子 Agent 模型未配置、名称不唯一或缺少密钥")
        return create_client(candidates[0])

    agent_tool = AgentTool(
        llm_factory=child_client,
        agent_loader=loader,
        task_manager=task_manager,
        parent_agent=agent,
        worktree_manager=worktree_manager,
        team_manager=team_manager,
        teams_config=teams_config,
    )
    if command_manager is None and isinstance(agent, Agent):
        command_manager = getattr(agent, "_command_tasks", None)
    tool_registry.register(agent_tool)
    tool_registry.register(TeamCreateTool(team_manager, teams_config, registry=tool_registry))
    tool_registry.register(TeamDeleteTool(team_manager))
    register_task_tools(tool_registry, task_manager, command_manager)

    if command_manager is not None and hasattr(command_manager, "has_active_for_worktree"):
        try:
            def _busy(name, _wtm=worktree_manager, _cm=command_manager):
                return _cm.has_active_for_worktree(str(_wtm.worktree_dir / str(name)))
            worktree_manager.busy_check = _busy
            resources.register_busy_check(_busy)
        except Exception:
            pass
    agent._agent_loader = loader
    agent._background_notifier = make_background_notifier(task_manager)
    agent._task_manager = task_manager  # Web 端任务面板的只读数据源
    if skill_executor is not None:
        skill_executor.task_manager = task_manager


def build_agent_sync(config, work_dir: Path, tool_registry) -> Agent:
    """同步构建 agent(不开新 event loop)。"""
    provider = config.providers[0]
    sandbox = PathSandbox(project_root=str(work_dir))
    permission_checker = PermissionChecker(
        sandbox=sandbox,
        mode=PermissionMode.DEFAULT,
    )
    system_prompt = build_system_prompt(
        work_dir=str(work_dir),
        extra=config.system_prompt,
    )
    agent = Agent(
        client=create_client(provider),
        system_prompt=system_prompt,
        tool_registry=tool_registry,
        permission_checker=permission_checker,
        work_dir=work_dir,
        compression=config.compression,
        instruction_loader=InstructionDocumentLoader(),
    )
    from archcode.command_tasks import CommandTaskManager
    agent._command_tasks = CommandTaskManager(work_dir)
    guard = getattr(config, "guard", None)
    if guard is not None:
        agent.guard_enabled = bool(getattr(guard, "enabled", True))
    return agent


def wire_all(config, work_dir: Path, agent: Agent, tool_registry, resources=None) -> SkillExecutor:
    """hooks + skills + agents 三段接线(顺序与既有分支一致)。"""
    _wire_hooks(config, work_dir, agent)
    skill_executor = _wire_skills(agent, tool_registry, work_dir)
    _wire_agents(config, agent, tool_registry, work_dir, skill_executor, resources=resources)
    return skill_executor


def build_agent_runtime(config, work_dir: Path, protocol: str, resources=None):
    """一键装配:registry + agent + 全部接线。

    Returns: (tool_registry, agent, skill_executor)
    """
    tool_registry = build_tool_registry(work_dir, protocol)
    agent = build_agent_sync(config, work_dir, tool_registry)
    skill_executor = wire_all(config, work_dir, agent, tool_registry, resources=resources)
    return tool_registry, agent, skill_executor


async def connect_mcp(mcp_server_configs: list | None, tool_registry):
    """按配置连接 MCP server 并注册工具(配置为空时不建 manager)。

    Returns: (mcp_manager | None, errors, successes)
    """
    mcp_manager: MCPManager | None = None
    mcp_errors: list[str] = []
    mcp_successes: list[tuple[str, int]] = []
    if mcp_server_configs:
        mcp_manager = MCPManager()
        mcp_manager.load_configs(mcp_server_configs)
        try:
            mcp_errors, mcp_successes = await mcp_manager.register_all_tools(
                tool_registry
            )
        except Exception as e:
            print(f"[MCP init error] {e}", file=sys.stderr)
    return mcp_manager, mcp_errors, mcp_successes


def build_child_agent(
    parent, client, system_prompt, registry, checker, max_iterations,
    inherit_tool_history=False, work_dir=None, skill_env_owner_root=None,
) -> Agent:
    """Share policy and connections while keeping each child's mutable state local."""
    from copy import deepcopy
    from uuid import uuid4

    root = work_dir if work_dir is not None else parent._work_dir
    if registry is not None:
        from archcode.tools.registry import ToolRegistry
        from archcode.tools.file_state import FileState
        from archcode.tools.file_io import FileTool
        from archcode.tools import Bash, Glob, Grep

        # Filtering retains references to parent tools. Never mutate those instances.
        scoped = ToolRegistry()
        state = FileState()
        for tool in registry.list_tools():
            name = tool.name
            if name == "LoadSkill":
                from archcode.skills.tools import LoadSkillTool
                tool = LoadSkillTool()
            elif root is not None and isinstance(tool, FileTool):
                tool = type(tool)(Path(root), state=state)
            elif root is not None and isinstance(tool, (Bash, Glob, Grep)):
                tool = type(tool)(Path(root))
            elif isinstance(tool, ToolSearchTool):
                tool = ToolSearchTool(scoped, protocol=client.protocol)
            scoped.register(tool, registry.owner_of(name))
            if not registry.is_enabled(name):
                scoped.disable(name)
            if registry.is_discovered(name):
                scoped.mark_discovered(name)
        registry = scoped
    child = Agent(
        client=client,
        system_prompt=system_prompt,
        tool_registry=registry,
        permission_checker=checker,
        max_iterations=max_iterations,
        work_dir=root,
        compression=getattr(parent, "_compression", None),
        max_output_tokens=getattr(parent, "_max_output_tokens", None) if client is parent._client else None,
        tool_result_namespace=uuid4().hex,
    )
    child._hook_engine = parent._hook_engine
    if root is not None and root != parent._work_dir and child._hook_engine is not None:
        from copy import copy
        child._hook_engine = copy(child._hook_engine)
        child._hook_engine._work_dir = Path(root)
    if getattr(parent, "_memory_manager", None) is not None:
        from copy import copy
        child._memory_manager = copy(parent._memory_manager)
        child._memory_manager.auto_extract = False
        child._memory_manager.status = {"state": "idle"}
    child._skill_loader = deepcopy(parent._skill_loader)
    if registry and child._skill_loader and registry.get("LoadSkill"):
        registry.get("LoadSkill").set_executor(SkillExecutor(
            agent=child, loader=child._skill_loader, recovery=child._recovery_state,
        ))
    child._spawned = True
    # F01：只有运行时显式标注的受管 Worktree 归属才允许继承主项目技能环境；
    # 同目录内派生的普通子任务/技能 Fork 继承父 Agent 已持有的显式归属，绝不按目录前缀或标志猜测。
    owner = skill_env_owner_root
    if owner is None and getattr(parent, "_skill_env_owner_root", None) and parent._work_dir is not None and root == parent._work_dir:
        owner = parent._skill_env_owner_root
    child._skill_env_owner_root = str(owner) if owner else None
    if inherit_tool_history:
        child._replacement_state = deepcopy(parent._replacement_state)
    return child
