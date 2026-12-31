import { useEffect, useRef } from 'react'
import { api, subscribeEvents } from '../api'
import { appendEvent, historyToItems, settleRunning } from '../state/chatReducer'
import type { SessionState } from '../state/sessionState'
import type { PlanInfo, TodoItem, WireEvent } from '../types'

interface Callbacks {
  render: () => void
  rename: (session: SessionState, id: string) => void
  finish: (session: SessionState) => void
  fileChanged: (workspace: string) => void
  notify: (message: string) => void
}

export function useSessionStream(callbacks: Callbacks) {
  const handlers = useRef(callbacks)
  handlers.current = callbacks
  const streams = useRef(new Set<SessionState>())
  useEffect(() => () => {
    for (const session of streams.current) session.stopListening()
    streams.current.clear()
  }, [])

  async function metadata(session: SessionState) {
    const revision = ++session.metaVersion
    const id = session.id
    const [context, usage, todos, mode, model] = await Promise.allSettled([
      api.context(id), api.usage(id), api.todo(id), api.permissionMode(id), api.sessionModel(id),
    ])
    if (revision !== session.metaVersion || session.id !== id) return
    if (context.status === 'fulfilled') session.context = context.value
    if (usage.status === 'fulfilled') session.usage = usage.value
    if (todos.status === 'fulfilled') session.todos = todos.value.todos
    if (mode.status === 'fulfilled') {
      session.perm = { mode: mode.value.mode, planMode: mode.value.plan_mode }
      session.plan = mode.value.plan ?? null
    }
    if (model.status === 'fulfilled') session.model = model.value
    handlers.current.render()
  }

  function process(session: SessionState, event: WireEvent) {
    const seq = Number(event.seq)
    if (!Number.isInteger(seq) || seq <= session.lastSeq) return
    session.lastSeq = seq
    if (['task_activity', 'session_activity', 'user_message', 'compact_finished', 'tool_result'].includes(event.type)) {
      session.activityVersion++
    }
    if (String(event.type).startsWith('steer_') || ['turn_started', 'turn_completed'].includes(event.type)) {
      window.dispatchEvent(new CustomEvent('archcode-steer', { detail: event }))
    }
    switch (event.type) {
      case 'plan_mode_changed':
      case 'plan_submitted':
      case 'plan_decision':
      case 'plan_progress':
      case 'plan_paused':
      case 'plan_completed': {
        const active = Boolean(event.active)
        const info = event as unknown as PlanInfo
        session.plan = info
        session.perm = {
          mode: String(event.permission_mode ?? (active ? 'plan' : session.perm.mode)),
          planMode: active,
        }
        if (event.type !== 'plan_mode_changed') session.activityVersion++
        handlers.current.render()
        break
      }
      case 'vision_failed':
        if(Array.isArray(event.attachments)){
          const text=String(event.text??'')
          if(session.attachments.length||session.uploads.length||session.draft||session.retry){
            session.returned.push({text,attachments:event.attachments})
          }else{
            session.attachments=event.attachments
            session.setDraft(text)
          }
        }
        handlers.current.notify('附件消息未执行，请检查后重试')
        break
      case 'instruction_diagnostics':
        if (Array.isArray(event.diagnostics)) {
          handlers.current.notify(event.diagnostics.map(d => d.source_path + ' · ' + d.message).join('\n'))
        }
        break
      case 'session_renamed':
        handlers.current.rename(session, String(event.session_id))
        break
      case 'user_message':
        session.runStart = Number(event.ts) || Date.now()
        session.queued = Number(event.queued_count ?? 0)
        break
      case 'permission_request':
        session.rememberPermission(event)
        break
      case 'artifact_added':
        window.dispatchEvent(new Event('archcode-artifacts'))
        session.activityVersion++
        handlers.current.render()
        break
      case 'guard_warning':
        handlers.current.notify(String(event.message ?? '检测到重复操作，已提醒 Agent 调整策略'))
        session.activityVersion++
        handlers.current.render()
        break
      case 'permission_resolved':
        session.permissions.delete(String(event.request_id))
        break
      case 'queued':
        session.queued = Number(event.position)
        break
      case 'error':
        session.failed = true
        break
      case 'tool_result':
        if (Array.isArray(event.todos)) session.todos = event.todos as TodoItem[]
        if (!event.is_error && ['WriteFile', 'EditFile'].includes(String(event.tool_name))) {
          handlers.current.fileChanged(session.workspace)
        }
        if (event.is_error && event.status === 'outcome_unknown') {
          handlers.current.notify('工具执行结果未知，请核对实际状态')
        } else if (event.is_error && event.status === 'timed_out') {
          handlers.current.notify('工具执行超时，结果可能不完整')
        }
        break
      case 'file_restored':
        handlers.current.fileChanged(session.workspace)
        break
      case 'compact_finished':
      case 'usage': {
        // 重放时合并同一批次的多次刷新，直接读取累计量。
        clearTimeout(session.refreshTimer)
        const version = session.version
        session.refreshTimer = window.setTimeout(() => {
          if (session.version === version) void metadata(session)
        }, 250)
        break
      }
    }
    appendEvent(session.items, event, session.runStart)
    handlers.current.render()
  }

  function listen(session: SessionState, runId: string, after = -1) {
    const revision = ++session.version
    session.close?.()
    session.runId = runId
    session.failed = false
    session.lastSeq = after
    session.reconnecting = false
    streams.current.add(session)
    const current = () => session.version === revision && session.runId === runId
    session.close = subscribeEvents(session.id, runId, after,
      event => {
        if (current() && event.run_id === runId) process(session, event)
      },
      recover => {
        if (!current()) return
        streams.current.delete(session)
        session.activityVersion++
        session.stopListening()
        settleRunning(session.items)
        if (recover) {
          void restore(session).catch(e => handlers.current.notify(String(e)))
        } else {
          handlers.current.finish(session)
          void metadata(session)
        }
        handlers.current.render()
      },
      connected => {
        if (!current()) return
        session.reconnecting = !connected
        handlers.current.render()
      })
  }

  async function restore(session: SessionState) {
    if (session.loading || session.sending) return
    const revision = ++session.version
    session.loading = true
    handlers.current.render()
    try {
      const view = await api.view(session.id)
      if (session.version !== revision) return
      session.stopListening()
      handlers.current.rename(session, view.session_id)
      session.items = historyToItems(view.history)
      session.queued = view.queued_count
      session.parentSession = view.parent_session ?? ''
      const activeTools = new Set(view.active_tool_ids)
      for (const item of session.items) {
        if (item.kind === 'tool' && activeTools.has(item.toolId)) item.running = true
      }
      session.loading = false
      if (view.running && view.run_id) {
        for (const event of view.permissions) session.rememberPermission(event)
        listen(session, view.run_id, view.after)
      }
      void metadata(session)
    } finally {
      if (session.version === revision) session.loading = false
      handlers.current.render()
    }
  }

  return { listen, restore, metadata }
}
