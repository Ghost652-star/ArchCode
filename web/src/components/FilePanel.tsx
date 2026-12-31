import { ListTree, Files, FileDiff, GitBranch, RefreshCw, X } from 'lucide-react'
import type { Item } from '../types'
import DiffBlock, { extractDiff } from './DiffBlock'
import { lazy, Suspense, useCallback, useEffect, useState } from 'react'
import FileTree from './FileTree'
import FilePreview from './FilePreview'
import styles from './FilePanel.module.css'

const GitPanel = lazy(() => import('./GitPanel'))

interface Props {
  onOverview?: () => void
  gitRequest?: { workspace: string; changes?: boolean } | null
  /** 服务端绑定工作区(树根)。 */
  workDir: string
  items?: Item[]
  request?: { workspace: string; path: string; line?: number; end?: number } | null
  refreshVersion?: number
  onClose?: () => void
  showBrowsingHint?: boolean
}

/** 右栏外壳:tab 条(固定"文件" + 可关文件 tab)+ 内容区(设计 §12.4)。 */
export default function FilePanel({ onOverview, workDir, items = [], showBrowsingHint = false, request, gitRequest, refreshVersion = 0, onClose }: Props) {
  const storageKey = 'ac-file-tabs:' + workDir
  const [initial] = useState(() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(storageKey) ?? '{}')
      if (Array.isArray(saved.paths) && saved.paths.every((p: unknown) => typeof p === 'string')) {
        return { paths: saved.paths as string[], active: saved.paths.includes(saved.active) ? saved.active as string : null }
      }
    } catch {
      // Ignore stale or unavailable browser storage.
    }
    return { paths: [], active: null }
  })
  const [paths, setPaths] = useState(initial.paths)
  const [active, setActive] = useState<string | null>(initial.active)
  const [view, setView] = useState<'files' | 'changes' | 'git'>('files')
  useEffect(() => {
    if (gitRequest?.workspace === workDir) setView(gitRequest.changes ? 'changes' : 'git')
  }, [gitRequest, workDir])
  const [manualRefresh, setManualRefresh] = useState(0)
  const refreshSignal = manualRefresh + refreshVersion

  useEffect(() => {
    try {
      sessionStorage.setItem(storageKey, JSON.stringify({ paths, active }))
    } catch {
      // Continue using in-memory tabs in private browsing.
    }
  }, [storageKey, paths, active])

  const [focus, setFocus] = useState<{ line: number; end: number; seq: number } | null>(null)
  const openFile = useCallback((path: string, line?: number, end?: number) => {
    setPaths((prev) => prev.includes(path) ? prev : [...prev, path])
    setView('files')
    setActive(path)
    setFocus(typeof line === 'number' ? { line, end: typeof end === 'number' ? end : line, seq: Date.now() } : null)
  }, [])

  useEffect(() => {
    if (request?.workspace === workDir) openFile(request.path, request.line, request.end)
  }, [request, workDir, openFile])

  function closeTab(path: string) {
    setPaths((prev) => prev.filter((p) => p !== path))
    if (active === path) setActive(null)
  }

  const refresh = useCallback(() => setManualRefresh((n) => n + 1), [])

  return (
    <div className={styles.root}>
      <header className={styles.header}>
        <strong>{view === 'git' ? 'Git 审查' : view === 'changes' ? '会话差异' : '项目文件'}</strong>
        {view !== 'changes' && (
          <button className={styles.iconBtn} onClick={refresh} title="刷新"><RefreshCw size={15} /></button>
        )}
        {onClose && <button className={styles.iconBtn} onClick={onClose} aria-label="关闭文件面板"><X size={16} /></button>}
      </header>
      <nav className={styles.strip} aria-label="右侧面板">
        {onOverview && <button className={styles.chip} onClick={onOverview}><ListTree size={15}/>概览</button>}
        <button
          className={styles.chip}
          aria-pressed={view === 'files' && !active}
          onClick={() => { setView('files'); setActive(null) }}
          title={workDir}
        >
          <Files size={15} />文件
        </button>
        <button className={styles.chip} aria-pressed={view === 'git'} onClick={() => setView('git')}>
          <GitBranch size={15} />Git
        </button>
        <button className={styles.chip} aria-pressed={view === 'changes'} onClick={() => setView('changes')}>
          <FileDiff size={15} />会话差异
        </button>
      </nav>
      {!!paths.length && (
        <div className={styles.tabs}>
          {paths.map((path) => (
            <div key={path} className={styles.chip} data-active={view === 'files' && active === path || undefined}>
              <button className={styles.chipName} onClick={() => openFile(path)} title={path}>
                {path.split(/[\\/]/).pop()}
              </button>
              <button className={styles.chipClose} aria-label={'关闭 ' + path} onClick={() => closeTab(path)}><X size={13} /></button>
            </div>
          ))}
        </div>
      )}
      <div className={styles.body} hidden={view !== 'files'}>
        {active ? (
          <FilePreview key={active} workspace={workDir} path={active} refreshSignal={refreshSignal}
            focusLine={focus?.line} focusEnd={focus?.end} focusSeq={focus?.seq} />
        ) : (
          <FileTree
            workDir={workDir}
            showBrowsingHint={showBrowsingHint}
            onOpenFile={openFile}
            refreshSignal={refreshSignal}
          />
        )}
      </div>
      {view === 'git' && (
        <Suspense fallback={<div className={styles.empty}>正在加载 Git…</div>}>
          <GitPanel workspace={workDir} version={refreshSignal} onOpen={openFile} />
        </Suspense>
      )}
      {view === 'changes' && <SessionChanges items={items} />}
    </div>
  )
}

function SessionChanges({ items }: { items: Item[] }) {
  const edits = items.flatMap(item => {
    if (item.kind !== 'tool' || item.running || item.isError) return []
    if (item.toolName !== 'WriteFile' && item.toolName !== 'EditFile') return []
    const { diff } = extractDiff(item.output)
    if (!diff) return []
    const path = item.args.file_path ?? item.args.path
    return [{ id: item.toolId, path: typeof path === 'string' ? path : item.toolName, diff }]
  }).reverse()
  return (
    <div className={styles.changes}>
      {!edits.length ? (
        <div className={styles.empty}>
          <FileDiff size={24} />
          <strong>本次会话暂无文件差异</strong>
          写入或编辑工具返回的差异会显示在这里。
        </div>
      ) : (
        <>
          <div className={styles.caption}>本次会话 · {edits.length} 次修改 · 最新在前</div>
          {edits.map(edit => (
            <Change key={edit.id} path={edit.path} diff={edit.diff} />
          ))}
        </>
      )}
    </div>
  )
}

function Change({ path, diff }: { path: string; diff: string }) {
  const [open, setOpen] = useState(false)
  return (
    <details onToggle={e => setOpen(e.currentTarget.open)}>
      <summary title={path}>{path}</summary>
      {open && <DiffBlock diff={diff} />}
    </details>
  )
}
