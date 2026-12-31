import { useState } from 'react'
import { api } from '../api'
import type { PermissionState, PlanInfo, TodoItem } from '../types'
import './turn.css'

interface Props {
  sessionId: string
  plan: PlanInfo | null
  active: boolean
  permission?: PermissionState
  todos: TodoItem[]
  onUpdated: (plan: PlanInfo) => void
  onStarted: () => void
  onPause: () => void
  onExit: () => void
}

const LABELS: Record<string, string> = {
  drafting: '制定中', review: '等待审阅', approved: '已批准', executing: '实施中',
  paused: '已暂停', completed: '已完成', cancelled: '已取消',
}

function cleanStep(content: string) {
  return content.replace(/^\s*\d+\s*[.、)）]\s*/, '').trim()
}

function stepStatuses(steps: string[], todos: TodoItem[]): Array<'pending' | 'running' | 'completed'> {
  return steps.map(step => {
    const target = step.trim()
    const match = todos.find(t => {
      const c = cleanStep(t.content)
      return c === target || t.content.includes(target) || (target.length >= 4 && c.length > 0 && target.includes(c))
    })
    return match?.status === 'completed' ? 'completed' : match?.status === 'in_progress' ? 'running' : 'pending'
  })
}

/** M6 AC-24: plan review card + execution progress, rendered above the composer. */
export default function PlanPanel({ sessionId, plan, active, permission, todos, onUpdated, onStarted, onPause, onExit }: Props) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [feedbackOpen, setFeedbackOpen] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [detail, setDetail] = useState<{ body: string; plan_path?: string } | null>(null)
  const [detailOpen, setDetailOpen] = useState(false)

  if (!plan?.plan_id) return null
  const recordStatus = plan.status ?? (active ? 'drafting' : '')
  if (!active && !['review', 'approved', 'executing', 'paused'].includes(recordStatus)) return null

  const steps = plan.steps ?? []
  const statuses = stepStatuses(steps, todos)
  const done = statuses.filter(s => s === 'completed').length
  const canReview = recordStatus === 'review'
  const pendingMatch = permission?.toolName === 'SubmitPlan'
    && (!permission.plan?.plan_id || permission.plan.plan_id === plan.plan_id)
  const title = plan.title || '实施计划'
  const stateLabel = LABELS[recordStatus] ?? (active ? '制定中' : recordStatus)

  async function decide(action: 'approve' | 'revise' | 'defer') {
    if (busy || !plan) return
    setBusy(true)
    setError('')
    try {
      const res = await api.planDecision(sessionId, {
        action, plan_id: plan.plan_id, revision: plan.revision,
        feedback: action === 'revise' ? feedback.trim() : undefined,
      })
      if (res.plan) onUpdated(res.plan)
      setFeedback('')
      setFeedbackOpen(false)
      if (res.run_id) onStarted()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function resume() {
    if (busy || !plan) return
    setBusy(true)
    setError('')
    try {
      const res = await api.planResume(sessionId, plan.plan_id)
      if (res.plan) onUpdated(res.plan)
      if (res.run_id) onStarted()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function toggleDetail() {
    if (!plan) return
    if (detail) { setDetailOpen(v => !v); return }
    setBusy(true)
    setError('')
    try {
      const row = await api.planDetail(sessionId, plan.plan_id)
      setDetail({ body: row.body ?? '', plan_path: row.plan_path })
      setDetailOpen(true)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return <section className="planPanel" aria-label="实施计划" data-status={recordStatus} data-active={active || undefined}>
    <header className="planHead">
      <span className="planGlyph" aria-hidden>◇</span>
      <b className="planTitle">{title}</b>
      <span className="planState" data-status={recordStatus}>{stateLabel}</span>
      {steps.length > 0 && <span className="planCount">{done}/{steps.length}</span>}
    </header>
    {pendingMatch && <span className="planHint">模型已提交计划，等待你的决定（批准前不会修改项目源码）。</span>}
    {active && recordStatus === 'drafting' && (
      <p className="planHint">严格只读：只允许阅读与更新计划文件，提交并经你批准后才会开始实施。</p>
    )}
    {recordStatus === 'paused' && plan.approved_at != null && (
      <p className="planHint">实施已暂停。继续前会重新核对计划文件与工作区状态，不会自动回滚已做修改。</p>
    )}
    {recordStatus === 'paused' && plan.approved_at == null && (
      <p className="planHint">计划已暂存，尚未开始实施。可再次审阅并批准。</p>
    )}
    {plan.summary && <p className="planSummary">{plan.summary}</p>}
    {steps.length > 0 && <div className="planSteps">
      {steps.map((step, i) => {
        const st = statuses[i]
        return <div className="planStep" key={i} data-state={st}>
          <span className="planStepMark" aria-hidden>{st === 'completed' ? '✓' : st === 'running' ? '●' : '○'}</span>
          <span className="planStepIdx">{i + 1}</span>
          <span className="planStepText">{cleanStep(step)}</span>
          <small>{st === 'completed' ? '已完成' : st === 'running' ? '进行中' : st === 'pending' && recordStatus === 'executing' ? '未验证完成' : '待办'}</small>
        </div>
      })}
    </div>}
    {(plan.acceptance?.length ?? 0) > 0 && <p className="planHint">{(plan.acceptance ?? []).length} 项验收要求</p>}
    {feedbackOpen && canReview && <div className="planFeedback">
      <textarea aria-label="计划修改意见" placeholder="写下希望如何修改计划……" value={feedback}
        onChange={e => setFeedback(e.target.value)} rows={2} />
      <div className="planActions">
        <button type="button" onClick={() => { setFeedbackOpen(false); setFeedback('') }} disabled={busy}>取消</button>
        <button type="button" disabled={busy || !feedback.trim()} onClick={() => void decide('revise')}>提交反馈</button>
      </div>
    </div>}
    {error && <p className="planError" role="alert">操作失败：{error}</p>}
    <div className="planActions">
      <button type="button" onClick={() => void toggleDetail()} disabled={busy}>{detailOpen ? '收起计划' : '查看完整计划'}</button>
      {canReview && !feedbackOpen && <>
        <button type="button" onClick={() => { setFeedbackOpen(true) }} disabled={busy}>提出修改</button>
        <button type="button" onClick={() => void decide('defer')} disabled={busy}>暂不执行</button>
        <button type="button" className="planPrimary" onClick={() => void decide('approve')} disabled={busy}>批准并实施</button>
      </>}
      {recordStatus === 'executing' && <>
        <button type="button" onClick={onPause} disabled={busy}>暂停执行</button>
      </>}
      {recordStatus === 'paused' && <>
        <button type="button" className="planPrimary" onClick={() => void resume()} disabled={busy}>
          {plan.approved_at != null ? '继续实施' : '再次审阅并批准'}
        </button>
      </>}
      {active && recordStatus !== 'review' && (
        <button type="button" onClick={onExit} disabled={busy}>退出计划</button>
      )}
    </div>
    {detailOpen && detail && <div className="planDetail">
      {detail.plan_path && <small>文件：{detail.plan_path}</small>}
      <pre>{detail.body || '（计划文件为空）'}</pre>
    </div>}
  </section>
}
