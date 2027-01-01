import { useMemo, useState } from 'react'
import { Cable, Check, ChevronDown, ChevronRight, CircleAlert, Globe, Plus, RefreshCw, Terminal } from 'lucide-react'
import { jsonFetch } from '../../api'
import { mcpEntry, validatePairs, validAddress, type Pair, type Transport } from '../settingsLogic'
import styles from '../SettingsPanel.module.css'
import { GearButton, Group, Modal, Row, Scope, StateView, Toggle, useSettingsUi } from './common'

export interface McpServerStatus {
  name: string
  status: 'idle' | 'connected' | 'failed' | 'disabled'
  tools: number
  tool_names?: string[]
  error?: string
  enabled?: boolean
  transport?: string
  pending?: boolean
}
export interface McpStatus {
  servers: McpServerStatus[]
  pending_restart: string[]
}

function maskUrl(raw: string): string {
  try {
    const u = new URL(raw)
    u.searchParams.forEach((_, k) => {
      if (/key|token|secret|password|auth/i.test(k)) u.searchParams.set(k, '***')
    })
    return u.toString()
  } catch {
    return raw.replace(/(token|key|secret)=([^&\s]+)/gi, '$1=***')
  }
}

function DictFields({ label, rows, change }: { label: string; rows: Pair[]; change: (rows: Pair[]) => void }) {
  const ui = useSettingsUi()
  return (
    <div style={{ marginTop: 8 }}>
      <div className={styles.fieldLabel}>{label}</div>
      {rows.map(([name, value], index) => (
        <div key={index} className={styles.entryRow}>
          <input className={styles.input} aria-label={`${label}名称 ${index + 1}`} placeholder="名称" value={name}
            onChange={e => { change(rows.map((p, i) => i === index ? [e.target.value, value] : p)); ui.markDirty(true) }} />
          <input className={styles.input} aria-label={`${label}值 ${index + 1}`} placeholder="值" type="password" autoComplete="new-password" value={value}
            onChange={e => { change(rows.map((p, i) => i === index ? [name, e.target.value] : p)); ui.markDirty(true) }} />
          <button type="button" aria-label={`移除${label}${index + 1}`} className={styles.iconBtn} onClick={() => { change(rows.filter((_, i) => i !== index)); ui.markDirty(true) }}>×</button>
        </div>
      ))}
      <button type="button" className={styles.inlineAction} onClick={() => { change([...rows, ['', '']]); ui.markDirty(true) }}>＋ 添加{label}</button>
    </div>
  )
}

