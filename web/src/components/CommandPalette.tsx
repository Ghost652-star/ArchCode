import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowUpDown, CornerDownLeft, FileText, GitBranch, MessageSquare, PanelLeft, Search, Settings, SquarePen, X } from 'lucide-react'
import { api } from '../api'
import type { SessionInfo } from '../types'
import styles from './CommandPalette.module.css'

interface Props {
  initialQuery: string
  workspace: string
  workspaces: string[]
  sessions: Record<string, SessionInfo[]>
  onSession: (workspace: string, id: string) => void
  onFile: (path: string) => void
  onOverview: (page: string) => void
  onGit: () => void
  onNew: () => void
  onSidebar: () => void
  onSettings: (id: string) => void
  onClose: () => void
}

type Result = {
  group: string
  icon: typeof Search
  label: string
  hint: string
  keepOpen?: boolean
  run: () => void
}

const pages = [
  ['models', '模型'], ['mcp', 'MCP 服务器'], ['skills', 'Skills'], ['agents', '子 Agent'],
  ['hooks', 'Hooks'], ['permissions', '权限'], ['appearance', '外观'],
]
const basename = (path: string) => path.split(/[\\/]/).pop() || path
type Match = { workspace: string; id: string; title: string; excerpt?: string }

function useSearch(workspaces: string[], workspace: string, text: string, filesOnly: boolean) {
  const [files, setFiles] = useState<string[]>([])
  const [hits, setHits] = useState<Match[]>([])
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  useLayoutEffect(() => {
    setFiles([])
    setHits([])
    setFailed(false)
    setLoading(Boolean(text))
    if (!text) return
    const controller = new AbortController()
    const { signal } = controller
    const timer = setTimeout(async () => {
      const queue = filesOnly || text.length < 2 ? [] : [...workspaces]
      const fail = () => { if (!signal.aborted) setFailed(true) }
      async function searchSessions() {
        while (queue.length && !signal.aborted) {
          const ws = queue.shift()!
          try {
            const { results } = await api.sessionsSearch(ws, text, signal)
            if (!signal.aborted) setHits(prev => [...prev, ...results.map(r => ({ ...r, workspace: ws }))])
          } catch { fail() }
        }
      }
      const fileSearch = workspace && api.filesSearch(workspace, text, signal)
        .then(r => { if (!signal.aborted) setFiles(r.results) }).catch(fail)
      await Promise.all([fileSearch, searchSessions(), searchSessions(), searchSessions()])
      if (!signal.aborted) setLoading(false)
    }, 200)
    return () => { clearTimeout(timer); controller.abort() }
  }, [workspaces, workspace, text, filesOnly])
  return { files, hits, failed, loading }
}

