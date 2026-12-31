"""Business handlers for ArchCode's built-in Slash Commands.

Handlers only express command behaviour through CommandContext and CommandUI.
The Textual App supplies the concrete UI implementation.
"""

from __future__ import annotations

from archcode.commands.core import CommandContext, CommandSpec


REVIEW_PROMPT = (
    "请审查当前工作区的代码变更。重点关注逻辑错误、安全问题、"
    "性能问题和代码风格。"
)
MEMORY_TYPES = frozenset({"user", "feedback", "project", "reference"})


async def handle_help(context: CommandContext) -> None:
    name = context.raw_args.strip().lstrip("/").lower()
    if not name:
        rows = ["可用命令："]
        rows.extend(
            f"  {spec.usage:<28} {spec.description}"
            for spec in context.registry.visible_commands()
        )
        rows.append("输入 /help <命令> 查看详细用法。")
        context.ui.show_system("\n".join(rows))
        return
    spec = context.registry.find(name)
    if spec is None:
        context.ui.show_system(f"未找到命令: /{name}\n输入 /help 查看可用命令。")
        return
    detail = f"{spec.usage}\n{spec.description}"
    if spec.argument_hint:
        detail += f"\n{spec.argument_hint}"
    context.ui.show_system(detail)


async def handle_status(context: CommandContext) -> None:
    context.ui.show_system(context.ui.status_text())


async def handle_compact(context: CommandContext) -> None:
    await context.ui.run_manual_compact(context.raw_args)


async def handle_clear(context: CommandContext) -> None:
    await context.ui.clear_to_new_session()


async def handle_plan(context: CommandContext) -> None:
    await context.ui.toggle_plan_mode(context.raw_args)


async def handle_exit_plan(context: CommandContext) -> None:
    await context.ui.exit_plan_mode()


async def handle_jobs(context: CommandContext) -> None:
    context.ui.handle_jobs(context.raw_args)


async def handle_permission(context: CommandContext) -> None:
    await context.ui.configure_permission(context.raw_args)


async def handle_review(context: CommandContext) -> None:
    prompt = REVIEW_PROMPT
    if context.raw_args.strip():
        prompt += f"\n\n额外关注：{context.raw_args.strip()}"
    await context.ui.run_agent_task(prompt)


async def handle_session(context: CommandContext) -> None:
    args = context.raw_args.split()
    manager = context.session_manager
    session = context.session
    if manager is None:
        context.ui.show_system("当前运行不支持会话持久化。")
        return
    if not args:
        session_id = getattr(session, "session_id", "(none)")
        count = getattr(getattr(session, "meta", None), "message_count", 0)
        context.ui.show_system(f"当前会话：{session_id}\n消息数：{count}")
        return
    command = args[0].lower()
    if command == "list" and len(args) == 1:
        metas = manager.list_sessions()
        if not metas:
            context.ui.show_system("没有可恢复的历史会话。")
            return
        context.ui.show_system(
            "历史会话：\n" + "\n".join(
                f"  {meta.id}  ·  {meta.title or '未命名'}  ·  {meta.message_count} 条"
                for meta in metas
            )
        )
        return
    if command == "new" and len(args) == 1:
        await context.ui.clear_to_new_session()
        return
    if command == "resume":
        if len(args) != 2:
            context.ui.show_system("用法：/session resume <id>")
            return
        await context.ui.resume_session(args[1])
        return
    if command == "delete":
        if len(args) < 2:
            context.ui.show_system("用法：/session delete <id> --confirm")
            return
        target = args[1]
        if "--confirm" not in args[2:]:
            context.ui.show_system(
                f"将删除会话：{target}\n确认执行：/session delete {target} --confirm"
            )
            return
        if target == getattr(session, "session_id", None):
            context.ui.show_system("不能删除当前活跃会话。请先 /session new 或恢复其他会话。")
            return
        if manager.delete(target):
            context.ui.show_system(f"已删除会话：{target}")
        else:
            context.ui.show_system(f"未找到会话：{target}")
        return
    context.ui.show_system(
        "用法：/session [list|new|resume <id>|delete <id> --confirm]"
    )


