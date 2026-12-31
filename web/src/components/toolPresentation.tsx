import {Bot, FilePenLine, FileText, ListChecks, Plug, Search, Terminal, Wrench} from 'lucide-react'

/** 前端唯一的工具展示规则表（标题 / 类别 / 图标），未知工具与 MCP 走通用降级。 */
export const TOOL_VERBS: Record<string, string> = {
  Bash: '终端',
  ReadFile: '读取',
  WriteFile: '写入',
  EditFile: '编辑',
  Grep: '搜索',
  Glob: '查找',
  Agent: '子代理',
  TodoWrite: '任务清单',
  LoadSkill: '技能',
  TaskList: '任务',
  TaskGet: '任务',
  TaskStop: '停止任务',
  TaskOutput: '任务输出',
  TeamCreate: '创建团队',
  TeamDelete: '解散团队',
  SendMessage: '发送消息',
  AskUserQuestion: '询问用户',
  SessionSearch: '检索历史会话',
}

export type ToolCategory = 'read' | 'write' | 'command' | 'agent' | 'external' | 'other'

const CATEGORY: Record<string, ToolCategory> = {
  ReadFile: 'read', Grep: 'read', Glob: 'read', TaskGet: 'read', TaskList: 'read', SessionSearch: 'read',
  WriteFile: 'write', EditFile: 'write', TodoWrite: 'write',
  Bash: 'command', TaskStop: 'command',
  Agent: 'agent', TeamCreate: 'agent', TeamDelete: 'agent', SendMessage: 'agent',
  LoadSkill: 'other', AskUserQuestion: 'other', TaskOutput: 'other',
}

export function isMcpTool(name: string) {
  return name.startsWith('mcp_')
}

export function toolCategory(name: string): ToolCategory {
  if (isMcpTool(name)) return 'external'
  return CATEGORY[name] ?? 'other'
}

/** 统一标题：已知工具用动作词，MCP 用外部工具，未知工具保留原名（不伪造图标语义）。 */
export function toolTitle(name: string) {
  if (isMcpTool(name)) return `外部工具 ${name.slice(4).replaceAll('_', ' / ')}`
  return TOOL_VERBS[name] ?? name
}

/** 统一结果说明（用于任务详情、报告等非聊天气泡入口）。 */
export function toolResultLabel(name: string, state: { running?: boolean; isError?: boolean; output?: string }) {
  if (state.running) return '执行中'
  if (state.isError) return '失败'
  if (state.output == null) return '无输出'
  return '成功'
}

/** 与聊天工具行一致的单行摘要；纯函数，便于报告/任务详情复用。 */
export function toolSummary(
  name: string,
  a: Record<string, unknown>,
  output = '',
  state: { isError?: boolean; running?: boolean } = {},
): string {
  const s = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v) ?? '')
  if (isMcpTool(name)) return name.slice(4)
  switch (name) {
    case 'Bash':
      return s(a.command)
    case 'ReadFile':
      return s(a.file_path) + (a.offset != null ? ` (offset ${s(a.offset)})` : '')
    case 'WriteFile':
    case 'EditFile':
      return s(a.file_path)
    case 'Grep':
    case 'Glob': {
      const query = s(a.pattern) + (a.path ? ' · ' + s(a.path) : '')
      if (!output || state.isError || state.running) return query
      if (['No matches found.', 'No files matched the pattern.'].includes(output)) return query + ' · 无匹配'
      if (output.startsWith('<persisted-output>')) return query + ' · 已保存完整结果'
      const count = output.trimEnd().split('\n').length
      return query + ' · ' + count + (name === 'Grep' ? ' 行结果' : ' 个文件')
    }
    case 'Agent':
      return s(a.name) || s(a.description) || 'subagent'
    case 'SessionSearch': {
      if (typeof a.ref === 'string' && a.ref) return '读取历史引用'
      const match = /找到 (\d+) 条/.exec(output || '')
      return (s(a.query) || '历史会话') + (match ? ' · ' + match[1] + ' 条结果' : '')
    }
    case 'TodoWrite': {
      const todos = Array.isArray(a.todos) ? a.todos as Array<{ status?: string; content?: string }> : []
      if (todos.length) {
        const active = todos.find(t => t?.status === 'in_progress')
        return [todos.filter(t => t?.status === 'completed').length + '/' + todos.length + ' 完成',
          active?.content].filter(Boolean).join(' · ')
      }
      return `${todos.length} 项`
    }
    default: {
      if (name === 'LoadSkill' && typeof a.name === 'string') return a.name
      if (name === 'AskUserQuestion' && typeof a.question === 'string') return a.question
      if (name === 'SendMessage' && typeof a.to === 'string') return `→ ${a.to}`
      const summary = Object.entries(a)
        .map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`)
        .join('  ')
      return summary || name
    }
  }
}

/** 工具行行首小图标(按类别:读/搜=放大镜,写/编=铅笔,Bash=终端,Agent=机器人)。 */
export function toolIcon(name: string) {
  if (isMcpTool(name)) return <Plug size={15} aria-hidden />
  const Icon = ({
    ReadFile: FileText, Grep: Search, Glob: Search, EditFile: FilePenLine, WriteFile: FilePenLine,
    Agent: Bot, Bash: Terminal, TodoWrite: ListChecks, TaskList: ListChecks, TaskGet: ListChecks,
  } as Record<string, typeof Wrench>)[name] ?? Wrench
  return <Icon size={15} aria-hidden />
}
