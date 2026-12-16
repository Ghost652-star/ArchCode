import {desktop,DesktopBar} from './Desktop'
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api } from './api'
import { useSessions } from './hooks/useSessions'
import { useResizablePanels } from './hooks/useResizablePanels'
import Sidebar from './components/Sidebar'
import Composer from './components/Composer'

import { ListTree, Search, Folder, FolderOpen, PanelLeft, PanelRight, ScanSearch, ListChecks, Files, ChevronRight } from 'lucide-react'
import FilePanel from './components/FilePanel'
import { useActivity } from './hooks/useActivity'
import TodoPanel from './components/TodoPanel'
import { ChatItems } from './components/ChatItems'
import styles from './App.module.css'

const PermissionDialog = lazy(() => import('./components/PermissionDialog'))
const SessionOverview = lazy(() => import('./components/SessionOverview'))
const CommandPalette = lazy(() => import('./components/CommandPalette'))
const SettingsPanel = lazy(() => import('./components/SettingsPanel'))

const suggestions = [
  { icon: Files, name: '了解项目', prompt: '请梳理当前项目的目录结构、入口文件和核心模块，推荐一条代码阅读路线。' },
  { icon: ScanSearch, name: '审查改动', prompt: '请审查当前工作区的未提交改动，按影响排序，指出可能的回归和缺少的测试。' },
  { icon: ListChecks, name: '制定计划', prompt: '先分析相关代码，列出实施步骤和验证方法，暂时不要修改文件。我的目标是：' },
]

