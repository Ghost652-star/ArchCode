import { useCallback, useEffect, useRef, useState } from 'react'
import { jsonFetch } from '../api'
import { isActive, type Task, type FileAccess, type Compression } from '../components/overviewData'

interface Snapshot {
  tasks: Task[]
  files: FileAccess[]
  compressions: Compression[]
}
const empty: Snapshot = { tasks: [], files: [], compressions: [] }

export function useActivity(sessionId: string, open: boolean, version: number) {
  const [data, setData] = useState({ ...empty, sessionId: '', error: false })
  const trigger = useRef<() => void>()
  const refresh = useCallback(() => trigger.current?.(), [])

  useEffect(() => {
    if (!sessionId) return
    const controller = new AbortController()
    const { signal } = controller
    const query = '?' + new URLSearchParams({ session_id: sessionId })
    let job = 0
    let busy = false
    let queued = false
    let needsSnapshot = open
    let polling = false

    function schedule(delay: number) {
      clearTimeout(job)
      if (!signal.aborted && !document.hidden) job = window.setTimeout(load, delay)
    }
    async function load() {
      if (signal.aborted || document.hidden) return
      if (busy) { queued = true; return }
      busy = true
      const full = needsSnapshot
      needsSnapshot = false
      try {
        const values = await jsonFetch<Partial<Snapshot> & { tasks: Task[] }>(
          (full ? '/api/session/activity' : '/api/tasks') + query, { signal })
        if (signal.aborted) return
        setData(prev => ({ ...(prev.sessionId === sessionId ? prev : empty), ...values, sessionId, error: false }))
        const active = values.tasks.some(isActive)
        if (!active && polling && open && !full) needsSnapshot = true
        polling = active
      } catch {
        if (!signal.aborted) setData(prev => ({ ...(prev.sessionId === sessionId ? prev : empty), sessionId, error: true }))
      } finally {
        busy = false
        if (queued || needsSnapshot || polling) schedule(queued || needsSnapshot ? 150 : open ? 2000 : 5000)
        queued = false
      }
    }
    function sync() {
      needsSnapshot = open
      schedule(0)
    }
    trigger.current = sync
    document.addEventListener('visibilitychange', sync)
    schedule(0)
    return () => {
      controller.abort()
      clearTimeout(job)
      trigger.current = undefined
      document.removeEventListener('visibilitychange', sync)
    }
  }, [sessionId, open])

  const last = useRef(version)
  const scheduled = useRef(0)
  useEffect(() => {
    if (last.current === version) return
    last.current = version
    if (scheduled.current) return
    scheduled.current = window.setTimeout(() => { scheduled.current = 0; refresh() }, 250)
  }, [version, refresh])
  useEffect(() => () => { clearTimeout(scheduled.current); scheduled.current = 0 }, [sessionId])

  const snapshot = data.sessionId === sessionId ? data : { ...empty, error: false }
  return { ...snapshot, running: snapshot.tasks.filter(isActive).length, refresh }
}
