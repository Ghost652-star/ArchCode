"""ArchCode 的 prompt 组装 + dynamic reminders。

三个职责:
- ``PromptBuilder``:链式组装多条 ``PromptSection``,按 priority 排序输出
- ``build_system_prompt``:静态 system 字段的入口,7 个 section + environment
- ``build_plan_mode_reminder``:动态 system-reminder 文本,plan mode 时每轮重发
"""

from __future__ import annotations

from archcode.prompts.sections import (
    COMMUNICATION_SECTION,
    DOING_TASKS_SECTION,
    EXECUTING_ACTIONS_SECTION,
    IDENTITY_SECTION,
    PromptSection,
    SYSTEM_SECTION,
    USING_TOOLS_SECTION,
    environment_section,
)


class PromptBuilder:
    """链式组装多条 PromptSection,按 priority 排序输出。"""

    def __init__(self) -> None:
        self._sections: list[PromptSection] = []

    def add(self, section: PromptSection) -> "PromptBuilder":
        self._sections.append(section)
        return self

    def build(self) -> str:
        # 排序、空 section 跳过、整体空行 join
        ordered = sorted(self._sections, key=lambda s: s.priority)
        parts = [s.content.strip() for s in ordered if s.content.strip()]
        return "\n\n".join(parts)


def build_system_prompt(
    work_dir: str | None = None,
    extra: str = "",
) -> str:
    """组装完整的 system prompt:7 个 section + environment + 可选 extra。

    Args:
        work_dir: 当前项目工作目录;用于 # Environment 段,也用于 plan reminder。
                  None 时,environment section 仍会生成但工作目录显示 "(unknown)"。
        extra: 配置文件里 system_prompt 字段的自定义追加内容(项目级指令)。

    扩展契约:将来新增内建静态 prompt section 时,加 kwarg 时必须:
      1. 默认值 = ""(空字符串),不变现有调用方
      2. 空字符串时跳过对应 section(PromptBuilder 不会加空 content)
      3. 非空时才 ``b.add(PromptSection(name=..., priority=..., content=...))``
      4. priority 排到 70 之后(environment 是 70)
      5. 不要用 list[xxx] 这种"复杂数据"——保持 string 不变,数据拼装在调用方完成
      6. 新参数如果会在同一个 Task 的每轮变化，必须走
         ``conversation.add_system_reminder``，不能改动稳定 system 字段。

    ``AGENTS.md`` 项目指令是例外：它由 ``InstructionDocumentLoader`` 在
    一个 Task 开始时编译，再通过 ``append_project_instructions`` 追加到本函数
    的稳定输出；任务内不会变动，因此仍可作为 prompt-cache 前缀。
    详细见 docs/prompts-design.md。

    Returns:
        完整 system prompt 字符串,直接喂给 LLM client。
    """
    b = PromptBuilder()
    b.add(IDENTITY_SECTION)
    b.add(SYSTEM_SECTION)
    b.add(DOING_TASKS_SECTION)
    b.add(EXECUTING_ACTIONS_SECTION)
    b.add(USING_TOOLS_SECTION)
    b.add(COMMUNICATION_SECTION)
    b.add(environment_section(work_dir))
    prompt = b.build()

    if extra.strip():
        prompt = prompt + "\n\n" + extra.strip()
    return prompt


def append_project_instructions(base_prompt: str, compiled_instructions: str) -> str:
    """把已编译的稳定项目规则追加到协议 system prompt。

    ``compiled_instructions`` 只在一个用户任务开始时检查并冻结；因此这里
    不涉及 conversation history，也不会在 ReAct 循环中反复改写 system 前缀。
    """
    if not compiled_instructions.strip():
        return base_prompt
    return f"{base_prompt.rstrip()}\n\n{compiled_instructions.strip()}"


# ---------------------------------------------------------------------------
# Dynamic reminders(走 conversation.add_system_reminder 而不是 system 字段)
# ---------------------------------------------------------------------------


_PROGRESS_REMINDER_START = 12
_PROGRESS_REMINDER_EVERY = 8


