# ArchCode 使用与架构参考

[返回首页](README.md)

## 终端交互

### 快捷键

| 按键 | 功能 |
|------|------|
| `Enter` | 发送消息 |
| `Shift+Enter` / `Ctrl+J` | 输入框内换行 |
| `Ctrl+L` | 清空当前对话 |
| `Ctrl+C` | 退出 |

### 输入框命令

| 命令 | 功能 |
|------|------|
| `/clear` | 清空当前对话 |
| `/compact` | 手动触发上下文压缩（不受自动阈值限制） |
| `/quit` / `/exit` | 退出 ArchCode |
| `/plan` | 进入 Plan 模式（只读工具 + 写计划文件） |
| `/exit-plan` | 退出 Plan 模式 |
| `/mode <default\|accept\|bypass>` | 切换权限模式（`default` 写操作需确认，`bypass` 全部放行） |
| `/skill list` | 列出已加载的 Skill（三层来源 + 描述） |
| `/skill info <name>` | 显示指定 Skill 的 frontmatter 与文件路径 |
| `/skill reload` | 重新扫描 Skill 目录（下一 Task 生效） |
| `/skill-name [args]` | 激活指定 Skill（`$ARGUMENTS` 替换后钉入对话） |

### 权限/提问弹窗（HITL）

工具调用需要用户确认时，弹出内嵌选项：

| 按键 | 功能 |
|------|------|
| `↑` / `↓` | 在选项间移动 |
| `1` - `9` | 直接选第 N 项（数字热键） |
| `Enter` | 确认当前选项 |
| `Esc` | 拒绝 / 取消 |
| `Space` | 多选模式切换勾选（仅 AskUserQuestion） |

弹窗的两种场景：
- **权限询问**：Yes / No 二选一
- **AskUserQuestion**：LLM 提问的多项选择题，支持多选

## 架构

ArchCode 采用严格分层设计：

```
Presentation    app.py / driver.py / styles.tcss       # Textual TUI，渲染 AgentEvent
                webui/server.py + web/                  # FastAPI + React Web 界面（同一 AgentEvent 流的另一消费者）
       │
Orchestration  agent.py                              # 用户消息 → LLM 流 → AgentEvent → 工具执行
       │
Communication  llm/client.py                         # LLMClient + 各厂商协议实现
                llm/events.py                        # 协议无关的 StreamEvent
       │
Data           conversation/models.py                 # Message, ToolUseBlock, ToolResultBlock
                conversation/manager.py              # ConversationManager（历史 + token anchor）
                context/                             # 上下文压缩（工具结果预算 + LLM 摘要 + 恢复附件）
       │
Config         config.py / prompts/                  # YAML 配置 + 系统提示词
                mcp/                                 # MCP 协议适配（stdio + HTTP）
                tools/                               # 本地工具 + 工具注册中心
                permissions/                         # 5 层权限校验
Collaboration  teams/                                 # Agent Teams（文件邮箱 / 共享任务列表 / 队员记账）
                worktree/                            # worktree 任务隔离（创建 / 复用 / 后台清理）
```

### 权限系统（5 层）

```
Layer 0: AskUserQuestion 永远 HITL
Layer 1: Plan mode 专用路径
Layer 2: 安全命令放行 / 危险命令拒绝
Layer 3: 路径沙箱（文件工具必须在 work_dir 内）
Layer 4: 模式矩阵（default / accept / bypass）
Layer 5: HITL 弹窗（上面都没决定的）
```

`/mode bypass` 直接放行所有命令；`/mode default` 是默认安全模式。

### MCP 工具接入

ArchCode 通过 MCP（Model Context Protocol）接入任意外部工具 server：

- 支持 stdio（本地子进程）和 streamable HTTP（远程）两种传输
- 工具默认延迟加载（LLM 通过 `ToolSearch` 按需加载 schema）
- 自动重连（单次尝试）
- 部分 server 失败不影响其他

配置示例见下方「配置」章节。

