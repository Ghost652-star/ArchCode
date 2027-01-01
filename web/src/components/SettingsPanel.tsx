import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import {
  Activity, ArrowLeft, Bot, Cable, Check, Cpu, HardDrive, Info, Monitor,
  PanelLeft, PanelRight, RefreshCw, Search, Settings as SettingsIcon, ShieldCheck,
  SlidersHorizontal, X, BookOpen, Workflow,
} from 'lucide-react'
import AppearanceSection from './AppearanceSection'
import Operations from './Operations'
import { desktop, DesktopPanel } from '../Desktop'
import { api } from '../api'
import styles from './SettingsPanel.module.css'
import { LEGACY_SECTION_IDS, SETTINGS_NAV, filterSettingsNav, nextEscapeAction, type SettingsSectionId } from './settingsLogic'
import { SettingsUiContext, type AttachmentSkillContext, type Scope } from './settings/common'
import { ProviderSection } from './settings/ProvidersSection'
import { McpSection, type McpStatus } from './settings/McpSection'
import { HooksSection } from './settings/HooksSection'
import { RulesMemorySection } from './settings/RulesMemorySection'
import { AgentsSection, type AgentDefInfo } from './settings/AgentsSection'
import { SkillsSection } from './settings/SkillsSection'

const ICONS: Record<SettingsSectionId, typeof Cpu> = {
  appearance: SettingsIcon,
  models: Cpu,
  permissions: ShieldCheck,
  agents: Bot,
  mcp: Cable,
  skills: BookOpen,
  memory: BookOpen,
  hooks: Workflow,
  operations: SlidersHorizontal,
  behavior: Monitor,
  storage: HardDrive,
  diagnostics: Activity,
  updates: Info,
}

const DESCRIPTIONS: Record<SettingsSectionId, string> = {
  appearance: '主题、皮肤、背景壁纸、字体与交互设置，支持预览后应用或取消撤销。',
  models: '配置模型供应商、接口地址、密钥与视觉模型授权。',
  permissions: '选择当前会话执行操作时的确认方式。',
  agents: '管理专用智能体的任务分工、模型策略和工具权限。',
  mcp: '查看外部服务的连接状态和可用工具。',
  skills: '管理可复用的任务指令、脚本和参考资料。',
  memory: '查看项目指令的加载情况，管理跨会话保留的记忆与偏好。',
  hooks: '在指定事件发生时执行自动化规则。',
  operations: '模型策略、项目用量、运行事件和后台资源管理。',
  behavior: '窗口关闭方式与后台通知。',
  storage: '各项目独立保存。迁移前请等待任务完成，并选择空目录。',
  diagnostics: '仅导出运行摘要与错误类别，不包含密钥和会话。',
  updates: '从 GitHub Releases 获取正式版本。',
}

const DEFAULT_SECTION: SettingsSectionId = 'models'

