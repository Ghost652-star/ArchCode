import { useEffect, useState } from 'react'
import { jsonFetch } from '../api'

/** M7 AC-43: 运行资源监测与手动释放。 */

type Resource = {
  key: string
  workspace: string
  sessions: Array<{ id: string; running: boolean; occupied: boolean }>
  session_count: number
  busy_count: number
  mcp_count: number
}

function wsName(path: string): string {
  const parts = path.replace(/\\/g, '/').split('/').filter(Boolean)
  return parts[parts.length - 1] || path
}

export default function RuntimeResources() {
  const [rows, setRows] = useState<Resource[]>([])
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)

  const refresh = () => {
    void jsonFetch<{ workspaces: Resource[] }>('/api/runtime/resources')
      .then(r => setRows(r.workspaces ?? []))
      .catch(e => setMessage(String(e)))
  }

  useEffect(() => { refresh() }, [])

  async function releasePreview(workspace: string, sessionId = '') {
    setBusy(true); setMessage('')
    try {
      const body: Record<string, string> = sessionId ? { session_id: sessionId } : { workspace }
      const preview = await jsonFetch<{ releasable: Array<{ session_id: string }>; protected: Array<{ session_id: string; reasons: string[] }> }>(
        '/api/runtime/release-preview', { method: 'POST', body: JSON.stringify(body) })
      const lines: string[] = []
      if (preview.releasable.length) lines.push(`可释放 ${preview.releasable.length} 个空闲会话。`)
      for (const p of preview.protected) lines.push(`会话 ${p.session_id.slice(0, 8)} 受保护：${p.reasons.join('、') || '占用中'}`)
      if (!preview.releasable.length) { setMessage(lines.join('\n') || '没有可释放的会话。'); return }
      if (!window.confirm(lines.join('\n') + '\n\n确认释放空闲运行时？（磁盘历史数据全部保留）')) return
      const res = await jsonFetch<{ released_sessions: number }>('/api/runtime/release',
        { method: 'POST', body: JSON.stringify(body) })
      setMessage(`已释放 ${res.released_sessions} 个会话运行时；下次打开时惰性重建。`)
      refresh()
    } catch (e) {
      setMessage(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section aria-label="运行资源" className="runtimeResources">
      <div className="studioToolbar">
        <small>已加载 {rows.length} 个工作区 · {rows.reduce((n, r) => n + r.session_count, 0)} 个会话运行时。
          释放只移除内存运行实例，磁盘历史全部保留。</small>
        <button onClick={refresh}>刷新</button>
      </div>
      {rows.map(r => (
        <div key={r.key} className="opFiles" aria-label={`资源 ${wsName(r.workspace)}`}>
          <div>
            <span><strong>{wsName(r.workspace)}</strong> · {r.session_count} 个会话 ·
              {r.busy_count ? `${r.busy_count} 个占用中` : '空闲'} · MCP {r.mcp_count}</span>
            <span>
              <button disabled={busy || r.busy_count > 0}
                title={r.busy_count ? '有会话占用中，需先逐个处理' : '释放该工作区空闲会话'}
                onClick={() => void releasePreview(r.workspace)}>释放工作区</button>
            </span>
          </div>
          {r.sessions.map(s => (
            <div key={s.id}>
              <span>{s.id.slice(0, 18)} {s.running ? '· 运行中' : s.occupied ? '· 后台占用' : '· 空闲'}</span>
              <span>{!s.occupied && <button disabled={busy} onClick={() => void releasePreview(r.workspace, s.id)}>释放</button>}</span>
            </div>
          ))}
        </div>
      ))}
      {rows.length === 0 && <p className="opHint">当前没有已加载的工作区。</p>}
      {message && <p role="status" className="opHint" style={{ whiteSpace: 'pre-wrap' }}>{message}</p>}
    </section>
  )
}