export default function CommandPalette(props: Props) {
  const { initialQuery, workspace, workspaces, sessions, onClose, onSettings } = props
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState(initialQuery)
  const [selected, setSelected] = useState(0)
  const filesOnly = query.startsWith('@')
  const commandsOnly = query.startsWith('>')
  const text = query.replace(/^[@>]/, '').trim().toLowerCase()
  const { files, hits, failed, loading } = useSearch(workspaces, workspace, commandsOnly ? '' : text, filesOnly)
  const rows: Result[] = []
  const mod = navigator.platform.includes('Mac') ? '⌘' : 'Ctrl'
  if (!filesOnly) {
    const add = (label: string, icon: typeof Search, hint: string, run: () => void, keepOpen = false) => {
      if (label.toLowerCase().includes(text)) rows.push({ group: '命令', icon, label, hint, run, keepOpen })
    }
    if (workspace) {
      add('新建对话', SquarePen, mod + ' ⇧ L', props.onNew)
      add('查看 Git 变更', GitBranch, basename(workspace), props.onGit)
      add('打开会话概览', PanelLeft, '', () => props.onOverview('summary'))
      add('查看子智能体', MessageSquare, '', () => props.onOverview('agents'))
      add('查看上下文', FileText, '', () => props.onOverview('context'))
      add('搜索项目文件', FileText, mod + ' ⇧ O', () => {
        setQuery('@')
        setSelected(0)
        input.current?.focus()
      }, true)
    }
    add('切换侧栏', PanelLeft, mod + ' B', props.onSidebar)
    add('打开设置', Settings, mod + ' ,', () => onSettings('models'))
    if (text || commandsOnly) for (const [key, name] of pages) {
      add('设置 · ' + name, Settings, '', () => onSettings(key))
    }
  }
  if (!commandsOnly && !filesOnly) {
    const seen = new Set<string>()
    const ordered = [workspace, ...workspaces.filter(ws => ws !== workspace)]
    for (const ws of ordered) {
      const local = (sessions[ws] ?? []).filter(s => (s.title || '').toLowerCase().includes(text))
      const matches = [...hits.filter(h => h.workspace === ws), ...local]
      for (const item of text ? matches : matches.slice(0, 2)) {
        const key = JSON.stringify([ws, item.id])
        if (seen.has(key)) continue
        seen.add(key)
        rows.push({ group: '会话', label: item.title || ('excerpt' in item && String(item.excerpt)) || '未命名会话',
          icon: MessageSquare, hint: basename(ws), run: () => props.onSession(ws, item.id) })
      }
    }
  }
  for (const path of files) rows.push({ group: '文件', icon: FileText, label: basename(path),
    hint: path, run: () => props.onFile(path) })

  const index = Math.min(selected, rows.length - 1)
  useLayoutEffect(() => {
    const el = dialog.current!
    el.showModal()
    input.current?.focus()
    return () => el.close()
  }, [])
  useEffect(() => {
    dialog.current?.querySelector('[aria-selected=true]')?.scrollIntoView({ block: 'nearest' })
  }, [index, query])
  function choose(row: Result) {
    if (!row.keepOpen) onClose()
    row.run()
  }
  return <dialog ref={dialog} className={styles.modal} aria-label="命令面板"
    onCancel={onClose} onClick={e => { if (e.target === e.currentTarget) onClose() }}>
    <div className={styles.search}>
      <Search size={20} />
      <input ref={input} value={query} role="combobox" aria-label="搜索命令、会话或文件"
        aria-expanded="true" aria-controls="palette-results" autoComplete="off"
        aria-activedescendant={index >= 0 ? 'result-' + index : undefined}
        placeholder="搜索命令、会话或文件…" onChange={e => { setQuery(e.target.value); setSelected(0) }}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing || e.keyCode === 229) return
          if (e.key === 'Escape') { e.preventDefault(); onClose() }
          if (!rows.length) return
          if (e.key === 'Enter') { e.preventDefault(); choose(rows[index]) }
          if (['ArrowUp','ArrowDown'].includes(e.key)) {
            e.preventDefault()
            setSelected((index + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length)
          }
        }} />
      <button aria-label="关闭命令面板" onClick={onClose}><X size={17}/></button>
    </div>
    <div className={styles.list} id="palette-results" role="listbox" aria-label="搜索结果">
      {rows.map(({ group, label, hint, icon: Icon }, i) =>
        <div key={i}>
          {rows[i - 1]?.group !== group && <div className={styles.group}>{group}</div>}
          <button tabIndex={-1} role="option" id={'result-' + i} aria-selected={index === i}
            title={[label, hint].join(' ')} onClick={() => choose(rows[i])}>
            <Icon size={16}/><span>{label}</span><small>{hint}</small>
          </button>
        </div>)}
      {(!rows.length || loading || failed) && <div className={styles.group} role="status">
        {loading ? '搜索中…' : failed ? '部分结果加载失败' : filesOnly && !text ? '输入文件名搜索当前项目' : '没有匹配结果'}
      </div>}
    </div>
    <footer><span>&gt; 命令　@ 文件</span><ArrowUpDown size={13}/>选择<CornerDownLeft size={13}/>打开</footer>
  </dialog>
}
