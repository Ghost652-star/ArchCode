import { useCallback, useEffect, useState } from 'react'
import { GitBranch, Plus, ShieldCheck, Terminal, Zap } from 'lucide-react'
import { api, ApiError, jsonFetch } from '../../api'
import { validAddress } from '../settingsLogic'
import styles from '../SettingsPanel.module.css'
import { GearButton, Group, Modal, Row, Scope, StateView, Toggle, useSettingsUi } from './common'

const HOOK_EVENTS: Array<[string, string]> = [
  ['pre_tool_use', '工具执行前'],
  ['post_tool_use', '工具执行后'],
  ['permission_request', '权限询问时'],
  ['post_tool_use_failure', '工具执行失败'],
  ['session_start', '会话开始'],
  ['turn_start', '轮次开始'],
  ['turn_end', '轮次结束'],
  ['session_end', '会话结束'],
]
const HOOK_GATE_EVENTS = new Set(['pre_tool_use', 'permission_request'])
const HOOK_EXECUTORS: Array<[string, string]> = [
  ['command', '命令（本地进程）'],
  ['prompt', '注入提示'],
  ['http', 'HTTP 请求'],
  ['agent', '子 agent'],
]
const HOOK_MAIN_FIELD: Record<string, string> = { command: 'command', prompt: 'message', http: 'url', agent: 'prompt' }
type HookScope = Scope | 'local'

interface ScopeState {
  items: Array<Record<string, unknown>>
  version?: string
  exists: boolean
}

function maskInlineSecret(text: string): string {
  return text.replace(/(sk-[A-Za-z0-9_-]{6,})|(token|key|password)=[^\s]+/gi, (m, _s, k) => (k ? `${k}=***` : '***'))
}