### Skill 系统

通过 SKILL.md 向 Agent 注入领域知识与操作流程。放在项目级 `<work_dir>/.archcode/skills/` 或用户级 `<archcode-root>/.archcode/skills/`，启动时扫描建目录、按需激活。

```text
skills/
├── review.md              # 单文件型:frontmatter(name/description) + 正文(SOP 模板)
└── deploy/                # 目录型:可附带 tool.json 声明专属工具
    ├── SKILL.md
    └── tools.json
```

- **激活方式**：模型调 `LoadSkill` 工具，或用户 `/skill-name args` 命令
- **激活后**：正文渲染 `$ARGUMENTS` 后钉入对话顶部 `<active-skills>` 消息；目录型的专属工具注册到 ToolRegistry（所有权归属该 Skill）
- **allowedTools**（可选 frontmatter）：激活期间只允许声明内的工具（模型看不见 + 硬调进不去）
- **生命周期**：`/clear` 清激活集合 + 注销专属工具；`/session resume` 激活集合从零开始
- 三层优先级（project > user > builtin），同名遮蔽 + 诊断

### Hook 系统

在 Agent 生命周期的关键节点上声明式配置自动化动作。放在 `<work_dir>/.archcode/config.yaml` 的 `hooks:` 键（或用户级 config.yaml，追加合并）。

```yaml
hooks:
  # 写 .py 后自动格式化
  - id: auto-format
    event: post_tool_use
    if: 'tool == "WriteFile" && args.path ~= "*.py"'
    action:
      type: command
      command: "black $FILE_PATH"

  # 禁止修改 vendor 目录
  - id: block-vendor
    event: pre_tool_use
    if: 'tool == "WriteFile" && args.path ~= "vendor/**"'
    action:
      type: command
      command: "echo 'vendor 目录由包管理工具管理，请勿手动修改'"
    reject: true
```

- **8 个事件**：session_start / turn_start / pre_tool_use / permission_request / post_tool_use / post_tool_use_failure / turn_end / session_end
- **条件**（`if`，可选）：`==` `!=` 精确/反向，`=~` 正则，`~=` glob（同 .gitignore）；`&&` / `||` 组合（不可混用）
- **四种执行器**：command（shell 命令）、prompt（注入提示词）、http（发请求）、agent（子 Agent，预留）
- **占位符**：`$EVENT` `$TOOL_NAME` `$FILE_PATH` `$MESSAGE` `$ERROR` `$TOOL_ARGS.<key>`
- **执行控制**：`reject: true`（拦截工具调用）、`once: true`（仅首次触发）、`async: true`（后台执行不等待）
- **三层追加合并**：应用级 + 项目级 + local 的 hooks 叠加生效

### 子 Agent(SubAgent)

主 Agent 通过统一的 `Agent` 工具把子任务派发给专门的子 Agent(独立上下文 + 收窄工具集),像调用普通工具一样自然。两种派发模式,按任务性质选:

```
任务类型?
├─ 固定角色、可限制工具 → 指定 subagent_type → 定义式(独立上下文、可选模型)
│   项目级 .archcode/agents/*.md > 用户级 > 内置(Explore / Plan / general-purpose)
└─ 临时任务、需要对话上下文 → subagent_type 留空 → Fork(继承父对话、命中缓存)
```