async def handle_memory(context: CommandContext) -> None:
    manager = context.memory_manager
    if manager is None:
        context.ui.show_system("当前运行不支持长期记忆。")
        return
    from archcode.memory.long_term import MemoryConflict

    show = context.ui.show_system
    args = context.raw_args.split(maxsplit=3)
    command = args[0].lower() if args else "list"
    scope = args[1] if len(args) > 1 else "all"
    try:
        if command == "status":
            r = manager.status
            show(f"最近提取 {r['state']} {r.get('at', '')} {r.get('error', '')}\n"
                 f"新增 {r.get('created',0)} · 更新 {r.get('updated',0)} · 跳过 {r.get('skipped',0)} · "
                 f"{r.get('elapsed_ms',0)} ms · 输入/输出 {r.get('input_tokens',0)}/{r.get('output_tokens',0)} token")
            return
        if command == "add" and scope in MEMORY_TYPES and len(args) >= 3:
            added = await manager.add_manual(scope, context.raw_args.split(maxsplit=2)[2])
            show("已添加长期记忆。" if added else "记忆重复或内容无效。")
            return
        if scope in ("user", "project", "all"):
            scopes = ("user", "project") if scope == "all" else (scope,)
            if command == "list" and len(args) <= 2:
                lines = []
                for region in scopes:
                    entries = manager.list_entries(region)
                    lines.append(f"{region} {len(entries)} 条")
                    lines.extend(f"{e.id} · {e.memory_type} · {e.source} · {e.updated_at or '时间未知'} · {e.name}"
                                 for e in entries)
                show("\n".join(lines))
                return
            if command == "clear" and len(args) >= 2:
                if args[2:] != ["--confirm"]:
                    show(f"确认清除全部 {scope} 记忆：/memory clear {scope} --confirm")
                    return
                for region in scopes:
                    counts = manager.clear_report(region)
                    show(f"{region} 已清除 {counts['removed']} 条，跳过 {counts['skipped']} 个文件。")
                return
            if scope != "all" and len(args) >= 3 and command in ("show", "delete", "update"):
                entry = manager.detail(scope, args[2])
                if command == "show":
                    show(entry["content"])
                    return
                if command == "delete" and args[3:] != ["--confirm"]:
                    show(f"确认删除 {entry['name']}：/memory delete {scope} {args[2]} --confirm")
                    return
                if len(args) == 4:
                    manager.change_manual(scope, args[2], entry["version"],
                                          content=args[3] if command == "update" else None)
                    show("记忆已更新。" if command == "update" else "记忆已删除。")
                    return
    except (LookupError, ValueError, MemoryConflict, OSError, RuntimeError):
        show("操作失败，请检查记忆 ID、内容、目录权限，或刷新后重试。")
        return
    show("/memory list [user|project] · status · add <type> <内容> · show <scope> <id> · "
         "update <scope> <id> <内容> · delete <scope> <id> --confirm · clear <scope|all> --confirm")


def create_skill_command(executor, skill_name: str, description: str) -> CommandSpec:
    """为已发现的 Skill 创建同名 Slash 命令(skills-design.md §4 闭包工厂)。

    禁止在循环体内直接 def handler——闭包捕获陷阱;工厂每次调用开新作用域。
    语义为 PROMPT 型:本地激活 Skill,再把用户参数作为任务文本交给 Agent。
    """

    async def handle_skill_command(context: CommandContext) -> None:
        message = executor.activate(
            skill_name, context.raw_args, conversation=context.conversation
        )
        if message.startswith("Error"):
            context.ui.show_system(message)
            return
        context.ui.show_system(message)
        trigger = context.raw_args.strip() or skill_name
        await context.ui.run_agent_task(trigger)

    return CommandSpec(
        name=skill_name,
        description=f"[skill] {description}",
        usage=f"/{skill_name} [参数]",
        handler=handle_skill_command,
    )


async def handle_skill(context: CommandContext) -> None:
    """管理入口:/skill list | info <name> | reload(skills-design.md 0.4)。"""
    executor = context.skill_executor
    if executor is None:
        context.ui.show_system("当前运行未启用 Skills。")
        return
    parts = context.raw_args.split(maxsplit=1)
    sub = parts[0].lower() if parts else "list"

    if sub == "list":
        manifests = executor.loader.manifests()
        if not manifests:
            context.ui.show_system(
                "未发现任何 Skill。检查三层目录:\n"
                "  <work_dir>/.archcode/skills/\n"
                "  <源码根>/.archcode/skills/\n"
                "  archcode/skills/builtin/"
            )
            return
        lines = ["已发现的 Skill:"]
        for name, manifest in sorted(manifests.items()):
            lines.append(
                f"  {name}  [{manifest.source}]  {manifest.description}"
            )
        context.ui.show_system("\n".join(lines))
        return

    if sub == "info":
        if len(parts) != 2:
            context.ui.show_system("用法:/skill info <name>")
            return
        name = parts[1].strip().lower()
        manifest = executor.loader.get(name)
        if manifest is None:
            context.ui.show_system(f"未找到 skill: {name}")
            return
        context.ui.show_system(
            f"name: {manifest.name}\n"
            f"source: {manifest.source}\n"
            f"path: {manifest.path}\n"
            f"checksum: {manifest.checksum[:16]}…\n"
            f"description: {manifest.description}"
        )
        return

    if sub == "reload":
        executor.loader.scan()
        context.ui.show_system(
            "已重新扫描 Skill 目录。目录变更将在下一个任务生效(命令集不变)。"
        )
        return

    context.ui.show_system("用法:/skill [list|info <name>|reload]")


def built_in_command_specs() -> list[CommandSpec]:
    """Return the startup registry for commands implemented in this scope."""

    return [
        CommandSpec("help", "显示可用命令及详细用法。", "/help [命令]", handle_help),
        CommandSpec("status", "显示当前运行状态。", "/status", handle_status),
        CommandSpec("compact", "压缩当前会话上下文。", "/compact [额外关注点]", handle_compact),
        CommandSpec("clear", "新建并切换至干净会话。", "/clear", handle_clear),
        CommandSpec("plan", "进入或退出 Plan Mode。", "/plan [任务]", handle_plan),
        CommandSpec("exit-plan", "退出 Plan Mode 并保留计划文件。", "/exit-plan", handle_exit_plan),
        CommandSpec("jobs", "查看或停止后台命令。", "/jobs [<task_id>|stop <task_id>]", handle_jobs),
        CommandSpec("permission", "查看或切换权限模式。", "/permission [mode <模式>]", handle_permission),
        CommandSpec("session", "管理持久化会话。", "/session [子命令]", handle_session),
        CommandSpec("memory", "查看和管理长期记忆。", "/memory [子命令]", handle_memory),
        CommandSpec("skill", "查看和管理 Skill。", "/skill [list|info <name>|reload]", handle_skill),
        CommandSpec("review", "审查当前代码变更。", "/review [额外关注点]", handle_review),
    ]
