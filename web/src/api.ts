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
  const isForm = init?.body instanceof FormData
  const headers = new Headers(init?.headers)
  if (!isForm && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const res = await fetch(url, {
    ...init,
    headers,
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

export interface SkillManageItem {
  id: string
  name: string
  description: string
  source: string
  relative_path: string
  path: string
  is_directory: boolean
  mode: string
  context: string
  enabled: boolean
  active: boolean
  shadowed_by: string | null
  disable_scope: string | null
  file_types: string[]
}

export interface SkillDetailInfo extends SkillManageItem {
  body: string
  allowed_tools: string[]
  allowed_tools_state: Array<{ name: string; available: boolean | null }>
  declared_requires: string[]
  requires_state: Array<{ name: string; available: boolean | null }>
  tool_names: string[]
  files: Array<{ path: string; size: number; kind: 'text' | 'binary' }>
  file_count: number
  truncated_files: boolean
  candidate_formats?: Array<{ ext: string; kind: 'explicit' | 'weak'; reason: string }>
  diagnostics: string[]
}

export interface SkillMatchCandidate {
  skill_id: string
  name: string
  source: string
  relative_path: string
  enabled: boolean
  active: boolean
  shadowed_by: string | null
  match_kind: 'binding' | 'explicit' | 'weak' | 'choice'
  reason_text: string
}

export interface AttachmentSkillMatch {
  status: 'available' | 'disabled' | 'missing_dep' | 'unknown'
  detail: string
  skill_name?: string
  skill_id?: string
  ext: string
  reason_code: string
  match_kind: 'binding' | 'explicit' | 'weak' | 'choice' | null
  conflict?: boolean
  candidates: SkillMatchCandidate[]
  binding: Record<string, unknown> | null
  session_choice?: { mode: 'plain' | 'choose'; target?: { name?: string } } | null
  env?: {
    target?: string; env_state?: string; interpreter?: string; basis?: string
    recipe_id?: string; recipe_label?: string; recipe_scope?: string
    missing?: string[]; unknown?: string[]; ok?: boolean
    results?: Array<{ key: string; status: string; version: string | null; detail: string }>
  }
}

export interface SkillBindingInfo {
  ext: string
  source: string
  entry: string
  name: string
  sha256: string
  updated_at: number
  valid: boolean
  reason_code: string
  reason_text: string
  skill_id: string | null
  skill_enabled: boolean | null
  skill_active: boolean | null
}

export interface SkillBindingsState {
  revision: number
  bindings: Record<string, SkillBindingInfo>
}

export interface SkillEnvStatus {
  state: 'not_configured' | 'ready' | 'needs_rebuild' | 'broken' | 'invalid_config'
  state_reason?: string
  workspace?: string
  owner_project?: string | null
  inherited?: boolean
  default_python?: string
  envs_root?: string
  env_id?: string
  env_dir?: string
  python?: string
  base_python?: string
  base_python_exists?: boolean
  python_version?: string
  packages?: Record<string, string>
  recipes?: string[]
  linked_skills?: string[]
  config_rev?: number
}

export interface SkillInstallPreview {
  ok: boolean
  installable: boolean
  token?: string
  reason_code: string
  message: string
  manual_instructions?: string
  recipe?: { id: string; title: string; scope: string }
  packages?: Array<{ dist: string; version: string; module: string; currently_installed: boolean; current_version: string | null }>
  source?: { kind: string; label: string }
  version_conflicts?: string[]
  env?: Record<string, unknown>
  impacts?: Record<string, unknown>
}

export interface SkillInstallJob {
  job_id: string
  kind?: string
  recipe_id?: string
  state: 'running' | 'done' | 'cancelled' | 'failed'
  step: string
  stage?: string
  reason_code?: string
  log: string[]
  error: string
  result?: { env_id: string; python: string; packages: Record<string, string> } | null
  started_at?: number | null
  finished_at?: number | null
  cancel_requested?: boolean
  committing?: boolean
  old_env_usable?: boolean | null
}

export interface SkillCleanupItem {
  id: string
  env_id?: string
  kind?: string
  lifecycle?: string
  path?: string
  note?: string
  reason?: string
}

export interface SkillCleanupResult {
  confirm_required?: boolean
  token?: string
  removable?: SkillCleanupItem[]
  protected?: SkillCleanupItem[]
  skipped?: SkillCleanupItem[]
  deleted?: SkillCleanupItem[]
  retired?: SkillCleanupItem[]
  failed?: SkillCleanupItem[]
  reason?: string
  config_rev?: number
  registry_revision?: number
}

export interface SkillInstallCancelResult {
  ok: boolean
  cancel_requested: boolean
  job_id: string | null
  state?: string | null
  reason_code?: string
  committing?: boolean
  message: string
}

export interface SkillImportPreview {
  token: string
  name: string
  description: string
  total_bytes: number
  files: Array<{ path: string; size: number }>
  has_scripts: boolean
  script_files: string[]
  requires: string[]
  file_types: string[]
  conflicts: Array<{ scope: string; exists: boolean; version: string | null; path: string }>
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

  skillsManage: (workspace: string, signal?: AbortSignal) =>
    jsonFetch<{ items: SkillManageItem[]; diagnostics: string[]; project_name: string }>(
      `/api/skills/manage${q({ workspace })}`, { signal },
    ),

  skillDetail: (workspace: string, id: string, signal?: AbortSignal) =>
    jsonFetch<SkillDetailInfo>(`/api/skills/detail${q({ workspace, id })}`, { signal }),

  skillPreview: (workspace: string, id: string, file: string) =>
    jsonFetch<{ kind: 'text' | 'binary' | 'too_large'; content: string; size: number; truncated: boolean; path: string }>(
      `/api/skills/preview${q({ workspace, id, file })}`,
    ),

  skillSetEnabled: (workspace: string, id: string, enabled: boolean, project_only = false) =>
    jsonFetch<{ ok: boolean; name: string; enabled: boolean; restart_required: boolean }>(
      `/api/skills/enabled${q({ workspace })}`, { method: 'PUT', body: JSON.stringify({ id, enabled, project_only }) },
    ),

  skillImportPreview: (workspace: string, files: File[], paths: string[], scope: string) => {
    const fd = new FormData()
    files.forEach((file, i) => {
      fd.append('files', file, file.name)
      fd.append('paths', paths[i] ?? file.name)
    })
    fd.append('scope', scope)
    return jsonFetch<SkillImportPreview>(`/api/skills/import/preview${q({ workspace })}`, {
      method: 'POST',
      body: fd,
    })
  },

  skillImportConfirm: (workspace: string, body: { token: string; scope: string; overwrite: boolean }) =>
    jsonFetch<{ ok: boolean; name: string; enabled: boolean; path: string }>(
      `/api/skills/import/confirm${q({ workspace })}`, { method: 'POST', body: JSON.stringify(body) },
    ),

  skillImportCancel: (workspace: string, token: string) =>
    jsonFetch<{ ok: boolean }>(`/api/skills/import/cancel${q({ workspace })}`, { method: 'POST', body: JSON.stringify({ token }) }),

  skillAttachmentMatch: (workspace: string, ext: string, attachmentId?: string, sessionId?: string, signal?: AbortSignal) =>
    jsonFetch<AttachmentSkillMatch>(
      `/api/skills/attachment-match${q({ workspace, ext, attachment_id: attachmentId, session_id: sessionId })}`,
      { signal },
    ),

  skillBindings: (workspace: string) =>
    jsonFetch<SkillBindingsState>(`/api/skills/bindings${q({ workspace })}`),

  skillBindSave: (workspace: string, body: { ext: string; skill_id: string; revision: number; confirm_changed?: boolean }) =>
    jsonFetch<SkillBindingsState & { ok?: boolean }>(`/api/skills/bindings${q({ workspace })}`, { method: 'PUT', body: JSON.stringify(body) }),

  skillUnbind: (workspace: string, ext: string, revision: number) =>
    jsonFetch<SkillBindingsState>(`/api/skills/bindings${q({ workspace, ext, revision })}`, { method: 'DELETE' }),

  sessionSkillChoice: (sessionId: string, body: { attachment_id: string; action: 'plain' | 'choose' | 'clear'; skill_id?: string }) =>
    jsonFetch<{ ok: boolean }>(`/api/sessions/${encodeURIComponent(sessionId)}/attachment-skill-choice`, { method: 'POST', body: JSON.stringify(body) }),

  skillEnvInterpreters: () =>
    jsonFetch<{ interpreters: Array<{ path: string; version: string; label: string }> }>('/api/skill-envs/interpreters'),

  skillEnvStatus: (workspace: string) =>
    jsonFetch<SkillEnvStatus>(`/api/skill-envs/status${q({ workspace })}`),

  skillEnvRecipes: () =>
    jsonFetch<{ recipes: Array<{ id: string; title: string; installable: boolean; formats: string[]; packages: Array<{ dist: string; version: string; module: string }>; scope: string }> }>('/api/skill-envs/recipes'),

  skillEnvPrepare: (workspace: string, body: { interpreter?: string; rebuild?: boolean }) =>
    jsonFetch<{ ok: boolean; python: string }>(`/api/skill-envs/prepare${q({ workspace })}`, { method: 'POST', body: JSON.stringify(body) }),

  skillDepsCheck: (workspace: string, skillId: string, recipeIds: string[]) =>
    jsonFetch<{ skill_name: string; recipes_checked: string[]; env: AttachmentSkillMatch['env'] }>(`/api/skills/deps-check${q({ workspace })}`, {
      method: 'POST', body: JSON.stringify({ skill_id: skillId, recipe_ids: recipeIds }),
    }),

  skillInstallPreview: (workspace: string, recipeId: string) =>
    jsonFetch<SkillInstallPreview>(`/api/skill-envs/install/preview${q({ workspace })}`, { method: 'POST', body: JSON.stringify({ recipe_id: recipeId }) }),

  skillInstallStart: (workspace: string, token: string) =>
    jsonFetch<{ ok: boolean; started: boolean; job_id: string }>(`/api/skill-envs/install${q({ workspace })}`, { method: 'POST', body: JSON.stringify({ token }) }),

  skillInstallStatus: (workspace: string) =>
    jsonFetch<{ job: SkillInstallJob | null; env: SkillEnvStatus }>(`/api/skill-envs/install/status${q({ workspace })}`),

  skillInstallCancel: (workspace: string, jobId?: string) =>
    jsonFetch<SkillInstallCancelResult>(`/api/skill-envs/install/cancel${q({ workspace })}`, { method: 'POST', body: JSON.stringify({ job_id: jobId }) }),

  skillEnvCleanup: (workspace: string, body: { confirm: boolean; token?: string; ids?: string[] }) =>
    jsonFetch<SkillCleanupResult>(`/api/skill-envs/cleanup${q({ workspace })}`, { method: 'POST', body: JSON.stringify(body) }),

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
    jsonFetch<{ path: string; data: Record<string, unknown>; exists: boolean; version?: string }>(
      `/api/settings/${scope}${q({ workspace })}`,
    ),

  putSettings: (scope: string, workspace: string, key: string, items: unknown[], version?: string) =>
    jsonFetch<{ ok: boolean; path: string; version?: string; restart_required: boolean }>(
      `/api/settings/${scope}${q({ workspace })}`,
      { method: 'PUT', body: JSON.stringify({ key, items, ...(version ? { version } : {}) }) },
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