- **定义式**:一个 agent 类型 = 一个 Markdown 定义文件(YAML frontmatter + 正文系统提示)。`tools` / `disallowedTools` 白黑名单裁剪能力;`permissionMode` 定权限基调;`maxTurns` 限轮次。在项目里新建定义文件,下次调用即可用。
- **Fork**:继承父 Agent 完整对话,拿到任务从头跑到尾,**始终后台运行**,结果经 `<task-notification>` 异步回传,主 Agent 不阻塞。
- **四道防线**工具过滤:全局禁止(不能 spawn / 不能问用户 / 不能调度)+ 自定义收紧 + 后台白名单 + 定义黑白名单。
- 定义式子 agent 默认前台同步执行(`run_in_background: true` 或定义 `background: true` 可转后台);用 `TaskList` / `TaskGet` 查后台任务。
- **权限**　普通子任务遇到需要确认的操作会拒绝执行。团队成员还会向负责人发送权限通知，消息不构成授权，也不会自动重试。已有的 `dontAsk` 模式仍按自身权限矩阵执行。
- **工具范围**　MCP 工具也受角色黑白名单约束。Skill Fork 未指定 `allowedTools` 时使用独立的后台工具集，可使用已启用的 MCP 工具。指定列表后，普通工具和 MCP 工具必须在列表中，系统工具单独保留。缺失、禁用或禁止的依赖会阻止启动。子任务无法通过 inline Skill 新增专属工具。
- **停止与结果**　停止主对话会停止当前前台委派。已启动的后台任务可在会话概览中单独取消。“已启动”仅表示派发成功。限流、压缩和工具执行都是过程状态，最终以任务详情为准。取消不会撤销已写入的文件。一次性 Worktree 结束时检查改动，有改动时保留副本，团队副本留给后续唤醒。
- **界面管理(Web 设置面板)**："子 Agent"节展示全部生效定义(来源层 / 模型 / 轮次预算 / 权限模式 / 工具白名单);新建、编辑、删除直接操作定义文件;内置定义(Explore / Plan / general-purpose)可"复制为项目级/用户级"后修改——同名即遮蔽内置,本体保持只读不可变。
- **Skill 联动**:skill 的 `mode: fork` 会创建后台子 agent 执行该 skill(按 `context` 档位携带父对话、按 `allowedTools` 过滤工具集);`mode: inline` 维持钉 SOP 进主对话。

### Worktree 任务隔离

`Agent` 工具带 `isolation: "worktree"` 时为任务创建独立 git worktree 副本,并行任务互不踩踏同一工作目录:

- **创建**:副本统一落在 `<work_dir>/.archcode/worktrees/<name>`(白名单 slug 校验,`/` 压平为 `+`;分支名 `worktree-<name>`);目录已存在且 HEAD 可读时直接复用,不重复执行 `git worktree add`
- **提示注入**:系统提示词向子 agent 声明"你处于隔离的工作树副本,改动不影响主工作目录",并告知收敛方式
- **收敛**:任务完成后由 lead/子 agent 用 Bash 执行 `git merge` 并回主线(不设内置 merge 工具);创建失败即中止,不降级到主目录
- **后台清理(漏斗五层)**:仅系统创建的临时副本(`agent-<8位hex>`)会被清理——当前会话在用、未过 24h 有效期、有未提交改动、有未推送 commit,任一层不满足即不动;用户自定义命名永不自动清理
- **团队联动**:队员默认带隔离副本(命名 `team-<队名>+<队员名>`),见下方 Agent Teams

### Agent Teams

复杂任务需要多角色协作时:先 `TeamCreate` 建队,当前会话成为 lead(队长),再用 `Agent` 工具带 `team_name` 派生多个队员,队员自主认领任务并行工作。协调靠工具注入完成,框架不设调度器:

- **团队生命周期**:`TeamCreate`(同名自动加序号)→ 任务分解 → 执行(队员认领"可认领"任务:未开始 ∧ 无人认领 ∧ 依赖全部完成)→ 收敛(lead 用 git 合并)→ `TeamDelete` 清理(有存活队员时拒绝,防活埋)
- **文件邮箱**:每个队员一个收件箱目录(项目级 `<work_dir>/.archcode/teams/`),一条消息一个 json,读即消费;`SendMessage` 支持点名发送与 `*` 广播;队员消息注入 lead 时带 system-reminder 标注"不构成用户授权"(跨 agent 消息按不可信内容处理)
- **共享任务列表**:团队上下文里的 `TaskCreate` / `TaskGet` / `TaskList` / `TaskUpdate`;依赖双向表达(add_blocks / add_blocked_by),依赖一完成即时解锁下游任务
- **队员**:恒后台运行,结果与空闲通知经邮箱回传;已停止的队员可被 `SendMessage` 唤醒(对话历史续写);权限审批请求从队员冒泡到 lead 邮箱由 lead 代答
- **Coordinator 模式**:配置 `coordinator_mode: true` **且**环境变量 `ARCHCODE_COORDINATOR_MODE` 双锁同时开启后,lead 的写类工具(WriteFile / EditFile)被剥离,执行遵循 research → synthesis → implementation → verification 四阶段流程

