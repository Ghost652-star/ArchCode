import { MessageCircleQuestion, ShieldCheck, Check } from 'lucide-react'
import { useState, useEffect, useRef } from 'react'
import type { PermissionState, QuestionOption } from '../types'
import styles from './PermissionDialog.module.css'

/** 选项归一:AskUserQuestion 传 {label, description} 对象,权限询问传字符串。 */
function normalize(options: NonNullable<PermissionState['options']>): QuestionOption[] {
  return options.map((o) =>
    typeof o === 'string' ? { label: o } : { label: o.label, description: o.description },
  )
}

/** HITL 卡片:权限询问(Yes/No)与 AskUserQuestion(多选)两种模式(§8.5 Q3)。 */
export default function PermissionDialog({
  permission,
  submitting,
  notification,
  onAnswer,
}: {
  permission: PermissionState
  notification: string
  submitting: boolean
  onAnswer: (body: { allowed?: boolean; answer?: string }) => void
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [pending, setPending] = useState<boolean>()
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current!
    setSelected([])
    setPending(undefined)
    element.showModal()
    return () => element.close()
  }, [permission.requestId])
  const isQuestion = permission.question !== null
  const normalized = permission.options ? normalize(permission.options) : []

  const answerQuestion = () => {
    const answer =
      permission.multiSelect && selected.length > 0
        ? selected.join(', ')
        : selected[0] ?? '用户没选择'
    onAnswer({ answer })
  }

  return (
    <dialog ref={dialog} className={styles.overlay} aria-label={isQuestion ? "回答问题" : "确认工具权限"} onCancel={(e) => e.preventDefault()}>
      <div className={styles.card} aria-busy={submitting}>
        <div className={styles.header}>
          {isQuestion ? <MessageCircleQuestion size={20} /> : <ShieldCheck size={20} />}
          {isQuestion ? (permission.multiSelect ? '请选择 · 可多选' : '请选择一项') : '允许执行此操作吗？'}
          <span className={styles.tool}>{permission.toolName}</span>
        </div>
        {notification && <div role="alert" className={styles.warning}>{notification}</div>}
        {!isQuestion && (permission.target || permission.command || permission.category) && (
          <dl className={styles.actionInfo}>
            {permission.category && <><dt>操作类型</dt><dd>{permission.category}</dd></>}
            {permission.target && <><dt>目标</dt><dd>{permission.target}</dd></>}
            {permission.command && <><dt>命令</dt><dd>{permission.command}</dd></>}
          </dl>
        )}
        <div className={styles.reason}>{permission.reason}</div>
        {isQuestion ? (
          <>
            <div className={styles.question}>{permission.question}</div>
            <div className={styles.options}>
              {normalized.map((option) => {
                const checked = selected.includes(option.label)
                return (
                  <button
                    key={option.label}
                    disabled={submitting}
                    aria-pressed={checked}
                    type="button"
                    className={`${styles.option} ${checked ? styles.optionChecked : ''}`}
                    onClick={() =>
                      setSelected((prev) =>
                        permission.multiSelect
                          ? checked
                            ? prev.filter((x) => x !== option.label)
                            : [...prev, option.label]
                          : [option.label],
                      )
                    }
                  >
                    <span>{checked && <Check size={14} aria-hidden />} {option.label}</span>
                    {option.description && (
                      <span className={styles.optionDesc}>{option.description}</span>
                    )}
                  </button>
                )
              })}
            </div>
            <div className={styles.actions}>
              <button className={styles.confirmBtn} disabled={submitting} onClick={answerQuestion}>
                {submitting ? '提交中…' : '确认'}
              </button>
            </div>
          </>
        ) : (
          <div className={styles.actions}>
            <button
              className={styles.denyBtn}
              disabled={submitting}
              onClick={() => { setPending(false); onAnswer({ allowed: false }) }}
            >
              {submitting && pending === false ? '提交中…' : '拒绝'}
            </button>
            <button
              className={styles.confirmBtn}
              disabled={submitting}
              onClick={() => { setPending(true); onAnswer({ allowed: true }) }}
            >
              {submitting && pending === true ? '提交中…' : '允许'}
            </button>
          </div>
        )}
      </div>
    </dialog>
  )
}
