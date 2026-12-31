import {
  ArrowDown, ArrowUp, ChevronRight, Ellipsis, Folder, FolderOpen, FolderPlus,
  Bell, PanelLeftClose, PanelLeftOpen, Pencil, Pin, PinOff, Search, Settings, SquarePen, Trash2,
} from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type { SessionInfo } from '../types'
import styles from './Sidebar.module.css'
import ActivityCenter from './ActivityCenter'

interface Props {
  /** 全部工作区的会话清单(各组同时展示,键 = 工作区路径)。 */
  sessionsByWs: Record<string, SessionInfo[]>
  /** 正在运行的会话 id(3s 轮询 /api/state,驱动会话行的转圈)。 */
  runningIds: string[]
  occupiedIds?: string[]
  statusById: Record<string, { waiting: boolean; unread: boolean; failed: boolean; queued: number }>
  onError: (message: string) => void
  openWorkspace: string
  openSessionId: string | null
  workspaces: string[]
  activeWorkspace: string
  collapsed: boolean
  onToggleCollapse: () => void
  onNewSession: () => void
  onSearchCommands: () => void
  /** 打开会话:跨项目时先切换工作区再恢复(App 内编排)。 */
  onOpenSession: (ws: string, id: string) => void | Promise<void>
  onOpenSettings: () => void
  onAddWorkspace: (path: string) => void
  onSwitchWorkspace: (path: string) => void
  /** 会话变更后的刷新:参数为被删除的会话 id(删除之外的操作传 null)。 */
  onSessionsChanged: (deletedId: string | null) => void
}

function baseName(p: string): string {
  const parts = p.split(/[\\/]/).filter(Boolean)
  return parts[parts.length - 1] ?? p
}

/** last_active_ms → 相对时间:分钟 / 小时 / 天,超 30 天回退日期。 */
function relTime(ms?: number): string {
  if (!ms) return ''
  const diff = Date.now() - ms
  const minute = 60_000
  const hour = 3_600_000
  const day = 86_400_000
  if (diff < minute) return '刚刚'
  if (diff < hour) return `${Math.max(1, Math.floor(diff / minute))}分钟`
  if (diff < day) return `${Math.floor(diff / hour)}小时`
  if (diff < 30 * day) return `${Math.floor(diff / day)}天`
  return new Date(ms).toLocaleDateString()
}

function useSavedList(key: string) {
  const [list, setList] = useState<string[]>(() => {
    try {
      const value = JSON.parse(localStorage.getItem(key) ?? '[]')
      if (Array.isArray(value)) return value.filter((v) => typeof v === 'string')
    } catch { /* 浏览器可能禁止存储 */ }
    return []
  })
  useEffect(() => {
    try { localStorage.setItem(key, JSON.stringify(list)) } catch { /* 保留内存状态 */ }
  }, [key, list])
  return [list, setList] as const
}

function Actions({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <details
      className={styles.actions}
      onToggle={e => {
        if (e.currentTarget.open) e.currentTarget.lastElementChild?.scrollIntoView?.({ block: 'nearest' })
      }}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false
      }}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.currentTarget.open = false
          e.currentTarget.querySelector('summary')?.focus()
          e.stopPropagation()
        }
      }}
    >
      <summary title={label} aria-label={label}><Ellipsis size={16} /></summary>
      <div className={styles.menu} onClick={(e) => {
        const details = e.currentTarget.closest('details')
        if (details) {
          details.open = false
          details.querySelector('summary')?.focus()
        }
      }}>
        {children}
      </div>
    </details>
  )
}