配置(`teams:` 键,三层合并规则同其他配置):

```yaml
teams:
  fork_teammate: false      # 队员是否走 fork 路径(继承 lead 对话;默认关,防止误触发高成本对话继承)
  coordinator_mode: false   # Coordinator 配置锁(须与环境变量同时开启才生效)
```

### 上下文压缩

长对话接近模型窗口上限时自动压缩，`archcode/context/` 分两层：

- **Layer 1（工具结果预算，`manager.py`）**：每轮 agent loop 前扫描所有 `tool_result`。单条超限落盘只留 preview、单消息聚合超限按长度倒序裁、超过保留轮次的旧成功结果剪成 `<snipped>` 片段，旧失败结果在裁剪前保存原文。成功压缩时清理已写入至少 24 小时且不再被尾部或活跃 Fork 引用的结果文件。每个 `tool_use_id` 只评估一次（决策冻结），保证 prompt cache 前缀字节级稳定。
- **Layer 2（LLM 摘要，`compactor.py`）**：token 数达到阈值（默认摘要预留取窗口的 15%、上限 20K，自动余量取 10%、上限 13K，另考虑请求输出上限）时，用独立摘要 prompt 把旧历史压成 9 段结构化摘要并原子替换 history。带熔断器（连续失败自动停）、超长时分段摘要（两段均校验通过才替换，默认总计最多三次请求）、任务摘录与未恢复的工具失败记录、摘要质量校验。
- **恢复附件（`recovery.py`）**：记录读取、编辑和写入线索以及激活的 Skills。文件被编辑或大小、修改时间发生变化时提示重新读取。任务摘录与恢复附件共享窗口 8% 的估算预算，最多 16,000 字符。检查点保存任务摘录、历史文件操作和工具失败线索，重启后不自动读取文件。

`/compact` 可随时手动触发压缩（跳过阈值检查）。压缩进度、token 用量在 TUI 状态栏实时显示。摘要也可走独立 provider（默认 MiniMax，见配置章节）。

## 配置

以下默认路径适用于源码运行。Windows 安装版使用安装向导指定的用户数据目录。每个项目默认保留各自的 `.archcode/`，桌面版可以单独迁移项目数据。配置导出仅包含模型名、协议、供应商名称和常规服务地址，导入后需要重新填写密钥。

配置文件按优先级合并，后面的文件优先。providers 列表整体替换，hooks 追加合并：

1. `<archcode-root>/.archcode/config.yaml`
2. `<work_dir>/.archcode/config.yaml`
3. `<work_dir>/.archcode/config.local.yaml`

`<archcode-root>` 是 ArchCode 自身的安装或源码根目录；`<work_dir>` 是通过 `-w` 指定的当前工作项目目录。真实配置可能包含密钥，请检查各仓库的忽略规则；仓库只提供 `.archcode/config.yaml.example` 作为可复制模板。

### LLM Providers

支持的协议：

| 协议 | 说明 |
|------|------|
| `openai-compat` | Chat Completions，适用于 OpenAI 兼容中转、vLLM、Ollama、DeepSeek 等 |
| `openai` | OpenAI Responses API |
| `anthropic` | Anthropic Messages API（支持 thinking） |

配置示例：

```yaml
providers:
  - name: deepseek
    protocol: openai-compat
    base_url: https://api.deepseek.com
    model: deepseek-v4-flash
    api_key: ${OPENAI_API_KEY}
    max_output_tokens: 16384
```

