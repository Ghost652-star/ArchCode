import MemorySettings from './MemorySettings'
import {desktop,DesktopPanel} from '../Desktop'
import {HardDrive,Monitor,Activity,Info,BookOpen} from 'lucide-react'
import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { Bot, Cable, Check, ChevronRight, Cpu, Palette, Puzzle, RefreshCw, ShieldCheck, Workflow, X } from 'lucide-react'
import { accents, codeFonts, defaults, getAppearance, setAppearance, type Appearance } from '../appearance'
import { api, jsonFetch } from '../api'
import { groupHooks, validAddress, mcpEntry, validatePairs, type Transport, type Pair } from './settingsLogic'
import styles from './SettingsPanel.module.css'

type Scope = 'user' | 'project'
type Section = 'memory' | 'models' | 'mcp' | 'skills' | 'agents' | 'hooks' | 'permissions' | 'appearance' | 'storage' | 'behavior' | 'diagnostics' | 'updates'

const SECTIONS = [
  { id: 'models', label: '模型', icon: Cpu, group: '连接', desc: '配置模型供应商、接口地址和可用模型。' },
  { id: 'mcp', label: 'MCP 服务器', icon: Cable, desc: '连接外部工具与数据源。' },
  { id: 'skills', label: 'Skills', icon: Puzzle, group: '智能体', desc: '查看已加载的技能及其来源。' },
  { id: 'agents', label: '子 Agent', icon: Bot, desc: '管理专用代理的提示词、工具和执行方式。' },
  { id: 'memory', label: '长期记忆', icon: BookOpen, desc: '管理跨会话保留的知识与偏好。更改将在下一次任务开始时生效。' },
  { id: 'hooks', label: 'Hooks', icon: Workflow, desc: '在指定事件发生时自动执行操作。' },
  { id: 'permissions', label: '权限', icon: ShieldCheck, desc: '选择当前会话执行操作时的确认方式。' },
  { id: 'appearance', label: '外观', icon: Palette, group: '偏好', desc: '更改即时生效，保存在当前浏览器中。' },
  {id:'behavior',label:'桌面行为',icon:Monitor,desc:'窗口关闭方式与后台通知'},
  {id:'storage',label:'存储与数据',icon:HardDrive,desc:'各项目独立保存。迁移前请等待任务完成，并选择空目录。'},
  {id:'diagnostics',label:'诊断中心',icon:Activity,group:'系统',desc:'仅导出运行摘要与错误类别，不包含密钥和会话。'},
  {id:'updates',label:'关于与更新',icon:Info,desc:'从 GitHub Releases 获取正式版本。'},
] as const

export interface AgentDefInfo {
  agent_type: string
  when_to_use: string
  source: string
  path: string
  model: string
  max_turns: number
  permission_mode: string
  background: boolean
  tools: string[]
  disallowed_tools: string[]
  system_prompt: string
}

