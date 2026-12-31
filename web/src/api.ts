/** 服务端 API 客户端:REST + SSE 订阅(多会话并行版,plan §4.3)。 */

import type {
  WireEvent,
  ContextInfo,
  DirListing,
  FileContent,
  FileSearch,
  SessionInfo,
  TodoItem,
  UsageTotal,
  PlanInfo,
} from './types'

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

export async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    const detail = await res.text()
    let message = detail
    try {
      const body = JSON.parse(detail)
      if (typeof body.detail === 'string') message = body.detail
    } catch {
      // 网关或服务启动时可能返回纯文本
    }
    throw new ApiError(res.status, message || res.statusText)
  }
  return res.json() as Promise<T>
}

const q = (params: Record<string, string | number | undefined>) => {
  const usp = new URLSearchParams()
  for (const [k, v] of Object.entries(params))
    if (v !== undefined && v !== '') usp.set(k, String(v))
  const s = usp.toString()
  return s ? `?${s}` : ''
}

export const api = {
  /** 全局状态:运行中会话 + 已注册工作区。 */
  state: () =>
    jsonFetch<{
      running_session_ids: string[]
      startup_workspace: string | null
      occupied_session_ids?: string[]
      execution_states?: Record<string, Record<string, number | boolean>>
      runs: Array<{ session_id: string; run_id: string; waiting: boolean; queued_count: number }>
      workspaces: string[]
      max_concurrent_runs: number
    }>('/api/state'),

  activities: (query: Record<string, string | number | boolean> = {}) =>
    jsonFetch<{ activities: Array<Record<string, unknown>>; unread: number }>(
      '/api/activities?' + new URLSearchParams(Object.entries(query).map(([k, v]) => [k, String(v)]))),
  activitiesUnread: async () => {
    const r = await jsonFetch<{ activities: Array<{ read_at: number | null }> }>('/api/activities?limit=200')
    return r.activities.filter(a => a.read_at == null).length
  },
  activitiesRead: (body: Record<string, unknown>) =>
    jsonFetch<{ ok: boolean; changed: number }>('/api/activities/read', { method: 'POST', body: JSON.stringify(body) }),
  registerWorkspace: (path: string) =>
    jsonFetch<{ ok: boolean; workspaces: string[]; work_dir: string }>('/api/workspaces', {
      method: 'POST',
      body: JSON.stringify({ path }),
    }),

  // ── 模型 ──
  model: () =>
    jsonFetch<{
      current: string
      providers: Array<{ name: string; model: string; protocol: string }>
    }>('/api/model'),

  switchModel: (name: string) =>
    jsonFetch<{ ok: boolean; model: string }>('/api/model', {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),

  sessionModel: (sessionId: string) =>
    jsonFetch<{ provider: string; model: string; override: boolean }>(
      `/api/sessions/${sessionId}/model`,
    ),

  /** provider 传空 = 重置回全局默认。 */
  setSessionModel: (sessionId: string, provider: string, model: string) =>
    jsonFetch<{
      ok: boolean
      provider: string
      model: string
      applied: boolean
      override: boolean
    }>(`/api/sessions/${sessionId}/model`, {
      method: 'POST',
      body: JSON.stringify({ provider, model }),
    }),

  // ── 会话 ──
  sessionsByWorkspace: (workspace: string) =>
    jsonFetch<{ workspace: string; sessions: SessionInfo[] }>(
      `/api/sessions${q({ workspace })}`,
    ).then((r) => r.sessions),

  newSession: (workspace: string) =>
    jsonFetch<{ session_id: string; workspace: string }>('/api/sessions', {
      method: 'POST',
      body: JSON.stringify({ workspace }),
    }),

  resume: (sessionId: string, workspace: string) =>
    jsonFetch<{ ok: boolean }>(
      `/api/sessions/${sessionId}/resume${q({ workspace })}`,
      { method: 'POST' },
    ),

  renameSession: (sessionId: string, workspace: string, title: string) =>
    jsonFetch<{ ok: boolean }>(
      `/api/sessions/${sessionId}/rename${q({ workspace })}`,
      { method: 'POST', body: JSON.stringify({ title }) },
    ),

  deleteSession: (sessionId: string, workspace: string) =>
    jsonFetch<{ ok: boolean }>(`/api/sessions/${sessionId}${q({ workspace })}`, {
      method: 'DELETE',
    }),

  sessionsSearch: (workspace: string, query: string, signal?: AbortSignal) =>
    jsonFetch<{ results: Array<{ id: string; title: string; excerpt: string }> }>(
      `/api/sessions/search${q({ workspace, q: query })}`, { signal },
    ),

  history: (sessionId: string) =>
    jsonFetch<Array<Record<string, unknown>>>(
      `/api/history${q({ session_id: sessionId })}`,
    ),

  // ── 对话运行 ──
  view: (sessionId: string) =>
    jsonFetch<{
      session_id: string
      run_id: string | null
      running: boolean
      history: Array<Record<string, unknown>>
      after: number
      permissions: WireEvent[]
      queued_count: number
      active_tool_ids: string[]
      parent_session?: string
    }>(`/api/sessions/${sessionId}/view`),

  chat: (sessionId: string, text: string, clientMessageId: string, references?: string[], clips?: unknown[],attachment_ids?:string[],preflight_id?:string,history_refs?:unknown[]) =>
    jsonFetch<{ ok: boolean; session_id: string; run_id: string; duplicate?: boolean; queued?: boolean; position?: number; command?: string; started?: boolean; message?: string; plan_mode?: boolean; mode?: string; plan?: PlanInfo }>('/api/chat', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, text, clips, attachment_ids,preflight_id, client_message_id: clientMessageId, references: references?.length ? references : undefined, history_refs: history_refs?.length ? history_refs : undefined }),
    }),

  abort: (sessionId: string, runId: string) =>
    jsonFetch<{ ok: boolean }>('/api/abort', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, run_id: runId }),
    }),

  // ── 逐会话观测 ──
  context: (sessionId: string) =>
    jsonFetch<ContextInfo>(`/api/context${q({ session_id: sessionId })}`),

  usage: (sessionId: string) =>
    jsonFetch<UsageTotal>(`/api/usage${q({ session_id: sessionId })}`),

  todo: (sessionId: string) => jsonFetch<{ todos: TodoItem[] }>(`/api/todo${q({ session_id: sessionId })}`),

  tasks: (sessionId: string) =>
    jsonFetch<{
      tasks: Array<{
        id: string
        name: string
        status: string
        elapsed: number
        input_tokens: number
        output_tokens: number
        tool_calls: number
        activity: string
        result_preview: string
      }>
    }>(`/api/tasks${q({ session_id: sessionId })}`),

  // ── 权限 ──
  answerPermission: (requestId: string, body: { allowed?: boolean; answer?: string }) =>
    jsonFetch<{ ok: boolean }>(`/api/permission/${requestId}`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  permissionMode: (sessionId: string) =>
    jsonFetch<{ mode: string; plan_mode: boolean; preference?: string; plan?: PlanInfo }>(
      `/api/permission-mode${q({ session_id: sessionId })}`,
    ),

  setPermissionMode: (sessionId: string, mode: string) =>
    jsonFetch<{ ok: boolean; mode: string; plan_mode?: boolean; preference?: string }>('/api/permission-mode', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, mode }),
    }),

  planState: (sessionId: string) =>
    jsonFetch<PlanInfo>(`/api/sessions/${encodeURIComponent(sessionId)}/plan`),

  planDetail: (sessionId: string, planId: string) =>
    jsonFetch<PlanInfo & { body: string; plan_path?: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/plans/${encodeURIComponent(planId)}`),

  planHistory: (sessionId: string) =>
    jsonFetch<{ plans: PlanInfo[] }>(`/api/sessions/${encodeURIComponent(sessionId)}/plans`),

  planDecision: (sessionId: string, body: { action: 'approve' | 'revise' | 'defer'; plan_id: string; revision?: number; feedback?: string }) =>
    jsonFetch<{ ok: boolean; action: string; started?: boolean; pending?: boolean; mode?: string; run_id?: string; message?: string; plan?: PlanInfo }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/plan/decision`, {
        method: 'POST',
        body: JSON.stringify(body),
      }),

  planResume: (sessionId: string, planId: string) =>
    jsonFetch<{ ok: boolean; resumed: string; started?: boolean; changed?: boolean; run_id?: string; plan?: PlanInfo }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/plans/${encodeURIComponent(planId)}/resume`, {
        method: 'POST',
      }),

  enterPlan: (sessionId: string) =>
    jsonFetch<{ ok: boolean; message?: string; mode?: string; plan_mode?: boolean; plan?: PlanInfo }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/plan/enter`, { method: 'POST' }),

  exitPlan: (sessionId: string) =>
    jsonFetch<{ ok: boolean; message?: string; mode?: string; plan_mode?: boolean; plan?: PlanInfo }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/plan/exit`, { method: 'POST' }),

  // ── Skills / 子 Agent(按工作区)──
  skills: (workspace: string) =>
    jsonFetch<
      Array<{ name: string; description: string; source: string; path: string; is_directory: boolean }>
    >(`/api/skills${q({ workspace })}`),

  agents: (workspace: string) =>
    jsonFetch<
      Array<{
        agent_type: string
        when_to_use: string
        source: string
        path: string
        model: string
        max_turns: number
        permission_mode: string
        background: boolean
        tools: string[]
        disallowed_tools: string[]
        system_prompt: string
      }>
    >(`/api/agents${q({ workspace })}`),

  saveAgent: (
    workspace: string,
    scope: string,
    payload: {
      agent_type: string
      when_to_use: string
      system_prompt: string
      tools: string[]
      disallowed_tools: string[]
      model: string
      max_turns: number
      permission_mode: string
      background: boolean
    },
  ) =>
    jsonFetch<{ ok: boolean; path: string; restart_required: boolean }>(
      `/api/agents/${scope}${q({ workspace })}`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),

  deleteAgent: (workspace: string, scope: string, agentType: string) =>
    jsonFetch<{ ok: boolean }>(
      `/api/agents/${scope}/${agentType}${q({ workspace })}`,
      { method: 'DELETE' },
    ),

  // ── 设置(config.yaml 读写,按工作区)──
  getSettings: (scope: string, workspace: string) =>
    jsonFetch<{ path: string; data: Record<string, unknown>; exists: boolean }>(
      `/api/settings/${scope}${q({ workspace })}`,
    ),

  putSettings: (scope: string, workspace: string, key: string, items: unknown[]) =>
    jsonFetch<{ ok: boolean; path: string; restart_required: boolean }>(
      `/api/settings/${scope}${q({ workspace })}`,
      { method: 'PUT', body: JSON.stringify({ key, items }) },
    ),

  // 配置热重载(skills/agents/hooks 立即生效;MCP/providers 重启生效)
  reloadConfigs: () =>
    jsonFetch<{
      ok: boolean
      sessions: number
      skills: number
      agents: number
      hooks: number
      diagnostics: string[]
    }>('/api/reload', { method: 'POST' }),

  // ── 工作区文件(按工作区)──
  listFiles: (workspace: string, path: string, signal?: AbortSignal) =>
    jsonFetch<DirListing>(`/api/files${q({ workspace, path })}`, { signal }),

  readFile: (workspace: string, path: string, signal?: AbortSignal) =>
    jsonFetch<FileContent>(`/api/file${q({ workspace, path })}`, { signal }),

  filesSearch: (workspace: string, query: string, signal?: AbortSignal) =>
    jsonFetch<FileSearch>(`/api/files/search${q({ workspace, q: query })}`, { signal }),

  pickDirectory: () =>
    jsonFetch<{ ok: boolean; path: string | null }>('/api/workspace/pick', {
      method: 'POST',
    }),
}

/**
 * 订阅会话事件流(EventSource)。返回关闭函数;
 * 连接意外断开时浏览器自动用 Last-Event-ID 续传。
 */
export function subscribeEvents(
  sessionId: string,
  runId: string,
  after: number,
  onEvent: (event: WireEvent) => void,
  onEnd: (recover: boolean) => void,
  onConnection: (connected: boolean) => void,
): () => void {
  const es = new EventSource(`/api/events/${sessionId}${q({ run_id: runId, after })}`)
  es.onopen = () => onConnection(true)
  es.addEventListener('agent', (message) => {
    let event: WireEvent
    try {
      event = JSON.parse((message as MessageEvent).data)
    } catch {
      es.close()
      onEnd(true)
      return
    }
    if (event.type === 'done' || event.type === 'stale') {
      es.close()
      onEnd(event.type === 'stale')
      return
    }
    onEvent(event)
  })
  es.onerror = () => {
    onConnection(false)
    if (es.readyState === EventSource.CLOSED) onEnd(true)
  }
  return () => es.close()
}