`api_key` 支持 `${VAR}` 模板，从环境变量读取（不进 git）。

### 请求调度

在单个供应商条目下可加入以下可选配置，与 `model` 同级。

```yaml
request_policy:
  max_concurrent: 2
  requests_per_minute: 0
  max_retries: 5
  retry_initial_seconds: 2
  retry_max_seconds: 60
  prioritize_main_agent: true
  retry_enabled: true
```

每分钟请求上限为 0 时不额外限制频率。服务端要求更长等待时遵循 `Retry-After`。已输出部分内容的请求不会自动重放。桌面版出现问题时，可从「设置 → 诊断中心」导出运行摘要和错误类别。

### MCP Servers

任意遵循 MCP 协议的 server 都可接入。两种 transport 二选一：

```yaml
mcp_servers:
  # ── stdio: 本地子进程 ─────────────────────────────

  # GitHub（npx 拉取官方 server）
  - name: github
    command: npx
    args: ["-y", "@modelcontextprotocol/server-github"]
    env:
      GITHUB_TOKEN: "${GITHUB_TOKEN}"

  # 本地文件系统（限制在指定目录）
  - name: filesystem
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/project"]

  # 自己写的 Python server
  - name: my_server
    command: python
    args: ["-m", "my_mcp_server"]

  # uvx 运行的 PyPI 包
  - name: doc_search
    command: uvx
    args: ["some-mcp-server"]

  # ── streamable_http: 远程服务 ─────────────────────

  # 自托管 MCP 网关
  - name: corp_gateway
    url: https://mcp.corp.example.com
    headers:
      Authorization: "Bearer ${MCP_TOKEN}"

  # SaaS 平台的 MCP endpoint
  - name: notion
    url: https://api.notion.com/mcp
    headers:
      Authorization: "Bearer ${NOTION_KEY}"
```

**任意 server 都遵循同样流程**：
1. 启动时连接（某个失败不影响其他）
2. 调用 `tools/list` 拿工具清单
3. 包成 `MCPToolWrapper`（`should_defer=True`）
4. LLM 通过 `ToolSearch` 按需加载 schema

配置也可通过 Web 设置面板的"MCP 服务器"节新增 / 编辑 / 删除（含环境变量），写入对应作用域的 `config.yaml`，重启生效。