/** 设置面板:作用域选择器 + 七节(§9.2)。项目级读写路由到当前打开会话的工作区。 */
export default function SettingsPanel({
  onClose,
  initialSection,
  onReload,
  workspace,
  sessionId,
}: {
  initialSection?: string
  onReload: () => void
  onClose: () => void
  workspace: string
  sessionId: string | null
}) {
  const [scope, setScope] = useState<Scope>('__TAURI_INTERNALS__' in window ? 'user' : 'project')
  const [section, setSection] = useState<Section>(() => SECTIONS.find(s => s.id === initialSection)?.id ?? 'models')
  const [data, setData] = useState<Record<string, unknown>>({})
  const [userData, setUserData] = useState<Record<string, unknown>>({})
  const [exists, setExists] = useState(true)
  const [notice, setNotice] = useState('')
  const [skills, setSkills] = useState<
    Array<{ name: string; description: string; source: string; path: string; is_directory: boolean }>
  >([])
  const [agents, setAgents] = useState<AgentDefInfo[]>([])
  // 主从视图:列表 → 详情/编辑(详情态存主键,切区块即清空)
  const [skillDetail, setSkillDetail] = useState<string | null>(null)
  const [agentDetail, setAgentDetail] = useState<string | null>(null)
  const [agentEdit, setAgentEdit] = useState<string | 'new' | null>(null)
  const [agentOverride, setAgentOverride] = useState<
    { def: AgentDefInfo; scope: Scope } | null
  >(null)
  const [hookEdit, setHookEdit] = useState<number | 'new' | null>(null)
  const [mode, setMode] = useState('default')
  const active = SECTIONS.find(item => item.id === section)!
  const scoped = ['memory', 'models', 'mcp', 'agents', 'hooks'].includes(section)
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  useEffect(() => {
    dialog.current?.querySelector('nav [aria-current="page"]')
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
  }, [section])

  const dirty = useRef(false)
  const [saving, setSaving] = useState(false)
  const [loaded, setLoaded] = useState<Scope | null>(null)
  const [loadError, setLoadError] = useState('')
  const [diagnostics, setDiagnostics] = useState<string[]>([])
  const [model, setModel] = useState<{ provider: string; model: string }>()
  const [connection, setConnection] = useState<McpStatus>()
  const [connectionError, setConnectionError] = useState(false)
  const [statusVersion, refreshStatus] = useState(0)
  const [saveError, setSaveError] = useState('')
  const [savedPath, setSavedPath] = useState('')
  const leave = () => {
    if (saving || (dirty.current && !window.confirm('有未保存的更改，确定放弃吗？'))) return false
    dirty.current = false
    setSaveError('')
    setNotice('')
    return true
  }
  const close = () => { if (leave()) onClose() }
  useEffect(() => {
    if (section !== 'mcp' || !workspace) return
    const controller = new AbortController()
    setConnectionError(false)
    jsonFetch<McpStatus>('/api/mcp/status?' + new URLSearchParams({ workspace }), { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setConnection(result) })
      .catch(() => { if (!controller.signal.aborted) setConnectionError(true) })
    return () => controller.abort()
  }, [section, workspace, statusVersion])

  const request = useRef(0)
  const load = useCallback(async () => {
    const token = ++request.current
    try {
      const res = await api.getSettings(scope, workspace)
      if (token !== request.current) return
      setUserData({})
      setData(res.data ?? {})
      setLoadError('')
      setLoaded(scope)
      setExists(res.exists)
    } catch (e) {
      if (token !== request.current) return
      setLoadError(String(e))
      setLoaded(null)
      setData({})
      setExists(false)
    }
    // 另一层(user/project)只读展示:当前作用域没配的条目,标注来源可见
    const otherScope = scope === 'user' ? 'project' : 'user'
    try {
      const res2 = await api.getSettings(otherScope, workspace)
      if (token !== request.current) return
      setUserData(res2.data ?? {})
    } catch {
      if (token === request.current) setUserData({})
    }
  }, [scope, workspace])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    api.skills(workspace).then(setSkills).catch(() => {})
    api.agents(workspace).then(setAgents).catch(() => {})
    if (!sessionId) return
    api.sessionModel(sessionId).then(setModel).catch(() => setModel(undefined))
    api.permissionMode(sessionId).then((r) => setMode(r.mode)).catch(() => {})
  }, [workspace, sessionId])

  const otherScope: Scope = scope === 'user' ? 'project' : 'user'

  const saveTo = useCallback(
    async (target: Scope, key: 'providers' | 'mcp_servers' | 'hooks', items: unknown[]) => {
      setSaving(true)
      setSaveError('')
      try {
        const res = await api.putSettings(target, workspace, key, items)
        dirty.current = false
        await load()
        refreshStatus(n => n + 1)
        setSavedPath(res.path)
        setNotice(res.restart_required ? '已保存，重启 ArchCode 后生效' : '已保存，点击重载配置后生效')
        return true
      } catch (e) {
        const message = e instanceof Error ? e.message : String(e)
        setSaveError(message)
        setNotice(message)
        dialog.current?.querySelector('.' + styles.content)?.scrollTo({ top: 0 })
        return false
      } finally {
        setSaving(false)
      }
    },
    [workspace, load],
  )

  const save = useCallback(
    (key: 'providers' | 'mcp_servers' | 'hooks', items: unknown[]) => {
      return saveTo(scope, key, items)
    },
    [scope, saveTo],
  )

  const providers = (data['providers'] as Array<Record<string, unknown>>) ?? []
  const mcpServers = (data['mcp_servers'] as Array<Record<string, unknown>>) ?? []
  const hooks = (data['hooks'] as Array<Record<string, unknown>>) ?? []

  return (
    <dialog ref={dialog} aria-label="设置" className={styles.overlay} onClick={close} onCancel={e => { e.preventDefault(); close() }}>
      <div className={styles.panel} onClick={(e) => e.stopPropagation()}>
        <div className={styles.header}>
          <span className={styles.title}>设置</span>
          {scoped && <select
            aria-label="配置作用域"
            className={styles.scope}
            value={scope}
            onChange={(e) => {
              if (!leave()) return
              setLoaded(null)
              setLoadError('')
              setNotice('')
              setSavedPath('')
              setHookEdit(null)
              setAgentEdit(null)
              setAgentOverride(null)
              setScope(e.target.value as Scope)
            }}
          >
            <option value="user">用户</option>
            <option value="project">项目</option>
          </select>}
          <span className={styles.notice} role="status">{notice}</span>
          {section !== 'appearance' && section !== 'memory' && <button
            aria-label="重载配置"
            className={styles.closeBtn}
            title="重扫技能/子代理定义并重建 hooks(技能/代理/hooks 改动保存后点此即生效)"
            onClick={async () => {
              if (dirty.current || saving) { setNotice('请先保存或取消当前更改'); return }
              try {
                const r = await api.reloadConfigs()
                setDiagnostics(r.diagnostics ?? [])
                setSavedPath('')
                refreshStatus(n => n + 1)
                onReload()
                await load()
                setSkills(await api.skills(workspace))
                setAgents(await api.agents(workspace))
                const diag = r.diagnostics?.length ? `;${r.diagnostics.length} 条诊断` : ''
                setNotice(
                  `已重载 ${r.sessions} 个会话(技能 ${r.skills} / 代理 ${r.agents} / hooks ${r.hooks})${diag}`,
                )
              } catch (e) {
                setNotice(e instanceof Error ? e.message : String(e))
              }
              setTimeout(() => setNotice(''), 4000)
            }}
          >
            <RefreshCw size={16} />
          </button>}
          <button className={styles.closeBtn} onClick={close} aria-label="关闭">
            <X size={18} />
          </button>
        </div>
        <div className={styles.body}>
          <nav className={styles.nav} aria-label="设置分类">
            {SECTIONS.filter(s=>desktop||!["behavior","storage","diagnostics","updates"].includes(s.id)).map((s) => (
              <Fragment key={s.id}>
                {'group' in s && <span className={styles.group}>{s.group}</span>}
                <button
                  aria-current={section === s.id ? 'page' : undefined}
                  className={`${styles.navItem} ${section === s.id ? styles.navActive : ''}`}
                  onClick={() => {
                    if (section === s.id || !leave()) return
                    setNotice('')
                    setSavedPath('')
                    setDiagnostics([])
                    setSection(s.id)
                    setSkillDetail(null)
                    setAgentDetail(null)
                    setAgentEdit(null)
                    setAgentOverride(null)
                    setHookEdit(null)
                  }}
                >
                  <s.icon size={16} /> {s.label}
                </button>
              </Fragment>
            ))}
          </nav>
          <div className={styles.content} aria-busy={saving}
            ref={el => { if (el) el.inert = saving }}
            onChangeCapture={e => {
              if ((e.target as HTMLElement).closest('.' + styles.formCard) && section !== 'permissions') dirty.current = true
            }}
            onClickCapture={e => {
              if (saving) { e.preventDefault(); e.stopPropagation(); return }
              const target = (e.target as HTMLElement).closest('button')
              if (target?.hasAttribute('data-dirty')) dirty.current = true
              if ((target?.classList.contains(styles.cancelBtn) || target?.classList.contains(styles.backBtn)) && !leave()) e.stopPropagation()
            }}
            key={section + (scoped ? scope : '')}>
            <div className={styles.heading}>
              <h2>{active.label}</h2>
              <span>{active.desc}</span>
            </div>
            {section === 'memory' && <MemorySettings key={scope + workspace} {...{scope, workspace, sessionId, dirty, setSaving}} />}
            {desktop && ["storage","behavior","diagnostics","updates"].includes(section) && <DesktopPanel section={section} workspace={workspace}/>}
            {savedPath && <div className={styles.hint}>已写入 {savedPath}</div>}
            {diagnostics.map((msg, i) => <div key={i} className={styles.errorText}>{msg}</div>)}
            {saveError && <div role="alert" className={styles.errorText}>{saveError}</div>}
            {['models', 'mcp', 'hooks'].includes(section) && loaded !== scope &&
              (loadError ? <div role="alert" className={styles.errorText}>{loadError} <button onClick={load}>重试</button></div>
                : <div role="status" className={styles.hint}>正在加载配置…</div>)}
            {['models', 'mcp', 'hooks'].includes(section) && loaded === scope && !exists && <div className={styles.hint}>首次保存时会在当前作用域创建 config.yaml。</div>}

            {section === 'models' && loaded === scope && (
              <ProviderSection
                current={model}
                items={providers}
                readOnlyItems={(userData['providers'] as Array<Record<string, unknown>>) ?? []}
                scope={scope}
                otherScope={otherScope}
                onSave={(items) => save('providers', items)}
                onSaveOther={(items) => saveTo(otherScope, 'providers', items)}
              />
            )}
            {section === 'mcp' && loaded === scope && (
              <McpSection
                status={connectionError ? null : connection}
                refresh={() => refreshStatus(n => n + 1)}
                items={mcpServers}
                readOnlyItems={(userData['mcp_servers'] as Array<Record<string, unknown>>) ?? []}
                scope={scope}
                otherScope={otherScope}
                onSave={(items) => save('mcp_servers', items)}
                onSaveOther={(items) => saveTo(otherScope, 'mcp_servers', items)}
              />
            )}
            {section === 'skills' && (() => {
              const detail = skills.find((s) => s.name === skillDetail)
              if (detail) return <SkillDetail skill={detail} onBack={() => setSkillDetail(null)} />
              return (
                <div>
                  {skills.length === 0 && <div className={styles.hint}>未加载任何技能</div>}
                  <div className={styles.listHead}>已加载 {skills.length} 个</div>
                  {skills.map((s) => (
                    <button
                      key={s.name}
                      type="button"
                      className={`${styles.row} ${styles.rowClickable}`}
                      onClick={() => setSkillDetail(s.name)}
                    >
                      <div className={styles.rowMain}>
                        <div className={styles.rowTitle}>/{s.name}</div>
                        <div className={styles.rowDesc}>{s.description}</div>
                      </div>
                      <span className={styles.tag}>{sourceLabel(s.source)}</span>
                      <ChevronRight className={styles.rowChevron} size={16} />
                    </button>
                  ))}
                  <div className={styles.hint}>
                    点击技能查看详情。可在对应的 SKILL.md 文件中编辑。
                  </div>
                </div>
              )
            })()}
            {section === 'agents' && (() => {
              if (agentEdit !== null) {
                const editing = agentOverride?.def ?? (agentEdit === 'new' ? null : agents.find((a) => a.agent_type === agentEdit) ?? null)
                const editScope: Scope =
                  agentOverride?.scope ??
                  (editing && editing.source !== 'builtin'
                    ? (editing.source as Scope)
                    : scope)
                return (
                  <AgentEditForm
                    initial={editing}
                    scope={editScope}
                    workspace={workspace}
                    onBack={() => {
                      setAgentEdit(null)
                      setAgentOverride(null)
                    }}
                    onSaved={(msg) => {
                      dirty.current = false
                      api.agents(workspace).then(setAgents).catch(() => {})
                      setNotice(msg)
                      window.setTimeout(() => setNotice(''), 4000)
                      setAgentEdit(null)
                      setAgentOverride(null)
                    }}
                  />
                )
              }
              const detail = agents.find((a) => a.agent_type === agentDetail)
              if (detail) {
                return (
                  <AgentDetail
                    agent={detail}
                    scope={scope}
                    onBack={() => setAgentDetail(null)}
                    onClone={(target) => {
                      setAgentOverride({ def: detail, scope: target })
                      setAgentDetail(null)
                      setAgentEdit(detail.agent_type)
                    }}
                  />
                )
              }
              return (
                <div>
                  {agents.length === 0 ? (
                    <div className={styles.emptyState}>
                      <div className={styles.emptyTitle}>没有找到子 agent 定义</div>
                      <div className={styles.emptyDesc}>
                        填写名称、工具白名单和系统提示词,保存后写入定义文件。
                      </div>
                      <button type="button" className={styles.addBtn} onClick={() => setAgentEdit('new')}>
                        + 新建
                      </button>
                    </div>
                  ) : (
                    <>
                      <div className={styles.listHeadRow}>
                        <span className={styles.listHead}>生效定义 {agents.length} 个</span>
                        <button type="button" className={styles.addBtn} onClick={() => setAgentEdit('new')}>
                          + 新建
                        </button>
                      </div>
                      {agents.map((a) => (
                        <button
                          key={a.agent_type}
                          type="button"
                          className={`${styles.row} ${styles.rowClickable}`}
                          onClick={() => {
                            if (a.source === 'builtin') setAgentDetail(a.agent_type)
                            else setAgentEdit(a.agent_type)
                          }}
                        >
                          <div className={styles.rowMain}>
                            <div className={styles.rowTitle}>{a.agent_type}</div>
                            <div className={styles.rowDesc}>{a.when_to_use}</div>
                            <div className={styles.rowDesc}>{a.model || '继承模型'} · {a.permission_mode || '默认权限'} · {a.tools?.length ? a.tools.length + ' 个指定工具' : '继承工具'}</div>
                          </div>
                          <span className={styles.tag}>{sourceLabel(a.source)}</span>
                          <span className={styles.tag}>{a.background ? '后台' : '前台'}</span>
                          <ChevronRight className={styles.rowChevron} size={16} />
                        </button>
                      ))}
                    </>
                  )}
                  <div className={styles.hint}>
                    内置定义只读，可复制后编辑。保存后点击右上角的重载按钮使配置生效。
                  </div>
                </div>
              )
            })()}
            {section === 'hooks' && loaded === scope && (() => {
              if (hookEdit !== null) {
                return (
                  <HookEditForm
                    hooks={hooks}
                    editing={hookEdit}
                    scope={scope}
                    onSave={async (items) => {
                      if (await save('hooks', items)) setHookEdit(null)
                    }}
                    onBack={() => setHookEdit(null)}
                  />
                )
              }
              return (
                <div>
                  <div className={styles.listHeadRow}>
                    <span className={styles.listHead}>{scope === 'project' ? '项目' : '用户'}级钩子 · {hooks.length} 条</span>
                    <button type="button" className={styles.addBtn} onClick={() => setHookEdit('new')}>
                      + 新建钩子
                    </button>
                  </div>
                  {hooks.length === 0 && (
                    <div className={styles.hint}>当前作用域暂无钩子</div>
                  )}
                  {groupHooks(hooks).map(([event, indexes]) => (
                    <section className={styles.hookGroup} key={event}>
                      <h3>{HOOK_EVENTS.find(([key]) => key === event)?.[1] || event}
                        <span>{indexes.length}</span>
                      </h3>
                      {indexes.map(i => <HookRow key={i} hook={hooks[i]} index={i}
                        edit={() => setHookEdit(i)} />)}
                    </section>
                  ))}
                  <div className={styles.hint}>
                    条件留空时，每次事件都会触发。保存后点击右上角的重载按钮使配置生效。
                  </div>
                </div>
              )
            })()}
            {section === 'permissions' && (
              <div>
                {!sessionId && (
                  <div className={styles.hint}>打开一个会话后可查看/切换权限模式。</div>
                )}
                <div className={styles.formCard}>
                  <div className={styles.permList}>
                    {(
                      [
                        ['default', '默认', '写操作需要逐次确认,读取不受限'],
                        ['accept', '自动接受', '写操作自动通过,不再逐次确认(谨慎使用)'],
                        ['bypass', '全部放行', '不做任何确认,风险自担'],
                      ] as Array<[string, string, string]>
                    ).map(([m, title, desc]) => (
                      <button
                        key={m}
                        disabled={!sessionId}
                        aria-pressed={!!sessionId && mode === m}
                        type="button"
                        className={`${styles.permRow} ${sessionId && mode === m ? styles.permRowActive : ''}`}
                        onClick={async () => {
                          if (!sessionId) return
                          try {
                            await api.setPermissionMode(sessionId, m)
                            setMode(m)
                          } catch (e) {
                            setNotice(String(e))
                          }
                        }}
                      >
                        <span className={styles.permRadio} data-on={sessionId && mode === m || undefined} />
                        <div className={styles.rowMain}>
                          <div className={styles.rowTitle}>
                            {m} · {title}
                          </div>
                          <div className={styles.rowDesc}>{desc}</div>
                        </div>
                        {sessionId && mode === m && (
                          <svg width={15} height={15} viewBox="0 0 16 16" fill="none" aria-hidden>
                            <path
                              d="M3 8.5l3.5 3.5L13 5"
                              stroke="var(--ac-brand-500)"
                              strokeWidth="1.8"
                              strokeLinecap="round"
                            />
                          </svg>
                        )}
                      </button>
                    ))}
                  </div>
                </div>
                <div className={styles.hint}>
                  权限变更立即生效，仅影响当前会话。
                </div>
              </div>
            )}
            {section === 'appearance' && <AppearanceSection />}
          </div>
        </div>
      </div>
    </dialog>
  )
}

