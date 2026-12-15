# ArchCode

ArchCode 是一个用 Python 实现的 AI 编程助手。你可以在终端或浏览器里打开本地项目，让 Agent 阅读代码、规划修改、执行工具，再逐文件检查改动。

[快速开始](#快速开始) · [Web 工作台](#web-工作台) · [终端快捷键](REFERENCE.md#终端交互) · [架构](REFERENCE.md#架构) · [配置参考](REFERENCE.md#配置)

![ArchCode 工作台，中间展示任务筛选逻辑的审查建议，右侧显示计划、子智能体和引用文件](assets/screenshots/workspace.png)

*两张截图均来自本地运行的 Web 界面。TaskFlow 是示例仓库，模型回复和子任务活动使用模拟数据。*

## 快速开始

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

## Web 工作台

| 想做什么 | 操作 |
| --- | --- |
| 找回之前的任务 | 按 `Ctrl+K` 搜索命令、已打开工作区的会话或当前项目文件名 |
| 指定阅读范围 | 输入 `@` 引用文件，输入 `/` 选择命令或技能 |
| 跟进并行任务 | 打开右上角的会话概览，查看计划和子智能体，点击任务查看工具步骤与结果预览 |
| 查看上下文 | 在会话概览里检查上下文占用、压缩记录和引用文件 |
| 调整设置 | 在左下角管理模型、MCP、Skills、子 Agent、Hooks、权限和外观 |

### 逐文件审查改动

按 `Ctrl+K` 搜索 `Git`，打开只读审查。右侧按未暂存、已暂存和未跟踪分组，展开文件即可对照对话中的建议检查差异。

![Git 只读审查展开 tasks.py，红绿两行显示筛选逻辑的变化](assets/screenshots/git-review.png)

## 开发与扩展

终端和 Web 共用 [Agent 主循环](archcode/agent.py) 和 [运行时装配](archcode/runtime.py)。Web 后端使用 FastAPI，通过 SSE 将回复、工具调用和权限请求传给 React 前端。

- [架构与权限](REFERENCE.md#架构) 介绍消息流、工具执行和权限检查。
- [扩展机制](REFERENCE.md#mcp-工具接入) 介绍 MCP、Skills、Hooks、子 Agent、Worktree 和 Agent Teams。
- [工作目录与沙箱](REFERENCE.md#工作目录与沙箱) 列出会话、计划和记忆的存放位置。

前端开发时，在两个终端分别运行 `uv run archcode --web -w "../my-project"` 和 `npm --prefix web run dev`。打开 [Vite 开发页面](http://localhost:5173)，API 请求会代理到后端的 8000 端口。