/** 侧栏:工作区分组树,每组同时展示各自会话,可折叠;点击跨项目会话自动切换(§10.5/§10.9-4)。 */
export default function Sidebar({
  sessionsByWs,
  runningIds,
  occupiedIds = [],
  statusById,
  onError,
  openWorkspace,
  openSessionId,
  workspaces,
  activeWorkspace,
  collapsed,
  onToggleCollapse,
  onNewSession,
  onSearchCommands,
  onOpenSession,
  onOpenSettings,
  onAddWorkspace,
  onSwitchWorkspace,
  onSessionsChanged,
}: Props) {
  // M7 AC-37: 全局活动中心
  const [activityOpen, setActivityOpen] = useState(false)
  const [activityUnread, setActivityUnread] = useState(0)
  useEffect(() => {
    if (!activityOpen) {
      const timer = window.setInterval(() => {
        void api.activitiesUnread().then(n => setActivityUnread(n)).catch(() => {})
      }, 15000)
      void api.activitiesUnread().then(n => setActivityUnread(n)).catch(() => {})
      return () => window.clearInterval(timer)
    }
    setActivityUnread(0)
    return undefined
  }, [activityOpen])
  const [query, setQuery] = useState('')
  const [searchOpen, setSearchOpen] = useState(false)
  const [adding, setAdding] = useState(false)
  const [newPath, setNewPath] = useState('')
  const [picking, setPicking] = useState(false)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [contentResults, setContentResults] = useState<
    Array<{ id: string; title: string; excerpt: string; workspace: string }>
  >([])
  const [folded, setFolded] = useSavedList('ac-ws-folded')
  const [pinned, setPinned] = useSavedList('ac-session-pins')
  const [order, setOrder] = useSavedList('ac-project-order')
  const projects = [...new Set([...order.filter(ws => workspaces.includes(ws)), ...workspaces])]
  const move = (index: number, delta: number) => {
    const next = [...projects]
    next.splice(index + delta, 0, ...next.splice(index, 1))
    setOrder(next)
  }
  const toggleFold = (ws: string) => {
    setFolded(prev => prev.includes(ws) ? prev.filter(p => p !== ws) : [...prev, ws])
  }
  const pinnedSet = new Set(pinned)

  const runningSet = new Set(runningIds)
  const occupiedSet = new Set(occupiedIds)

  const groupSessions = useCallback(
    (ws: string) =>
      (sessionsByWs[ws] ?? []).filter(
        (s) =>
          !query ||
          s.id.toLowerCase().includes(query.toLowerCase()) ||
          (s.title ?? '').toLowerCase().includes(query.toLowerCase()),
      ),
    [sessionsByWs, query],
  )

  // 内容搜索(≥2 字符触发,防抖 300ms):服务端扫会话 JSONL,返回首次命中摘要
  useEffect(() => {
    const q = query.trim()
    setContentResults([])
    if (!activeWorkspace || q.length < 2) return
    let cancelled = false
    const timer = setTimeout(() => {
      api
        .sessionsSearch(activeWorkspace, q)
        .then(({ results }) => {
          if (!cancelled) setContentResults(results.map((r) => ({ ...r, workspace: activeWorkspace })))
        })
        .catch((e) => {
          if (!cancelled) onError(`搜索失败：${e.message}`)
        })
    }, 300)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [query, activeWorkspace, onError])

  const commitRename = useCallback(
    async (ws: string, id: string) => {
      const value = renameValue.trim()
      setRenamingId(null)
      if (!value) return
      try {
        await api.renameSession(id, ws, value)
        onSessionsChanged(null)
      } catch (e) {
        onError(`重命名失败：${e instanceof Error ? e.message : String(e)}`)
      }
    },
    [renameValue, onError, onSessionsChanged],
  )

  const removeSession = useCallback(
    async (ws: string, s: SessionInfo) => {
      if (!window.confirm(`删除会话 "${s.title || s.id.slice(0, 18)}"?`)) return
      try {
        await api.deleteSession(s.id, ws)
        setPinned(prev => prev.filter(id => id !== s.id))
        onSessionsChanged(s.id)
      } catch (e) {
        onError(`删除失败：${e instanceof Error ? e.message : String(e)}`)
      }
    },
    [onError, onSessionsChanged, setPinned],
  )

  // 折叠 = 56px 图标栏:展开入口常驻,不消失
  if (collapsed) {
    return (
      <div className={styles.collapsed}>
        <button className={styles.iconBtn} onClick={onToggleCollapse} title="展开侧栏">
          <PanelLeftOpen size={18} />
        </button>
        <button className={styles.iconBtn} onClick={onNewSession} title="新对话">
          <SquarePen size={18} />
        </button>
        <button className={styles.iconBtn} onClick={onSearchCommands} title="搜索命令、会话和文件">
          <Search size={18} />
        </button>
        <button className={styles.iconBtn} onClick={() => setActivityOpen(true)}
          title="活动中心：后台任务完成、失败与待处理事项" aria-label="活动中心">
          <Bell size={18} />
          {activityUnread > 0 && <span className={styles.activityBadge} aria-label={`${activityUnread} 条未读`}>{activityUnread > 99 ? '99+' : activityUnread}</span>}
        </button>
        <span className={styles.railSpring} />
        <button className={styles.iconBtn} onClick={onOpenSettings} title="设置">
          <Settings size={18} />
        </button>
      </div>
    )
  }

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <span className={styles.brand}>
          <img src="/archcode.png" width="23" height="23" alt="" />
          ArchCode
        </span>
        <button className={styles.iconBtn} onClick={onToggleCollapse} title="折叠侧栏">
          <PanelLeftClose size={17} />
        </button>
      </div>
      <div className={styles.shortcuts}>
        <button className={styles.newBtn} onClick={onNewSession}>
          <SquarePen size={16} /> 新建对话
        </button>
        <button
          className={styles.searchBtn}
          title="搜索会话"
          aria-expanded={searchOpen}
          data-on={searchOpen || undefined}
          onClick={() => { setSearchOpen(!searchOpen); setQuery('') }}
        >
          <Search size={16} /> 搜索会话
          <button className={styles.actionBtn} onClick={() => setActivityOpen(true)}>
            <Bell size={16} /> 活动中心{activityUnread > 0 ? `（${activityUnread}）` : ''}
          </button>
        </button>
      </div>

      {searchOpen && (
        <input
          className={styles.search}
          aria-label="搜索会话"
          placeholder="搜索会话(标题 / ID / 内容)"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              setSearchOpen(false)
              setQuery('')
              setContentResults([])
            }
          }}
          autoFocus
        />
      )}

      <div className={styles.wsHeader}>
        <span className={styles.groupLabel}>工作区</span>
        <button className={styles.iconBtn} title="添加工作区" aria-expanded={adding} onClick={() => setAdding(!adding)}>
          <FolderPlus size={16} />
        </button>
      </div>
      {adding && (
        <div className={styles.addWs}>
          <button
            type="button"
            className={styles.pickBtn}
            disabled={picking}
            onClick={async () => {
              setPicking(true)
              try {
                const r = await api.pickDirectory()
                if (r.path) {
                  onAddWorkspace(r.path)
                  setAdding(false)
                }
              } catch (e) {
                onError(e instanceof Error ? e.message : String(e))
              } finally {
                setPicking(false)
              }
            }}
          >
            {picking ? '请在弹出的窗口中选择…' : '选择文件夹…'}
          </button>
          <div className={styles.addWsRow}>
            <input
              className={styles.addWsInput}
              placeholder="或手动输入路径,如 F:\Projects\demo"
              value={newPath}
              onChange={(e) => setNewPath(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && newPath.trim()) {
                  onAddWorkspace(newPath.trim())
                  setNewPath('')
                  setAdding(false)
                }
              }}
            />
            <button
              className={styles.addWsBtn}
              disabled={!newPath.trim()}
              onClick={() => {
                if (newPath.trim()) {
                  onAddWorkspace(newPath.trim())
                  setNewPath('')
                  setAdding(false)
                }
              }}
            >
              添加
            </button>
          </div>
        </div>
      )}

      <div className={styles.workspaceList}>
        {projects.map((ws, index) => {
          const active = ws === activeWorkspace
          const isLive = ws === openWorkspace
          const group = groupSessions(ws).sort((a, b) => Number(pinnedSet.has(b.id)) - Number(pinnedSet.has(a.id)))
          const foldedGroup = !query && folded.includes(ws)
          return (
            <div key={ws}>
              <div
                className={`${styles.wsRow} ${active ? styles.wsActive : ''}`}
                title={ws}
              >
                <button
                  type="button"
                  className={styles.wsFold}
                  aria-label={foldedGroup ? '展开会话列表' : '折叠会话列表'}
                  aria-expanded={!foldedGroup}
                  disabled={!!query}
                  onClick={() => toggleFold(ws)}
                >
                  <ChevronRight size={13} data-open={!foldedGroup || undefined} />
                </button>
                <button type="button" className={styles.wsNameBtn} onClick={() => onSwitchWorkspace(ws)} aria-pressed={active}>
                  {active ? <FolderOpen size={16} /> : <Folder size={16} />}
                  <span className={styles.wsName}>{baseName(ws)}</span>
                  {isLive && <span className={styles.wsLive} title="当前会话所在工作区" />}
                </button>
                {projects.length > 1 && (
                  <Actions label={baseName(ws) + ' 工作区排序'}>
                    <button disabled={!index} onClick={() => move(index, -1)}><ArrowUp size={14} />上移</button>
                    <button disabled={index === projects.length - 1} onClick={() => move(index, 1)}><ArrowDown size={14} />下移</button>
                  </Actions>
                )}
              </div>
              {!foldedGroup && (
                <div className={styles.sessionList}>
                  {group.length === 0 && (
                    <div className={styles.empty}>{query ? '无匹配会话' : '暂无会话'}</div>
                  )}
                  {group.map((s) => {
                    const renaming = renamingId === s.id
                    const pinnedSession = pinnedSet.has(s.id)
                    const status = statusById[s.id]
                    const running = runningSet.has(s.id)
                    const state = status?.waiting ? 'waiting' : status?.failed ? 'failed' : status?.unread ? 'unread' : undefined
                    const label = state && { waiting: '待确认', failed: '失败', unread: '未读' }[state]
                    return (
                      <div
                        key={s.id}
                        className={styles.sessionRow}
                        data-current={openSessionId === s.id || undefined}
                      >
                        {renaming ? (
                          <input
                            className={styles.renameInput}
                            value={renameValue}
                            onChange={(e) => setRenameValue(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter' && !e.nativeEvent.isComposing) e.currentTarget.blur()
                              if (e.key === 'Escape') setRenamingId(null)
                            }}
                            onBlur={() => commitRename(ws, s.id)}
                            autoFocus
                          />
                        ) : (
                          <>
                            <button
                              className={styles.sessionMain}
                              onClick={() => onOpenSession(ws, s.id)}
                              title={s.title || s.id}
                              aria-current={openSessionId === s.id ? 'page' : undefined}
                            >
                              {(running || state) && <span
                                className={styles.sessionDot}
                                data-running={running && !state || undefined}
                                data-state={state}
                                aria-hidden
                              />}
                              {pinnedSession && <Pin size={12} />}
                              <span className={styles.sessionTitle}>
                                {s.title || s.id.slice(0, 18)}
                              </span>
                            </button>
                            <Actions label={(s.title || s.id) + ' 会话操作'}>
                              <button onClick={() => setPinned(prev => pinnedSession ? prev.filter(id => id !== s.id) : [...prev, s.id])}>
                                {pinnedSession ? <PinOff size={14} /> : <Pin size={14} />}
                                {pinnedSession ? '取消置顶' : '置顶会话'}
                              </button>
                              <button onClick={() => { setRenamingId(s.id); setRenameValue(s.title ?? '') }}>
                                <Pencil size={14} />重命名会话
                              </button>
                              <button title={running ? '运行中，无法删除' : occupiedSet.has(s.id) ? '仍有后台任务占用，无法删除' : '删除会话'}
                                disabled={running || occupiedSet.has(s.id)} onClick={() => removeSession(ws, s)}>
                                <Trash2 size={14} />删除会话
                              </button>
                            </Actions>
                            <span className={styles.sessionTime} data-state={state}>
                              {label || (running ? '运行中' : occupiedSet.has(s.id) ? '后台任务中' : status?.queued ? `排队 ${status.queued}` : relTime(s.last_active_ms))}
                            </span>
                          </>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          )
        })}
        {workspaces.length === 0 && !searchOpen && !adding && (
          <div className={styles.wsEmpty}>
            <div className={styles.wsEmptyIcon} aria-hidden>
              <svg width={18} height={18} viewBox="0 0 16 16" fill="none">
                <path
                  d="M2 4.5A1.5 1.5 0 0 1 3.5 3h3l1.5 2h4.5A1.5 1.5 0 0 1 14 6.5v5A1.5 1.5 0 0 1 12.5 13h-9A1.5 1.5 0 0 1 2 11.5v-7z"
                  stroke="currentColor"
                  strokeWidth="1.2"
                  strokeLinejoin="round"
                />
              </svg>
            </div>
            <div className={styles.wsEmptyTitle}>还没有工作区</div>
            <div className={styles.wsEmptyDesc}>添加一个项目文件夹后就能开始对话</div>
            <button className={styles.wsEmptyBtn} onClick={() => setAdding(true)}>
              + 添加工作区
            </button>
          </div>
        )}
        {contentResults.length > 0 && (
          <div className={styles.contentResults}>
            <div className={styles.groupLabel}>内容匹配(当前工作区)</div>
            {contentResults.map((r) => (
              <button
                key={r.id}
                className={styles.contentRow}
                onClick={() => onOpenSession(r.workspace, r.id)}
                title={r.excerpt}
              >
                <span className={styles.sessionTitle}>
                  {r.title || r.id.slice(0, 18)}
                </span>
                <span className={styles.contentExcerpt}>{r.excerpt}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      <div className={styles.foot}>
        <button className={styles.settingsBtn} onClick={onOpenSettings}>
          <Settings size={18} /> 设置
        </button>
      </div>
      {activityOpen && <ActivityCenter
        workspaces={workspaces}
        onClose={() => setActivityOpen(false)}
        onOpenSession={(ws, id) => { setActivityOpen(false); void onOpenSession(ws, id) }}
      />}
    </div>
  )
}