/** Provider 行列表 + 添加表单(§9.1 ModelsSection 的极简版)。 */
/** 供应商管理:列表 ↔ 编辑表单(字段对应 ProviderConfig,重启生效)。 */
function ProviderSection({
  current,
  items,
  readOnlyItems,
  scope,
  otherScope,
  onSave,
  onSaveOther,
}: {
  current?: { provider: string; model: string }
  items: Array<Record<string, unknown>>
  readOnlyItems: Array<Record<string, unknown>>
  scope: Scope
  otherScope: Scope
  onSave: (items: unknown[]) => Promise<boolean>
  onSaveOther: (items: unknown[]) => Promise<boolean>
}) {
  type Editing = { source: 'current' | 'other'; idx: number } | 'new'
  const [editing, setEditing] = useState<Editing | null>(null)
  const defaults = {max_concurrent:2,requests_per_minute:0,max_retries:5,retry_initial_seconds:2,retry_max_seconds:60,prioritize_main_agent:true,retry_enabled:true}
  const [limits, setLimits] = useState(defaults)
  const [testResult,setTestResult] = useState('')
  const [clearKey, setClearKey] = useState(false)
  const [form, setForm] = useState({
    name: '',
    protocol: 'openai-compat',
    base_url: '',
    model: '',
    api_key: '',
    max_output_tokens: '16384',
    context_window: '0',
    thinking: false,
  })
  const set = (k: string, v: string | boolean) => setForm((f) => ({ ...f, [k]: v }))

  const startEdit = (source: 'current' | 'other', idx: number | 'new') => {
    setTestResult('')
    const row = idx === 'new' ? null : (source==='current' ? items : readOnlyItems)[idx]
    setLimits({...defaults,...(row?.request_policy as Partial<typeof defaults>)})
    setClearKey(false)
    if (idx !== 'new') setEditing({ source, idx })
    else setEditing('new')
    if (idx === 'new') {
      setForm({
        name: '',
        protocol: 'openai-compat',
        base_url: '',
        model: '',
        api_key: '',
        max_output_tokens: '16384',
        context_window: '0',
        thinking: false,
      })
      return
    }
    const p = (source === 'current' ? items : readOnlyItems)[idx] as Record<string, unknown>
    setForm({
      name: String(p['name'] ?? ''),
      protocol: String(p['protocol'] ?? 'openai-compat'),
      base_url: String(p['base_url'] ?? ''),
      model: String(p['model'] ?? ''),
      api_key: '',
      max_output_tokens: String(p['max_output_tokens'] ?? 16384),
      context_window: String(p['context_window'] ?? 0),
      thinking: Boolean(p['thinking']),
    })
  }

  if (editing !== null) {
    const isNew = editing === 'new'
    const source = isNew ? 'current' : editing.source
    const originList = source === 'current' ? items : readOnlyItems
    const scopeLabel =
      source === 'current'
        ? scope === 'project' ? '项目' : '用户'
        : otherScope === 'project' ? '项目' : '用户'
    const original = isNew ? {} : originList[editing.idx]
    const error = !form.name.trim() || !form.model.trim() ? '请填写名称和模型名' :
      isNew && originList.some(item => item.name === form.name.trim()) ? '同一作用域中已有该供应商' :
      !validAddress(form.base_url) && !/^\$\{[A-Za-z_]\w*\}/.test(form.base_url) ? '请输入有效的 HTTP 或 HTTPS 地址' :
      !/^\d+$/.test(form.max_output_tokens) || Number(form.max_output_tokens) < 1 ? '输出上限必须为正整数' :
      !/^\d+$/.test(form.context_window) ? '上下文窗口必须为非负整数' : ''
    const persist = async (next: unknown[]) => {
      const success = await (source === 'current' ? onSave : onSaveOther)(next)
      if (success) setEditing(null)
    }
    const save = (testing=false) => {
      const entry: Record<string, unknown> = {
        ...original,
        request_policy:limits,
        name: form.name.trim(),
        protocol: form.protocol,
        base_url: form.base_url.trim(),
        model: form.model.trim(),
        ...(clearKey || form.api_key.trim() ? { api_key: clearKey ? '' : form.api_key.trim() } : {}),
        max_output_tokens: parseInt(form.max_output_tokens, 10) || 16384,
        context_window: parseInt(form.context_window, 10) || 0,
        thinking: form.thinking,
      }
      if(testing){
        setTestResult('连接中…')
        fetch('/api/provider-test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(entry)})
          .then(async r=>setTestResult(r.ok?'连接成功':(await r.json()).detail || '连接失败')).catch(()=>setTestResult('网络异常'))
        return
      }
      void persist(isNew ? [...originList, entry] : originList.map((p, j) => j === editing.idx ? entry : p))
    }
    return (
      <div>
        <button type="button" className={styles.backBtn} onClick={() => setEditing(null)}>
          ‹ 返回列表
        </button>
        <div className={styles.detailTitle}>
          {isNew ? '添加供应商' : `编辑 · ${form.name}`}
        </div>
        <div className={styles.formCard}>
          <div className={styles.formScope}>保存位置 · {scopeLabel}</div>
          <div className={styles.subhead}>基础信息</div>
          <div className={styles.fieldRow}>
            <div>
              <label className={styles.fieldLabel}>名称</label>
              <input
                className={styles.input}
                placeholder="如 deepseek"
                value={form.name}
                disabled={!isNew}
                onChange={(e) => set('name', e.target.value)}
              />
            </div>
            <div>
              <label className={styles.fieldLabel}>协议</label>
              <select
                className={styles.input}
                value={form.protocol}
                onChange={(e) => set('protocol', e.target.value)}
              >
                <option value="openai-compat">openai-compat</option>
                <option value="openai">openai</option>
                <option value="anthropic">anthropic</option>
              </select>
            </div>
          </div>
          <div className={styles.subhead}>模型与凭据</div>
          <label className={styles.fieldLabel}>接口地址 · base_url</label>
          <input
            className={styles.input}
            placeholder="如 https://api.deepseek.com"
            value={form.base_url}
            onChange={(e) => set('base_url', e.target.value)}
          />
          <label className={styles.fieldLabel}>模型名</label>
          <input
            className={styles.input}
            placeholder="如 deepseek-v4-flash"
            value={form.model}
            onChange={(e) => set('model', e.target.value)}
          />
          <label className={styles.fieldLabel}>API Key</label>
          <input
            className={styles.input}
            type="password"
            autoComplete="new-password"
            disabled={clearKey}
            placeholder={original.api_key ? '留空保留现有密钥，输入新密钥以替换' : '可选'}
            value={form.api_key}
            onChange={(e) => set('api_key', e.target.value)}
          />
          {!!original.api_key && <label className={styles.toggleRow}>
            清除已保存的密钥
            <input type="checkbox" checked={clearKey} onChange={e => setClearKey(e.target.checked)} />
          </label>}
          <div className={styles.subhead}>高级参数</div>
          <div className={styles.fieldRow}>
            <div>
              <label className={styles.fieldLabel}>最大输出 tokens</label>
              <input
                className={styles.input}
                type="number"
                min={1}
                value={form.max_output_tokens}
                onChange={(e) => set('max_output_tokens', e.target.value)}
              />
            </div>
            <div>
              <label className={styles.fieldLabel}>上下文窗口(0 = 默认 128k)</label>
              <input
                className={styles.input}
                type="number"
                min={0}
                value={form.context_window}
                onChange={(e) => set('context_window', e.target.value)}
              />
            </div>
          </div>
          <div className={styles.toggleRow}>
            <span className={styles.toggleLabel}>开启思考模式(thinking,模型需支持)</span>
            <input
              type="checkbox"
              checked={form.thinking}
              onChange={(e) => set('thinking', e.target.checked)}
            />
          </div>
          {error && <div className={styles.errorText}>{error}</div>}
          <details style={{margin:'12px 0'}}>
            <summary>高级请求设置</summary>
            {(Object.keys(defaults) as (keyof typeof defaults)[]).map((k,i)=>
              <label key={k} style={{display:'flex',justifyContent:'space-between',padding:'6px 0'}}>
              {['最大并发','每分钟请求数（0 不限）','最多重试次数','初始等待秒数','最大退避秒数','优先主 Agent','自动重试'][i]}
              {typeof limits[k]==='boolean'?<input type="checkbox" checked={Boolean(limits[k])} onChange={e=>setLimits({...limits,[k]:e.target.checked})}/>:
              <input type="number" min={0} style={{width:80}} value={Number(limits[k])} onChange={e=>setLimits({...limits,[k]:Number(e.target.value)})}/>}</label>)}
          </details>
          <div className={styles.editActions}>
            {!isNew && (
              <button
                type="button"
                className={styles.deleteBtn}
                onClick={() => {
                  if (window.confirm('确定删除供应商 ' + form.name + ' 吗？')) {
                    void persist(originList.filter((_, j) => j !== editing.idx))
                  }
                }}
              >
                删除
              </button>
            )}
            <button type="button" disabled={!!error || testResult==='连接中…'} onClick={()=>save(true)}>测试连接</button>
            <span>{testResult}</span>
            <span className={styles.spring} />
            <button type="button" className={styles.cancelBtn} onClick={() => setEditing(null)}>
              取消
            </button>
            <button
              type="button"
              className={styles.addBtn}
              disabled={!!error}
              onClick={()=>save()}
            >
              保存
            </button>
          </div>
        </div>
        <div className={styles.hint}>
          配置写入{scopeLabel}级 config.yaml，空闲会话立即生效。
        </div>
      </div>
    )
  }

  return (
    <div>
      {items.length === 0 && readOnlyItems.length > 0 && (
        <div className={styles.hint}>当前作用域暂无配置。下方条目来自{otherScope === 'user' ? '用户级' : '项目级'}配置，编辑后会写回原文件。</div>
      )}
      <div className={styles.listHeadRow}>
        <span className={styles.listHead}>{scope === 'project' ? '项目' : '用户'}级配置 · {items.length} 个</span>
        <button type="button" className={styles.addBtn} onClick={() => startEdit('current', 'new')}>
          + 添加供应商
        </button>
      </div>
      {items.length === 0 && readOnlyItems.length === 0 && (
        <div className={styles.emptyState}>
          <div className={styles.emptyTitle}>还没有配置供应商</div>
          <div className={styles.emptyDesc}>填写名称、协议、base_url 和模型名,保存后重启生效。</div>
        </div>
      )}
      {readOnlyItems.map((p, i) => (
        <button
          key={`ro-${i}`}
          type="button"
          className={`${styles.row} ${styles.rowClickable}`}
          onClick={() => startEdit('other', i)}
          title="点击编辑(写回其来源作用域文件)"
        >
          <div className={styles.rowMain}>
            <div className={styles.rowTitle}>
              {String(p['name'] ?? '')} · {String(p['model'] ?? '')}
            </div>
            <div className={styles.rowDesc}>
              {String(p['protocol'] ?? '')} · {String(p['base_url'] ?? '')}
            </div>
          </div>
          {current && current.provider === p.name && current.model === p.model &&
            (otherScope === 'project' || !items.length) && <span className={styles.tag} data-status="connected">当前使用</span>}
          <span className={styles.tag}>{otherScope === 'user' ? '用户级' : '项目级'}</span>
          <ChevronRight className={styles.rowChevron} size={16} />
        </button>
      ))}
      {items.map((p, i) => (
        <button
          key={i}
          type="button"
          className={`${styles.row} ${styles.rowClickable}`}
          onClick={() => startEdit('current', i)}
        >
          <div className={styles.rowMain}>
            <div className={styles.rowTitle}>
              {String(p['name'] ?? '')} · {String(p['model'] ?? '')}
            </div>
            <div className={styles.rowDesc}>
              {String(p['protocol'] ?? '')} · {String(p['base_url'] ?? '')}
            </div>
          </div>
          {current && current.provider === p.name && current.model === p.model &&
            (scope === 'project' || !readOnlyItems.length) && <span className={styles.tag} data-status="connected">当前使用</span>}
          <span className={styles.tag}>{sourceLabel(scope)}</span>
          <ChevronRight className={styles.rowChevron} size={16} />
        </button>
      ))}
      {items.length > 0 && (
        <div className={styles.hint}>点击条目可编辑。重启 ArchCode 后配置生效。</div>
      )}
    </div>
  )
}

interface McpStatus {
  servers: Array<{ name: string; status: 'idle' | 'connected' | 'failed'; tools: number }>
  pending_restart: string[]
}

function ConnectionBadge({ status, name }: { status: McpStatus | null | undefined; name: string }) {
  const server = status?.servers.find(item => item.name === name)
  const pending = status?.pending_restart?.includes(name)
  const text = status === null ? '状态不可用' : !status ? '正在查询' :
    pending ? '等待重启' : server?.status === 'connected' ? '已连接 · ' + server.tools + ' 个工具' :
    server?.status === 'failed' ? '连接失败' : '尚未连接'
  return <span className={styles.tag} data-status={pending ? 'pending' : server?.status}>{text}</span>
}

function DictFields({ label, rows, change }: { label: string; rows: Pair[]; change: (rows: Pair[]) => void }) {
  return (
    <>
      <div className={styles.fieldLabel}>{label}</div>
      {rows.map(([name, value], index) => (
        <div key={index} className={styles.entryRow}>
          <input className={styles.input} aria-label={label + '名称'} placeholder="名称" value={name}
            onChange={e => change(rows.map((pair, i) => i === index ? [e.target.value, value] : pair))} />
          <input className={styles.input} aria-label={label + '值'} placeholder="值" type="password"
            autoComplete="new-password" value={value}
            onChange={e => change(rows.map((pair, i) => i === index ? [name, e.target.value] : pair))} />
          <button data-dirty aria-label={'移除' + label} className={styles.closeBtn}
            onClick={() => change(rows.filter((_, i) => i !== index))}><X size={15} /></button>
        </div>
      ))}
      <button className={styles.inlineAction} data-dirty onClick={() => change([...rows, ['', '']])}>＋ 添加{label}</button>
    </>
  )
}

function McpSection({
  items, readOnlyItems, scope, otherScope, onSave, onSaveOther, status, refresh,
}: {
  items: Record<string, unknown>[]
  readOnlyItems: Record<string, unknown>[]
  scope: Scope
  otherScope: Scope
  onSave: (items: unknown[]) => Promise<boolean>
  onSaveOther: (items: unknown[]) => Promise<boolean>
  status?: McpStatus | null
  refresh: () => void
}) {
  const [editing, setEditing] = useState<{ target: Scope; index: number } | null>(null)
  const [form, setForm] = useState<Transport>()
  const update = (patch: Partial<Transport>) => setForm(previous => ({ ...previous!, ...patch }))
  const startEdit = (target: Scope, index: number) => {
    const item = (target === scope ? items : readOnlyItems)[index] ?? {}
    const pairs = (input: unknown): Pair[] => Object.entries(input ?? {}).map(([key, value]) => [key, String(value)])
    setForm({
      name: String(item.name ?? ''), type: item.url ? 'http' : 'stdio', url: String(item.url ?? ''),
      command: String(item.command ?? ''), args: (item.args as string[]) ?? [],
      env: pairs(item.env), headers: pairs(item.headers),
    })
    setEditing({ target, index })
  }
  const back = () => { setEditing(null); setForm(undefined) }
  if (editing && form) {
    const { target, index } = editing
    const source = target === scope ? items : readOnlyItems
    const save = target === scope ? onSave : onSaveOther
    const http = form.type === 'http'
    const error = !form.name.trim() ? '请填写服务器名称' :
      source.some((s, i) => i !== index && s.name === form.name.trim()) ? '同一作用域中已有该名称' :
      http && !validAddress(form.url) ? '请输入有效的 HTTP 或 HTTPS 地址' :
      !http && !form.command.trim() ? '请填写本地命令' : validatePairs(http ? form.headers : form.env, http)
    return (
      <div>
        <button className={styles.backBtn} onClick={back}>‹ 返回列表</button>
        <div className={styles.detailTitle}>{index < 0 ? '新建 MCP 服务器' : '编辑 · ' + form.name}</div>
        <div className={styles.formCard}>
          <div className={styles.formScope}>保存位置 · {sourceLabel(target)} config.yaml</div>
          <div className={styles.fieldRow}>
            <label className={styles.fieldLabel}>名称
              <input className={styles.input} placeholder="如 ocr-tool" value={form.name} onChange={e => update({ name: e.target.value })} />
            </label>
            <label className={styles.fieldLabel}>连接方式
              <select className={styles.input} value={form.type} onChange={e => update({ type: e.target.value })}>
                <option value="stdio">stdio · 本地命令</option>
                <option value="http">HTTP · 远程服务</option>
              </select>
            </label>
          </div>
          {http ? (
            <>
              <label className={styles.fieldLabel}>URL
                <input className={styles.input} value={form.url} placeholder="https://example.com/mcp"
                  onChange={e => update({ url: e.target.value })} />
              </label>
              <DictFields label="请求头" rows={form.headers} change={headers => update({ headers })} />
            </>
          ) : (
            <>
              <label className={styles.fieldLabel}>命令
                <input className={styles.input} placeholder="如 python" value={form.command} onChange={e => update({ command: e.target.value })} />
              </label>
              <div className={styles.fieldLabel}>参数 · 每行一个，保留空格</div>
              {form.args.map((arg, index) => (
                <div className={styles.entryRow} key={index}>
                  <input className={styles.input} aria-label={'参数 ' + (index + 1)} value={arg}
                    onChange={e => update({ args: form.args.map((a, i) => i === index ? e.target.value : a) })} />
                  <button className={styles.closeBtn} data-dirty aria-label="移除参数"
                    onClick={() => update({ args: form.args.filter((_, i) => i !== index) })}><X size={15} /></button>
                </div>
              ))}
              <button className={styles.inlineAction} data-dirty onClick={() => update({ args: [...form.args, ''] })}>＋ 添加参数</button>
              <DictFields label="环境变量" rows={form.env} change={env => update({ env })} />
            </>
          )}
          {error && <div className={styles.errorText}>{error}</div>}
          <div className={styles.editActions}>
            {index >= 0 && <button className={styles.deleteBtn} onClick={async () => {
              if (window.confirm('确定删除 ' + source[index].name + ' 吗？') && await save(source.filter((_, i) => i !== index))) back()
            }}>删除</button>}
            <span className={styles.spring} />
            <button className={styles.cancelBtn} onClick={back}>取消</button>
            <button className={styles.addBtn} disabled={!!error} onClick={async () => {
              const next = source.slice()
              next[index < 0 ? next.length : index] = mcpEntry(source[index] ?? {}, form)
              if (await save(next)) back()
            }}>保存</button>
          </div>
        </div>
        <div className={styles.hint}>保存后重启 ArchCode 生效。切换连接方式会清除另一种方式的字段。</div>
      </div>
    )
  }

  return (
    <div>
      <div className={styles.listHeadRow}>
        <button className={styles.inlineAction} onClick={refresh}><RefreshCw size={13} /> 刷新状态</button>
        <button className={styles.addBtn} onClick={() => startEdit(scope, -1)}>＋ 新建</button>
      </div>
      {!items.length && !readOnlyItems.length && <div className={styles.emptyState}>还没有配置 MCP 服务器</div>}
      {[scope, otherScope].map(target => (target === scope ? items : readOnlyItems).map((entry, i) => {
        const name = String(entry.name)
        const hidden = target === 'user' && (scope === 'project' ? items : readOnlyItems).length > 0
        return (
          <button key={target + i} className={styles.row + ' ' + styles.rowClickable} onClick={() => startEdit(target, i)}>
            <div className={styles.rowMain}>
              <div className={styles.rowTitle}>{name}</div>
              <div className={styles.rowDesc}>{sourceLabel(target)} · {entry.url ? 'HTTP' : 'stdio · ' + entry.command}</div>
            </div>
            {hidden ? <span className={styles.tag}>项目配置已覆盖</span> : <ConnectionBadge name={name} status={status} />}
            <ChevronRight className={styles.rowChevron} size={16} />
          </button>
        )
      }))}
      <div className={styles.hint}>状态来自当前工作区。编辑写回来源文件，重启 ArchCode 后生效。</div>
    </div>
  )
}

function sourceLabel(source: string): string {
  if (source === 'user') return '用户级'
  if (source === 'project') return '项目级'
  if (source === 'builtin') return '内置'
  return source
}

/** 详情视图:技能(描述全文/来源/类型/文件路径 + 复制)。 */
function SkillDetail({
  skill,
  onBack,
}: {
  skill: { name: string; description: string; source: string; path: string; is_directory: boolean }
  onBack: () => void
}) {
  return (
    <div>
      <button type="button" className={styles.backBtn} onClick={onBack}>
        ‹ 返回列表
      </button>
      <div className={styles.detailTitle}>/{skill.name}</div>
      <div className={styles.detailGrid}>
        <span className={styles.detailLabel}>描述</span>
        <span className={styles.detailValue}>{skill.description || '(无描述)'}</span>
        <span className={styles.detailLabel}>来源</span>
        <span className={styles.detailValue}>{sourceLabel(skill.source)}</span>
        <span className={styles.detailLabel}>类型</span>
        <span className={styles.detailValue}>{skill.is_directory ? '目录型技能' : '单文件技能'}</span>
        <span className={styles.detailLabel}>文件路径</span>
        <span className={styles.detailValue}>
          <code className={styles.mono}>{skill.path}</code>
          <CopyMini text={skill.path} />
        </span>
      </div>
      <div className={styles.hint}>
        编辑技能请修改对应 SKILL.md 文件,保存后点击右上角的重载按钮使配置生效。
      </div>
    </div>
  )
}

/** 详情视图:子 agent 定义(内置只读 + "复制为项目级/用户级"遮蔽入口)。 */
function AgentDetail({
  agent,
  scope,
  onBack,
  onClone,
}: {
  agent: AgentDefInfo
  scope: Scope
  onBack: () => void
  onClone: (target: Scope) => void
}) {
  return (
    <div>
      <button type="button" className={styles.backBtn} onClick={onBack}>
        ‹ 返回列表
      </button>
      <div className={styles.detailTitle}>{agent.agent_type}</div>
      <div className={styles.detailGrid}>
        <span className={styles.detailLabel}>选用依据</span>
        <span className={styles.detailValue}>{agent.when_to_use || '(无描述)'}</span>
        <span className={styles.detailLabel}>来源</span>
        <span className={styles.detailValue}>{sourceLabel(agent.source)}</span>
        <span className={styles.detailLabel}>模型</span>
        <span className={styles.detailValue}>
          {agent.model && agent.model !== 'inherit' ? agent.model : '沿用主对话模型'}
        </span>
        <span className={styles.detailLabel}>轮次预算</span>
        <span className={styles.detailValue}>最多 {agent.max_turns} 轮</span>
        <span className={styles.detailLabel}>权限模式</span>
        <span className={styles.detailValue}>{agent.permission_mode}</span>
        <span className={styles.detailLabel}>运行方式</span>
        <span className={styles.detailValue}>{agent.background ? '后台运行' : '前台(阻塞)'}</span>
        <span className={styles.detailLabel}>工具白名单</span>
        <span className={styles.detailValue}>
          {agent.tools.length > 0 ? agent.tools.join('、') : '不限制(全部工具)'}
        </span>
        {agent.disallowed_tools.length > 0 && (
          <>
            <span className={styles.detailLabel}>禁用工具</span>
            <span className={styles.detailValue}>{agent.disallowed_tools.join('、')}</span>
          </>
        )}
        {agent.path && (
          <>
            <span className={styles.detailLabel}>文件路径</span>
            <span className={styles.detailValue}>
              <code className={styles.mono}>{agent.path}</code>
              <CopyMini text={agent.path} />
            </span>
          </>
        )}
      </div>
      {agent.source === 'builtin' && (
        <div className={styles.cloneRow}>
          <span className={styles.cloneLabel}>内置定义不可直接改,可复制一份来遮蔽:</span>
          <button type="button" className={styles.cloneBtn} onClick={() => onClone('project')}>
            复制为项目级
          </button>
          <button type="button" className={styles.cloneBtn} onClick={() => onClone('user')}>
            复制为用户级
          </button>
        </div>
      )}
      <div className={styles.hint}>
        修改定义请编辑对应 Markdown 文件,或复制一份自定义,保存后点击右上角的重载按钮使配置生效。
      </div>
    </div>
  )
}

/** 复制小按钮(路径旁,带成功态)。 */
function CopyMini({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      className={styles.copyMini}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setCopied(true)
          window.setTimeout(() => setCopied(false), 1500)
        } catch {
          /* 剪贴板不可用时静默 */
        }
      }}
    >
      {copied ? '已复制' : '复制'}
    </button>
  )
}