export default function App() {
  const [palette, setPalette] = useState<string | null>(null)
  const [section, setSection] = useState('models')
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [reloadVersion, setReloadVersion] = useState(0)
  const [toast, setToast] = useState('')
  const notify = useCallback((message: string) => setToast(message), [])
  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast(''), 4500)
    return () => clearTimeout(timer)
  }, [toast])
  const chat = useSessions(notify)
  const { session, workspaces, sessionsByWs, runningIds, statusById, addWorkspace } = chat
  const activeWorkspace = session?.workspace ?? ''
  const openWs = activeWorkspace
  const openId = session?.id ?? null
  const running = Boolean(session?.runId)
  const items = session?.items ?? []
  const { current: modelName, providers } = chat.model
  const permission = session?.permissions.values().next().value
  const {
    overview, overviewVisible, docked, overlay, openOverview, pinOverview, closeOverview,
    sidebarCollapsed, sidebarW, filesW, showFiles, dragging, animating, toggleSidebarCollapsed,
    toggleFiles, onSidebarStart, onSidebarDrag, onFilesStart, onFilesDrag, onDragEnd,
    gridTemplateColumns, sidebarDrawer, filesDrawer, mobile, closeDrawers, openFile, fileRequest, openGit, gitRequest,
  } = useResizablePanels(openWs)
  const activity = useActivity(openId ?? '', overviewVisible, session?.activityVersion ?? 0)
  const overviewPanel = useRef<HTMLElement>(null)
  const overviewTrigger = useRef<HTMLButtonElement>(null)
  const focusBeforeOverview = useRef<HTMLElement | null>(null)
  const closing = useRef<Animation | null>(null)
  const [returnToOverview, setReturnToOverview] = useState(false)
  const [overviewKey, setOverviewKey] = useState(0)
  function showOverview(page = 'summary') {
    closing.current?.cancel()
    if (!overviewVisible) focusBeforeOverview.current = document.activeElement as HTMLElement
    setReturnToOverview(false)
    setOverviewKey(k => k + 1)
    openOverview(page)
  }
  function dismissOverview() {
    const back = focusBeforeOverview.current
    const el = overviewPanel.current
    const finish = () => {
      if (!el || el.isConnected) {
        closeOverview()
        const target = back?.isConnected && back !== document.body ? back : overviewTrigger.current
        target?.focus({ preventScroll: true })
      }
    }
    if (!docked && el && document.documentElement.dataset.motion !== 'reduced' &&
        !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      closing.current?.cancel()
      closing.current = el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 120 })
      closing.current.onfinish = finish
    } else finish()
  }
  useEffect(() => {
    if (!overviewVisible) return
    const panel = overviewPanel.current
    if (!docked && !document.querySelector('dialog[open]')) panel?.focus({ preventScroll: true })
    function outside(event: PointerEvent) {
      if (docked || document.querySelector('dialog[open]')) return
      const target = event.target as Node
      if (!panel?.contains(target) && !overviewTrigger.current?.contains(target)) closeOverview()
    }
    function escape(event: KeyboardEvent) {
      if (event.defaultPrevented || event.key !== 'Escape' || document.querySelector('dialog[open]')) return
      if (!docked || panel?.contains(event.target as Node)) dismissOverview()
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('keydown', escape)
    return () => {
      closing.current?.cancel()
      document.removeEventListener('pointerdown', outside)
      document.removeEventListener('keydown', escape)
    }
  }, [overviewVisible, docked])
  const scrollRef = useRef<HTMLDivElement>(null)
  const [detached, setDetached] = useState(false)
  useLayoutEffect(() => {
    const el = scrollRef.current
    if (!el || !session) return
    el.scrollTop = session.scrollTop ?? el.scrollHeight
    setDetached(session.scrollTop !== null)
  }, [session])
  useLayoutEffect(() => {
    const el = scrollRef.current
    if (el && session?.scrollTop === null) el.scrollTop = el.scrollHeight
  })
  function onScroll() {
    const el = scrollRef.current
    if (!el || !session) return
    const away = el.scrollHeight - el.scrollTop - el.clientHeight > 80
    session.scrollTop = away ? el.scrollTop : null
    setDetached(away)
  }
  function jumpToBottom() {
    if (session) session.scrollTop = null
    setDetached(false)
  }
  function newSession() {
    closeDrawers()
    if (openWs) void chat.open(openWs, undefined, true)
  }
  function openWorkspaceSession(ws: string, id?: string) {
    closeDrawers()
    return chat.open(ws, id)
  }
  function openSettingsPage(id: string) {
    setSection(id)
    closeDrawers()
    setSettingsOpen(true)
  }
  const [setup, setSetup] = useState(false)
  useEffect(() => {
    if ('__TAURI_INTERNALS__' in window && !localStorage.getItem('ac-welcome'))
      fetch('/api/model').then(r => r.json()).then(m => setSetup(m.configured === false)).catch(()=>{})
  }, [])
  function dismissSetup() { localStorage.setItem('ac-welcome','1'); setSetup(false) }
  function openSettings() { openSettingsPage('models') }
  function showPalette(prefix = '') {
    closeDrawers()
    setPalette(prefix)
  }
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (e.isComposing || e.keyCode === 229 || e.defaultPrevented || e.altKey ||
          !(e.ctrlKey || e.metaKey) || permission || settingsOpen || palette !== null ||
          document.querySelector('dialog[open]')) return
      const key = (e.shiftKey ? 'shift+' : '') + e.key.toLowerCase()
      const actions: Record<string, () => void> = {
        k: () => showPalette(), 'shift+o': () => showPalette('@'),
        'shift+l': newSession, b: toggleSidebarCollapsed, ',': openSettings,
      }
      const action = actions[key]
      if (!action || (key === 'shift+l' && !openWs)) return
      e.preventDefault()
      if (!e.repeat) action()
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  })
  useEffect(() => {
    if (permission) setPalette(null)
  }, [permission])
  function reload() {
    setReloadVersion(n => n + 1)
    void chat.refreshModel()
    if (session) void chat.metadata(session)
  }
  const isEmpty = items.length === 0
  const stack = useRef<HTMLDivElement>(null)
  const firstSend = useRef<number | null>(null)
  useLayoutEffect(() => {
    const editor = stack.current?.querySelector('textarea')
    if (!isEmpty && firstSend.current !== null && stack.current && editor &&
        document.documentElement.dataset.motion !== 'reduced' &&
        !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      const offset = firstSend.current - editor.getBoundingClientRect().top
      stack.current.animate([{ transform: 'translateY(' + offset + 'px)' }, { transform: 'none' }],
        { duration: 280, easing: 'cubic-bezier(.22,.72,.2,1)' })
    }
    firstSend.current = null
  }, [isEmpty, session])
  const title = sessionsByWs[openWs]?.find(entry => entry.id === openId)?.title
  const activeBaseName = activeWorkspace
    ? activeWorkspace.split(/[\\/]/).filter(Boolean).pop() ?? ''
    : ''

  return (<>
    {desktop&&<DesktopBar busy={!!runningIds.length} permission={!!permission} failed={!!statusById[openId||'']?.failed} action={id=>{
      if(id==='new')newSession()
      if(id==='settings')openSettings()
      if(id==='updates')openSettingsPage('updates')
      if(id==='pick')api.pickDirectory().then(r=>r.path&&addWorkspace(r.path)).catch(e=>notify(String(e)))
    }}/>}
    <div
      className={styles.frame}
      style={{ gridTemplateColumns,height:desktop?"calc(100% - 34px)":undefined }}
      data-dragging={dragging || undefined}
      data-animating={animating || undefined}
    >
      {toast && !permission && <button className={styles.toast} role="alert" onClick={() => setToast('')}>{toast}</button>}
      {(sidebarDrawer || filesDrawer) && <button className={styles.backdrop} aria-label="关闭面板" onClick={closeDrawers} />}
      <div className={styles.sidebarCol} data-drawer={sidebarDrawer || undefined}>
        <Sidebar
          sessionsByWs={sessionsByWs}
          runningIds={runningIds}
          statusById={statusById}
          onError={notify}
          openWorkspace={openWs}
          openSessionId={openId}
          workspaces={workspaces}
          activeWorkspace={activeWorkspace}
          collapsed={sidebarCollapsed}
          onToggleCollapse={toggleSidebarCollapsed}
          onNewSession={newSession}
          onOpenSession={openWorkspaceSession}
          onOpenSettings={openSettings}
          onAddWorkspace={path => { closeDrawers(); void addWorkspace(path) }}
          onSwitchWorkspace={openWorkspaceSession}
          onSessionsChanged={chat.changed}
        />
      </div>
      <div className={styles.mainColumn} data-empty={isEmpty || undefined}>
        <div className={styles.mainHeader}>
          {mobile && <button className={styles.iconBtn} aria-label="工作区" onClick={toggleSidebarCollapsed}><PanelLeft size={18} /></button>}
          <Folder size={16} aria-hidden />
          <span className={styles.mainTitle} title={openWs}>{activeBaseName || 'ArchCode'}</span>
          <ChevronRight size={14} aria-hidden />
          <span className={styles.crumb}>{isEmpty ? '新对话' : title || '当前对话'}</span>
          <span className={styles.headerSpring} />
          {running && <span className={styles.busy} role="status">{permission ? '等待确认' : '执行中'}</span>}
          {(chat.offline || session?.reconnecting) && <span role="status" className={styles.connection}>
            {chat.offline ? '服务离线，正在重试' : '正在重连'}
          </span>}
          <button className={styles.paletteBtn} onClick={() => showPalette()} aria-label="命令面板" title="搜索命令、会话和文件">
            <Search size={15} /><span>搜索</span><kbd>{navigator.platform.includes('Mac') ? '⌘ K' : 'Ctrl K'}</kbd>
          </button>
          <button ref={overviewTrigger} className={styles.iconBtn} data-on={overviewVisible || undefined}
            disabled={!openWs} aria-expanded={overviewVisible} aria-label="会话概览" title="会话概览"
            onClick={() => overviewVisible ? dismissOverview() : showOverview()}>
            <ListTree size={18}/>
            {activity.running > 0 && <span className={styles.agentCount}>{activity.running}</span>}
          </button>
          <button
            className={styles.iconBtn}
            onClick={toggleFiles}
            disabled={!openWs}
            data-on={showFiles || undefined}
            title={!openWs ? '先添加工作区' : showFiles ? '收起文件面板' : '打开文件面板'}
          >
            <PanelRight size={18} />
          </button>
        </div>
        <div className={styles.scroll} ref={scrollRef} onScroll={onScroll} id="chat-scroll">
          {session && !isEmpty && (
            <div className="contentColumn">
              <ChatItems running={running} key={session.key} items={items} runStart={session.runStart} workspace={openWs} onOpenFile={openFile} />
            </div>
          )}
        </div>
        {detached && (
          <button className={styles.jumpBottom} onClick={jumpToBottom}>
            ↓ 回到底部
          </button>
        )}
        <div className={styles.composerSeat}>
          <div className={styles.composerStack} ref={stack}>
            {isEmpty && <div className={styles.intro}>
              <svg width="46" height="46" viewBox="0 0 26 26" fill="none" aria-hidden>
                <path fill="currentColor" d="M2 23V13a11 11 0 0 1 22 0v10h-5V13a6 6 0 0 0-12 0v10z" />
                <path fill="var(--ac-brand-ink)" d="M10 23V13a3 3 0 0 1 6 0v10z" />
              </svg>
              <h1>{openWs ? '想在这个项目里做什么？' : '打开项目，开始编程'}</h1>
            </div>}
            <TodoPanel onPlan={() => showOverview('plan')} todos={session?.todos ?? []} />
            {session?.retry && <div className={styles.retry}>
              <span>发送失败 · {session.retry.text}</span>
              <button onClick={() => chat.submit(session, session.retry)}>重试</button>
              <button onClick={() => {
                session.editRetry()
                chat.update()
              }}>编辑</button>
            </div>}
            {!session ? <button className={styles.pick} onClick={async () => {
              try {
                const { path } = await api.pickDirectory()
                if (path) await addWorkspace(path)
              } catch (e) { notify(String(e)) }
            }}><FolderOpen size={17} />打开工作区</button> : <Composer
              running={running}
              key={session?.key}
              disabled={!session || session.loading}
              draft={session?.draft ?? ''}
              onContext={() => showOverview('context')}
              onDraftChange={(value, path) => {
                session.setDraft(value, path)
                chat.update()
              }}
              onError={notify}
              reloadVersion={reloadVersion}
              workspace={openWs}
              usage={session?.usage}
              context={session?.context}
              permissionMode={session?.perm.mode ?? 'default'}
              planMode={session?.perm.planMode ?? false}
              modelName={modelName}
              providers={providers}
              onSend={text => {
                const accepted = chat.send(session, text)
                if (accepted && isEmpty) firstSend.current = stack.current?.querySelector('textarea')?.getBoundingClientRect().top ?? null
                return accepted
              }}
              onAbort={() => {
                if (session?.runId) api.abort(session.id, session.runId).catch(e => notify(String(e)))
              }}
              onNewSession={newSession}
              onModeChange={async (mode) => {
                if (!session) return
                try {
                  await api.setPermissionMode(session.id, mode)
                  await chat.metadata(session)
                } catch (e) {
                  notify(String(e))
                }
              }}
              sessionId={openId ?? ''}
              sessionModel={session?.model ?? null}
              onSessionModelChange={m => {
                if (!session) return
                session.metaVersion++
                session.model = m
                chat.update()
              }}
              onOpenSettings={openSettings}
            />}
            {isEmpty && session && <div className={styles.suggestions}>
              {suggestions.map(({ icon: Icon, name, prompt }) => <button key={name}
                disabled={session.loading} onClick={() => {
                  session.draft = [session.draft, prompt].filter(Boolean).join('\n')
                  chat.update()
                  stack.current?.querySelector('textarea')?.focus()
                }}><Icon size={15} />{name}</button>)}
            </div>}
          </div>
        </div>
      </div>
      {overviewVisible && session && (
        <>
          {overlay && <button className={styles.backdrop} aria-label="关闭抽屉" onClick={dismissOverview}/>}
          <aside ref={overviewPanel} className={styles.overview} tabIndex={-1} aria-label="会话详情"
            data-docked={docked || undefined} data-drawer={overlay || undefined}>
            <Suspense fallback={<div className={styles.loading}>正在读取会话…</div>}>
              <SessionOverview key={session.key + '-' + overviewKey} initialPage={overview ?? 'summary'}
                sessionId={session.id} workspace={openWs} items={items} todos={session.todos}
                refreshVersion={chat.files[openWs]} context={session.context} usage={session.usage}
                activity={activity} pinned={docked} canPin={!overlay} onPin={pinOverview} onClose={dismissOverview}
                onFile={path => { setReturnToOverview(true); openFile(path) }}
                onGit={() => { setReturnToOverview(true); openGit() }}
                onChanges={() => { setReturnToOverview(true); openGit(true) }} />
            </Suspense>
          </aside>
        </>
      )}
      {showFiles && (
        <div className={styles.filesCol}>
          <FilePanel onOverview={returnToOverview ? () => showOverview() : undefined} gitRequest={gitRequest} items={items} key={openWs} workDir={openWs} request={fileRequest}
            refreshVersion={chat.files[openWs]} onClose={filesDrawer ? closeDrawers : undefined} />
        </div>
      )}
      {!sidebarCollapsed && !sidebarDrawer && (
        <DragHandle left={`${sidebarW}px`} onStart={onSidebarStart} onDrag={onSidebarDrag} onEnd={onDragEnd} />
      )}
      {(docked || (showFiles && !filesDrawer)) && (
        <DragHandle
          left={`calc(100% - ${filesW}px)`}
          onStart={onFilesStart}
          onDrag={onFilesDrag}
          onEnd={onDragEnd}
        />
      )}
      {permission && <Suspense fallback={<div className={styles.toast} role="status">正在加载权限请求…</div>}><PermissionDialog key={permission.requestId} permission={permission} notification={toast} submitting={session.submitting}
        onAnswer={body => chat.answer(session, permission.requestId, body)} /></Suspense>}
      {palette !== null && !permission && (
        <Suspense fallback={<div className={styles.toast} role="status">正在加载命令面板…</div>}>
          <CommandPalette onOverview={showOverview} initialQuery={palette} onClose={() => setPalette(null)}
            workspace={openWs} workspaces={workspaces} sessions={sessionsByWs}
            onSession={openWorkspaceSession} onFile={openFile} onGit={openGit}
            onNew={newSession} onSidebar={toggleSidebarCollapsed} onSettings={openSettingsPage} />
        </Suspense>
      )}
      {setup && <dialog open style={{position:'fixed',top:'26%',zIndex:1000,borderRadius:16,padding:30,maxWidth:440,boxShadow:'0 12px 80px #0004',border:'1px solid #8884'}}>
        <h2>欢迎使用 ArchCode</h2>
        <p style={{margin:'18px 0'}}>在用户设置中编辑默认模型，填写服务地址、模型名和 API Key。也可以先打开项目，浏览文件和 Git 差异。</p>
        <button style={{padding:10,background:'#3366dc',color:'white',borderRadius:8}} onClick={()=>{dismissSetup();openSettings()}}>配置模型</button>
        <button style={{padding:10}} onClick={dismissSetup}>稍后设置</button>
      </dialog>}
      {settingsOpen && (
        <Suspense fallback={<div className={styles.toast} role="status">正在加载设置…</div>}>
          <SettingsPanel initialSection={section}
            key={openWs}
            onReload={reload}
            onClose={() => { setSettingsOpen(false); reload() }}
            workspace={activeWorkspace}
            sessionId={openId}
          />
        </Suspense>
      )}
    </div></>
  )
}

