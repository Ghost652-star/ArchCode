import { useState } from 'react'
import { Cpu, Pencil, Plus } from 'lucide-react'
import { VisionSettings } from '../Attachments'
import { validAddress } from '../settingsLogic'
import styles from '../SettingsPanel.module.css'
import { GearButton, Group, Modal, Row, Scope, StateView, useSettingsUi } from './common'

export function ProviderSection({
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
  const ui = useSettingsUi()
  type Editing = { source: 'current' | 'other'; idx: number } | 'new'
  const [editing, setEditing] = useState<Editing | null>(null)
  const defaults = { max_concurrent: 2, requests_per_minute: 0, max_retries: 5, retry_initial_seconds: 2, retry_max_seconds: 60, prioritize_main_agent: true, retry_enabled: true }
  const [limits, setLimits] = useState(defaults)
  const [testResult, setTestResult] = useState('')
  const [testing, setTesting] = useState(false)
  const [clearKey, setClearKey] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [localDirty, setLocalDirty] = useState(false)
  const [form, setForm] = useState({
    name: '', protocol: 'openai-compat', base_url: '', model: '', api_key: '',
    max_output_tokens: '16384', context_window: '0', thinking: false,
  })
  const set = (k: string, v: string | boolean) => {
    setForm(f => ({ ...f, [k]: v }))
    setLocalDirty(true)
    ui.markDirty(true)
  }

  const startEdit = (source: 'current' | 'other', idx: number | 'new') => {
    setTestResult('')
    setTesting(false)
    setConfirmDelete(false)
    setLocalDirty(false)
    const row = idx === 'new' ? null : (source === 'current' ? items : readOnlyItems)[idx]
    setLimits({ ...defaults, ...(row?.request_policy as Partial<typeof defaults>) })
    setClearKey(false)
    setForm(idx === 'new' ? {
      name: '', protocol: 'openai-compat', base_url: '', model: '', api_key: '',
      max_output_tokens: '16384', context_window: '0', thinking: false,
    } : {
      name: String(row!['name'] ?? ''),
      protocol: String(row!['protocol'] ?? 'openai-compat'),
      base_url: String(row!['base_url'] ?? ''),
      model: String(row!['model'] ?? ''),
      api_key: '',
      max_output_tokens: String(row!['max_output_tokens'] ?? 16384),
      context_window: String(row!['context_window'] ?? 0),
      thinking: Boolean(row!['thinking']),
    })
    setEditing(idx === 'new' ? 'new' : { source, idx })
  }

  const closeEdit = () => {
    if (localDirty && !window.confirm('有未保存的模型修改，确定放弃吗？')) return
    ui.markDirty(false)
    setEditing(null)
  }

  if (editing !== null) {
    const isNew = editing === 'new'
    const source = isNew ? 'current' : editing.source
    const originList = source === 'current' ? items : readOnlyItems
    const scopeLabel = (source === 'current' ? scope : otherScope) === 'project' ? '项目级' : '用户级'
    const original = isNew ? {} : originList[editing.idx]
    const error = !form.name.trim() || !form.model.trim() ? '请填写名称和模型名' :
      isNew && originList.some(item => item.name === form.name.trim()) ? '同一作用域中已有该供应商' :
      !validAddress(form.base_url) && !/^\$\{[A-Za-z_]\w*\}/.test(form.base_url) ? '请输入有效的 HTTP 或 HTTPS 地址' :
      !/^\d+$/.test(form.max_output_tokens) || Number(form.max_output_tokens) < 1 ? '输出上限必须为正整数' :
      !/^\d+$/.test(form.context_window) ? '上下文窗口必须为非负整数' : ''
    const persist = async (next: unknown[]) => {
      const success = await (source === 'current' ? onSave : onSaveOther)(next)
      if (success) {
        ui.markDirty(false)
        setEditing(null)
      }
    }
    const save = (test = false) => {
      const entry: Record<string, unknown> = {
        ...original,
        request_policy: limits,
        name: form.name.trim(),
        protocol: form.protocol,
        base_url: form.base_url.trim(),
        model: form.model.trim(),
        ...(clearKey || form.api_key.trim() ? { api_key: clearKey ? '' : form.api_key.trim() } : {}),
        max_output_tokens: parseInt(form.max_output_tokens, 10) || 16384,
        context_window: parseInt(form.context_window, 10) || 0,
        thinking: form.thinking,
      }
      if (test) {
        setTesting(true)
        setTestResult('连接中…')
        fetch('/api/provider-test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(entry) })
          .then(async r => setTestResult(r.ok ? '连接成功' : (await r.json()).detail || '连接失败'))
          .catch(() => setTestResult('网络异常'))
          .finally(() => setTesting(false))
        return
      }
      void persist(isNew ? [...originList, entry] : originList.map((p, j) => j === editing.idx ? entry : p))
    }

    return (
      <Modal
        title={isNew ? '添加模型供应商' : `编辑 · ${form.name}`}
        subtitle={`保存位置 · ${scopeLabel} config.yaml`}
        icon={<Cpu size={17} />}
        onClose={closeEdit}
        leftActions={!isNew ? (
          confirmDelete ? (
            <>
              <span className={styles.errorText}>确认删除 {form.name}？</span>
              <button type="button" className={styles.outline} onClick={() => void persist(originList.filter((_, j) => j !== editing.idx))}>确认删除</button>
              <button type="button" className={styles.cancelBtn} onClick={() => setConfirmDelete(false)}>取消</button>
            </>
          ) : (
            <button type="button" className={`${styles.outline} ${styles.danger}`} onClick={() => setConfirmDelete(true)}>删除</button>
          )
        ) : undefined}
        actions={
          <>
            <button type="button" className={styles.outline} disabled={!!error || testing} onClick={() => save(true)}>{testing ? '测试中…' : '测试连接'}</button>
            <button type="button" className={styles.cancelBtn} onClick={closeEdit}>取消</button>
            <button type="button" className={styles.primary} disabled={!!error} onClick={() => save()}>保存</button>
          </>
        }
      >
        <div className={styles.fieldRow}>
          <div>
            <label className={styles.fieldLabel}>名称</label>
            <input className={styles.input} data-autofocus placeholder="如 deepseek" value={form.name} disabled={!isNew} onChange={e => set('name', e.target.value)} />
          </div>
          <div>
            <label className={styles.fieldLabel}>协议</label>
            <select className={styles.input} value={form.protocol} onChange={e => set('protocol', e.target.value)}>
              <option value="openai-compat">openai-compat</option>
              <option value="openai">openai</option>
              <option value="anthropic">anthropic</option>
            </select>
          </div>
        </div>
        <label className={styles.fieldLabel}>接口地址 · base_url</label>
        <input className={styles.input} placeholder="如 https://api.deepseek.com" value={form.base_url} onChange={e => set('base_url', e.target.value)} />
        <label className={styles.fieldLabel}>模型名</label>
        <input className={styles.input} placeholder="如 deepseek-chat" value={form.model} onChange={e => set('model', e.target.value)} />
        <label className={styles.fieldLabel}>API Key {original.api_key ? '（已设置；留空保留旧值）' : '（未设置）'}</label>
        <input className={styles.input} type="password" autoComplete="new-password" disabled={clearKey} placeholder={original.api_key ? '留空保留现有密钥，输入新密钥以替换' : '可选'} value={form.api_key} onChange={e => set('api_key', e.target.value)} />
        {!!original.api_key && (
          <label className={styles.checkRow}>清除已保存的密钥
            <input type="checkbox" checked={clearKey} onChange={e => { setClearKey(e.target.checked); ui.markDirty(true) }} />
          </label>
        )}
        <div className={styles.fieldRow}>
          <div>
            <label className={styles.fieldLabel}>最大输出 tokens</label>
            <input className={styles.input} type="number" min={1} value={form.max_output_tokens} onChange={e => set('max_output_tokens', e.target.value)} />
          </div>
          <div>
            <label className={styles.fieldLabel}>上下文窗口（0 = 默认 128k）</label>
            <input className={styles.input} type="number" min={0} value={form.context_window} onChange={e => set('context_window', e.target.value)} />
          </div>
        </div>
        <label className={styles.checkRow}>开启思考模式（thinking，模型需支持）
          <input type="checkbox" checked={form.thinking} onChange={e => set('thinking', e.target.checked)} />
        </label>
        <details style={{ marginTop: 10 }}>
          <summary style={{ cursor: 'pointer', fontSize: 13 }}>高级请求策略（并发、重试与退避）</summary>
          {(Object.keys(defaults) as (keyof typeof defaults)[]).map((k, i) => (
            <label key={k} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '6px 0', fontSize: 13 }}>
              {['最大并发', '每分钟请求数（0 不限）', '最多重试次数', '初始等待秒数', '最大退避秒数', '优先主 Agent', '自动重试'][i]}
              {typeof limits[k] === 'boolean'
                ? <input type="checkbox" checked={Boolean(limits[k])} onChange={e => { setLimits({ ...limits, [k]: e.target.checked }); ui.markDirty(true) }} />
                : <input className={styles.input} style={{ width: 90 }} type="number" min={0} value={Number(limits[k])} onChange={e => { setLimits({ ...limits, [k]: Number(e.target.value) }); ui.markDirty(true) }} />}
            </label>
          ))}
        </details>
        {error && <div className={styles.errorText}>{error}</div>}
        {testResult && <div className={styles.hint} role="status">{testResult}（测试不修改已保存配置）</div>}
        <p className={styles.hint}>配置写入{scopeLabel} config.yaml；空闲会话立即生效，运行中的会话在下一条消息生效。</p>
      </Modal>
    )
  }

  return (
    <>
      <Group
        title="模型供应商"
        count={items.length + readOnlyItems.length}
        action={<button type="button" className={styles.primary} onClick={() => startEdit('current', 'new')}><Plus size={14} /> 添加供应商</button>}
        first
      >
        {items.length === 0 && readOnlyItems.length === 0 && (
          <div style={{ padding: 12 }}><StateView kind="empty" title="还没有配置模型供应商" description="添加供应商后可在无密钥状态下先浏览文件；发送对话前需完成密钥配置。" /></div>
        )}
        {readOnlyItems.map((p, i) => {
          const overridden = scope === 'project' && items.length > 0
          return (
            <Row
              key={`other-${i}`}
              icon={<Cpu size={17} />}
              tint="#96aaff"
              title={`${String(p['name'] ?? '')} · ${String(p['model'] ?? '')}`}
              desc={`${String(p['protocol'] ?? '')} · ${String(p['base_url'] ?? '')}`}
              status={overridden ? '已被项目级覆盖' : undefined}
              tags={current && current.provider === p.name && current.model === p.model ? <span className={styles.tag}>当前会话</span> : undefined}
              controls={<><span className={styles.tag}>{otherScope === 'user' ? '用户级' : '项目级'}</span><GearButton onClick={() => startEdit('other', i)} label={`编辑 ${String(p['name'])}`} /></>}
              onOpen={() => startEdit('other', i)}
            />
          )
        })}
        {items.map((p, i) => (
          <Row
            key={`cur-${i}`}
            icon={<Cpu size={17} />}
            tint="#5ecbb5"
            title={`${String(p['name'] ?? '')} · ${String(p['model'] ?? '')}`}
            desc={`${String(p['protocol'] ?? '')} · ${String(p['base_url'] ?? '')}${p['api_key'] ? ' · 已设密钥' : ' · 未设密钥'}`}
            tags={current && current.provider === p.name && current.model === p.model ? <span className={styles.tag}>当前会话</span> : undefined}
            controls={<><span className={styles.tag}>{scope === 'user' ? '用户级' : '项目级'}</span><button type="button" className={styles.iconBtn} aria-label={`编辑 ${String(p['name'])}`} onClick={() => startEdit('current', i)}><Pencil size={14} /></button></>}
            onOpen={() => startEdit('current', i)}
          />
        ))}
      </Group>
      <Group title="多模态视觉模型">
        <div style={{ padding: 12 }}>
          {ui.workspace ? <VisionSettings workspace={ui.workspace} key={ui.workspace} /> : <p className={styles.hint}>打开工作区后可配置图片视觉模型与授权。</p>}
        </div>
      </Group>
    </>
  )
}
