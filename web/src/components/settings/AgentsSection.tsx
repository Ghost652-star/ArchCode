import { useState } from 'react'
import { Bot, Compass, ListChecks, Plus, Settings as SettingsIcon } from 'lucide-react'
import { api } from '../../api'
import styles from '../SettingsPanel.module.css'
import { Group, Modal, Row, Scope, StateView, useSettingsUi } from './common'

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
  role_model?: string
}

function modelLabel(a: AgentDefInfo): string {
  if (a.model && a.model !== 'inherit') return a.model
  if (a.role_model) return `角色策略：${a.role_model}`
  return '继承主模型'
}

export function AgentsSection({
  agents,
  reloadAgents,
  providers,
}: {
  agents: AgentDefInfo[]
  reloadAgents: () => void
  providers: Array<{ name: string; model: string }>
}) {
  const ui = useSettingsUi()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('全部')
  const [detail, setDetail] = useState<AgentDefInfo | null>(null)
  const [editing, setEditing] = useState<{ def: AgentDefInfo | null; scope: Scope; copy: boolean } | null>(null)

  const q = query.trim().toLowerCase()
  const visible = agents.filter(a => {
    if (q && !`${a.agent_type} ${a.when_to_use}`.toLowerCase().includes(q)) return false
    if (filter === '项目级' && a.source !== 'project') return false
    if (filter === '用户级' && a.source !== 'user') return false
    if (filter === '内置' && a.source !== 'builtin') return false
    return true
  })

  const groups: Array<{ key: string; title: string; match: (a: AgentDefInfo) => boolean }> = [
    { key: 'builtin', title: '内置（只读，可复制后编辑）', match: a => a.source === 'builtin' },
    { key: 'project', title: `当前项目 · ${ui.workspace ? ui.workspace.split(/[\\/]/).filter(Boolean).pop() : ''}`, match: a => a.source === 'project' },
    { key: 'user', title: '用户级 · 所有项目', match: a => a.source === 'user' },
  ]

  return (
    <>
      <div className={styles.toolbar} style={{ marginTop: 0 }}>
        <label className={styles.searchBox}>
          <input aria-label="搜索子 Agent" placeholder="搜索子 Agent 名称或职责" value={query} onChange={e => setQuery(e.target.value)} />
        </label>
        <select className={styles.select} aria-label="筛选来源" value={filter} onChange={e => setFilter(e.target.value)}>
          {['全部', '项目级', '用户级', '内置'].map(x => <option key={x} value={x}>{x}</option>)}
        </select>
        <button type="button" className={styles.primary} disabled={!ui.workspace} onClick={() => setEditing({ def: null, scope: ui.scope, copy: false })} title={!ui.workspace ? '请先打开项目工作区' : undefined}>
          <Plus size={14} /> 新建智能体
        </button>
      </div>
      {!ui.workspace && <StateView kind="forbidden" title="未打开项目工作区" description="内置子 Agent 仍可查看与复制到用户级；项目级子 Agent 需先打开工作区。" />}
      {agents.length > 0 && !visible.length && <StateView kind="no-match" title="没有匹配的子 Agent" actionLabel="清除筛选" onAction={() => { setQuery(''); setFilter('全部') }} />}
      {visible.length === 0 && agents.length === 0 && <StateView kind="empty" title="没有找到子 Agent 定义" actionLabel="新建智能体" onAction={() => setEditing({ def: null, scope: ui.scope, copy: false })} />}

      {groups.map(g => {
        const list = visible.filter(g.match)
        if (!list.length) return null
        return (
          <Group key={g.key} title={g.title} muted count={list.length}>
            {list.map(a => (
              <Row
                key={`${a.source}-${a.agent_type}`}
                icon={a.agent_type === 'Explore' ? <Compass size={16} /> : a.agent_type === 'Plan' ? <ListChecks size={16} /> : <Bot size={16} />}
                tint={a.source === 'project' ? '#bc91ee' : a.source === 'user' ? '#69ce9e' : '#63cab5'}
                title={a.agent_type}
                desc={a.when_to_use}
                tags={<>
                  <span className={styles.tag}>{a.background ? '后台' : '前台'}</span>
                  <span className={styles.tag}>{a.tools.length ? `${a.tools.length} 个工具` : '继承工具'}</span>
                </>}
                status={<span className={styles.status}>{modelLabel(a)}</span>}
                controls={
                  <button type="button" className={styles.iconBtn} aria-label={`管理 ${a.agent_type}`} title={a.source === 'builtin' ? '查看详情与复制' : `编辑 ${a.agent_type}`} onClick={() => {
                    if (a.source === 'builtin') setDetail(a)
                    else setEditing({ def: a, scope: a.source === 'user' ? 'user' : 'project', copy: false })
                  }}>
                    <SettingsIcon size={15} />
                  </button>
                }
                onOpen={() => {
                  if (a.source === 'builtin') setDetail(a)
                  else setEditing({ def: a, scope: a.source === 'user' ? 'user' : 'project', copy: false })
                }}
              />
            ))}
          </Group>
        )
      })}
      <p className={styles.hint}>
        同名定义按项目级 &gt; 用户级 &gt; 内置遮蔽，列表展示当前生效定义。模型选择优先级：调用方显式指定 &gt; 定义 model 字段 &gt; 运行管理中的角色模型策略 &gt; 继承主模型。保存后点击顶部「重载配置」使新任务生效。
      </p>

      {detail && (
        <Modal title={detail.agent_type} subtitle={`内置定义 · 只读`} icon={<Bot size={17} />} onClose={() => setDetail(null)}
          actions={
            <>
              <button type="button" className={styles.outline} disabled={!ui.workspace} onClick={() => {
                setDetail(null)
                setEditing({ def: detail, scope: 'project', copy: true })
              }}>复制为项目级</button>
              <button type="button" className={styles.primary} onClick={() => {
                setDetail(null)
                setEditing({ def: detail, scope: 'user', copy: true })
              }}>复制为用户级</button>
            </>
          }>
          <div className={styles.detailGrid}>
            <span className={styles.detailLabel}>选用依据</span><span className={styles.detailValue}>{detail.when_to_use || '—'}</span>
            <span className={styles.detailLabel}>模型来源</span><span className={styles.detailValue}>{modelLabel(detail)}（子 Agent 实际由运行时按此顺序解析）</span>
            <span className={styles.detailLabel}>轮次预算</span><span className={styles.detailValue}>最多 {detail.max_turns} 轮</span>
            <span className={styles.detailLabel}>权限模式</span><span className={styles.detailValue}>{detail.permission_mode}</span>
            <span className={styles.detailLabel}>工具白名单</span><span className={styles.detailValue}>{detail.tools.length ? detail.tools.join('、') : '继承工具表'}</span>
            <span className={styles.detailLabel}>禁用工具</span><span className={styles.detailValue}>{detail.disallowed_tools.length ? detail.disallowed_tools.join('、') : '无额外禁用'}</span>
          </div>
          <h3>系统提示词</h3>
          <pre className={styles.codeBlock}>{detail.system_prompt}</pre>
          <p className={styles.hint}>内置文件不会被修改；副本写入所选作用域的 agents 目录后可独立编辑。</p>
        </Modal>
      )}

      {editing && (
        <AgentFormModal
          initial={editing.def}
          scope={editing.scope}
          lockName={!editing.copy && editing.def !== null}
          workspace={ui.workspace}
          providers={providers}
          onBack={() => setEditing(null)}
          onSaved={msg => {
            ui.markDirty(false)
            ui.setSaveState({ pending: true })
            ui.notify(msg)
            setEditing(null)
            reloadAgents()
          }}
        />
      )}
    </>
  )
}