/** 列宽拖拽手柄:跨在列边界上的浮层,鼠标事件 + rAF 节流(设计 §11.3)。
 *  在 window 上跟踪鼠标，拖出分隔条后仍可调整宽度。 */
function DragHandle(props: {
  left: string
  onStart: () => void
  onDrag: (dx: number) => void
  onEnd: () => void
}) {
  const [active, setActive] = useState(false)
  const dragging = useRef(false)
  const origin = useRef(0)
  const latest = useRef(0)
  const raf = useRef<number | null>(null)
  const cb = useRef(props)
  cb.current = props

  const reportMove = useCallback((clientX: number) => {
    latest.current = clientX
    if (raf.current === null) {
      raf.current = requestAnimationFrame(() => {
        raf.current = null
        cb.current.onDrag(latest.current - origin.current)
      })
    }
  }, [])

  const onMouseMove = useCallback(
    (e: MouseEvent) => {
      if (!dragging.current) return
      reportMove(e.clientX)
    },
    [reportMove],
  )

  const finish = useCallback(() => {
    if (!dragging.current) return
    dragging.current = false
    window.removeEventListener('mousemove', onMouseMove)
    window.removeEventListener('mouseup', finish)
    if (raf.current !== null) {
      cancelAnimationFrame(raf.current)
      raf.current = null
    }
    setActive(false)
    cb.current.onEnd()
  }, [onMouseMove])

  const start = useCallback(
    (clientX: number) => {
      if (dragging.current) return
      dragging.current = true
      origin.current = clientX
      latest.current = clientX
      setActive(true)
      cb.current.onStart()
      window.addEventListener('mousemove', onMouseMove)
      window.addEventListener('mouseup', finish)
    },
    [onMouseMove, finish],
  )

  const onMouseDown = useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (e.button !== 0) return
      e.preventDefault()
      start(e.clientX)
    },
    [start],
  )

  return (
    <div
      className={styles.handle}
      style={{ left: props.left }}
      data-dragging={active || undefined}
      onMouseDown={onMouseDown}
    />
  )
}