export default function SettingsPanel({
  onClose,
  initialSection,
  onReload,
  workspace,
  sessionId,
  onUseCommand,
  attachmentContext,
}: {
  initialSection?: string
  onReload: () => void
  onClose: () => void
  workspace: string
  sessionId: string | null
  onUseCommand?: (command: string) => void
  attachmentContext?: AttachmentSkillContext | null
}) {
  const isDesktopOnly = (id: string) => !desktop && ['behavior', 'storage', 'diagnostics', 'updates'].includes(id)
  const resolveSection = (value?: string): SettingsSectionId =>
    LEGACY_SECTION_IDS.includes(value as SettingsSectionId) && !isDesktopOnly(value || '')
      ? (value as SettingsSectionId)
      : DEFAULT_SECTION

  const [section, setSection] = useState<SettingsSectionId>(() => resolveSection(initialSection))
  const [scope, setScopeState] = useState<Scope>(() => (workspace ? 'project' : 'user'))
  const [navQuery, setNavQuery] = useState('')
  const [navOpen, setNavOpen] = useState(false)
  const [data, setData] = useState<Record<string, unknown>>({})
  const [otherData, setOtherData] = useState<Record<string, unknown>>({})
  const [versions, setVersions] = useState<{ user: string; project: string }>({ user: 'missing', project: 'missing' })
  const [loadedScope, setLoadedScope] = useState<Scope | null>(null)
  const [loadError, setLoadError] = useState('')
  const [exists, setExists] = useState(true)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [notice, setNotice] = useState<{ text: string; tone: 'ok' | 'warn' | 'error' } | null>(null)
  const [saveBanner, setSaveBanner] = useState<{ text: string; tone: 'ok' | 'warn' | 'error'; reloadable?: boolean } | null>(null)
  const [diagnostics, setDiagnostics] = useState<string[]>([])
  const [connection, setConnection] = useState<McpStatus>()
  const [connectionError, setConnectionError] = useState(false)
  const [statusVersion, refreshStatus] = useState(0)
  const [mode, setMode] = useState('default')
  const [sessionModel, setSessionModel] = useState<{ provider: string; model: string }>()
  const [agents, setAgents] = useState<AgentDefInfo[]>([])
  const [providers, setProviders] = useState<Array<{ name: string; model: string }>>([])
  const [skillsReloadTick, setSkillsReloadTick] = useState(0)

  const dirty = useRef(false)
  const dialogCount = useRef(0)
  void dialogCount
  const searchRef = useRef<HTMLInputElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const rootRef = useRef<HTMLDivElement>(null)
  const request = useRef(0)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  const activeMeta = SETTINGS_NAV.find(s => s.id === section)!
  const scopedTop = ['models', 'mcp', 'operations'].includes(section)
  const effectiveScope: Scope = !workspace ? 'user' : scope

  const markDirty = useCallback((v = true) => { dirty.current = v }, [])
  const confirmLeave = useCallback(() => {
    if (dirty.current && !window.confirm('有未保存的更改，确定放弃吗？')) return false
    dirty.current = false
    return true
  }, [])

  const closeSettings = useCallback(() => {
    if (!confirmLeave()) return
    setSaveError('')
    closeRef.current()
  }, [confirmLeave])

  const load = useCallback(async () => {
    const token = ++request.current
    try {
      const other: Scope = effectiveScope === 'user' ? 'project' : 'user'
      const res = await api.getSettings(effectiveScope, workspace)
      if (token !== request.current) return
      setData(res.data ?? {})
      setLoadedScope(effectiveScope)
      setExists(res.exists)
      setVersions(v => ({ ...v, [effectiveScope]: res.version ?? 'missing' }))
      setLoadError('')
      if (workspace) {
        try {
          const res2 = await api.getSettings(other, workspace)
          if (token !== request.current) return
          setOtherData(res2.data ?? {})
          setVersions(v => ({ ...v, [other]: res2.version ?? 'missing' }))
        } catch {
          if (token === request.current) setOtherData({})
        }
      } else {
        setOtherData({})
      }
    } catch (e) {
      if (token !== request.current) return
      setLoadError(e instanceof Error ? e.message : String(e))
      setLoadedScope(null)
      setData({})
      setExists(false)
    }
  }, [effectiveScope, workspace])

  useEffect(() => { void load() }, [load])

  // MCP 状态只在进入 MCP 页时读取；切走中止迟到结果
  useEffect(() => {
    if (section !== 'mcp' || !workspace) return
    const c = new AbortController()
    setConnectionError(false)
    const probe = statusVersion > 0 ? '&refresh=1' : ''
    fetch(`/api/mcp/details?workspace=${encodeURIComponent(workspace)}${probe}`, { signal: c.signal })
      .then(async r => {
        if (!r.ok) throw new Error('状态读取失败')
        return r.json() as Promise<McpStatus>
      })
      .then(res => { if (!c.signal.aborted) setConnection(res) })
      .catch(() => { if (!c.signal.aborted) setConnectionError(true) })
    return () => c.abort()
  }, [section, workspace, statusVersion, effectiveScope])

  useEffect(() => {
    if (!workspace) { setAgents([]); return }
    const c = new AbortController()
    api.agents(workspace).then(list => { if (!c.signal.aborted) setAgents(list) }).catch(() => {})
    api.model().then(m => { if (!c.signal.aborted) setProviders(m.providers) }).catch(() => {})
    if (sessionId) {
      api.sessionModel(sessionId).then(m => { if (!c.signal.aborted) setSessionModel(m) }).catch(() => {})
      api.permissionMode(sessionId).then(r => { if (!c.signal.aborted) setMode(r.mode) }).catch(() => {})
    }
    return () => c.abort()
  }, [workspace, sessionId, skillsReloadTick])

  const navigateTo = useCallback((nextId: string) => {
    const resolved = resolveSection(nextId)
    if (resolved === section) {
      setNavOpen(false)
      return
    }
    if (!confirmLeave()) return
    setSection(resolved)
    setNavOpen(false)
    setNotice(null)
    setSaveError('')
    setDiagnostics([])
    dirty.current = false
    if (scrollRef.current) scrollRef.current.scrollTop = 0
  }, [section, confirmLeave])

  // 外部上下文直达（例如命令面板再次点击其他设置项）
  useEffect(() => {
    if (initialSection && resolveSection(initialSection) !== section) {
      navigateTo(initialSection)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialSection])

  const setScope = (next: Scope) => {
    if (next === scope) return
    if (!confirmLeave()) return
    setScopeState(next)
    setNotice(null)
    setSaveError('')
    setLoadedScope(null)
  }

  const saveScope = async (target: Scope, key: 'providers' | 'mcp_servers' | 'hooks', items: unknown[]): Promise<boolean> => {
    setSaving(true)
    setSaveError('')
    try {
      const res = await api.putSettings(target, workspace, key, items, versions[target])
      dirty.current = false
      setVersions(v => ({ ...v, [target]: res.version ?? v[target] }))
      await load()
      refreshStatus(n => n + 1)
      setSkillsReloadTick(n => n + 1)
      if (key === 'providers') {
        setSaveBanner({ text: '已保存并已生效（空闲会话立即更新；运行中会话在下一条消息使用新模型配置）。', tone: 'ok' })
        onReload()
      } else if (key === 'mcp_servers') {
        setSaveBanner({ text: '已保存 · 待重启 ArchCode。保存不会启动任何进程；重启后按启用状态建立或断开连接。', tone: 'warn' })
      } else {
        setSaveBanner({ text: '已保存 · 待重载。点击「立即重载」使 Hooks 改动在当前工作区生效。', tone: 'warn', reloadable: true })
      }
      return true
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e)
      setSaveError(message)
      setNotice({ text: message, tone: 'error' })
      return false
    } finally {
      setSaving(false)
    }
  }

  const reloadConfigs = useCallback(async (): Promise<boolean> => {
    if (dirty.current || saving) {
      setNotice({ text: '请先保存或取消当前未保存的更改后再重载', tone: 'warn' })
      return false
    }
    try {
      const r = await api.reloadConfigs()
      setDiagnostics(r.diagnostics ?? [])
      refreshStatus(n => n + 1)
      setSkillsReloadTick(n => n + 1)
      onReload()
      await load()
      if (r.diagnostics?.length) {
        setSaveBanner({ text: `部分重载完成，但有 ${r.diagnostics.length} 条诊断：失败项保留原运行态。请查看下方诊断说明。`, tone: 'warn' })
      } else {
        setSaveBanner({ text: `已生效 · 已重载 ${r.sessions} 个会话（技能 ${r.skills} / 子 Agent ${r.agents} / Hooks ${r.hooks}）。`, tone: 'ok' })
      }
      return true
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setSaveBanner({ text: `重载失败：${msg}。已保存版本仍保留在磁盘，当前运行态沿用旧配置。`, tone: 'error' })
      return false
    }
  }, [saving, onReload, load])

  const setSaveState = useCallback((state: { pending?: boolean; restart?: boolean; error?: string } | null) => {
    if (!state) { setSaveBanner(null); return }
    if (state.error) setSaveBanner({ text: state.error, tone: 'error' })
    else if (state.restart) setSaveBanner({ text: '已保存 · 待重启 ArchCode 后生效。当前运行态尚未改变。', tone: 'warn' })
    else if (state.pending) setSaveBanner({ text: '已保存 · 待重载。点击「立即重载」应用到当前会话。', tone: 'warn', reloadable: true })
  }, [])

  const notify = useCallback((message: string, tone: 'ok' | 'warn' | 'error' = 'ok') => {
    setNotice({ text: message, tone })
  }, [])

  const handleUseCommand = (command: string) => {
    dirty.current = false
    onUseCommand?.(command)
    closeRef.current()
  }

  // Ctrl+F 定位导航搜索；Esc 逐层退出（弹窗 > 抽屉 > 搜索词 > 设置页）
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing) return
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
        e.preventDefault()
        if (window.innerWidth <= 790) setNavOpen(true)
        requestAnimationFrame(() => {
          searchRef.current?.focus()
          searchRef.current?.select()
        })
        return
      }
      if (e.key === 'Escape') {
        const modalOpen = !!document.querySelector('dialog[open]')
        if (modalOpen) return // 交给原生 dialog 的 onCancel
        e.preventDefault()
        e.stopPropagation()
        const action = nextEscapeAction({ modalOpen: false, drawerOpen: navOpen, query: navQuery })
        if (action === 'close-drawer') setNavOpen(false)
        else if (action === 'clear-search') {
          setNavQuery('')
          searchRef.current?.focus()
        } else closeSettings()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [navOpen, navQuery, closeSettings])

  // 打开设置时聚焦当前导航项；关闭时还原焦点
  useEffect(() => {
    const root = rootRef.current
    const btn = root?.querySelector<HTMLElement>('[aria-current="page"]')
    btn?.focus({ preventScroll: true })
  }, [])

  const navItems = filterSettingsNav(navQuery, desktop)
  const groupsRendered = [0, 1, 2, 3].map(g => navItems.filter(i => i.group === g)).filter(g => g.length)

  const uiValue = {
    workspace,
    sessionId,
    scope: effectiveScope,
    setScope,
    dirty,
    markDirty,
    confirmLeave,
    notify,
    setSaveState,
    reloadConfigs,
    onUseCommand: handleUseCommand,
    closeSettings,
    attachmentContext: attachmentContext ?? null,
    setAttachmentContext: () => {},
    navigate: navigateTo,
  }

  return (
    <SettingsUiContext.Provider value={uiValue}>
      <div ref={rootRef} className={styles.page} data-testid="settings-workspace" data-section={section} onClick={e => e.stopPropagation()}>
        <nav className={`${styles.nav} ${navOpen ? styles.navDrawer : ''}`} aria-label="设置分类">
          <div className={styles.brand}>
            <img src="/archcode.svg" alt="" />
            <span className={styles.brandText}><span>ArchCode</span></span>
            <div style={{ flex: 1 }} />
            <button type="button" className={styles.iconBtn} aria-label="返回对话" title="返回对话" onClick={closeSettings}>
              <ArrowLeft size={16} />
            </button>
          </div>
          <label className={styles.navSearch}>
            <Search size={14} aria-hidden />
            <input
              ref={searchRef}
              type="search"
              aria-label="搜索设置"
              placeholder="搜索设置"
              value={navQuery}
              onChange={e => setNavQuery(e.target.value)}
            />
            {navQuery ? (
              <button type="button" className={styles.iconBtn} style={{ padding: 2 }} aria-label="清空搜索" onClick={() => setNavQuery('')}><X size={12} /></button>
            ) : <kbd>Ctrl F</kbd>}
          </label>

          {groupsRendered.map((group, idx) => (
            <Fragment key={idx}>
              {idx > 0 && <div className={styles.navSep} role="separator" />}
              {group.map(item => {
                const Icon = ICONS[item.id]
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`${styles.navItem} ${section === item.id ? styles.navActive : ''}`}
                    aria-current={section === item.id ? 'page' : undefined}
                    onClick={() => navigateTo(item.id)}
                  >
                    <Icon size={15} /> <span>{item.label}</span>
                  </button>
                )
              })}
            </Fragment>
          ))}
          {!navItems.length && <div className={styles.navEmpty}>没有匹配「{navQuery}」的设置项</div>}

          <div className={styles.navFoot}>
            <div className={styles.navSep} role="separator" />
            <button type="button" className={styles.navItem} onClick={closeSettings}>
              <ArrowLeft size={15} /> <span>返回对话</span>
            </button>
          </div>
        </nav>

        <div className={styles.main}>
          <div className={styles.mobileBar}>
            <button type="button" className={styles.iconBtn} aria-label="打开设置导航" onClick={() => setNavOpen(true)}><PanelLeft size={18} /></button>
            <span>{activeMeta.label}</span>
            <span style={{ flex: 1 }} />
            <button type="button" className={styles.iconBtn} aria-label="返回对话" onClick={closeSettings}><ArrowLeft size={17} /></button>
          </div>
          {navOpen && window.innerWidth <= 790 && (
            <button type="button" aria-label="收起设置导航" onClick={() => setNavOpen(false)}
              style={{ position: 'fixed', inset: 0, zIndex: 90, background: 'transparent', border: 0 }} />
          )}
          <div className={styles.scroll} ref={scrollRef}>
            <article className={styles.article}>
              <div className={styles.pageHead}>
                <div>
                  <h1>{activeMeta.label}</h1>
                  <p>{DESCRIPTIONS[section]}</p>
                </div>
                <div className={styles.pageActions}>
                  {scopedTop && (
                    <select aria-label="配置作用域" className={styles.select} value={effectiveScope} disabled={saving}
                      onChange={e => setScope(e.target.value as Scope)}>
                      <option value="project" disabled={!workspace}>项目级{!workspace ? '（请先打开项目）' : ''}</option>
                      <option value="user">用户级</option>
                    </select>
                  )}
                  {!['appearance', 'memory', 'permissions', 'operations'].includes(section) && (
                    <button type="button" className={styles.outline} onClick={() => void reloadConfigs()} title="重扫技能与子 Agent 定义并重建 Hooks">
                      <RefreshCw size={14} /> 重载配置
                    </button>
                  )}
                </div>
              </div>

              {saveBanner && (
                <div className={styles.banner} data-tone={saveBanner.tone} role="status" data-testid="settings-save-banner">
                  <span>{saveBanner.text}</span>
                  <div style={{ display: 'flex', gap: 8 }}>
                    {saveBanner.reloadable && <button type="button" className={styles.primary} onClick={() => void reloadConfigs()}>立即重载</button>}
                    <button type="button" className={styles.iconBtn} aria-label="关闭状态提示" onClick={() => setSaveBanner(null)}><X size={14} /></button>
                  </div>
                </div>
              )}
              {notice && (
                <div className={styles.banner} data-tone={notice.tone} role="status">
                  <span>{notice.text}</span>
                  <button type="button" className={styles.iconBtn} aria-label="关闭通知" onClick={() => setNotice(null)}><X size={14} /></button>
                </div>
              )}
              {diagnostics.length > 0 && (
                <div className={styles.hint} style={{ marginBottom: 10 }}>
                  {diagnostics.map((d, i) => <div key={i} className={styles.errorText}>• {d}</div>)}
                </div>
              )}
              {saveError && <div className={styles.errorText} role="alert">{saveError}</div>}

              {section === 'operations' && (
                <div className={styles.list} style={{ border: 'none', background: 'transparent' }}>
                  <Operations key={`${effectiveScope}-${workspace}`} workspace={workspace} scope={effectiveScope} sessionId={sessionId} />
                </div>
              )}
              {section === 'memory' && <RulesMemorySection key={workspace} />}
              {desktop && ['storage', 'behavior', 'diagnostics', 'updates'].includes(section) && (
                <div className={styles.formCard} style={{ paddingTop: 16 }}>
                  <DesktopPanel section={section} workspace={workspace} />
                </div>
              )}

              {['models', 'mcp'].includes(section) && loadedScope !== effectiveScope && (
                loadError
                  ? <div role="alert" className={styles.errorText}>{loadError} <button type="button" className={styles.outline} onClick={() => void load()}>重试</button></div>
                  : <p className={styles.hint} role="status">正在加载配置…</p>
              )}
              {['models', 'mcp'].includes(section) && loadedScope === effectiveScope && !exists && (
                <div className={styles.hint}>首次保存时会在当前作用域创建 config.yaml。</div>
              )}
              {['models', 'mcp'].includes(section) && loadError && loadedScope === effectiveScope && (
                <div role="alert" className={styles.errorText}>{loadError} <button type="button" className={styles.outline} onClick={() => void load()}>重试</button></div>
              )}

              {section === 'models' && loadedScope === effectiveScope && (
                <div key={`models-${effectiveScope}-${workspace}`}>
                  <ProviderSection
                    current={sessionModel}
                    items={(data.providers as Array<Record<string, unknown>>) ?? []}
                    readOnlyItems={(otherData.providers as Array<Record<string, unknown>>) ?? []}
                    scope={effectiveScope}
                    otherScope={effectiveScope === 'user' ? 'project' : 'user'}
                    onSave={items => saveScope(effectiveScope, 'providers', items)}
                    onSaveOther={items => saveScope(effectiveScope === 'user' ? 'project' : 'user', 'providers', items)}
                  />
                </div>
              )}

              {section === 'mcp' && loadedScope === effectiveScope && (
                <McpSection
                  key={`mcp-${effectiveScope}-${workspace}`}
                  status={connectionError ? null : connection}
                  refresh={() => refreshStatus(n => n + 1)}
                  items={(data.mcp_servers as Array<Record<string, unknown>>) ?? []}
                  readOnlyItems={(otherData.mcp_servers as Array<Record<string, unknown>>) ?? []}
                  scope={effectiveScope}
                  otherScope={effectiveScope === 'user' ? 'project' : 'user'}
                  onSaveScope={(target, items) => saveScope(target, 'mcp_servers', items)}
                />
              )}

              {section === 'skills' && <SkillsSection key={`skills-${workspace}`} />}
              {section === 'agents' && (
                <AgentsSection key={`agents-${workspace}`} agents={agents} reloadAgents={() => setSkillsReloadTick(n => n + 1)} providers={providers} />
              )}
              {section === 'hooks' && workspace && <HooksSection key={`hooks-${workspace}`} />}
              {section === 'hooks' && !workspace && (
                <div className={styles.stateBox} data-state="forbidden" role="status">
                  <h3>Hooks 配置需要打开项目工作区</h3>
                  <p>Hooks 按项目目录绑定运行上下文。请先打开项目；通用、外观、模型（用户级）设置仍可正常使用。</p>
                </div>
              )}

              {section === 'permissions' && (
                <div className={styles.list}>
                  {!sessionId && <div style={{ padding: '12px 13px' }}><p className={styles.hint} style={{ margin: 0 }}>打开一个会话后可查看并切换该会话的权限模式。</p></div>}
                  {([
                    ['default', 'default · 默认', '写操作需要逐次确认，读取不受限'],
                    ['accept', 'accept · 自动接受', '写操作自动通过，不再逐次确认（谨慎使用）'],
                    ['bypass', 'bypass · 全部放行', '不做任何确认，风险自担'],
                  ] as Array<[string, string, string]>).map(([m, title, desc]) => (
                    <div key={m} className={styles.unit}>
                      <button type="button" disabled={!sessionId}
                        className={`${styles.permRow} ${sessionId && mode === m ? styles.permRowActive : ''}`}
                        aria-pressed={!!sessionId && mode === m}
                        onClick={async () => {
                          if (!sessionId) return
                          try {
                            await api.setPermissionMode(sessionId, m)
                            setMode(m)
                            notify(`权限模式已立即切换为 ${m}（仅当前会话）`)
                          } catch (e) {
                            notify(e instanceof Error ? e.message : String(e), 'error')
                          }
                        }}>
                        <span className={styles.permRadio} data-on={!!sessionId && mode === m || undefined} />
                        <div className={styles.rowMain}>
                          <div className={styles.rowTitle}>{title}</div>
                          <div className={styles.rowDesc} style={{ whiteSpace: 'normal' }}>{desc}</div>
                        </div>
                        {sessionId && mode === m && <Check size={16} color="var(--ac-brand-ink)" />}
                      </button>
                    </div>
                  ))}
                </div>
              )}

              {section === 'appearance' && (
                <div key="appearance-editor">
                  <AppearanceSection />
                  <p className={styles.hint}>外观修改沿用原预览机制：未点击「应用」的预览在离开本页时自动撤销，不会覆盖已保存的外观配置。</p>
                </div>
              )}
            </article>
          </div>
        </div>
      </div>
    </SettingsUiContext.Provider>
  )
}
