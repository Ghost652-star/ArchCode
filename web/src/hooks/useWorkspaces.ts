import { useCallback, useRef, useState } from 'react'
import { api, ApiError } from '../api'
import type { SessionInfo } from '../types'

const WS_KEY = 'ac-workspaces'
const ACTIVE_KEY = 'ac-active-workspace'
const lastKey = (ws: string) => 'ac-last-session:' + ws

function savedPaths(): string[] {
  try {
    const paths = JSON.parse(localStorage.getItem(WS_KEY) ?? '[]')
    return Array.isArray(paths) ? paths.filter(p => typeof p === 'string' && p.trim()) : []
  } catch {
    return []
  }
}

export function rememberSelection(ws: string, id: string) {
  if (id && !id.startsWith('draft-')) localStorage.setItem(lastKey(ws), id)
  else localStorage.removeItem(lastKey(ws))
}

export function lastSession(ws: string) {
  return localStorage.getItem(lastKey(ws))
}

export function useWorkspaces(notify: (message: string) => void) {
  const paths = useRef<string[]>([])
  const [workspaces, setWorkspaces] = useState<string[]>([])
  const [sessionsByWs, setSessions] = useState<Record<string, SessionInfo[]>>({})
  const serial = useRef(0)

  const update = useCallback((list: string[]) => {
    paths.current = [...new Set(list)]
    setWorkspaces(paths.current)
    localStorage.setItem(WS_KEY, JSON.stringify(paths.current))
  }, [])

  const refreshSessions = useCallback(async () => {
    const request = ++serial.current
    const results = await Promise.allSettled(paths.current.map(async ws =>
      [ws, await api.sessionsByWorkspace(ws)] as const))
    if (request !== serial.current) return
    setSessions(prev => {
      const next = { ...prev }
      for (const result of results) {
        if (result.status === 'fulfilled') next[result.value[0]] = result.value[1]
      }
      return next
    })
  }, [])

  const initialize = useCallback(async (signal: AbortSignal) => {
    const state = await api.state()
    if (signal.aborted) return
    const saved = localStorage.getItem(ACTIVE_KEY)
    const known = new Set(state.workspaces)
    let preferred = saved
    for (const path of savedPaths()) {
      if (signal.aborted) return
      if (known.has(path)) continue
      try {
        const { work_dir } = await api.registerWorkspace(path)
        known.add(work_dir)
        if (saved === path) preferred = work_dir
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 400)) throw e
        notify('工作区不可用：' + path)
      }
    }
    if (signal.aborted) return
    update([...known])
    return state.startup_workspace || (preferred && known.has(preferred) ? preferred : paths.current[0])
  }, [update, notify])

  const register = useCallback(async (path: string) => {
    const { work_dir } = await api.registerWorkspace(path.trim())
    update([...paths.current, work_dir])
    return work_dir
  }, [update])

  return { workspaces, sessionsByWs, refreshSessions, initialize, register }
}
