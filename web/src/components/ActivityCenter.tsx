import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'

/** M7 AC-37: 全局活动中心（跨工作区任务通知与待处理入口）。 */

type Activity = {
  event_id: string
  workspace_id: string
  session_id: string
  task_id: string
  kind: string
  status: string
  title: string
  summary: string
  created_at: number
  read_at: number | null
  target: string
}

type Props = {
  workspaces: string[]
  onClose: () => void
  onOpenSession: (workspace: string, sessionId: string) => void
}

const FILTERS: Array<{ key: string; label: string; match: (a: Activity) => boolean }> = [
  { key: 'all', label: '全部', match: () => true },
  { key: 'unread', label: '未读', match: (a) => a.read_at == null },
  { key: 'pending', label: '待处理', match: (a) => ['review', 'pending', 'waiting_approval', 'waiting_plan'].includes(a.status) },
  { key: 'failed', label: '失败', match: (a) => ['failed', 'outcome_unknown'].includes(a.status) },
  { key: 'done', label: '完成', match: (a) => a.status === 'completed' },
]

const STATUS_TEXT: Record<string, string> = {
  completed: '已完成', failed: '失败', cancelled: '已取消', interrupted: '已中断',
  outcome_unknown: '结果未知', review: '等待批准', pending: '待处理',
}
const KIND_TEXT: Record<string, string> = { task: '子任务', command: '后台命令', plan: '计划' }

function wsName(path: string): string {
  const parts = path.replace(/\\/g, '/').split('/').filter(Boolean)
  return parts[parts.length - 1] || path
}

function relTime(ms: number): string {
  const diff = Date.now() - ms
  if (diff < 60_000) return '刚刚'
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`
  return new Date(ms).toLocaleDateString()
}

export default function ActivityCenter({ workspaces, onClose, onOpenSession }: Props) {
  const [items, setItems] = useState<Activity[]>([])
  const [filter, setFilter] = useState('all')
  const [muted, setMuted] = useState<string[]>(() => {
    try { return JSON.parse(localStorage.getItem('ac-activity-muted') || '[]') } catch { return [] }
  })
  const [loading, setLoading] = useState(false)

  const refresh = () => {
    setLoading(true)
    const params = new URLSearchParams({ limit: '120' })
    void api.activities({ limit: 120 })
      .then(r => setItems((r.activities ?? []) as Activity[]))
      .catch(() => {})
      .finally(() => setLoading(false))
  }

  useEffect(() => { refresh() }, [])

  const visible = useMemo(() => {
    const match = FILTERS.find(f => f.key === filter)?.match ?? (() => true)
    return items.filter(a => !muted.includes(a.workspace_id)).filter(match)
  }, [items, filter, muted])

  const unreadByWs = useMemo(() => {
    const map: Record<string, number> = {}
    for (const a of items) if (a.read_at == null) map[a.workspace_id] = (map[a.workspace_id] ?? 0) + 1
    return map
  }, [items])

  async function markRead(a?: Activity) {
    const body = a ? { ids: [a.event_id] } : { all: true }
    try {
      await api.activitiesRead(body)
      refresh()
    } catch { /* 忽略：下轮刷新 */ }
  }

  function toggleMute(path: string) {
    const next = muted.includes(path) ? muted.filter(p => p !== path) : [...muted, path]
    setMuted(next)
    localStorage.setItem('ac-activity-muted', JSON.stringify(next))
  }

  return (
    <div className="activityCenter" role="dialog" aria-label="活动中心">
      <div className="acHead">
        <strong>活动中心</strong>
        <span className="acSpace" />
        <button onClick={() => void markRead()}>全部标为已读</button>
        <button onClick={onClose} aria-label="关闭活动中心">关闭</button>
      </div>
      <div className="acFilters" role="tablist" aria-label="活动筛选">
        {FILTERS.map(f =>
          <button key={f.key} role="tab" aria-selected={filter === f.key}
            data-active={filter === f.key || undefined}
            onClick={() => setFilter(f.key)}>{f.label}</button>)}
      </div>
      <div className="acList">
        {visible.length === 0 && <p className="opHint">{loading ? '加载中…' : '暂无活动记录。后台任务完成、失败或计划等待批准时会出现在这里。'}</p>}
        {visible.map(a => (
          <div key={a.event_id} className="acRow" data-unread={a.read_at == null || undefined}>
            <span className="acDot" aria-hidden
              data-status={a.status === 'failed' || a.status === 'outcome_unknown' ? 'failed'
                : a.status === 'completed' ? 'done' : 'pending'} />
            <div className="acBody">
              <div className="acTitle">
                <strong>{wsName(a.workspace_id)}</strong>
                <small>{relTime(a.created_at)}</small>
                {a.read_at == null && <em>未读</em>}
              </div>
              <div className="acText">
                {KIND_TEXT[a.kind] ?? a.kind} · {STATUS_TEXT[a.status] ?? a.status}
                {a.title ? ` · ${a.title}` : ''}{a.summary ? ` · ${a.summary}` : ''}
              </div>
            </div>
            <div className="acActions">
              <button onClick={() => { void markRead(a); onOpenSession(a.workspace_id, a.session_id) }}>
                查看详情
              </button>
            </div>
          </div>
        ))}
      </div>
      <div className="acFoot">
        <small>静音的工作区：{muted.length ? muted.map(wsName).join('、') : '无'}</small>
        {items.length > 0 && [...new Set(items.map(i => i.workspace_id))].map(path => (
          <button key={path} onClick={() => toggleMute(path)}>
            {muted.includes(path) ? '取消静音 ' : '静音 '}{wsName(path)}
          </button>
        ))}
      </div>
    </div>
  )
}
