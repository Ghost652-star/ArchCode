import { useCallback, useEffect, useState } from 'react'
import { BookOpen, FileText, RefreshCw } from 'lucide-react'
import { jsonFetch } from '../../api'
import MemorySettings from '../MemorySettings'
import HistorySearchSettings from '../HistorySearchSettings'
import styles from '../SettingsPanel.module.css'
import { Group, Modal, Row, StateView, useSettingsUi } from './common'

interface InstructionRow {
  priority: number
  label: string
  origin: string
  path: string
  exists: boolean
  loaded: boolean
  in_context: boolean
  reason: string
}

export function RulesMemorySection() {
  const ui = useSettingsUi()
  const [memoryScope, setMemoryScope] = useState<'user' | 'project'>(ui.workspace ? 'project' : 'user')
  const [rows, setRows] = useState<InstructionRow[]>([])
  const [diagnostics, setDiagnostics] = useState<string[]>([])
  const [compiled, setCompiled] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [viewing, setViewing] = useState<{ label: string; content: string } | null>(null)
  const [viewError, setViewError] = useState('')

  const load = useCallback(async (signal?: AbortSignal) => {
    if (!ui.workspace) { setRows([]); return }
    setLoading(true)
    setError('')
    try {
      const r = await jsonFetch<{ items: InstructionRow[]; compiled: boolean; diagnostics: string[] }>(
        `/api/instructions?workspace=${encodeURIComponent(ui.workspace)}`, { signal },
      )
      if (signal?.aborted) return
      setRows(r.items)
      setCompiled(r.compiled)
      setDiagnostics(r.diagnostics)
      setLoading(false)
    } catch (e) {
      if (signal?.aborted) return
      setError(e instanceof Error ? e.message : String(e))
      setLoading(false)
    }
  }, [ui.workspace])

  useEffect(() => {
    const c = new AbortController()
    void load(c.signal)
    return () => c.abort()
  }, [load])

  const openContent = async (index: number) => {
    setViewError('')
    try {
      const r = await jsonFetch<{ label: string; content: string }>(
        `/api/instructions/content?workspace=${encodeURIComponent(ui.workspace)}&index=${index}`,
      )
      setViewing(r)
    } catch (e) {
      setViewError(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <>
      <Group
        title="项目指令（只读）"
        muted
        action={<button type="button" className={styles.iconBtn} aria-label="刷新项目指令" title="刷新（只读）" onClick={() => void load()}><RefreshCw size={15} /></button>}
        first
      >
        <div style={{ padding: '10px 13px', fontSize: 12, color: 'var(--ac-label-tertiary)' }}>
          编译顺序：项目根目录 AGENTS.md（优先级 1）→ 项目 .archcode/AGENTS.md（优先级 2）→ 用户级 AGENTS.md（优先级 3）。
          每个用户任务开始时由同一编译器加载并冻结到本次任务；支持 @include 递归展开与 4000 token 预算上限。首版不提供关闭开关。
        </div>
      </Group>
      {!ui.workspace && (
        <StateView kind="forbidden" title="未打开项目工作区" description="通用指令设置与下方用户记忆仍可使用；打开项目工作区后可查看项目 AGENTS.md 的加载情况。" />
      )}
      {ui.workspace && loading && <StateView kind="loading" title="正在编译项目指令快照…" />}
      {ui.workspace && error && <StateView kind="error" title="读取项目指令失败" description={error} actionLabel="重试" onAction={() => void load()} />}
      {ui.workspace && !loading && !error && rows.length > 0 && (
        <Group title="来源与纳入状态" muted>
          {rows.map((row, index) => (
            <Row
              key={row.priority}
              icon={row.loaded ? <BookOpen size={16} /> : <FileText size={16} />}
              tint={row.loaded ? '#5ecbb5' : '#8caaff'}
              title={<>{row.label}<span className={styles.tag}>优先级 {row.priority}</span></>}
              desc={row.origin}
              status={
                <span className={styles.status} data-tone={row.loaded ? 'ok' : row.exists ? 'warn' : undefined} title={row.reason}>
                  {row.loaded ? '已纳入上下文' : row.reason}
                </span>
              }
              controls={<button type="button" className={styles.outline} disabled={!row.exists} onClick={() => void openContent(index)}>查看</button>}
            />
          ))}
        </Group>
      )}
      {diagnostics.length > 0 && (
        <div className={styles.hint}>
          {diagnostics.map((d, i) => <div key={i}>• {d}</div>)}
        </div>
      )}
      {viewError && <div className={styles.errorText} role="alert">{viewError}</div>}

      <Group title="长期记忆" muted>
        <div style={{ padding: '10px 13px 0' }}>
          <div className={styles.segment} role="tablist" aria-label="记忆作用域" style={{ maxWidth: 320 }}>
            <button type="button" role="tab" aria-selected={memoryScope === 'user'} aria-pressed={memoryScope === 'user'} onClick={() => setMemoryScope('user')}>用户记忆 · 所有项目共享</button>
            <button type="button" role="tab" aria-selected={memoryScope === 'project'} aria-pressed={memoryScope === 'project'} onClick={() => setMemoryScope('project')}>项目记忆 · 仅当前项目</button>
          </div>
        </div>
        <div style={{ padding: '4px 13px 10px' }}>
          <p className={styles.hint} style={{ margin: 0 }}>
            {memoryScope === 'user'
              ? '用户偏好仅由你手动添加，所有项目均可读取；自动提取不会写入用户级记忆。更改在下一轮生效。'
              : '交互式主 Agent 成功完成任务后可自动提取到当前项目；子 Agent、Fork 与单次 -p 不自动提取。与其他窗口并发编辑会按版本拒绝旧写入并保留草稿。'}
          </p>
          {memoryScope === 'project' && !ui.workspace ? (
            <p className={styles.hint}>请先打开项目工作区后再管理项目记忆。</p>
          ) : (
            <MemorySettings
              key={`${memoryScope}-${ui.workspace}`}
              scope={memoryScope}
              workspace={ui.workspace}
              sessionId={ui.sessionId}
              dirty={ui.dirty}
              setSaving={() => {}}
            />
          )}
        </div>
      </Group>

      {ui.workspace && (
        <Group title="跨会话历史检索" muted>
          <div style={{ padding: 12 }}><HistorySearchSettings workspace={ui.workspace} /></div>
        </Group>
      )}

      {viewing && (
        <Modal title={viewing.label} subtitle="只读查看（在编辑器中修改文件后，下一个用户任务自动生效）" wide onClose={() => setViewing(null)}
          actions={<button type="button" className={styles.primary} onClick={() => setViewing(null)}>关闭</button>}>
          <pre className={styles.codeBlock} style={{ maxHeight: '56dvh' }}>{viewing.content}</pre>
        </Modal>
      )}
    </>
  )
}
