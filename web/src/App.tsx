import { AttachmentSession } from './components/Attachments'
import { WallpaperLayer } from './components/WallpaperLayer'
import {desktop,DesktopBar} from './Desktop'
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, jsonFetch } from './api'
import { useSessions } from './hooks/useSessions'
import { useResizablePanels } from './hooks/useResizablePanels'
import Sidebar from './components/Sidebar'
import Composer from './components/Composer'

import { ListTree, Search, Folder, FolderOpen, PanelLeft, PanelRight, ScanSearch, ListChecks, Files, ChevronRight } from 'lucide-react'
import FilePanel from './components/FilePanel'
import { useActivity } from './hooks/useActivity'
import TodoPanel from './components/TodoPanel'
import { ChatItems } from './components/ChatItems'
import PlanPanel from './components/PlanPanel'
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
  const [skillContext, setSkillContext] = useState<{ attachmentId: string; name: string; ext: string } | null>(null)
  const settingsTriggerRef = useRef<HTMLElement | null>(null)
  const [reloadVersion, setReloadVersion] = useState(0)
  const [toast, setToast] = useState('')
  const notify = useCallback((message: string) => setToast(message), [])
  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast(''), 4500)
    return () => clearTimeout(timer)
  }, [toast])
  const chat = useSessions(notify)
  const { session, workspaces, sessionsByWs, runningIds, occupiedIds, statusById, addWorkspace } = chat
  const activeWorkspace = session?.workspace ?? ''
  const openWs = activeWorkspace
  const openId = session?.id ?? null
  // M7 AC-45: 会话异常恢复提示（打开会话时检查最近轮次与未结束任务）
  const [recovery, setRecovery] = useState<{ needs_attention: boolean; items: Array<{ kind: string; status: string; text: string }> } | null>(null)
  const [recoveryDismissed, setRecoveryDismissed] = useState('')
  useEffect(() => {
    if (!openId) { setRecovery(null); return }
    const controller = new AbortController()
    setRecovery(null)
    jsonFetch<{ needs_attention: boolean; items: Array<{ kind: string; status: string; text: string }> }>(
      `/api/sessions/${encodeURIComponent(openId)}/recovery`, { signal: controller.signal })
      .then(r => setRecovery(r))
      .catch(() => {})
    return () => controller.abort()
  }, [openId])
  const running = Boolean(session?.runId)
  const items = session?.items ?? []
  const { current: modelName, providers } = chat.model
  const permission = session?.permissions.values().next().value
  const planPermission = permission?.toolName === 'SubmitPlan' ? permission : undefined
  const modalPermission = permission && permission.toolName !== 'SubmitPlan' ? permission : undefined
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
  const [overviewKey, setOverviewKey] = useState(0)
  function showOverview(page = 'summary') {
    if (!overviewVisible) focusBeforeOverview.current = document.activeElement as HTMLElement
    setOverviewKey(k => k + 1)
    openOverview(page)
  }
  function dismissOverview() {
    const back = focusBeforeOverview.current
    closeOverview()
    const target = back?.isConnected && back !== document.body ? back : overviewTrigger.current
    target?.focus({ preventScroll: true })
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
    settingsTriggerRef.current = document.activeElement as HTMLElement | null
    setSkillContext(null)
    setSection(id)
    closeDrawers()
    setSettingsOpen(true)
  }
  function openSkillContext(ctx: { attachmentId: string; name: string; ext: string }) {
    settingsTriggerRef.current = document.activeElement as HTMLElement | null
    setSkillContext(ctx)
    setSection('skills')
    closeDrawers()
    setSettingsOpen(true)
  }
  function closeSettingsView() {
    setSettingsOpen(false)
    reload()
    const prev = settingsTriggerRef.current
    window.setTimeout(() => { if (prev?.isConnected) prev.focus({ preventScroll: true }) }, 0)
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
    {desktop&&<DesktopBar busy={!!runningIds.length || !!occupiedIds.length} permission={!!permission} failed={!!statusById[openId||'']?.failed} action={id=>{
      if(id==='new')newSession()
      if(id==='settings')openSettings()
      if(id==='updates')openSettingsPage('updates')
      if(id==='pick')api.pickDirectory().then(r=>r.path&&addWorkspace(r.path)).catch(e=>notify(String(e)))
    }}/>}
    <div
      className={styles.frame}
      style={{ gridTemplateColumns, height: desktop ? 'calc(100% - 34px)' : undefined, display: settingsOpen ? 'none' : undefined }}
      data-dragging={dragging || undefined}
      data-animating={animating || undefined}
      aria-hidden={settingsOpen || undefined}
    >
      <WallpaperLayer dim={showFiles ? .35 : running ? .55 : items.length ? .75 : 1} />
      {toast && !permission && <button className={styles.toast} role="alert" onClick={() => setToast('')}>{toast}</button>}
      {(sidebarDrawer || filesDrawer) && <button className={styles.backdrop} aria-label="关闭面板" onClick={closeDrawers} />}
      <div className={styles.sidebarCol} data-drawer={sidebarDrawer || undefined}>
        <Sidebar
          sessionsByWs={sessionsByWs}
          runningIds={runningIds}
          occupiedIds={occupiedIds}
          statusById={statusById}
          onError={notify}
          openWorkspace={openWs}
          openSessionId={openId}
          workspaces={workspaces}
          activeWorkspace={activeWorkspace}
          collapsed={sidebarCollapsed}
          onToggleCollapse={toggleSidebarCollapsed}
          onNewSession={newSession}
          onSearchCommands={() => showPalette()}
          onOpenSession={openWorkspaceSession}
          onOpenSettings={openSettings}
          onAddWorkspace={path => { closeDrawers(); void addWorkspace(path) }}
          onSwitchWorkspace={openWorkspaceSession}
          onSessionsChanged={chat.changed}
        />
      </div>
      <div className={styles.mainColumn} data-empty={isEmpty || undefined}>
        {recovery?.needs_attention && recoveryDismissed !== (openId ?? '') && (
          <div className="recoveryBanner" role="status" aria-label="任务恢复提示">
            <div>
              <strong>上次执行未正常结束</strong>
              <ul>{recovery.items.map((it, i) => <li key={i}>{it.text}</li>)}</ul>
              <small>不会自动重放历史命令或调用模型；确认现状后可继续对话。</small>
            </div>
            <div className="recoveryActions">
              <button onClick={() => { showOverview('summary'); setRecoveryDismissed(openId ?? '') }}>查看执行记录</button>
              <button onClick={() => setRecoveryDismissed(openId ?? '')}>知道了</button>
            </div>
          </div>
        )}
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
              <AttachmentSession.Provider value={session.id}><ChatItems running={running} key={session.key} items={items} runStart={session.runStart} workspace={openWs} onOpenFile={openFile}
                sessionId={openId ?? session.id} onOpenSession={id => { if (openWs) void chat.open(openWs, id) }} /></AttachmentSession.Provider>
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
              <img src="/archcode.png" width="46" height="46" alt="" />
              <h1>{openWs ? '想在这个项目里做什么？' : '打开项目，开始编程'}</h1>
              <p>{openWs ? `当前工作区 · ${activeBaseName}` : '选择一个工作区，浏览文件或开始对话。'}</p>
            </div>}
            <PlanPanel
              sessionId={openId ?? session?.id ?? ''}
              plan={session?.plan ?? null}
              active={session?.perm.planMode ?? false}
              permission={planPermission}
              todos={session?.todos ?? []}
              onUpdated={plan => {
                if (!session) return
                session.plan = plan
                session.perm = { mode: plan.permission_mode ?? session.perm.mode, planMode: Boolean(plan.active) }
                chat.update()
              }}
              onStarted={() => { if (session) void chat.restore(session) }}
              onPause={() => {
                if (session?.runId) api.abort(session.id, session.runId).catch(e => notify(String(e)))
              }}
              onExit={() => {
                if (!session || !openId) return
                api.exitPlan(openId).then(r => {
                  session.perm = { mode: r.mode || 'default', planMode: false }
                  session.plan = r.plan ?? null
                  if (r.message) notify(r.message)
                  chat.update()
                }).catch(e => notify(String(e)))
              }}
            />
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
              mediaSession={session??undefined} mediaUpdate={chat.update}
              clips={session?.clips ?? []}
              changeClips={clips=>{if(session){session.clips=clips
                try {
                  const notes=clips.filter(c=>c.comment!==undefined)
                  if(notes.length)localStorage.setItem(session.reviewKey,JSON.stringify(notes))
                  else localStorage.removeItem(session.reviewKey)
                }catch{notify('批注仅保存在当前窗口')}
                chat.update()}}}
              historyRefs={session?.historyRefs ?? []}
              changeHistoryRefs={refs=>{if(session){session.historyRefs=refs;chat.update()}}}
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
              onExitPlan={async () => {
                if (!session || !openId) return
                try {
                  const r = await api.exitPlan(openId)
                  session.perm = { mode: r.mode || 'default', planMode: false }
                  session.plan = r.plan ?? null
                  if (r.message) notify(r.message)
                  chat.update()
                } catch (e) {
                  notify(String(e))
                }
              }}
              onModeChange={async (mode) => {
                if (!session) return
                try {
                  const r = await api.setPermissionMode(session.id, mode)
                  if (typeof r.plan_mode === 'boolean') {
                    session.perm = { mode: r.mode || mode, planMode: r.plan_mode }
                    chat.update()
                  }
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
              onManageSkillForAttachment={openSkillContext}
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
                onBranch={(id,text,files)=>{closeDrawers();void chat.open(openWs,id,false,text,files)}}
                parentSession={session.parentSession}
                onParent={()=>{if(session.parentSession){closeDrawers();void chat.open(openWs,session.parentSession)}}}
                sessionId={session.id} workspace={openWs} items={items} todos={session.todos} plan={session.plan}
                refreshVersion={chat.files[openWs]} context={session.context} usage={session.usage}
                activity={activity} pinned={docked} canPin={!overlay} onPin={pinOverview} onClose={dismissOverview}
                onBrowseFiles={toggleFiles} onFile={openFile}
                onGit={() => openGit()} onChanges={() => openGit(true)} />
            </Suspense>
          </aside>
        </>
      )}
      {showFiles && (
        <div className={styles.filesCol}>
          <FilePanel onOverview={() => showOverview()} gitRequest={gitRequest} items={items} key={openWs} workDir={openWs} request={fileRequest}
            refreshVersion={chat.files[openWs]} onClose={filesDrawer ? closeDrawers : toggleFiles} />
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
      {palette !== null && !permission && (
        <Suspense fallback={<div className={styles.toast} role="status">正在加载命令面板…</div>}>
          <CommandPalette onOverview={showOverview} initialQuery={palette} onClose={() => setPalette(null)}
            workspace={openWs} workspaces={workspaces} sessions={sessionsByWs}
            onSession={openWorkspaceSession} onFile={openFile} onGit={openGit}
            onNew={newSession} onSidebar={toggleSidebarCollapsed} onSettings={openSettingsPage}
            onQuoteHistory={ref => {
              if (!session) { notify('请先打开一个会话，再引用历史消息'); return }
              const existing = session.historyRefs ?? []
              if (existing.length >= 10) { notify('单条消息最多引用 10 段历史消息'); return }
              const total = existing.reduce((n, r) => n + r.content.length, 0)
                + (session.clips ?? []).reduce((n, c) => n + c.content.length, 0)
                + ref.content.length
              if (total > 32000) { notify('引用总长度超过 32000 字符，请缩小选区'); return }
              session.historyRefs = [...existing, { ...ref, reference_id: crypto.randomUUID() }]
              chat.update()
              notify('已引用到输入框')
            }} />
        </Suspense>
      )}
      {setup && <dialog open style={{position:'fixed',top:'26%',zIndex:1000,borderRadius:16,padding:30,maxWidth:440,boxShadow:'0 12px 80px #0004',border:'1px solid #8884'}}>
        <h2>欢迎使用 ArchCode</h2>
        <p style={{margin:'18px 0'}}>在用户设置中编辑默认模型，填写服务地址、模型名和 API Key。也可以先打开项目，浏览文件和 Git 差异。</p>
        <button style={{padding:10,background:'#3366dc',color:'white',borderRadius:8}} onClick={()=>{dismissSetup();openSettings()}}>配置模型</button>
        <button style={{padding:10}} onClick={dismissSetup}>稍后设置</button>
      </dialog>}
    </div>
    {settingsOpen && (
      <div style={{ position: 'fixed', left: 0, right: 0, bottom: 0, top: desktop ? 34 : 0, zIndex: 70, background: 'var(--ac-bg-base)' }}>
        <Suspense fallback={<div className={styles.toast} role="status">正在加载设置…</div>}>
          <SettingsPanel initialSection={section}
            key={openWs}
            onReload={reload}
            onClose={closeSettingsView}
            workspace={activeWorkspace}
            sessionId={openId}
            attachmentContext={skillContext}
            onUseCommand={command => {
              if (session) {
                const cur = session.draft ?? ''
                const next = !cur.trim() ? command : cur.includes(command.trim()) ? cur : command + cur
                session.setDraft(next)
                chat.update()
              }
            }}
          />
        </Suspense>
      </div>
    )}
    {modalPermission && <Suspense fallback={<div className={styles.toast} role="status">正在加载权限请求…</div>}><PermissionDialog key={modalPermission.requestId} permission={modalPermission} notification={toast} submitting={session.submitting}
      onAnswer={body => chat.answer(session, modalPermission.requestId, body)} /></Suspense>}
    </>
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
