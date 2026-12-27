import type { ContextInfo } from '../types'
import { fmtTokens } from '../format'
import styles from './ContextMeter.module.css'

export default function ContextMeter({ context, onOpen }: {
  context: ContextInfo | null
  onOpen: () => void
}) {
  if (!context || context.window <= 0 || context.total_tokens <= 0) return null
  const ratio = Math.max(0, context.percent)
  const pct = Math.round(ratio * 100) + '%'
  const summary = '上下文估算 ' + fmtTokens(context.total_tokens) + ' / ' + fmtTokens(context.window)
  const threshold = context.auto_compact_at
  const detail = threshold ? summary + ' · 自动压缩阈值 ' + fmtTokens(threshold) : summary
  return (
    <button type="button" className={styles.chip} title={detail + ' · 查看详情'}
      aria-label={detail + '，' + pct + '，查看上下文'} onClick={onOpen}>
      <svg width={16} height={16} viewBox="0 0 16 16" aria-hidden>
        <circle cx="8" cy="8" r="6" fill="none" stroke="var(--ac-border-l2)" strokeWidth="2" />
        <circle cx="8" cy="8" r="6" fill="none" pathLength={1} strokeWidth="2"
          stroke={ratio >= .9 ? 'var(--ac-state-error)' : ratio >= .7 ? 'var(--ac-state-warn)' : 'var(--ac-brand-ink)'}
          strokeDasharray="1" strokeDashoffset={1 - Math.min(ratio, 1)} transform="rotate(-90 8 8)" />
      </svg>
      <span>{pct}</span>
    </button>
  )
}