export function HooksSection() {
  const ui = useSettingsUi()
  const [scopes, setScopes] = useState<Record<string, ScopeState>>({})
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('全部')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [editing, setEditing] = useState<{ scope: HookScope; index: number } | null>(null)

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setLoadError('')
    try {
      const results = await Promise.all(
        (['user', 'project', 'local'] as const).map(async sc => {
          if (sc !== 'user' && !ui.workspace) return [sc, { items: [], exists: false, version: 'missing' }] as const
          const res = await api.getSettings(sc, ui.workspace)
          void signal
          const raw = Array.isArray(res.data.hooks) ? res.data.hooks as Array<Record<string, unknown>> : []
          return [sc, { items: raw, version: res.version, exists: res.exists }] as const
        }),
      )
      setScopes(Object.fromEntries(results))
      setLoading(false)
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : String(e))
      setLoading(false)
    }
  }, [ui.workspace])

  useEffect(() => {
    const c = new AbortController()
    void loadAll(c.signal)
    return () => c.abort()
  }, [loadAll])

  const persistScope = async (target: HookScope, items: Array<Record<string, unknown>>): Promise<boolean> => {
    setSaving(true)
    setSaveError('')
    try {
      const res = await api.putSettings(target, ui.workspace, 'hooks', items, scopes[target]?.version)
      const nextData = await api.getSettings(target, ui.workspace)
      setScopes(prev => ({ ...prev, [target]: { items, version: nextData.version ?? res.version, exists: true } }))
      ui.setSaveState({ pending: true })
      return true
    } catch (e) {
      const msg = e instanceof ApiError && e.status === 409
        ? e.message
        : `保存失败：${e instanceof Error ? e.message : String(e)}`
      setSaveError(msg)
      return false
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <StateView kind="loading" title="正在读取各作用域 Hook 配置…" />
  if (loadError) return <StateView kind="error" title="读取 Hook 配置失败" description={loadError} actionLabel="重试" onAction={() => void loadAll()} />

  const flat: Array<{ hook: Record<string, unknown>; scope: HookScope; index: number; order: number }> = []
  let order = 0
  for (const sc of ['user', 'project', 'local'] as HookScope[]) {
    ;(scopes[sc]?.items ?? []).forEach((hook, index) => {
      flat.push({ hook, scope: sc, index, order: order++ })
    })
  }

  const q = query.trim().toLowerCase()
  const scopeText = (s: string) => s === 'project' ? '项目级' : s === 'user' ? '用户级' : '项目本地'
  const visible = flat.filter(({ hook, scope }) => {
    const action = (hook.action ?? {}) as Record<string, unknown>
    const hay = `${hook.id ?? ''} ${hook.if ?? ''} ${action.type ?? ''} ${hook.event ?? ''} ${action.command ?? action.message ?? action.url ?? action.prompt ?? ''}`.toLowerCase()
    if (q && !hay.includes(q)) return false
    if (filter === '已禁用' && !hook.disabled) return false
    if (['项目级', '用户级', '项目本地'].includes(filter) && scopeText(scope) !== filter) return false
    return true
  })

  // 按事件聚合显示，组内严格保持真实配置合并顺序（app → project → local 追加）
  const groups = new Map<string, typeof visible>()
  for (const item of visible) {
    const ev = String(item.hook.event ?? '')
    if (!groups.has(ev)) groups.set(ev, [])
    groups.get(ev)!.push(item)
  }

  return (
    <>
      <div className={styles.toolbar} style={{ marginTop: 0 }}>
        <label className={styles.searchBox}>
          <input aria-label="搜索 Hooks" placeholder="搜索名称、条件或命令" value={query} onChange={e => setQuery(e.target.value)} />
        </label>
        <select className={styles.select} aria-label="筛选来源" value={filter} onChange={e => setFilter(e.target.value)}>
          {['全部', '项目级', '用户级', '项目本地', '已禁用'].map(x => <option key={x} value={x}>{x}</option>)}
        </select>
        <button type="button" className={styles.primary} disabled={!ui.workspace} onClick={() => setEditing({ scope: 'project', index: -1 })} title={!ui.workspace ? '请先打开工作区' : undefined}>
          <Plus size={14} /> 新建规则
        </button>
      </div>
      {saveError && <div className={styles.errorText} role="alert">{saveError}（可保留草稿重试）</div>}
      <p className={styles.hint}>
        合并顺序为用户级 → 项目级 → 项目本地依次追加（事件内按顺序号执行）。禁用或编辑仅写回该条所属作用域的文件，不会整份回写合并结果。
      </p>
      {flat.length === 0 && (
        <StateView kind="empty" title="还没有配置 Hook 规则" description="新建规则后保存到磁盘，点击顶部「重载配置」即可在当前工作区生效。" />
      )}
      {flat.length > 0 && !visible.length && (
        <StateView kind="no-match" title="没有匹配的 Hook 规则" actionLabel="清除筛选" onAction={() => { setQuery(''); setFilter('全部') }} />
      )}
      {[...groups.entries()].map(([event, entries]) => (
        <Group key={event} title={`${HOOK_EVENTS.find(([k]) => k === event)?.[1] || event} · ${event}`} muted count={entries.length}>
          {entries.map(({ hook, scope, index, order }) => {
            const action = (hook.action ?? {}) as Record<string, unknown>
            const type = String(action.type ?? '')
            const body = String(action[HOOK_MAIN_FIELD[type]] ?? '')
            const disabled = Boolean(hook.disabled)
            const name = String(hook.id || `${event}#${index + 1}`)
            return (
              <Row
                key={`${scope}-${index}-${name}`}
                dim={disabled}
                icon={type === 'command' ? <Terminal size={16} /> : type === 'http' ? <Zap size={16} /> : <ShieldCheck size={16} />}
                tint={type === 'command' ? '#75b8fa' : type === 'http' ? '#ed9d76' : '#b799f2'}
                title={<>{name}<span className={styles.tag}>顺序 {order + 1}</span></>}
                desc={`${HOOK_EXECUTORS.find(([k]) => k === type)?.[1] || type} · ${maskInlineSecret(body).slice(0, 120)}${hook.if ? ` ｜ 条件：${String(hook.if).slice(0, 80)}` : ''}`}
                tags={<>
                  {!!hook.reject && <span className={styles.tag} data-status="failed">拒绝</span>}
                  {!!hook.once && <span className={styles.tag}>仅一次</span>}
                  {!!hook.async && <span className={styles.tag}>异步</span>}
                </>}
                status={disabled ? <span className={styles.status}>已禁用</span> : undefined}
                controls={<>
                  <span className={styles.tag}>{scopeText(scope)}</span>
                  <Toggle checked={!disabled} disabled={saving} onChange={next => {
                    const list = (scopes[scope]?.items ?? []).map((it, i) => {
                      if (i !== index) return it
                      const copy = { ...it }
                      if (next) delete copy.disabled
                      else copy.disabled = true
                      return copy
                    })
                    void persistScope(scope, list)
                  }} label={`启用 ${name}`} />
                  <GearButton onClick={() => setEditing({ scope, index })} label={`管理 ${name}`} />
                </>}
                onOpen={() => setEditing({ scope, index })}
              />
            )
          })}
        </Group>
      ))}

      {editing && (
        <HookEditModal
          scope={editing.scope}
          index={editing.index}
          items={scopes[editing.scope]?.items ?? []}
          saving={saving}
          error={saveError}
          onSave={async (target, next) => {
            const ok = await persistScope(target, next)
            if (ok) {
              ui.markDirty(false)
              setEditing(null)
            }
          }}
          onClose={() => {
            if (ui.dirty.current && !window.confirm('有未保存的 Hook 修改，确定放弃吗？')) return
            ui.markDirty(false)
            setEditing(null)
          }}
        />
      )}
    </>
  )
}

function HookEditModal({
  scope, index, items, saving, error, onSave, onClose,
}: {
  scope: HookScope
  index: number
  items: Array<Record<string, unknown>>
  saving: boolean
  error: string
  onSave: (target: HookScope, items: Array<Record<string, unknown>>) => Promise<void>
  onClose: () => void
}) {
  const ui = useSettingsUi()
  const isNew = index < 0
  const orig: Record<string, unknown> = isNew ? {} : (items[index] ?? {})
  const origAction = (orig.action as Record<string, unknown>) ?? {}
  const [targetScope, setTargetScope] = useState<HookScope>(scope)
  const [event, setEvent] = useState(String(orig.event ?? 'pre_tool_use'))
  const [actionType, setActionType] = useState(String(origAction.type ?? 'command'))
  const [mainValue, setMainValue] = useState(String(origAction[HOOK_MAIN_FIELD[String(origAction.type ?? 'command')] ?? 'command'] ?? ''))
  const [condition, setCondition] = useState(String(orig.if ?? ''))
  const [reject, setReject] = useState(Boolean(orig.reject))
  const [once, setOnce] = useState(Boolean(orig.once))
  const [asyncExec, setAsyncExec] = useState(Boolean(orig.async))
  const [enabled, setEnabled] = useState(!orig.disabled)
  const [timeoutSec, setTimeoutSec] = useState(String(origAction.timeout ?? 60))
  const [name, setName] = useState(String(orig.id ?? ''))
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [simEvent, setSimEvent] = useState(String(orig.event ?? 'pre_tool_use'))
  const [simTool, setSimTool] = useState('WriteFile')
  const [simPath, setSimPath] = useState('src/example.py')
  const [simBusy, setSimBusy] = useState(false)
  const [simResult, setSimResult] = useState<{ status: string; detail: string } | null>(null)

  const touch = () => ui.markDirty(true)
  const errorMsg = name.trim() && items.some((h, idx) => idx !== index && h.id === name.trim())
    ? '该作用域中已有同名 Hook（可重命名以避免混淆）' : !mainValue.trim() ? '请填写操作内容' :
    actionType === 'http' && !validAddress(mainValue) ? '请输入不含账号密码的 HTTP 或 HTTPS 地址' :
    !/^[1-9]\d*$/.test(timeoutSec) ? '超时必须为正整数' : ''
  const gate = HOOK_GATE_EVENTS.has(event)
  const mainField = HOOK_MAIN_FIELD[actionType]

  const save = () => {
    if (errorMsg || saving) return
    const action: Record<string, unknown> = {
      ...(origAction.type === actionType ? origAction : {}),
      type: actionType,
      [mainField]: mainValue.trim(),
      timeout: parseInt(timeoutSec, 10) || 60,
    }
    const entry: Record<string, unknown> = { ...orig, event, action }
    if (name.trim()) entry.id = name.trim(); else delete entry.id
    if (condition.trim()) entry.if = condition.trim(); else delete entry.if
    if (reject && gate) entry.reject = true; else delete entry.reject
    if (once) entry.once = true; else delete entry.once
    if (asyncExec && !gate && actionType !== 'prompt') entry.async = true; else delete entry.async
    if (!enabled) entry.disabled = true; else delete entry.disabled
    delete entry.__source__
    const baseList = items
    const next = isNew ? [...baseList, entry] : baseList.map((h, j) => j === index ? entry : h)
    void onSave(targetScope, next)
  }

  const simulate = async () => {
    setSimBusy(true)
    try {
      const r = await jsonFetch<{ status: string; detail: string }>('/api/hooks/simulate', {
        method: 'POST',
        body: JSON.stringify({
          condition, event: simEvent, tool_name: simTool,
          file_path: simPath, args: { file_path: simPath },
        }),
      })
      setSimResult(r)
    } catch (e) {
      setSimResult({ status: 'error', detail: e instanceof Error ? e.message : String(e) })
    } finally {
      setSimBusy(false)
    }
  }

  return (
    <Modal
      title={isNew ? '新建 Hook 规则' : `编辑 · ${String(orig.id ?? event)}`}
      subtitle={isNew ? undefined : `来源：${scope === 'project' ? '项目级' : scope === 'user' ? '用户级' : '项目本地'}（仅修改该作用域内这一条）`}
      icon={<GitBranch size={17} />}
      onClose={onClose}
      leftActions={!isNew ? (
        confirmDelete ? (
          <>
            <span className={styles.errorText}>确认仅从当前作用域删除此条？同名其他作用域不受影响。</span>
            <button type="button" className={styles.outline} disabled={saving} onClick={() => void onSave(scope, items.filter((_, i) => i !== index))}>确认删除</button>
            <button type="button" className={styles.cancelBtn} onClick={() => setConfirmDelete(false)}>取消</button>
          </>
        ) : <button type="button" className={`${styles.outline} ${styles.danger}`} onClick={() => setConfirmDelete(true)}>删除</button>
      ) : undefined}
      actions={
        <>
          <button type="button" className={styles.cancelBtn} onClick={onClose}>取消</button>
          <button type="button" className={styles.primary} disabled={!!errorMsg || saving} onClick={save}>{saving ? '保存中…' : '保存'}</button>
        </>
      }
    >
      {isNew && (
        <>
          <label className={styles.fieldLabel}>保存位置</label>
          <select className={styles.input} value={targetScope} onChange={e => { setTargetScope(e.target.value as HookScope); touch() }}>
            <option value="project">项目级（当前项目 config.yaml）</option>
            <option value="user">用户级（用户 config.yaml）</option>
            <option value="local">项目本地（config.local.yaml）</option>
          </select>
        </>
      )}
      <div className={styles.fieldRow}>
        <div>
          <label className={styles.fieldLabel}>名称（可选，展示用）</label>
          <input className={styles.input} aria-label="规则名称" data-autofocus value={name} placeholder="例如 auto-format" onChange={e => { setName(e.target.value); touch() }} />
        </div>
        <div>
          <label className={styles.fieldLabel}>事件</label>
          <select className={styles.input} value={event} onChange={e => {
            const next = e.target.value
            setEvent(next)
            if (!HOOK_GATE_EVENTS.has(next)) setReject(false)
            if (HOOK_GATE_EVENTS.has(next) || actionType === 'prompt') setAsyncExec(false)
            touch()
          }}>
            {HOOK_EVENTS.map(([v, label]) => <option key={v} value={v}>{v}（{label}）</option>)}
          </select>
        </div>
        <div>
          <label className={styles.fieldLabel}>执行方式</label>
          <select className={styles.input} value={actionType} onChange={e => {
            const next = e.target.value
            setActionType(next)
            setMainValue(String(origAction[HOOK_MAIN_FIELD[next]] ?? ''))
            if (next === 'prompt') setAsyncExec(false)
            touch()
          }}>
            {HOOK_EXECUTORS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </select>
        </div>
      </div>
      <label className={styles.fieldLabel}>
        {actionType === 'command' ? '命令' : actionType === 'http' ? 'URL' : actionType === 'prompt' ? '注入的提示内容' : '子 agent 任务提示词'}
      </label>
      {actionType === 'prompt' || actionType === 'agent' ? (
        <textarea aria-label={actionType === "prompt" ? "注入提示" : "子 Agent 提示词"} className={styles.input} rows={3} value={mainValue} onChange={e => { setMainValue(e.target.value); touch() }} />
      ) : (
        <input aria-label={actionType === "command" ? "命令" : "URL"} className={styles.input} placeholder={actionType === 'command' ? '例如 uv run .archcode/hooks/check.py' : '例如 http://127.0.0.1:9000/hook'} value={mainValue} onChange={e => { setMainValue(e.target.value); touch() }} />
      )}
      <label className={styles.fieldLabel}>条件（if 表达式，可选；支持 == != =~ ~=，&& 或 || 不可混用）</label>
      <input aria-label="条件表达式" className={styles.input} placeholder='例如 tool == "Bash" 或 args.file_path ~= "**/*.py"，留空总是触发' value={condition} onChange={e => { setCondition(e.target.value); touch() }} />

      <div className={styles.inset} style={{ marginTop: 10 }}>
        <strong style={{ fontSize: 13 }}>条件模拟（只判断条件，不执行任何命令 / HTTP / 模型）</strong>
        <div className={styles.fieldRow} style={{ marginTop: 6 }}>
          <div>
            <label className={styles.fieldLabel}>示例事件</label>
            <input aria-label="示例事件" className={styles.input} value={simEvent} onChange={e => setSimEvent(e.target.value)} />
          </div>
          <div>
            <label className={styles.fieldLabel}>示例工具名</label>
            <input aria-label="示例工具名" className={styles.input} value={simTool} onChange={e => setSimTool(e.target.value)} />
          </div>
          <div>
            <label className={styles.fieldLabel}>示例 args.file_path</label>
            <input aria-label="示例参数 file_path" className={styles.input} value={simPath} onChange={e => setSimPath(e.target.value)} />
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 8, flexWrap: 'wrap' }}>
          <button type="button" className={styles.outline} disabled={simBusy} onClick={() => void simulate()}>{simBusy ? '判断中…' : '模拟条件'}</button>
          {simResult && (
            <span data-testid="hook-sim-result" className={styles.status} data-tone={simResult.status === 'matched' ? 'ok' : simResult.status === 'error' ? 'error' : undefined} role="status">
              {simResult.detail}
            </span>
          )}
        </div>
      </div>

      <label className={styles.checkRow}>启用此规则
        <input type="checkbox" checked={enabled} onChange={e => { setEnabled(e.target.checked); touch() }} />
      </label>
      <label className={styles.checkRow}>拒绝执行（reject，仅 pre_tool_use / permission_request）
        <input type="checkbox" checked={reject} disabled={!gate} onChange={e => { setReject(e.target.checked); touch() }} />
      </label>
      <label className={styles.checkRow}>仅触发一次（once）
        <input type="checkbox" checked={once} onChange={e => { setOnce(e.target.checked); touch() }} />
      </label>
      <label className={styles.checkRow}>异步执行（async，gate 事件与 prompt 不可用）
        <input type="checkbox" checked={asyncExec} disabled={gate || actionType === 'prompt'} onChange={e => { setAsyncExec(e.target.checked); touch() }} />
      </label>
      <label className={styles.fieldLabel}>超时（秒）</label>
      <input className={styles.input} type="number" min={1} value={timeoutSec} onChange={e => { setTimeoutSec(e.target.value); touch() }} />

      {errorMsg && <div className={styles.errorText}>{errorMsg}</div>}
      {error && <div className={styles.errorText} role="alert">{error}</div>}
      <p className={styles.hint}>保存后需点击页面顶部「重载配置」重建 HookEngine，实际 gate 短路（第一条拒绝即停止后续 gate）与 observe 顺序保持不变。模拟结果只表示条件是否匹配。</p>
    </Modal>
  )
}
