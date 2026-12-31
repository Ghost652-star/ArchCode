import type { Item, TodoItem } from '../types'

export interface Task {
  attempt?: number
  retry_of?: string
  id: string
  name: string
  role?: string
  task?: string
  model?: string
  parallel?: boolean
  status: string
  parent_id?: string
  elapsed?: number
  input_tokens?: number
  output_tokens?: number
  tool_calls?: number
  phase?: string
  retries?: number
  waited?: number
  cache_read?: number
  cache_creation?: number
  worktree?: string
  activity?: string
  result_preview?: string
  cancellable?: boolean
  kind?: 'command' | string
  title?: string
  exit_code?: number | null
  started_at?: number
  ended_at?: number | null
  steps?: { label: string; status: string; elapsed?: number }[]
  truncated?: boolean
  context?: {
    tokens: number
    window: number
    output_limit: number
    auto_count: number
    force_count: number
    running?: { mode: 'auto' | 'force'; before_tokens: number }
    history: { mode: 'auto' | 'force'; before_tokens: number; after_tokens: number; success: boolean }[]
  } | null
}

export interface Compression {
  id: string
  time: number
  mode: string
  status: string
  elapsed?: number
  retained?: number
  requests?: number
  files?: number
  failed_tools?: number
  total_chars?: number
  dropped?: number
  summary_preview?: string
  error?: string
  before_tokens?: number
  after_tokens?: number
}

export interface FileAccess {
  path: string
  kind: 'reference' | 'read' | 'write'
  count: number
  time: number
}

export function isActive(t: Task) {
  return ['running', 'waiting', 'queued', 'pending', 'rate_limited', 'retrying',
    'starting', 'created', 'cancelling'].includes(t.status)
}

export function taskGroups(tasks: Task[]) {
  const groups = ['运行中', '失败与中断', '已完成', '已取消']
  const byGroup = groups.map(() => [] as Task[])
  for (const task of tasks) {
    const index = isActive(task) ? 0 : task.status === 'completed' ? 2 : task.status === 'cancelled' ? 3 : 1
    byGroup[index].push(task)
  }
  return byGroup.map((items, i) => {
    const rows: { task: Task; depth: number }[] = []
    const visited = new Set<string>()
    const children = new Map<string, Task[]>()
    const ids = new Set(items.map(t => t.id))
    for (const item of items) {
      if (!item.parent_id) continue
      const siblings = children.get(item.parent_id) ?? []
      siblings.push(item)
      children.set(item.parent_id, siblings)
    }
    function visit(task: Task, depth: number) {
      if (visited.has(task.id)) return
      visited.add(task.id)
      rows.push({ task, depth })
      children.get(task.id)?.forEach(child => visit(child, depth + 1))
    }
    for (const t of items) if (!ids.has(t.parent_id)) visit(t, 0)
    for (const t of items) visit(t, 0)
    return { title: groups[i], rows }
  }).filter(g => g.rows.length)
}

export function usageColor(percent: number) {
  return percent >= .9 ? 'state-error' : percent >= .7 ? 'state-warn' : 'brand-ink'
}

export function planPreview(todos: TodoItem[]) {
  const start = Math.max(0, Math.min(todos.length - 5, todos.findIndex(t => t.status === 'in_progress') - 1))
  return todos.slice(start, start + 5)
}

// Archived conversations may have tool records but no activity log.
export function fileGroups(files: FileAccess[], items: Item[], workspace = '') {
  const recorded = new Map(files.map(f => [f.kind + ':' + f.path, f]))
  const fallback = new Map<string, FileAccess>()
  const root = workspace.replaceAll('\\', '/').replace(/\/$/, '') + '/'
  for (const [index, item] of items.entries()) {
    if (item.kind !== 'tool' || item.running || item.isError || typeof item.args.file_path !== 'string') continue
    const kind = item.toolName === 'ReadFile' ? 'read' : ['EditFile', 'WriteFile'].includes(item.toolName) ? 'write' : null
    if (!kind) continue
    let path = item.args.file_path.replaceAll('\\', '/').replace(/^\.\//, '')
    if (workspace && path.startsWith(root)) path = path.slice(root.length)
    if (!path || /^(\/|[A-Za-z]:)/.test(path) || path.split('/').includes('..')) continue
    const key = kind + ':' + path
    if (!recorded.has(key)) fallback.set(key, { path, kind, count: 1 + (fallback.get(key)?.count ?? 0), time: index })
  }
  return [...recorded.values(), ...fallback.values()].sort((a, b) => b.time - a.time)
}
