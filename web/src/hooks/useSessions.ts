import {patchRevision} from '../gitApi'
import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { api, ApiError } from '../api'
import { SessionState, type PendingMessage } from '../state/sessionState'
import { useSessionStream } from './useSessionStream'
import { lastSession, rememberSelection, useWorkspaces } from './useWorkspaces'

type ServerState = Awaited<ReturnType<typeof api.state>>

export function useSessions(notify: (message: string) => void) {
  const { workspaces, sessionsByWs, refreshSessions, initialize, register } = useWorkspaces(notify)
  const sessions = useRef(new Map<string, SessionState>()).current
  const selections = useRef(new Map<string, SessionState>()).current
  const active = useRef<SessionState | null>(null)
  const navigation = useRef(0)
  const [, update] = useReducer(n => n + 1, 0)
  const frame = useRef(0)
  const render = useCallback(() => {
    if (!frame.current) frame.current = requestAnimationFrame(() => {
      frame.current = 0
      update()
    })
  }, [])
  const [offline, setOffline] = useState(false)
  const [runs, setRuns] = useState<ServerState['runs']>([])
  const occupiedIdsRef = useRef<string[]>([])  // M7 AC-34: 后台占用会话
  const [occupiedIds, setOccupiedIds] = useState<string[]>([])
  const [model, setModel] = useState<Awaited<ReturnType<typeof api.model>>>({ current: '', providers: [] })
  const [files, setFiles] = useState<Record<string, number>>({})

  function rename(s: SessionState, id: string) {
    if (id === s.id || !id) return
    sessions.delete(s.id)
    s.id = id
    sessions.set(id, s)
    if (selections.get(s.workspace) === s) rememberSelection(s.workspace, id)
    void refreshSessions()
  }

  const { listen, restore, metadata } = useSessionStream({
    render, rename, notify,
    finish(s) {
      s.unread = active.current !== s
      setRuns(prev => prev.filter(r => r.session_id !== s.id))
      void refreshSessions()
    },
    fileChanged(ws) {
      setFiles(prev => ({ ...prev, [ws]: (prev[ws] ?? 0) + 1 }))
    },
  })

  async function open(ws: string, requested?: string, fresh = false, initialDraft?: string, files?:import('../components/Attachments').Attachment[]) {
    const token = ++navigation.current
    const previous = selections.get(ws)
    const emptyDraft = previous?.id.startsWith('draft-') && !previous.sending &&
      !previous.attachments.length && !previous.uploads.length && !previous.runId && !previous.draft && !previous.retry
    if (fresh && previous === active.current && emptyDraft) return
    let id = fresh ? null : requested ?? previous?.id ?? lastSession(ws)
    try {
      let session = id ? sessions.get(id) : undefined
      if (id && !session) {
        try {
          await api.resume(id, ws)
        } catch (e) {
          if (!(e instanceof ApiError && e.status === 404)) throw e
          id = null
          notify('会话已失效，已打开空白对话')
        }
      }
      if (token !== navigation.current) return
      if (!id) id = (await api.newSession(ws)).session_id
      if (token !== navigation.current) return
      session = sessions.get(id) ?? new SessionState(id, ws)
      if (session.workspace !== ws) throw new Error('会话与工作区不匹配')
      sessions.set(id, session)
      if (!session.runId && !session.sending) {
        try {
          await restore(session)
        } catch (e) {
          if (!(e instanceof ApiError && e.status === 404)) throw e
          sessions.delete(id)
          if (token !== navigation.current) return
          if (id.startsWith('draft-')) throw e
          await open(ws, undefined, true)
          return
        }
      }
      if (token !== navigation.current) return
      if(files) session.attachments=files
      if(initialDraft) session.setDraft(initialDraft)
      active.current = session
      session.unread = false
      selections.set(ws, session)
      rememberSelection(ws, session.id)
      localStorage.setItem('ac-active-workspace', ws)
      update()
    } catch (e) {
      if (token === navigation.current) notify('打开会话失败：' + String(e))
    }
  }

  async function addWorkspace(path: string) {
    const token = ++navigation.current
    try {
      const ws = await register(path)
      void refreshSessions()
      if (token === navigation.current) await open(ws)
    } catch (e) {
      notify(String(e))
    }
  }

  function changed(id: string | null) {
    const s = id && sessions.get(id)
    if (s) {
      s.stopListening()
      sessions.delete(s.id)
      if (selections.get(s.workspace) === s) {
        selections.delete(s.workspace)
        rememberSelection(s.workspace, '')
      }
      if (active.current === s) {
        active.current = null
        void open(s.workspace, undefined, true)
      }
    }
    void refreshSessions()
  }

  async function submit(s: SessionState, message: PendingMessage) {
    s.sending = true
    s.retry = undefined
    update()
    try {
      const reviewKey=s.reviewKey
      const notes=(message.clips??[]).filter(c=>c.comment!==undefined)
      for(const note of notes){
        if(!note.review)continue
        const query=new URLSearchParams({workspace:s.workspace,path:note.path})
        let url='/api/git/diff?'+query+'&group='+encodeURIComponent(note.review)
        if(note.review.startsWith('wt:'))url='/api/worktree-results/'+encodeURIComponent(note.review.slice(3))+'/diff?'+query
        const response=await fetch(url)
        if(!response.ok)throw Error('批注来源不可用，请重新选择 '+note.path)
        const {diff}=await response.json() as {diff:string}
        const digest=patchRevision(diff)
        if(digest!==note.digest)throw Error('差异已变化，请重新选择 '+note.path)
      }
      const result = await api.chat(s.id, message.text, message.clientId, message.references, message.clips,message.attachments?.map(r=>r.id),message.preflight,message.historyRefs)
      if(notes.length){
        try{if(localStorage.getItem(reviewKey)===JSON.stringify(notes))localStorage.removeItem(reviewKey)}catch{}
      }
      rename(s, result.session_id)
      if (typeof result.plan_mode === 'boolean') {
        s.perm = { mode: result.mode || s.perm.mode, planMode: result.plan_mode }
      }
      if (result.plan) s.plan = result.plan
      if (result.command && !result.started) {
        s.sending = false
        if (result.message) notify(result.message)
        update()
        return
      }
      if (result.run_id !== s.runId) {
        if (result.duplicate || result.queued) {
          s.sending = false
          await restore(s)
        } else {
          s.stopListening()
          listen(s, result.run_id)
        }
      }
    } catch (e) {
      s.retry = message
      notify('发送失败：' + String(e))
    } finally {
      s.sending = false
      update()
    }
  }

  function send(s: SessionState, text: string) {
    if (s.sending || s.loading || s.retry) return false
    void submit(s, s.pending(text))
    s.clips = []
    s.historyRefs = []
    s.attachments=[]
    s.preflight=''
    return true
  }

  async function answer(s: SessionState, id: string, body: { allowed?: boolean; answer?: string }) {
    if (s.submitting) return
    s.submitting = true
    update()
    try {
      await api.answerPermission(id, body)
      s.permissions.delete(id)
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) s.permissions.delete(id)
      notify('确认失败：' + String(e))
    } finally {
      s.submitting = false
      update()
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let initialized = false
    let timer: number
    let previousRuns = new Map<string, string>()
    async function poll() {
      try {
        if (!initialized) {
          const ws = await initialize(signal)
          if (signal.aborted) return
          setModel(await api.model())
          if (signal.aborted) return
          if (ws) await open(ws)
          await refreshSessions()
          initialized = true
        }
        if (signal.aborted) return
        const state = await api.state()
        if (signal.aborted) return
        setOffline(false)
        setRuns(state.runs)
        occupiedIdsRef.current = state.occupied_session_ids ?? []
        setOccupiedIds(occupiedIdsRef.current)
        const next = new Map(state.runs.map(r => [r.session_id, r.run_id]))
        if (next.size !== previousRuns.size || state.runs.some(r => previousRuns.get(r.session_id) !== r.run_id)) {
          void refreshSessions()
        }
        previousRuns = next
        for (const s of sessions.values()) {
          if (s.sending || s.loading) continue
          const run = next.get(s.id)
          if ((run && run !== s.runId) || (s.reconnecting && !run)) {
            void restore(s).catch(e => notify(String(e)))
          }
        }
      } catch {
        if (!signal.aborted) setOffline(true)
      } finally {
        if (!signal.aborted) timer = window.setTimeout(poll, 3000)
      }
    }
    void poll()
    return () => {
      controller.abort()
      navigation.current++
      clearTimeout(timer)
      cancelAnimationFrame(frame.current)
      frame.current = 0
    }
  }, [initialize, refreshSessions, notify])

  const statusById: Record<string, { waiting: boolean; unread: boolean; failed: boolean; queued: number }> = {}
  const running = new Set(runs.map(r => r.session_id))
  // M7 AC-34: 后台占用会话（后台子任务/命令/上传/审批/排队/未知结果）由服务端统一判定
  const occupied = new Set(occupiedIdsRef.current)
  for (const run of runs) {
    statusById[run.session_id] = { waiting: run.waiting, unread: false, failed: false, queued: run.queued_count }
  }
  for (const s of sessions.values()) {
    if (s.runId) running.add(s.id)
    statusById[s.id] = { waiting: s.permissions.size > 0, unread: s.unread, failed: s.failed, queued: s.queued }
  }
  return {
    session: active.current, workspaces, sessionsByWs, runningIds: [...running],
    occupiedIds, statusById,
    offline, model, files, open, addWorkspace, changed, send, submit, answer, update, metadata,
    restore,
    refreshModel: () => api.model().then(setModel).catch(e => notify(String(e))),
  }
}
