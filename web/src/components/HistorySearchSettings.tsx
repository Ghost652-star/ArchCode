import { useEffect, useState } from 'react'
import { jsonFetch } from '../api'

/** M6 AC-30: per-project user authorization for model-side history search. */
export default function HistorySearchSettings({ workspace }: { workspace: string }) {
  const [enabled, setEnabled] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  useEffect(() => {
    if (!workspace) return
    const controller = new AbortController()
    jsonFetch<{ enabled: boolean }>('/api/settings/history-search?' + new URLSearchParams({ workspace }), { signal: controller.signal })
      .then(r => { setEnabled(r.enabled); setLoaded(true) })
      .catch(e => { if (!controller.signal.aborted) setMessage(e instanceof Error ? e.message : String(e)) })
    return () => controller.abort()
  }, [workspace])
  if (!workspace) return null
  async function toggle() {
    if (busy) return
    setBusy(true); setMessage('')
    try {
      const res = await jsonFetch<{ ok: boolean; enabled: boolean }>('/api/settings/history-search', {
        method: 'PUT', body: JSON.stringify({ workspace, enabled: !enabled }),
      })
      setEnabled(res.enabled)
      setMessage(res.enabled
        ? '已开启：仅允许主 Agent 搜索当前项目历史会话中的可见消息。关闭后后续查询立即失败；已进入模型上下文的内容无法撤回。'
        : '已关闭：Agent 无法主动搜索历史会话；用户仍可以用 Ctrl+K 手动引用历史消息。')
    } catch (e) { setMessage(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  return <section aria-label="历史会话检索" style={{ marginBottom: 12, padding: '10px 12px', border: '1px solid var(--ac-border-l1)', borderRadius: 10 }}>
    <strong>历史会话检索</strong>
    <p style={{ fontSize: 12, color: 'var(--ac-label-tertiary)', margin: '4px 0 8px' }}>
      默认关闭。开启后仅允许交互式主 Agent 搜索当前项目历史会话中可见的用户消息与助手回复；
      授权保存在本机用户设置中、按项目隔离，项目配置文件无法开启。只读，不读取历史附件原件，也不执行历史中的命令。
    </p>
    <label style={{ display: 'flex', gap: 8, alignItems: 'center', cursor: 'pointer' }}>
      <input type="checkbox" checked={enabled} disabled={!loaded || busy} onChange={() => void toggle()} />
      允许主 Agent 搜索当前项目的历史会话
    </label>
    {message && <p role="status" style={{ fontSize: 12, color: 'var(--ac-label-secondary)', marginTop: 6 }}>{message}</p>}
  </section>
}
