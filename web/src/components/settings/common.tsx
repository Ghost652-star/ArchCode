import { createContext, useContext, useEffect, useRef, type MutableRefObject, type ReactNode } from 'react'
import { AlertCircle, Check, ChevronRight, Loader2, Settings, X } from 'lucide-react'
import styles from '../SettingsPanel.module.css'

export type Scope = 'user' | 'project'

export interface AttachmentSkillContext {
  attachmentId: string
  name: string
  ext: string
}

export interface SettingsUi {
  workspace: string
  sessionId: string | null
  scope: Scope
  setScope: (scope: Scope) => void
  dirty: MutableRefObject<boolean>
  markDirty: (value?: boolean) => void
  confirmLeave: () => boolean
  notify: (message: string, tone?: 'ok' | 'warn' | 'error') => void
  setSaveState: (state: { pending?: boolean; restart?: boolean; error?: string } | null) => void
  reloadConfigs: () => Promise<boolean>
  onUseCommand: (command: string) => void
  closeSettings: () => void
  attachmentContext: AttachmentSkillContext | null
  setAttachmentContext: (ctx: AttachmentSkillContext | null) => void
  navigate: (section: string) => void
}

export const SettingsUiContext = createContext<SettingsUi>(null as unknown as SettingsUi)
export const useSettingsUi = () => useContext(SettingsUiContext)

export function sourceLabel(source: string): string {
  if (source === 'user' || source === 'app') return '用户级'
  if (source === 'project') return '项目级'
  if (source === 'local') return '项目本地'
  if (source === 'builtin') return '内置'
  return source
}

export function sourceTint(source: string): string {
  if (source === 'project') return '#96aaff'
  if (source === 'user' || source === 'app') return '#5ecbb5'
  if (source === 'builtin') return '#f2b46d'
  return '#8caaff'
}

export function Toggle({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean
  onChange: (next: boolean) => void
  label: string
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={checked}
      disabled={disabled}
      className={styles.toggle}
      onClick={(e) => {
        e.stopPropagation()
        onChange(!checked)
      }}
    />
  )
}

export function Group({
  title,
  count,
  action,
  muted,
  first,
  children,
}: {
  title: ReactNode
  count?: number
  action?: ReactNode
  muted?: boolean
  first?: boolean
  children: ReactNode
}) {
  return (
    <section className={styles.group}>
      <h3 className={`${styles.groupHead} ${muted ? styles.groupTitleMuted : ''} ${first ? styles.groupHeadFirst : ''}`}>
        <span>{title}</span>
        {count !== undefined && <span className={styles.groupCount}>{count}</span>}
        {action && <span className={styles.groupActions}>{action}</span>}
      </h3>
      <div className={styles.list}>{children}</div>
    </section>
  )
}

export function Row({
  icon,
  tint,
  title,
  desc,
  tags,
  status,
  statusTone,
  controls,
  onOpen,
  dim,
}: {
  icon?: ReactNode
  tint?: string
  title: ReactNode
  desc?: ReactNode
  tags?: ReactNode
  status?: ReactNode
  statusTone?: 'ok' | 'warn' | 'error'
  controls?: ReactNode
  onOpen?: () => void
  dim?: boolean
}) {
  return (
    <div className={`${styles.unit} ${dim ? styles.dim : ''}`}>
      <div className={styles.row}>
        {onOpen ? (
          <button type="button" className={styles.open} onClick={onOpen}>
            {icon && (
              <span className={styles.avatar} style={tint ? ({ '--tint': tint } as Record<string, string>) : undefined}>
                {icon}
              </span>
            )}
            <div className={styles.rowMain}>
              <div className={styles.rowTitle}>{title}</div>
              {desc && <span className={styles.rowDesc}>{desc}</span>}
              {tags && <div style={{ marginTop: 4, display: 'flex', gap: 5, flexWrap: 'wrap' }}>{tags}</div>}
            </div>
          </button>
        ) : (
          <div className={styles.rowText}>
            <div className={styles.rowTitle}>{title}</div>
            {desc && <span className={styles.rowDesc} style={{ whiteSpace: 'normal' }}>{desc}</span>}
          </div>
        )}
        {status && (
          <span className={styles.status} data-tone={statusTone}>
            {status}
          </span>
        )}
        {controls}
      </div>
    </div>
  )
}

