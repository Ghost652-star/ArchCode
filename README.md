# ArchCode

**[下载 Windows x64 安装包 · v0.3.5](https://github.com/Ghost652-star/ArchCode/releases/download/v0.3.5/ArchCode-0.3.5-windows-x64-setup.exe)** · [发行说明与 SHA256 校验文件](https://github.com/Ghost652-star/ArchCode/releases/tag/v0.3.5)

[English](README.en.md) · [Windows 桌面版](#windows-桌面版) · [源码运行](#源码运行) · [架构](#架构) · [配置手册](REFERENCE.md#配置)

ArchCode 是一个用 Python 实现的 AI 编程助手。你可以在 Windows 桌面、浏览器或终端打开本地项目，安排多个 Agent 并行阅读代码，再对照工具记录和 Git 差异审查结果。

![ArchCode 工作台展示工作区会话、工具执行结果、子智能体和引用文件](assets/screenshots/workspace.png)

*工作台截图来自当前源码的 Web 界面，使用示例仓库、会话与子任务记录。Windows 安装包的界面以对应发行版本为准。*

## Windows 桌面版

从 [GitHub Releases](https://github.com/Ghost652-star/ArchCode/releases/latest) 获取最新版本，也可以按下方步骤从源码运行或[自行构建](#构建与发布)。

1. 运行 `ArchCode-<版本>-windows-x64-setup.exe`，分别选择程序目录和用户数据目录。需要 Windows WebView2 运行环境。
2. 打开工作区。没有 API Key 也能浏览文件、查看 Git 和创建空白会话。
3. 在「设置 → 模型」中选择用户作用域，填写服务地址、模型名和密钥。点击「测试连接」会向该服务发送一次简短请求。

在「设置 → 存储与数据」可查看各项目占用、迁移数据或更改缓存与日志位置；「设置 → 运行管理」可查看用量与费用、配置子 Agent 角色模型策略并清理检查点、工具结果等本地数据。迁移前请等待任务结束，选择空目录，并在重启后确认数据完整再处理旧副本。

在「关于与更新」中可以检查 GitHub 正式版、下载安装包并确认覆盖安装。**当前安装包未签名**，SHA256 仅用于校验完整性。请核对下载来源，更新前退出运行中的任务。

## 源码运行

需要 Python 3.11 或更高版本和 [uv](https://docs.astral.sh/uv/)。使用 Web 界面还需要 Node.js 和 npm。

### 1. 安装依赖

```bash
git clone https://github.com/Ghost652-star/ArchCode.git
cd ArchCode
uv sync
```

### 2. 连接模型

在 ArchCode 仓库的 `.archcode/config.yaml` 中配置模型。已有配置可跳过这一步。以下示例使用兼容 OpenAI Chat Completions 的接口。

```yaml
providers:
  - name: default
    protocol: openai-compat
    base_url: https://api.openai.com/v1
    model: gpt-4o-mini
    api_key: ${OPENAI_API_KEY}
```

将 `base_url` 和 `model` 换成服务商提供的地址和模型名，在启动 ArchCode 的终端设置环境变量 `OPENAI_API_KEY`。也支持 [OpenAI Responses 和 Anthropic Messages](REFERENCE.md#llm-providers)。

[完整配置示例](.archcode/config.yaml.example) 还包含 MCP 服务器配置。首次体验只需上面的 `providers` 部分。

### 3. 打开项目

在 ArchCode 仓库根目录执行以下命令。将 `../my-project` 换成你要查看的本地项目路径，路径中有空格时保留引号。

**Web 工作台**首次使用或更新前端后需要构建。启动后打开 [localhost:8000](http://localhost:8000)。

```bash
npm --prefix web ci
npm --prefix web run build
uv run archcode --web -w "../my-project"
```

**终端交互**和**单次提问**可直接运行。任选一条命令即可。

```bash
# 进入 Textual 终端界面
uv run archcode -w "../my-project"

# 输出一次回答后退出
uv run archcode -w "../my-project" -p "请找出项目入口和测试命令，列出依据，不修改文件。"
```

> 首次使用建议选择熟悉的项目，保留默认权限确认。会话等数据会写入目标项目的 `.archcode/`，提交前请检查忽略规则，避免提交本地配置、密钥和会话记录。

<details>
<summary>查看终端界面</summary>

![Textual 终端欢迎页，使用临时 TaskFlow 项目和示例模型](assets/screenshots/terminal.svg)

[终端快捷键与命令](REFERENCE.md#终端交互)

</details>

## Web 工作台

左侧按工作区整理会话，中间展示对话和工具执行，右侧可切换会话概览、文件与 Git 审查。重复的同类工具操作合并显示，执行失败时展开错误详情。窄窗口下，右侧面板可从工具栏打开为抽屉。

| 想做什么 | 操作 |
| --- | --- |
| 找回之前的任务 | 按 `Ctrl+K` 搜索命令、已打开工作区的会话或当前项目文件名，也可搜索历史消息正文并跳转到命中位置 |
| 指定阅读范围 | 输入 `@` 引用文件，输入 `/` 选择命令或技能，或选中代码后点击「引用到对话」 |
| 任务运行中补充要求 | 在输入框写下补充指令并点击「补充到当前任务」，在下一个安全决策点生效，不打断已发出的请求 |
| 跟进并行任务 | 打开右上角的会话概览，查看子智能体的排队、重试和执行进度，点击任务查看步骤和结果或取消后台任务 |
| 审查与撤销改动 | 在会话概览按轮查看文件改动、命令结果和执行报告，预览并撤销受控的写入或编辑 |
| 查看上下文 | 在会话概览里检查上下文占用、压缩记录和引用文件 |
| 调整设置 | 在左下角管理模型、MCP、Skills、子 Agent、Hooks、权限、外观、长期记忆与运行管理 |

### 逐文件审查改动

在右侧面板选择「Git」，也可以按 `Ctrl+K` 搜索 `Git`。只读审查按未暂存、已暂存和未跟踪分组，展开文件即可查看差异。「会话差异」显示本次会话里写入或编辑工具返回的差异。

![Git 只读审查按未暂存、已暂存和未跟踪分组，并展开会话恢复代码的差异](assets/screenshots/git-review.png)

### 自定义主题与壁纸

> 以下功能已在当前源码中提供，Windows v0.3.5 安装包尚未包含。壁纸默认关闭。

1. 打开「设置 → 外观 → 主题与颜色」，从经典、午夜、石墨、极光和松林中选择皮肤，搭配深浅模式和强调色。
2. 在「背景壁纸」中选择六款渐变之一，或拖入本地 PNG、JPEG、静态 WebP 图片。竖图可以试试「模糊填充」，用九宫格调整主体位置。
3. 点击「查看完整效果」预览工作区，满意后点击「应用」。打开「智能弱化背景」后，开始对话、执行任务或查看文件时，壁纸会自动淡化。

切换皮肤会保留字号、代码字体和界面密度。Web 版将图片保存在当前浏览器站点中，桌面版保存在所选用户数据目录中。详见[图片限制、存储与恢复](REFERENCE.md#背景壁纸)。

<details>
<summary>查看午夜皮肤和极光渐变的设置截图</summary>

![午夜皮肤下的背景壁纸与智能弱化选项](assets/screenshots/appearance.png)

</details>

## 编码交互与运行管理

> 以下功能已在当前源码中提供，Windows v0.3.5 安装包尚未包含。

- **代码引用**：在文件预览、Git 差异和助手代码块中选中连续行，点击悬浮栏「引用到对话」即可随问题发送（最多 10 段、共 32,000 字符）；引用随草稿保留，历史消息中可展开原文，查看来源文件、行号并点击「定位原文件」高亮对应行（Diff 旧版与助手代码块仅保留原文）。
- **历史消息检索**：`Ctrl+K` 搜索会话正文，命中项打开只读原文并高亮关键词，可上一处/下一处跳转；索引在后台建立，损坏或迁移后可在「设置 → 运行管理」重建。
- **实时补充**：任务运行中输入补充要求，点击「补充到当前任务」会在下一个安全决策点注入，不打断已发出的模型请求或工具调用；可撤回未消费指令，未送达可放回输入框。终端交互使用 `/steer <内容>`。
- **执行报告与安全恢复**：会话概览中按轮查看真实文件改动、命令退出码、工具失败、子任务与用量；受控的 EditFile/WriteFile 可预览并撤销，文件被手动修改或状态不明确时拒绝覆盖，撤销操作自身可反向恢复。支持从历史消息创建分支继续尝试，分支不会自动修改磁盘文件。
- **运行管理**：在「设置 → 运行管理」中查看 Token/缓存/费用统计与趋势、配置子 Agent 角色模型策略与价格、设置保留期限和诊断日志，并按类别清理检查点、工具结果、旧用量和索引。
- **多 Agent Studio**：会话概览「子智能体」提供任务列表、任务关系图与可选 2D 像素虚拟工位，展示真实阶段、模型、工具次数、耗时与 Worktree；视图会随主题、皮肤与减少动态效果设置适配。

## 长期记忆

Web 和桌面端打开 **设置 → 长期记忆**，用左上角的作用域选择「项目」或「用户」。支持查找、筛选、新建、编辑、删除和清空。列表下方可查看当前会话最近一次提取的状态和用量。修改在下一次任务开始时刷新。

- **项目记忆**只供当前项目使用。交互式主 Agent 完成任务后可能额外请求一次模型，自动提取项目知识或参考资料。自动提取不能删除条目、覆盖手动维护的条目或写入用户记忆。子 Agent 和单次调用 `-p` 不发起提取。
- **用户记忆**由你手动保存，所有项目均可读取。保存前请确认没有仅属于某个仓库的约定。旧版用户记忆仍会共享，可在设置中检查和删除。
- **读取与隐私**。目录会发送给当前模型，正文按需通过 `ReadFile` 读取。记忆使用本地 Markdown 明文保存。避免写入密码、密钥或其他敏感信息。清空记忆不会擦除旧会话中已出现的内容。

终端交互模式示例

```text
/memory add user 用中文解释代码
/memory add project 运行测试使用 uv run pytest
/memory list project
/memory show project <id>
/memory update project <id> 运行测试使用 uv run pytest -q
/memory delete project <id> --confirm
/memory status
```

`<id>` 使用列表中的标识。批量删除前请确认作用域，详见[长期记忆管理](REFERENCE.md#长期记忆管理)。

## 架构

```mermaid
flowchart TD
    Desktop["Windows · Tauri 2"] --> UI["React 工作台"]
    Browser["浏览器"] --> UI
    UI <-->|HTTP / SSE| API["FastAPI · 工作区与会话"]
    API --> Runtime["Python Agent 运行时"]
    TUI["Textual / 单次提问"] --> Runtime
    Runtime --> Context["会话记忆与上下文压缩"]
    Runtime --> Tasks["子 Agent 与后台任务"]
    Runtime --> Tools["权限检查与 Hooks"]
    Tools --> Builtin["文件、命令与 MCP 工具"]
    Runtime --> Scheduler["模型请求调度"]
    Tasks --> Scheduler
    Scheduler --> Models["OpenAI / Anthropic / 兼容接口"]
```

同一进程中，使用相同服务地址和凭据的模型请求共享调度。默认最多并发 2 个请求。遇到临时限流，尚未输出内容的请求可等待后重试。并发数和重试次数可在模型的高级请求设置中调整。

## 开发与扩展

终端和 Web 共用 [Agent 主循环](archcode/agent.py) 和 [运行时装配](archcode/runtime.py)。Web 后端使用 FastAPI，通过 SSE 将回复、工具调用和权限请求传给 React 前端。

- [架构与权限](REFERENCE.md#架构) 介绍消息流、工具执行和权限检查。
- [扩展机制](REFERENCE.md#mcp-工具接入) 介绍 MCP、Skills、Hooks、子 Agent、Worktree 和 Agent Teams。
- [工作目录与沙箱](REFERENCE.md#工作目录与沙箱) 列出会话、计划和记忆的存放位置。

前端开发时，在两个终端分别运行 `uv run archcode --web -w "../my-project"` 和 `npm --prefix web run dev`。打开 [Vite 开发页面](http://localhost:5173)，API 请求会代理到后端的 8000 端口。

## 构建与发布

在 Windows x64 准备 Python、uv、Node.js、Rust MSVC、Visual Studio C++ 构建工具、Windows SDK 和 NSIS。使用 PowerShell 7 在仓库根目录运行以下命令，按实际位置调整 NSIS 路径。

```powershell
./desktop/build.ps1 -Compiler "C:\Program Files (x86)\NSIS\makensis.exe"
```

[构建脚本](desktop/build.ps1) 会同步项目虚拟环境、编译前端与桌面程序、打包 Python 后端并运行[独立后端测试](desktop/smoke.py)。安装程序、`SHA256SUMS.txt` 和 `build-info.json` 输出到 `desktop/out/`。

[Windows 构建工作流](.github/workflows/windows.yml) 支持手动构建。推送与版本匹配的 `v*` 标签还会尝试创建 Release 草稿，发布前由维护者检查确认。