export function McpSection({
  items,
  readOnlyItems,
  scope,
  otherScope,
  onSaveScope,
  status,
  refresh,
}: {
  items: Record<string, unknown>[]
  readOnlyItems: Record<string, unknown>[]
  scope: Scope
  otherScope: Scope
  onSaveScope: (target: Scope, items: unknown[]) => Promise<boolean>
  status: McpStatus | null
  refresh: () => void
}) {
  const ui = useSettingsUi()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('全部')
  const [expanded, setExpanded] = useState<string | null>(null)
  const [editing, setEditing] = useState<{ target: Scope; index: number } | null>(null)
  const [form, setForm] = useState<(Transport & { enabled: boolean }) | null>(null)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [testBusy, setTestBusy] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; text: string; tools?: string[] }>>({})
  const [showImport, setShowImport] = useState(false)
  const [importText, setImportText] = useState('{\n  "mcpServers": {\n    "local-docs": {\n      "command": "uvx",\n      "args": ["docs-server"]\n    }\n  }\n}')
  const [importScope, setImportScope] = useState<Scope>(scope)
  const [preview, setPreview] = useState<{
    ok: boolean
    items: Array<{ config: Record<string, unknown>; transport: string; errors: string[] }>
    errors: Array<{ name: string; message: string }>
    warnings: string[]
  } | null>(null)
  const [importBusy, setImportBusy] = useState(false)
  const [importError, setImportError] = useState('')

  const update = (patch: Partial<Transport & { enabled: boolean }>) => {
    setForm(prev => prev ? { ...prev, ...patch } : prev)
    ui.markDirty(true)
  }
  const startEdit = (target: Scope, index: number) => {
    const item = (target === scope ? items : readOnlyItems)[index] ?? {}
    const pairs = (input: unknown): Pair[] => Object.entries((input as Record<string, unknown>) ?? {}).map(([k, v]) => [k, String(v)])
    setForm({
      name: String(item.name ?? ''), type: item.url ? 'http' : 'stdio', url: String(item.url ?? ''),
      command: String(item.command ?? ''), args: (item.args as string[]) ?? [],
      env: pairs(item.env), headers: pairs(item.headers), enabled: index < 0 ? false : item.enabled !== false,
    })
    setConfirmDelete(false)
    setEditing({ target, index })
    ui.markDirty(false)
  }
  const closeEdit = () => {
    if (ui.dirty.current && !window.confirm('有未保存的服务器修改，确定放弃吗？')) return
    ui.markDirty(false)
    setEditing(null)
    setForm(null)
  }

  const toggleEnabled = async (target: Scope, index: number, enabled: boolean) => {
    const source = target === scope ? items : readOnlyItems
    const next = source.map((it, i) => i === index ? { ...it, enabled } : it)
    const ok = await onSaveScope(target, next)
    if (ok) {
      refresh()
      ui.setSaveState({ restart: true, pending: true })
    }
  }

  const runTest = async (key: string, cfg: Record<string, unknown>) => {
    setTestBusy(key)
    try {
      const r = await jsonFetch<{ ok: boolean; tools: string[]; error: string }>('/api/mcp/test', {
        method: 'POST', body: JSON.stringify({ config: cfg }),
      })
      setTestResults(prev => ({ ...prev, [key]: { ok: r.ok, text: r.ok ? `临时连接成功，发现 ${r.tools.length} 个工具（测试后已关闭连接）` : r.error, tools: r.tools } }))
    } catch (e) {
      setTestResults(prev => ({ ...prev, [key]: { ok: false, text: e instanceof Error ? e.message : String(e) } }))
    } finally {
      setTestBusy(null)
    }
  }

  const runImportPreview = async () => {
    setImportError('')
    setImportBusy(true)
    try {
      const r = await jsonFetch<typeof preview>('/api/mcp/import-preview', {
        method: 'POST', body: JSON.stringify({ text: importText, scope: importScope, workspace: ui.workspace }),
      })
      setPreview(r)
    } catch (e) {
      setPreview(null)
      setImportError(e instanceof Error ? e.message : String(e))
    } finally {
      setImportBusy(false)
    }
  }

  const confirmImport = async () => {
    if (!preview?.ok || !preview.items.length) return
    const targetList = (importScope === scope ? items : readOnlyItems).slice()
    for (const row of preview.items) targetList.push(row.config)
    setImportBusy(true)
    const ok = await onSaveScope(importScope, targetList)
    setImportBusy(false)
    if (ok) {
      setShowImport(false)
      setPreview(null)
      refresh()
      ui.notify(`已添加 ${preview.items.length} 个服务（默认禁用，未启动进程）。启用后需重启 ArchCode 生效。`)
      ui.setSaveState({ restart: true, pending: true })
    }
  }

  const projectItems = scope === 'project' ? items : readOnlyItems
  const q = query.trim().toLowerCase()

  const matches = (entry: Record<string, unknown>) => {
    const name = String(entry.name ?? '')
    if (q && !`${name} ${entry.command ?? ''} ${entry.url ?? ''}`.toLowerCase().includes(q)) return false
    if (filter === '已禁用' && entry.enabled !== false) return false
    return true
  }

  const renderRow = (target: Scope, entry: Record<string, unknown>, index: number) => {
    const name = String(entry.name ?? '')
    const enabled = entry.enabled !== false
    const key = `${target}:${index}:${name}`
    const server = status?.servers.find(s => s.name === name)
    const overridden = target === 'user' && projectItems.length > 0
    const pending = status?.pending_restart?.includes(name) || server?.pending
    let stateText = ''
    let tone: 'ok' | 'warn' | 'error' | undefined
    if (!enabled) stateText = '已禁用'
    else if (server?.status === 'connected') { stateText = `已连接 · ${server.tools} 工具`; tone = 'ok' }
    else if (server?.status === 'failed') { stateText = '连接失败'; tone = 'error' }
    else stateText = '未连接'
    const isOpen = expanded === key
    return (
      <div className={styles.unit} key={key}>
        <div className={`${styles.row} ${!enabled || overridden ? styles.dim : ''}`}>
          <button type="button" className={styles.open} onClick={() => setExpanded(isOpen ? null : key)} aria-expanded={isOpen}>
            <span style={{ color: 'var(--ac-label-tertiary)', display: 'inline-flex' }}>{isOpen ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</span>
            <span className={styles.avatar} style={{ '--tint': entry.url ? '#7cafff' : '#69ce9e' } as Record<string, string>}>
              {entry.url ? <Globe size={17} /> : <Terminal size={17} />}
            </span>
            <span className={styles.rowMain}>
              <span className={styles.rowTitle}>{name}</span>
              <span className={styles.rowDesc}>
                {entry.url ? `HTTP · ${maskUrl(String(entry.url))}` : `stdio · ${String(entry.command ?? '')}`}
              </span>
            </span>
          </button>
          {overridden && <span className={styles.tag}>项目配置已覆盖</span>}
          {pending && <span className={styles.status} data-tone="warn">待重启</span>}
          {tone ? (
            <span className={styles.status} data-tone={tone}>
              {tone === 'ok' ? <Check size={13} /> : tone === 'error' ? <CircleAlert size={13} /> : null}
              {stateText}
            </span>
          ) : <span className={styles.status}>{stateText}</span>}
          <Toggle checked={enabled} onChange={next => void toggleEnabled(target, index, next)} label={`启用 ${name}`} />
          <GearButton onClick={() => startEdit(target, index)} label={`管理 ${name}`} />
        </div>
        {isOpen && (
          <div className={styles.details}>
            <p>传输方式：{entry.url ? 'HTTP（streamable）' : 'stdio（本地子进程）'} · 来源：{target === 'user' ? '用户级' : '项目级'} · 配置启用：{enabled ? '是' : '否'}</p>
            {entry.env && Object.keys(entry.env as object).length > 0 && <p>环境变量键：{Object.keys(entry.env as object).join('、')}（值已隐藏）</p>}
            {entry.headers && Object.keys(entry.headers as object).length > 0 && <p>请求头键：{Object.keys(entry.headers as object).join('、')}（值已隐藏）</p>}
            {overridden && <p>当前项目级 mcp_servers 非空，按合并规则整表覆盖用户级列表。</p>}
            {pending && <p data-tone="warn">磁盘配置与当前运行态不一致，重启 ArchCode 后按新配置连接。</p>}
            {server?.status === 'failed' && server.error && <p className={styles.errorText}>连接错误（已脱敏）：{server.error}</p>}
            {server?.status === 'connected' && (server.tool_names?.length ?? 0) > 0 && (
              <>
                <p>已发现工具 · {server.tool_names!.length}</p>
                <div className={styles.inset} style={{ marginTop: 4 }}>{server.tool_names!.map(t => <div key={t}><code>{t}</code></div>)}</div>
              </>
            )}
            <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
              <button type="button" className={styles.outline} disabled={!enabled || testBusy === key}
                onClick={() => void runTest(key, entry)}>
                {testBusy === key ? '测试中…' : '测试连接'}
              </button>
              <button type="button" className={styles.linkBtn} onClick={() => startEdit(target, index)}>编辑配置</button>
            </div>
            {!enabled && <p>启用开关保存后需重启连接；测试连接仅对已启用的服务开放。</p>}
            {testResults[key] && (
              <div className={styles.inset} style={{ marginTop: 8 }} role="status">
                <p style={{ color: testResults[key].ok ? 'var(--ac-state-success)' : 'var(--ac-state-error)' }}>{testResults[key].text}</p>
                {testResults[key].tools?.length ? <p style={{ fontFamily: 'var(--ac-font-code)' }}>{testResults[key].tools!.join(', ')}</p> : null}
              </div>
            )}
          </div>
        )}
      </div>
    )
  }

  const groupEntries = (target: Scope) => (target === scope ? items : readOnlyItems)
    .map((entry, index) => ({ entry, index }))
    .filter(({ entry }) => matches(entry))
    .filter(({ entry }) => filter === '全部' || filter === '已禁用' || sourceLabelFor(target) === filter)

  function sourceLabelFor(t: Scope) { return t === 'project' ? '项目级' : '用户级' }

  const editingError = (() => {
    if (!editing || !form) return ''
    const source = editing.target === scope ? items : readOnlyItems
    const http = form.type === 'http'
    return !form.name.trim() ? '请填写服务器名称' :
      source.some((s, i) => i !== editing.index && s.name === form.name.trim()) ? '同一作用域中已有该名称' :
      http && !validAddress(form.url) ? '请输入有效的 HTTP 或 HTTPS 地址（不含账号密码）' :
      !http && !form.command.trim() ? '请填写本地命令' : validatePairs(http ? form.headers : form.env, http)
  })()

  return (
    <>
      <div className={styles.toolbar} style={{ marginTop: 0 }}>
        <button type="button" className={styles.outline} onClick={() => { setShowImport(true); setPreview(null); setImportError(''); setImportScope(scope) }}>导入 JSON</button>
        <button type="button" className={styles.primary} onClick={() => startEdit(scope, -1)}><Plus size={14} /> 添加服务器</button>
      </div>
      <div className={styles.toolbar}>
        <label className={styles.searchBox}>
          <input aria-label="搜索 MCP 服务器" placeholder="搜索 MCP 服务器名称或地址" value={query} onChange={e => setQuery(e.target.value)} />
        </label>
        <select className={styles.select} aria-label="筛选来源" value={filter} onChange={e => setFilter(e.target.value)}>
          {['全部', '项目级', '用户级', '已禁用'].map(x => <option key={x} value={x}>{x}</option>)}
        </select>
        <button type="button" className={styles.iconBtn} title="刷新连接状态（只读取，不启动进程）" aria-label="刷新连接状态" onClick={refresh}><RefreshCw size={15} /></button>
      </div>
      {!items.length && !readOnlyItems.length && (
        <StateView kind="empty" title="还没有配置 MCP 服务器" description="可通过表单或粘贴 mcpServers JSON 添加。新建与导入的服务默认禁用，确认保存不会启动进程。" />
      )}
      {items.length + readOnlyItems.length > 0 && groupEntries(scope).length === 0 && groupEntries(otherScope).length === 0 && (
        <StateView kind="no-match" title="没有匹配的服务器" actionLabel="清除筛选" onAction={() => { setQuery(''); setFilter('全部') }} />
      )}
      {[scope, otherScope].map(target => {
        const list = groupEntries(target)
        if (!list.length) return null
        const label = target === 'project' ? `当前项目 · ${ui.workspace.split(/[\\/]/).filter(Boolean).pop() || '工作区'}` : '用户级 · 所有项目'
        return (
          <Group key={target} title={label} muted count={list.length}>
            {list.map(({ entry, index }) => renderRow(target, entry, index))}
          </Group>
        )
      })}

      {editing && form && (
        <Modal
          title={editing.index < 0 ? '新建 MCP 服务器' : `编辑 · ${form.name}`}
          subtitle={`保存位置 · ${editing.target === 'project' ? '项目级' : '用户级'} config.yaml · 保存不启动进程`}
          icon={<Cable size={17} />}
          onClose={closeEdit}
          leftActions={editing.index >= 0 ? (
            confirmDelete ? (
              <>
                <span className={styles.errorText}>确认删除 {form.name}？（仅移除当前作用域条目）</span>
                <button type="button" className={styles.outline} onClick={async () => {
                  const source = editing.target === scope ? items : readOnlyItems
                  if (await onSaveScope(editing.target, source.filter((_, i) => i !== editing.index))) {
                    ui.markDirty(false)
                    setEditing(null)
                    refresh()
                    ui.setSaveState({ restart: true, pending: true })
                  }
                }}>确认删除</button>
                <button type="button" className={styles.cancelBtn} onClick={() => setConfirmDelete(false)}>取消</button>
              </>
            ) : <button type="button" className={`${styles.outline} ${styles.danger}`} onClick={() => setConfirmDelete(true)}>删除</button>
          ) : undefined}
          actions={
            <>
              <button type="button" className={styles.cancelBtn} onClick={closeEdit}>取消</button>
              <button type="button" className={styles.primary} disabled={!!editingError} onClick={async () => {
                const { target, index } = editing
                const source = target === scope ? items : readOnlyItems
                const next = source.slice()
                next[index < 0 ? next.length : index] = { ...mcpEntry(source[index] ?? {}, form), enabled: form.enabled }
                if (await onSaveScope(target, next)) {
                  ui.markDirty(false)
                  setEditing(null)
                  setForm(null)
                  refresh()
                  ui.setSaveState({ restart: true, pending: true })
                }
              }}>保存</button>
            </>
          }
        >
          <div className={styles.fieldRow}>
            <div>
              <label className={styles.fieldLabel}>名称</label>
              <input className={styles.input} data-autofocus placeholder="如 local-docs" value={form.name} disabled={editing.index >= 0} onChange={e => update({ name: e.target.value })} />
            </div>
            <div>
              <label className={styles.fieldLabel}>连接方式</label>
              <select className={styles.input} value={form.type} onChange={e => update({ type: e.target.value })}>
                <option value="stdio">stdio · 本地命令</option>
                <option value="http">HTTP · 远程服务</option>
              </select>
            </div>
          </div>
          {form.type === 'http' ? (
            <>
              <label className={styles.fieldLabel}>URL</label>
              <input className={styles.input} value={form.url} placeholder="https://example.com/mcp" onChange={e => update({ url: e.target.value })} />
              <DictFields label="请求头" rows={form.headers} change={headers => update({ headers })} />
            </>
          ) : (
            <>
              <label className={styles.fieldLabel}>命令</label>
              <input className={styles.input} placeholder="如 uvx 或 python" value={form.command} onChange={e => update({ command: e.target.value })} />
              <div className={styles.fieldLabel}>参数 · 每行一项，保留空格</div>
              {form.args.map((arg, index) => (
                <div className={styles.entryRow} key={index}>
                  <input className={styles.input} aria-label={`参数 ${index + 1}`} value={arg} onChange={e => update({ args: form.args.map((a, i) => i === index ? e.target.value : a) })} />
                  <button type="button" className={styles.iconBtn} aria-label="移除参数" onClick={() => update({ args: form.args.filter((_, i) => i !== index) })}>×</button>
                </div>
              ))}
              <button type="button" className={styles.inlineAction} onClick={() => update({ args: [...form.args, ''] })}>＋ 添加参数</button>
              <DictFields label="环境变量" rows={form.env} change={env => update({ env })} />
            </>
          )}
          <label className={styles.checkRow}>保存后启用此服务器（仍需重启 ArchCode 才会连接）
            <input type="checkbox" checked={form.enabled} onChange={e => update({ enabled: e.target.checked })} />
          </label>
          {editingError && <div className={styles.errorText}>{editingError}</div>}
          <p className={styles.hint}>保存仅写入当前作用域 config.yaml，不启动任何进程。环境变量与请求头的已保存值已填入密码框，未改动则原样保留。切换连接方式会清除另一种方式的字段。</p>
        </Modal>
      )}

      {showImport && (
        <Modal
          title="通过 JSON 导入 MCP 服务器"
          subtitle="支持标准 mcpServers 配置片段 · 仅解析预览，绝不启动进程"
          icon={<Cable size={17} />}
          onClose={() => { setShowImport(false); setPreview(null) }}
          actions={
            <>
              <button type="button" className={styles.cancelBtn} onClick={() => { setShowImport(false); setPreview(null) }}>取消</button>
              {!preview ? (
                <button type="button" className={styles.primary} disabled={importBusy} onClick={() => void runImportPreview()}>{importBusy ? '检查中…' : '预览配置'}</button>
              ) : (
                <>
                  <button type="button" className={styles.outline} onClick={() => setPreview(null)}>返回修改</button>
                  <button type="button" className={styles.primary} disabled={!preview.ok || importBusy || !preview.items.length} onClick={() => void confirmImport()}>
                    {importBusy ? '写入中…' : `确认添加 ${preview.items.length} 个服务`}
                  </button>
                </>
              )}
            </>
          }
        >
          <label className={styles.fieldLabel}>目标作用域</label>
          <select className={styles.input} value={importScope} disabled={!!preview} onChange={e => { setImportScope(e.target.value as Scope); setPreview(null) }}>
            <option value="project">项目级（当前项目 config.yaml）</option>
            <option value="user">用户级（所有项目 config.yaml）</option>
          </select>
          <label className={styles.fieldLabel}>mcpServers JSON</label>
          <textarea className={styles.input} rows={9} spellCheck={false} value={importText} disabled={!!preview} onChange={e => { setImportText(e.target.value); setPreview(null) }} />
          {importError && <div className={styles.errorText} role="alert">{importError}</div>}
          {preview && (
            <div style={{ marginTop: 12 }}>
              <h3 style={{ fontSize: 14 }}>导入预览（默认全部禁用）</h3>
              {preview.items.map((it, i) => (
                <div key={i} className={styles.inset} style={{ marginBottom: 6 }}>
                  <strong>{String(it.config.name)}</strong> · {it.transport === 'stdio' ? 'stdio' : 'HTTP'} · 默认禁用
                  {it.errors.length > 0 && <div className={styles.errorText}>{it.errors.map((e, j) => <div key={j}>• {e}</div>)}</div>}
                </div>
              ))}
              {!preview.ok && (
                <p className={styles.errorText} role="alert">存在错误项（不支持字段、无效地址或同名冲突），已禁止写入，不会部分导入。请修改 JSON 后重新预览。</p>
              )}
              {preview.ok && <p className={styles.hint}>全部条目通过校验。确认后仅写入磁盘配置，不启动子进程或网络连接。</p>}
            </div>
          )}
        </Modal>
      )}
    </>
  )
}