export function GearButton({ onClick, label }: { onClick: () => void; label: string }) {
  return (
    <button type="button" className={styles.iconBtn} aria-label={label} title={label} onClick={(e) => { e.stopPropagation(); onClick() }}>
      <Settings size={15} />
    </button>
  )
}

export function RowChevron() {
  return <ChevronRight size={15} style={{ color: 'var(--ac-label-caption)', flex: 'none' }} />
}

export function StateView({
  kind,
  title,
  description,
  actionLabel,
  onAction,
}: {
  kind: 'loading' | 'empty' | 'no-match' | 'forbidden' | 'error'
  title: string
  description?: string
  actionLabel?: string
  onAction?: () => void
}) {
  return (
    <div className={styles.stateBox} role={kind === 'error' ? 'alert' : 'status'} data-state={kind}>
      {kind === 'loading' && <Loader2 size={20} className="spin" aria-hidden />}
      {kind === 'error' && <AlertCircle size={20} color="var(--ac-state-error)" aria-hidden />}
      {kind === 'empty' && <Check size={20} aria-hidden />}
      <h3>{title}</h3>
      {description && <p>{description}</p>}
      {actionLabel && onAction && (
        <button type="button" className={styles.outline} onClick={onAction}>{actionLabel}</button>
      )}
    </div>
  )
}

export function Modal({
  title,
  subtitle,
  icon,
  tint,
  wide,
  onClose,
  actions,
  leftActions,
  children,
}: {
  title: ReactNode
  subtitle?: ReactNode
  icon?: ReactNode
  tint?: string
  wide?: boolean
  onClose: () => void
  actions?: ReactNode
  leftActions?: ReactNode
  children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  const opener = useRef<HTMLElement | null>(null)

  useEffect(() => {
    opener.current = document.activeElement as HTMLElement | null
    const el = ref.current
    if (!el) return
    if (!el.open) el.showModal()
    const focusable = el.querySelector<HTMLElement>('[data-autofocus], input:not([type=hidden]), textarea, select, button')
    focusable?.focus({ preventScroll: true })
    return () => {
      if (el.open) el.close()
      const prev = opener.current
      if (prev?.isConnected) window.setTimeout(() => prev.focus({ preventScroll: true }), 0)
    }
  }, [])

  return (
    <dialog
      ref={ref}
      className={`${styles.modal} ${wide ? styles.modalWide : ''}`}
      aria-label={typeof title === 'string' ? title : '设置详情'}
      onCancel={(e) => {
        e.preventDefault()
        closeRef.current()
      }}
      onClick={(e) => {
        const el = ref.current
        if (!el || e.target !== el) return
        const r = el.getBoundingClientRect()
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) closeRef.current()
      }}
    >
      <div className={styles.modalInner}>
        <div className={styles.modalTop}>
          {icon && (
            <span className={styles.avatar} style={tint ? ({ '--tint': tint } as Record<string, string>) : undefined}>
              {icon}
            </span>
          )}
          <div style={{ flex: 1, minWidth: 0 }}>
            <strong>{title}</strong>
            {subtitle && <p>{subtitle}</p>}
          </div>
          <button type="button" className={styles.iconBtn} aria-label="关闭弹窗" onClick={() => closeRef.current()}>
            <X size={18} />
          </button>
        </div>
        <div className={styles.modalBody}>{children}</div>
        {(actions || leftActions) && (
          <footer className={styles.modalFoot}>
            {leftActions && <span className={styles.modalFootStart}>{leftActions}</span>}
            {actions}
          </footer>
        )}
      </div>
    </dialog>
  )
}