/** 新建/编辑子 agent:表单字段严格对应 AgentDef 的 frontmatter + 正文。 */
function AgentEditForm({
  initial,
  scope,
  workspace,
  onSaved,
  onBack,
}: {
  initial: AgentDefInfo | null
  scope: string
  workspace: string
  onSaved: (msg: string) => void
  onBack: () => void
}) {
  const isNew = initial === null
  const [name, setName] = useState(initial?.agent_type ?? '')
  const [whenToUse, setWhenToUse] = useState(initial?.when_to_use ?? '')
  const [systemPrompt, setSystemPrompt] = useState(initial?.system_prompt ?? '')
  const [tools, setTools] = useState((initial?.tools ?? []).join(', '))
  const [disallowed, setDisallowed] = useState((initial?.disallowed_tools ?? []).join(', '))
  const [model, setModel] = useState(
    initial?.model && initial.model !== 'inherit' ? initial.model : '',
  )
  const [maxTurns, setMaxTurns] = useState(String(initial?.max_turns ?? 50))
  const [perm, setPerm] = useState(initial?.permission_mode ?? 'default')
  const [background, setBackground] = useState(initial?.background ?? false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const nameValid = /^[A-Za-z][A-Za-z0-9_-]{1,63}$/.test(name.trim())
  const canSave = nameValid && whenToUse.trim() !== '' && systemPrompt.trim() !== ''

  const save = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await api.saveAgent(workspace, scope, {
        agent_type: name.trim(),
        when_to_use: whenToUse.trim(),
        system_prompt: systemPrompt.trim(),
        tools: tools.split(',').map((s) => s.trim()).filter(Boolean),
        disallowed_tools: disallowed.split(',').map((s) => s.trim()).filter(Boolean),
        model: model.trim(),
        max_turns: Number(maxTurns) || 50,
        permission_mode: perm,
        background,
      })
      onSaved(`已写入 ${res.path},重启 ArchCode 后生效`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setBusy(false)
    }
  }

  const remove = async () => {
    if (!initial) return
    if (!window.confirm(`删除子 agent 定义 "${initial.agent_type}"?`)) return
    setBusy(true)
    setError('')
    try {
      await api.deleteAgent(workspace, scope, initial.agent_type)
      onSaved(`已删除 ${initial.agent_type},重启 ArchCode 后生效`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setBusy(false)
    }
  }

  return (
    <div>
      <button type="button" className={styles.backBtn} onClick={onBack}>
        ‹ 返回列表
      </button>
      <div className={styles.detailTitle}>{isNew ? '新建子 Agent' : `编辑 · ${initial!.agent_type}`}</div>
      <div className={styles.formCard}>
        <div className={styles.formScope}>保存位置 · {scope === 'project' ? '项目' : '用户'}</div>
        <div className={styles.fieldRow}>
          <div>
            <label className={styles.fieldLabel}>名称</label>
            <input
              className={styles.input}
              placeholder="如 code-reviewer(字母开头)"
              value={name}
              disabled={!isNew}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div>
            <label className={styles.fieldLabel}>轮次预算</label>
            <input
              className={styles.input}
              type="number"
              min={1}
              max={500}
              value={maxTurns}
              onChange={(e) => setMaxTurns(e.target.value)}
            />
          </div>
          <div>
            <label className={styles.fieldLabel}>权限模式</label>
            <select className={styles.input} value={perm} onChange={(e) => setPerm(e.target.value)}>
              <option value="default">default</option>
              <option value="acceptEdits">acceptEdits</option>
              <option value="dontAsk">dontAsk</option>
            </select>
          </div>
        </div>
        <label className={styles.fieldLabel}>描述(选用依据,展示给主模型)</label>
        <input
          className={styles.input}
          placeholder="何时应该使用这个子 agent"
          value={whenToUse}
          onChange={(e) => setWhenToUse(e.target.value)}
        />
        <label className={styles.fieldLabel}>模型</label>
        <input
          className={styles.input}
          placeholder="留空沿用主对话模型"
          value={model}
          onChange={(e) => setModel(e.target.value)}
        />
        <div className={styles.fieldRow2}>
          <div>
            <label className={styles.fieldLabel}>工具白名单</label>
            <input
              className={styles.input}
              placeholder="逗号分隔,留空 = 全部工具"
              value={tools}
              onChange={(e) => setTools(e.target.value)}
            />
          </div>
          <div>
            <label className={styles.fieldLabel}>禁用工具</label>
            <input
              className={styles.input}
              placeholder="逗号分隔,可留空"
              value={disallowed}
              onChange={(e) => setDisallowed(e.target.value)}
            />
          </div>
        </div>
        <label className={styles.fieldLabel}>运行方式</label>
        <select
          className={styles.input}
          value={background ? 'bg' : 'fg'}
          onChange={(e) => setBackground(e.target.value === 'bg')}
        >
          <option value="fg">前台(阻塞主对话)</option>
          <option value="bg">后台运行</option>
        </select>
        <label className={styles.fieldLabel}>系统提示词(该子 agent 的身份与规则)</label>
        <textarea
          className={styles.input}
          rows={8}
          placeholder="描述这个子 agent 的角色、边界和规则..."
          value={systemPrompt}
          onChange={(e) => setSystemPrompt(e.target.value)}
        />
        {error && <div className={styles.errorText}>{error}</div>}
        <div className={styles.editActions}>
          {!isNew && (
            <button type="button" className={styles.deleteBtn} disabled={busy} onClick={remove}>
              删除
            </button>
          )}
          <span className={styles.spring} />
          <button type="button" className={styles.cancelBtn} onClick={onBack}>
            取消
          </button>
          <button
            type="button"
            className={styles.addBtn}
            disabled={!canSave || busy}
            onClick={save}
          >
            保存
          </button>
        </div>
      </div>
      <div className={styles.hint}>
        同名的自定义代理会覆盖内置版本。保存后点击右上角的重载按钮使配置生效。
      </div>
    </div>
  )
}

/** hook 常量(与 archcode/hooks/models.py 的合法值同步)。 */
const HOOK_EVENTS: Array<[string, string]> = [
  ['session_start', '会话开始'],
  ['turn_start', '轮次开始'],
  ['pre_tool_use', '工具执行前'],
  ['permission_request', '权限询问时'],
  ['post_tool_use', '工具执行后'],
  ['post_tool_use_failure', '工具执行失败'],
  ['turn_end', '轮次结束'],
  ['session_end', '会话结束'],
]
const HOOK_GATE_EVENTS = new Set(['pre_tool_use', 'permission_request'])
const HOOK_EXECUTORS: Array<[string, string]> = [
  ['command', '命令(本地进程)'],
  ['prompt', '注入提示'],
  ['http', 'HTTP 请求'],
  ['agent', '子 agent'],
]
const HOOK_MAIN_FIELD: Record<string, string> = {
  command: 'command',
  prompt: 'message',
  http: 'url',
  agent: 'prompt',
}

function HookRow({ hook, index, edit }: { hook: Record<string, unknown>; index: number; edit: () => void }) {
  const action = (hook.action ?? {}) as Record<string, unknown>
  const type = String(action.type ?? '')
  const body = String(action[HOOK_MAIN_FIELD[type]] ?? '')
  const [expanded, setExpanded] = useState(false)
  const [feedback, setFeedback] = useState('')
  const name = String(hook.id || '钩子 ' + (index + 1))
  return (
    <div className={styles.hook}>
      <button className={styles.hookHeader} onClick={edit}>
        <span className={styles.rowTitle}>{name}</span>
        <span className={styles.spring} />
        {!!hook.reject && <span className={styles.tag} data-status="failed">拒绝执行</span>}
        {!!hook.once && <span className={styles.tag}>仅一次</span>}
        {!!hook.async && <span className={styles.tag}>异步</span>}
        <ChevronRight size={15} />
      </button>
      <button className={styles.ruleDetail} aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <span>{HOOK_EXECUTORS.find(([key]) => key === type)?.[1] || type}</span><code>{body}</code>
        <span>触发条件</span><code>{String(hook.if || '总是触发')}</code>
      </button>
      <div className={styles.hookTools}>
        <button onClick={() => setExpanded(!expanded)}>{expanded ? '收起' : '展开详情'}</button>
        <button onClick={async () => {
          try {
            await navigator.clipboard.writeText([body, hook.if].filter(Boolean).join('\n'))
            setFeedback('已复制')
          } catch { setFeedback('复制失败') }
        }}>{feedback || '复制内容与条件'}</button>
        <button className={styles.inlineAction} onClick={edit}>编辑</button>
      </div>
    </div>
  )
}

function HookEditForm({
  hooks,
  editing,
  scope,
  onSave,
  onBack,
}: {
  hooks: Array<Record<string, unknown>>
  editing: number | 'new'
  scope: string
  onSave: (items: Array<Record<string, unknown>>) => void
  onBack: () => void
}) {
  const isNew = editing === 'new'
  const orig: Record<string, unknown> = isNew ? {} : (hooks[editing as number] ?? {})
  const origAction = (orig['action'] as Record<string, unknown>) ?? {}
  const [event, setEvent] = useState(String(orig['event'] ?? 'pre_tool_use'))
  const [actionType, setActionType] = useState(String(origAction['type'] ?? 'command'))
  const [mainValue, setMainValue] = useState(
    String(origAction[HOOK_MAIN_FIELD[String(origAction['type'] ?? 'command')] ?? 'command'] ?? ''),
  )
  const [condition, setCondition] = useState(String(orig['if'] ?? ''))
  const [reject, setReject] = useState(Boolean(orig['reject']))
  const [once, setOnce] = useState(Boolean(orig['once']))
  const [asyncExec, setAsyncExec] = useState(Boolean(orig['async']))
  const [timeout, setTimeoutSec] = useState(String(origAction['timeout'] ?? 60))
  const [name, setName] = useState(String(orig.id ?? ''))
  const error = name.trim() && hooks.some((h, index) => index !== editing && h.id === name.trim())
    ? '已有同名钩子' : !mainValue.trim() ? '请填写操作内容' :
    actionType === 'http' && !validAddress(mainValue) ? '请输入 HTTP 或 HTTPS 地址' :
    !/^[1-9]\d*$/.test(timeout) ? '超时必须为正整数' : ''
  const gate = HOOK_GATE_EVENTS.has(event)
  const mainField = HOOK_MAIN_FIELD[actionType]
  const canSave = !error

  const switchEvent = (next: string) => {
    setEvent(next)
    if (!HOOK_GATE_EVENTS.has(next)) setReject(false)
    if (HOOK_GATE_EVENTS.has(next) || actionType === 'prompt') setAsyncExec(false)
  }
  const switchActionType = (next: string) => {
    setActionType(next)
    setMainValue(String(origAction[HOOK_MAIN_FIELD[next]] ?? ''))
    if (next === 'prompt') setAsyncExec(false)
  }

  const save = () => {
    if (!canSave) return
    const action: Record<string, unknown> = {
      ...(origAction.type === actionType ? origAction : {}),
      type: actionType,
      [mainField]: mainValue.trim(),
      timeout: parseInt(timeout, 10) || 60,
    }
    const entry: Record<string, unknown> = { ...orig, event, action }
    if (name.trim()) entry.id = name.trim()
    else delete entry.id
    if (condition.trim()) entry['if'] = condition.trim()
    else delete entry['if']
    if (reject) entry['reject'] = true
    else delete entry['reject']
    if (once) entry['once'] = true
    else delete entry['once']
    if (asyncExec) entry['async'] = true
    else delete entry['async']
    delete entry['__source__']
    const items = isNew
      ? [...hooks, entry]
      : hooks.map((h, j) => (j === editing ? entry : h))
    onSave(items)
  }

  return (
    <div>
      <button type="button" className={styles.backBtn} onClick={onBack}>
        ‹ 返回列表
      </button>
      <div className={styles.detailTitle}>{isNew ? '新建钩子' : `编辑 · ${String(orig['id'] ?? event)}`}</div>
      <div className={styles.formCard}>
        <div className={styles.formScope}>保存位置 · {scope === 'project' ? '项目' : '用户'}</div>
        <label className={styles.fieldLabel}>名称
          <input className={styles.input} value={name} placeholder="可选，例如 auto-format" onChange={e => setName(e.target.value)} />
        </label>
        <div className={styles.fieldRow}>
          <div>
            <label className={styles.fieldLabel}>事件</label>
            <select className={styles.input} value={event} onChange={(e) => switchEvent(e.target.value)}>
              {HOOK_EVENTS.map(([v, label]) => (
                <option key={v} value={v}>
                  {v}({label})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className={styles.fieldLabel}>执行方式</label>
            <select
              className={styles.input}
              value={actionType}
              onChange={(e) => switchActionType(e.target.value)}
            >
              {HOOK_EXECUTORS.map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
            </select>
          </div>
        </div>
        <label className={styles.fieldLabel}>
          {actionType === 'command'
            ? '命令'
            : actionType === 'http'
              ? 'URL'
              : actionType === 'prompt'
                ? '注入的提示内容'
                : '子 agent 任务提示词'}
        </label>
        {actionType === 'prompt' || actionType === 'agent' ? (
          <textarea
            className={styles.input}
            rows={3}
            value={mainValue}
            onChange={(e) => setMainValue(e.target.value)}
          />
        ) : (
          <input
            className={styles.input}
            placeholder={actionType === 'command' ? "例如 uv run .archcode/hooks/check.py" : '例如 http://127.0.0.1:9000/hook'}
            value={mainValue}
            onChange={(e) => setMainValue(e.target.value)}
          />
        )}
        <label className={styles.fieldLabel}>条件(if 表达式,可选)</label>
        <input
          className={styles.input}
          placeholder={`例如 tool == "Bash"，留空则总是触发`}
          value={condition}
          onChange={(e) => setCondition(e.target.value)}
        />
        <div className={styles.toggleRow}>
          <span className={styles.toggleLabel}>拒绝执行(reject,仅 {[...HOOK_GATE_EVENTS].join(' / ')})</span>
          <input
            type="checkbox"
            checked={reject}
            disabled={!gate}
            onChange={(e) => setReject(e.target.checked)}
          />
        </div>
        <div className={styles.toggleRow}>
          <span className={styles.toggleLabel}>仅触发一次(once)</span>
          <input type="checkbox" checked={once} onChange={(e) => setOnce(e.target.checked)} />
        </div>
        <div className={styles.toggleRow}>
          <span className={styles.toggleLabel}>异步执行(async,gate 事件与注入提示不可用)</span>
          <input
            type="checkbox"
            checked={asyncExec}
            disabled={gate || actionType === 'prompt'}
            onChange={(e) => setAsyncExec(e.target.checked)}
          />
        </div>
        <div className={styles.fieldRow}>
          <div>
            <label className={styles.fieldLabel}>超时(秒)</label>
            <input
              className={styles.input}
              type="number"
              min={1}
              value={timeout}
              onChange={(e) => setTimeoutSec(e.target.value)}
            />
          </div>
        </div>
        {error && <div className={styles.errorText}>{error}</div>}
        <div className={styles.editActions}>
          {!isNew && <button className={styles.deleteBtn} onClick={() => {
            if (window.confirm('确定删除此钩子吗？')) onSave(hooks.filter((_, i) => i !== editing))
          }}>删除</button>}
          <span className={styles.spring} />
          <button type="button" className={styles.cancelBtn} onClick={onBack}>
            取消
          </button>
          <button
            type="button"
            className={styles.addBtn}
            disabled={!canSave}
            onClick={save}
          >
            保存
          </button>
        </div>
      </div>
      <div className={styles.hint}>
        保存仅更新当前作用域的 hooks 列表。点击右上角的重载按钮使配置生效。
      </div>
    </div>
  )
}

function AppearanceSection() {
  const [prefs, setPrefs] = useState(getAppearance)
  const [saved, setSaved] = useState(true)
  function update(change: Partial<Appearance>) {
    const next = { ...prefs, ...change }
    setPrefs(next)
    setSaved(setAppearance(next))
  }

  return (
    <>
      <div className={styles.themes}>
        {([['light', '浅色'], ['dark', '深色'], ['system', '跟随系统']] as const).map(([id, name]) => (
          <button key={id} aria-pressed={prefs.theme === id} onClick={() => update({ theme: id })}>
            <span aria-hidden className={styles.preview} data-preview={id}>
              <i /><i /><i />
            </span>
            <span>{name} {prefs.theme === id && <Check size={15} />}</span>
          </button>
        ))}
      </div>
      <div className={styles.prefRow}>
        强调色
        <div className={styles.swatches}>
          {(Object.keys(accents) as Array<Appearance['accent']>).map(accent => (
            <button key={accent} title={accents[accent][0]} aria-label={accents[accent][0]}
              aria-pressed={prefs.accent === accent} style={{ background: accents[accent][2] }}
              onClick={() => update({ accent })}>
              {prefs.accent === accent && <Check size={14} strokeWidth={3} />}
            </button>
          ))}
        </div>
      </div>
      {([['fontSize', '界面字号', [14, 15, 16, 17, 18]], ['codeSize', '代码字号', [12, 13, 14, 15, 16, 17, 18]]] as const).map(([key, label, sizes]) => (
        <label key={key} className={styles.prefRow}>{label}
          <select value={prefs[key]} onChange={e => update({ [key]: Number(e.target.value) })}>
            {sizes.map(size => <option key={size} value={size}>{size} px</option>)}
          </select>
        </label>
      ))}
      <label className={styles.prefRow}>代码字体
        <select value={prefs.codeFont} onChange={e => update({ codeFont: e.target.value as Appearance['codeFont'] })}>
          {Object.entries(codeFonts).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select>
      </label>
      <div className={styles.sample}><code><span>const</span> project = "ArchCode"</code></div>
      <div className={styles.prefRow}>界面密度
        <div className={styles.segment}>
          {(['normal', 'compact'] as const).map(density => (
            <button key={density} aria-pressed={prefs.density === density} onClick={() => update({ density })}>
              {density === 'normal' ? '舒适' : '紧凑'}
            </button>
          ))}
        </div>
      </div>
      <label className={styles.prefRow}>减少动态效果
        <input type="checkbox" role="switch" checked={prefs.motion === 'reduced'}
          onChange={e => update({ motion: e.target.checked ? 'reduced' : 'auto' })} />
      </label>
      {!saved && <div role="status" className={styles.errorText}>无法写入浏览器存储，本次更改仅在当前页面生效。</div>}
      <button className={styles.reset} onClick={() => update(defaults)}>恢复默认外观</button>
    </>
  )
}