发现新 server：搜索 `mcp-server-*`（npm / PyPI）、看 [MCP 官方 server 列表](https://github.com/modelcontextprotocol/servers)。

### 上下文压缩配置

压缩配置按应用、项目、本地三个层级逐字段覆盖。省略字段或使用空块时继承下层设置，显式 `enabled: false` 会保留。默认值只用于未配置的字段。

自动压缩阈值使用模型窗口减去 `summary_output_reserve` 和 `auto_safety_margin`，最低为窗口的一半。`/compact` 和超窗后的强制压缩跳过门槛检查。`manual_safety_margin` 仍可从旧配置读取，目前没有手动触发门槛。

```yaml
compression:
  enabled: true            # 总开关
  single_char_limit: 50000 # Layer 1: 单条 tool_result 落盘阈值（字符）
  aggregate_char_limit: 200000  # Layer 1: 单消息内聚合阈值
  preview_chars: 2000      # 落盘后 preview 长度
  summary_output_reserve: 20000 # 自动压缩计算中的摘要预留
  auto_safety_margin: 13000    # 自动压缩计算中的安全余量
  keep_recent_turns: 10    # Layer 2: 保留最近 N 轮原文
  max_summary_failures: 3  # auto_compact 熔断阈值
  # 摘要可走独立 provider（默认关闭，走主对话 client）
  summary_provider:
    enabled: false
    protocol: openai-compat
    base_url: https://api.MiniMax.io/v1
    model: MiniMax-M3
    api_key_env: MINIMAX_API_KEY
```

## 文件编辑与命令执行

主 Agent 的默认工具仍为 15 个。本轮沿用 ReadFile、EditFile、WriteFile 和 Bash 的入口。

- **读取与续读**　ReadFile 返回带行号的正文和读取进度。行号从 1 开始，offset 从 0 开始。单页默认最多 2,000 行，另受字符预算限制。按返回的 offset 和 column 续读超长行。分页必须来自同一版本。只有实际进入模型请求的页面才用于写入判断。
- **局部修改**　先读取目标区域，再用 EditFile 提交唯一的原文。匹配计入重叠位置，重复时最多显示五处行号及附近片段。换行标准化只用于定位，未修改区域保持原始字节。相同内容不会触发磁盘写入。
- **整文件覆盖**　WriteFile 允许新建文件。覆盖已有文件要求当前 Agent 知道完整的最新内容。修改时间、大小或内容发生变化时，先重新读取并合并其他修改。自动接受编辑模式同样执行检查。新会话、Fork 和压缩后的写入可能需要补读。
- **文件格式与并发**　支持 UTF-8 及 BOM，整文件覆盖沿用主要行尾，默认新建为 UTF-8、LF。无法解码、包含 NUL、只读或有多个硬链接的已有文件拒绝替换。同进程按实际路径协调写入，写入同目录临时文件后再检查和替换。外部程序不受进程内锁约束。
- **输出与恢复**　开启压缩且有会话结果目录时，超过 10,000 字符或配置单条上限的输出优先落盘，预览附带位置。使用 ReadFile 按权限回读。无法保存、识别出疑似凭证或超出采集上限时，遵循工具提示缩小查询范围。识别凭证只是启发式保护，请避免直接输出秘密。
- **命令**　非零退出码随错误返回。标准输出和标准错误各保留最多 1 MiB 原始字节，超限只捕获头尾，遗漏部分无法从落盘文件恢复。取消和超时按 Windows Job 或 POSIX 进程组清理。Bash 直接发起的文件修改不经过 EditFile / WriteFile 的版本校验。

## 工作目录与沙箱

`-w` 参数指定工作目录，工具读写的相对路径以它为基准。运行时数据区分为应用级与项目级；请在目标仓库中按需配置 .gitignore。

```text
<archcode-root>/.archcode/        # ArchCode 自己的应用级数据
├─ config.yaml                    # 本机 API / Provider / hooks 配置
├─ AGENTS.md                      # 用户级指令文档
├─ skills/                        # 用户级 Skill（跨项目通用）
└─ memory/                        # 用户级长期记忆

<work_dir>/.archcode/             # 当前工作项目的数据
├─ config.yaml                    # 项目级配置（可含 hooks）
├─ config.local.yaml              # 本地覆盖（不进 Git）
├─ AGENTS.md                      # 项目私有指令文档
├─ skills/                        # 项目级 Skill
├─ agents/                        # 项目级子 Agent 定义
├─ teams/                         # Agent Teams 状态（邮箱 / 共享任务列表 / 注册表）
├─ worktrees/                     # worktree 任务隔离副本（临时副本后台自动清理）
├─ sessions/                      # 当前项目的会话 JSONL
├─ session/tool-results/          # 按会话和子 Agent 隔离的工具结果
├─ plans/                         # 当前项目的计划文件
├─ debug.log                      # 日志（追加模式）
└─ memory/                        # 项目级长期记忆
```

其中，`sessions/` 用于恢复某个具体对话，`session/tool-results/` 是可在压缩后清理的临时文件，`plans/` 保存项目工作计划，两个 `memory/` 分别保存用户级与项目级长期知识。实际运行时目录会随着工作项目和本机配置产生，不属于源码，也不应提交。

```bash
# 沙箱以 F:/myproject 为根，工具以该目录为工作目录
uv run archcode -w F:/myproject
```

不指定 `-w` 时，默认用当前目录（`os.getcwd()`）。

## 会话与任务恢复

- 新工具结果使用会话专属目录。历史中已有的工具结果引用仍可读取，压缩只清理当前会话拥有且未被活动 Fork 引用的结果。
- Web 会随会话保存带消息 ID 的受理回执。重连或重启后重发相同 ID 会返回原回执。工具执行被中断时，恢复材料会标明结果未知，核对文件与命令的实际状态后再决定是否重跑。
- SSE 按运行 ID 和事件序号接续。事件离开回放窗口后，界面读取当前会话快照，再继续接收事件。子 Agent 历史保留任务摘要、工具步骤与结果预览，重启前未结束的任务标记为中断。
- 桌面迁移只在主会话、后台子任务和记忆写入都已收尾时开始。复制和校验期间暂停写入，迁移成功后重启以启用新目录。迁移失败时恢复写入。
- Web 保存模型设置后更新空闲会话，运行中的会话从下一条消息开始采用新配置。重新加载命令仍用于 Skills、子 Agent 和 Hooks。MCP 配置需要重启。

## 测试

以下命令适用于包含本地 `tests/` 目录的开发环境。当前仓库未跟踪该目录，直接克隆后没有这些测试用例。

```bash
uv run pytest                           # 全部测试
uv run pytest tests/test_mcp_*.py       # MCP 相关
uv run pytest -k conversation           # 按名字过滤
```


## 长期记忆管理

在交互式终端使用 `/memory`，或在 Web、桌面端使用「设置 → 规则与记忆」中的长期记忆分组。

| 命令 | 用途 |
|---|---|
| `/memory list [user或project]` | 省略作用域时显示两组记忆及 ID |
| `/memory add <type> <正文>` | user、feedback 跨项目共享，project、reference 限当前项目 |
| `/memory show <scope> <id>` | 查看一条正文 |
| `/memory update <scope> <id> <正文>` | 更新后由用户手动维护 |
| `/memory delete <scope> <id> --confirm` | 删除单条 |
| `/memory clear <scope> --confirm` | 清空 user、project 或 all 范围内的有效条目，包含未进入模型目录的条目 |
| `/memory status` | 查看当前会话最近的提取结果及独立用量 |

手动输入上限为 8192 字符，首行作为标题。目录每个范围最多展示 200 条，合计使用不超过 25 KiB 的注入预算。正文与索引分开存储，编辑请使用管理入口，直接修改 MEMORY.md 会被重新生成的索引覆盖。旧条目没有来源信息时按未知处理，自动提取无权覆盖。

设置页报告编辑冲突时，先复制未保存的内容，再重新加载。自动提取遇到版本冲突会跳过本次写入。提取诊断仅在当前运行会话中保留，模型未返回用量时统计可能为零。

## 背景壁纸

「设置 → 通用（原外观）」提供经典、午夜、石墨、极光和松林五套皮肤。每套可单独选择深浅模式和强调色。主题和壁纸需要点击「应用」，关闭设置会放弃预览，排版与交互即时保存。

- 支持静态 PNG、JPEG、WebP，单张最多 20 MiB 和 4000 万像素。可选择、拖入或在选图区粘贴。导入时等比缩放至最长边 3840 像素以内并转为 WebP，保留原文件。
- 背景默认关闭。裁剪填满适合宽屏，完整显示保留原图比例，模糊填充可用于竖图。九宫格控制位置。智能弱化使会话、运行任务和打开文件面板时的可见度依次降至设定值的 75%、55%、35%，另有阅读遮罩。
- Web 图片只保存在当前站点的 IndexedDB，请使用 localhost、回环地址或 HTTPS。清除站点数据或更换端口后可能需要重新导入。桌面版使用用户数据目录下的 appearance/wallpapers，随用户数据迁移。两端不共享图片库。
- 图片库最多 12 张。关闭壁纸和恢复默认背景均保留图片。删除已应用的图片前先关闭或切换并应用。删除只影响本地副本，即时生效。图片缺失时使用主题底色，在背景设置中重新选择即可。