function AgentFormModal({
  initial, scope, lockName, workspace, providers, onBack, onSaved,
}: {
  initial: AgentDefInfo | null
  scope: Scope
  lockName: boolean
  workspace: string
  providers: Array<{ name: string; model: string }>
  onBack: () => void
  onSaved: (msg: string) => void
}) {
  const ui = useSettingsUi()
  const [targetScope, setTargetScope] = useState<Scope>(scope)
  const [name, setName] = useState(initial?.agent_type ?? '')
  const [whenToUse, setWhenToUse] = useState(initial?.when_to_use ?? '')
  const [systemPrompt, setSystemPrompt] = useState(initial?.system_prompt ?? '')
  const [tools, setTools] = useState((initial?.tools ?? []).join(', '))
  const [disallowed, setDisallowed] = useState((initial?.disallowed_tools ?? []).join(', '))
  const [model, setModel] = useState(initial?.model && initial.model !== 'inherit' ? initial.model : '')
  const [maxTurns, setMaxTurns] = useState(String(initial?.max_turns ?? 50))
  const [perm, setPerm] = useState(initial?.permission_mode ?? 'default')
  const [background, setBackground] = useState(initial?.background ?? false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const isNew = lockName === false
  const nameValid = /^[A-Za-z][A-Za-z0-9_-]{1,63}$/.test(name.trim())
  const canSave = nameValid && whenToUse.trim() !== '' && systemPrompt.trim() !== '' && !!workspace

  const touch = () => ui.markDirty(true)
  const close = () => {
    if (ui.dirty.current && !window.confirm('有未保存的子 Agent 修改，确定放弃吗？')) return
    ui.markDirty(false)
    onBack()
  }

  const save = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await api.saveAgent(workspace, targetScope, {
        agent_type: name.trim(),
        when_to_use: whenToUse.trim(),
        system_prompt: systemPrompt.trim(),
        tools: tools.split(',').map(s => s.trim()).filter(Boolean),
        disallowed_tools: disallowed.split(',').map(s => s.trim()).filter(Boolean),
        model: model.trim(),
        max_turns: Number(maxTurns) || 50,
        permission_mode: perm,
        background,
      })
      onSaved(`已写入 ${targetScope === 'project' ? '项目级' : '用户级'}定义，点击「重载配置」后对新任务生效`)
      void res
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setBusy(false)
    }
  }

  const remove = async () => {
    if (!initial || initial.source === 'builtin') return
    setBusy(true)
    setError('')
    try {
      await api.deleteAgent(workspace, targetScope, initial.agent_type)
      onSaved(`已删除 ${targetScope === 'project' ? '项目级' : '用户级'}定义 ${initial.agent_type}，重载后恢复下层同名定义或移除`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setBusy(false)
    }
  }

  return (
    <Modal
      title={lockName ? `编辑 · ${initial!.agent_type}` : `新建子 Agent${initial ? `（基于 ${initial.agent_type} 副本）` : ''}`}
      subtitle={`保存位置 · ${targetScope === 'project' ? '项目级' : '用户级'} agents 目录`}
      icon={<Bot size={17} />}
      onClose={close}
      leftActions={lockName && initial?.source !== 'builtin' ? (
        confirmDelete ? (
          <>
            <span className={styles.errorText}>确认删除 {initial.agent_type} 定义文件？</span>
            <button type="button" className={styles.outline} disabled={busy} onClick={() => void remove()}>确认删除</button>
            <button type="button" className={styles.cancelBtn} onClick={() => setConfirmDelete(false)}>取消</button>
          </>
        ) : <button type="button" className={`${styles.outline} ${styles.danger}`} onClick={() => setConfirmDelete(true)}>删除</button>
      ) : undefined}
      actions={
        <>
          <button type="button" className={styles.cancelBtn} onClick={close}>取消</button>
          <button type="button" className={styles.primary} disabled={!canSave || busy} onClick={() => void save()}>{busy ? '保存中…' : '保存'}</button>
        </>
      }
    >
      {isNew && (
        <>
          <label className={styles.fieldLabel}>保存作用域</label>
          <select className={styles.input} value={targetScope} onChange={e => setTargetScope(e.target.value as Scope)}>
            <option value="project">项目级（仅当前项目生效，优先级最高）</option>
            <option value="user">用户级（所有项目可用）</option>
          </select>
        </>
      )}
      <div className={styles.fieldRow}>
        <div>
          <label className={styles.fieldLabel}>名称（字母开头，字母/数字/_/-）</label>
          <input className={styles.input} data-autofocus value={name} disabled={lockName} onChange={e => { setName(e.target.value); touch() }} />
        </div>
        <div>
          <label className={styles.fieldLabel}>轮次预算</label>
          <input className={styles.input} type="number" min={1} max={500} value={maxTurns} onChange={e => { setMaxTurns(e.target.value); touch() }} />
        </div>
        <div>
          <label className={styles.fieldLabel}>权限模式</label>
          <select className={styles.input} value={perm} onChange={e => { setPerm(e.target.value); touch() }}>
            <option value="default">default</option>
            <option value="acceptEdits">acceptEdits</option>
            <option value="dontAsk">dontAsk</option>
          </select>
        </div>
      </div>
      <label className={styles.fieldLabel}>功能描述（选用依据，展示给主模型）</label>
      <input aria-label="选用依据" className={styles.input} value={whenToUse} placeholder="何时应该使用这个子 Agent" onChange={e => { setWhenToUse(e.target.value); touch() }} />
      <label className={styles.fieldLabel}>模型（留空 = 角色模型策略或继承主模型）</label>
      <input className={styles.input} list="ac-agent-model-options" value={model} placeholder="供应商名称或模型名，留空继承主模型" onChange={e => { setModel(e.target.value); touch() }} />
      <datalist id="ac-agent-model-options">
        {providers.map(p => <option key={p.name} value={p.name}>{p.model}</option>)}
      </datalist>
      <div className={styles.fieldRow2}>
        <div>
          <label className={styles.fieldLabel}>工具白名单（逗号分隔，留空继承）</label>
          <input className={styles.input} value={tools} onChange={e => { setTools(e.target.value); touch() }} />
        </div>
        <div>
          <label className={styles.fieldLabel}>禁用工具（逗号分隔）</label>
          <input className={styles.input} value={disallowed} onChange={e => { setDisallowed(e.target.value); touch() }} />
        </div>
      </div>
      <label className={styles.fieldLabel}>执行方式</label>
      <select className={styles.input} value={background ? 'bg' : 'fg'} onChange={e => { setBackground(e.target.value === 'bg'); touch() }}>
        <option value="fg">前台（阻塞等待子任务结果）</option>
        <option value="bg">后台运行（任务通知回传）</option>
      </select>
      <label className={styles.fieldLabel}>系统提示词</label>
      <textarea className={styles.input} rows={8} value={systemPrompt} onChange={e => { setSystemPrompt(e.target.value); touch() }} />
      {error && <div className={styles.errorText} role="alert">{error}</div>}
      <p className={styles.hint}>模型按供应商名称或模型名匹配已配置供应商；若不存在、不唯一或缺少密钥，任务会明确报错并保留父模型预算，不会隐式切换供应商。工具白名单与禁用名单由运行时过滤后传给子任务。</p>
    </Modal>
  )
}