def build_progress_reminder(iteration: int) -> str | None:
    """长任务的中途进度提醒（advisory，不阻断任何工具）。

    仅在第 12、20、28……轮触发一次。用于提醒模型区分"还有明确步骤"与
    "关键结果已获得但仍在反复核对"；不会按工具名或结果内容强制停止。
    """
    if iteration < _PROGRESS_REMINDER_START:
        return None
    if (iteration - _PROGRESS_REMINDER_START) % _PROGRESS_REMINDER_EVERY:
        return None
    return (
        f"[进度核对] 已连续执行 {iteration} 轮工具调用。请先判断任务是否已有可用结果：\n"
        "- 如果关键结果已获得，剩余不确定只集中在个别细节，请只用已有结果收尾，并明确标出不确定的点、依据和可选下一步；"
        "最多做一次简单核对，不要写脚本做逐字/逐像素或字形比对，也不要把一次核对展开成多轮分析。\n"
        "- 如果缺少某项能力且无法安全获得，请说明限制和可选下一步，不要用低效替代方案反复尝试。\n"
        "- 如果任务确实还有未完成的明确步骤（如分页读取、失败修复后的复验或用户明确要求的逐项校对），继续执行即可。"
    )


_PLAN_MODE_FULL_REMINDER_INTERVAL = 5


def build_plan_mode_reminder(
    plan_path: str,
    work_dir: str | None,
    *,
    iteration: int = 1,
) -> str:
    """构造 plan mode 的 reminder 文本。

    system-reminder 跟 system prompt 的区别:
    - system prompt 静态,session 启一次,在每轮 API 的 messages 里出现
    - system-reminder 动态,每轮重新发,让 LLM 知道"你现在在什么 mode / 状态"

    调用方把返回值塞进 conversation.add_system_reminder(text)。

    Args:
        plan_path: plan 文件的绝对路径(<work_dir>/.archcode/plans/{slug}.md)
        work_dir: 当前项目工作目录;None 时不显示项目边界提示。
        iteration: 当前 ReAct iteration。第 1、6、11……轮发送完整提醒，
            中间轮次发送简短提醒。

    Returns:
        提醒文本,会被包在 <system-reminder>...</system-reminder> 标签里发出。
    """
    if iteration > 1 and (iteration - 1) % _PLAN_MODE_FULL_REMINDER_INTERVAL:
        return (
            "Plan Mode 仍开启（严格只读）。仅可执行只读操作；只能修改计划文件：\n"
            f"{plan_path}\n"
            "不要修改其他项目文件，不要执行 Bash、MCP 或 Skill 工具。"
            "计划写完后用 SubmitPlan 提交审阅。完整 Plan Mode 工作流见此前提醒。"
        )

    work_dir_block = ""
    if work_dir:
        work_dir_block = (
            f"\n项目工作目录: {work_dir}\n"
            "  这个目录可能有代码(已有项目),也可能是空的(新项目)。\n"
            "  请只在这个目录及其子目录里工作。"
            "\n"
        )

    return (
        "Plan mode 已开启（严格只读）。\n\n"
        "允许的工具: ReadFile、Glob、Grep、TodoWrite、AskUserQuestion、只读探索子 Agent（Explore/Plan）。\n"
        "WriteFile 和 EditFile 只允许修改下面的计划文件；其他文件写入、Bash 命令、\n"
        "MCP 工具、Skill 工具和写入型子 Agent 都会被直接拒绝。"
        f"{work_dir_block}\n"
        "根据用户需求 + 项目当前状态,把方案写到下面的 plan 文件:\n"
        "  - 项目已有代码:可读相关文件理解现状,再设计增量改动\n"
        "  - 全新项目 / 新功能:基于用户描述和任何澄清问答直接设计\n"
        "  - 不确定的细节先问用户,别瞎假设\n"
        "计划写完后调用 SubmitPlan 工具提交用户审阅（title、summary、steps、acceptance）。\n"
        "用户会选择批准并实施、提出修改意见或暂不执行；在用户批准前不要修改项目源码。\n\n"
        f"Plan file: {plan_path}"
    )
