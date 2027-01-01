import { useCallback, useEffect, useRef, useState } from 'react'
import { BookOpen, Boxes, Code2, FileText, FolderUp, PackagePlus, Plus, RefreshCw, Upload, Zap } from 'lucide-react'
import { api, ApiError, type SkillDetailInfo, type SkillImportPreview, type SkillManageItem } from '../../api'
import styles from '../SettingsPanel.module.css'
import { GearButton, Group, Modal, Row, sourceLabel, StateView, Toggle, useSettingsUi } from './common'
import { BindingPanel, RuntimeEnvPanel } from './SkillEnvBindingPanels'

const ICONS = [Code2, Boxes, BookOpen, FileText, Zap]
const TINTS = ['#96aaff', '#b594f7', '#5ecbb5', '#fa837d', '#f6ad69']

function skillVisual(name: string) {
  let h = 0
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0
  return { Icon: ICONS[h % ICONS.length], tint: TINTS[h % TINTS.length] }
}

export function SkillsSection() {
  const ui = useSettingsUi()
  const [items, setItems] = useState<SkillManageItem[]>([])
  const [projectName, setProjectName] = useState('')
  const [diagnostics, setDiagnostics] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('全部')
  const [detailId, setDetailId] = useState<string | null>(null)
  const [importOpen, setImportOpen] = useState(false)
  const [toggling, setToggling] = useState<string | null>(null)
  const [attachStatus, setAttachStatus] = useState<{ status: string; detail: string; skill_id?: string } | null>(null)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setLoadError('')
    try {
      const r = await api.skillsManage(ui.workspace, signal)
      if (signal?.aborted) return
      setItems(r.items)
      setProjectName(r.project_name)
      setDiagnostics(r.diagnostics)
      setLoading(false)
    } catch (e) {
      if (signal?.aborted) return
      setLoadError(e instanceof Error ? e.message : String(e))
      setLoading(false)
    }
  }, [ui.workspace])

  useEffect(() => {
    const c = new AbortController()
    void load(c.signal)
    return () => c.abort()
  }, [load])

  const refreshAttachMatch = useCallback(async () => {
    if (!ui.attachmentContext) return
    try {
      const r = await api.skillAttachmentMatch(ui.workspace, ui.attachmentContext.ext)
      setAttachStatus(r)
      return r
    } catch {
      return null
    }
  }, [ui.attachmentContext, ui.workspace])

  useEffect(() => { void refreshAttachMatch() }, [refreshAttachMatch])

  // 附件跳转进入时自动定位对应技能详情（只定位一次）
  const autoOpenedRef = useRef(false)
  useEffect(() => {
    if (autoOpenedRef.current || !ui.attachmentContext || !attachStatus) return
    autoOpenedRef.current = true
    if (attachStatus.skill_id) setDetailId(attachStatus.skill_id)
  }, [ui.attachmentContext, attachStatus])

  const toggleSkill = async (item: SkillManageItem, next: boolean, local = false) => {
    if (!local && item.source === 'user' && item.disable_scope !== 'project' &&
        !window.confirm(`将为所有项目${next ? '启用' : '禁用'}用户技能 ${item.name}，是否继续？`)) return
    setToggling(item.id)
    try {
      const result = await api.skillSetEnabled(ui.workspace, item.id, next, local)
      await load()
      void refreshAttachMatch()
      ui.notify(`${item.name} 已${result.enabled ? '启用' : '禁用'}。配置已保存；当前正在执行的任务保留本轮快照，下一轮或新任务使用新状态。`)
    } catch (e) {
      ui.notify(`修改失败：${e instanceof Error ? e.message : String(e)}`, 'error')
    } finally {
      setToggling(null)
    }
  }

  if (!ui.workspace) {
    return <StateView kind="forbidden" title="技能管理需要项目工作区" description="项目与用户技能来源均绑定到具体项目目录。请先从侧栏打开一个工作区；通用、外观等设置不受影响。" />
  }
  if (loading) return <StateView kind="loading" title="正在扫描三层技能来源…" />
  if (loadError) return <StateView kind="error" title="技能目录读取失败" description={loadError} actionLabel="重试" onAction={() => void load()} />

  const q = query.trim().toLowerCase()
  const filtered = items.filter(it => {
    if (q && !`${it.name} ${it.description}`.toLowerCase().includes(q)) return false
    if (filter === '项目级' && it.source !== 'project') return false
    if (filter === '用户级' && it.source !== 'user') return false
    if (filter === '内置' && it.source !== 'builtin') return false
    if (filter === '已禁用' && it.enabled) return false
    if (filter === '被覆盖' && !it.shadowed_by) return false
    return true
  })

  const groups = [
    { key: 'project', title: `当前项目 · ${projectName || '工作区'}`, match: (i: SkillManageItem) => i.source === 'project' },
    { key: 'user', title: '用户级 · 所有项目', match: (i: SkillManageItem) => i.source === 'user' },
    { key: 'builtin', title: '内置', match: (i: SkillManageItem) => i.source === 'builtin' },
  ]

  return (
    <>
      {ui.attachmentContext && (
        <div className={styles.banner} data-tone={attachStatus?.status === 'available' ? 'ok' : 'warn'} role="status">
          <div>
            正在为附件「{ui.attachmentContext.name}」检查处理技能（关联附件 ID：{ui.attachmentContext.attachmentId.slice(0, 8)}…）：
            <strong>{attachStatus ? attachStatus.detail : '正在检查…'}</strong>
            <div>草稿、代码引用、附件与所选模型已保留，未自动发送。普通文件始终可按现有副本机制发送；图片仍严格走视觉模型授权预检。</div>
          </div>
          <div style={{ display: 'flex', gap: 6 }}>
            {attachStatus?.skill_id && <button type="button" className={styles.outline} onClick={() => setDetailId(attachStatus.skill_id!)}>查看匹配技能</button>}
            <button type="button" className={styles.primary} onClick={() => { void refreshAttachMatch(); ui.closeSettings() }}>返回对话</button>
          </div>
        </div>
      )}

      <div className={styles.toolbar} style={{ marginTop: 0 }}>
        <label className={styles.searchBox}>
          <input aria-label="搜索技能" placeholder="搜索技能名称或描述" value={query} onChange={e => setQuery(e.target.value)} />
        </label>
        <select className={styles.select} aria-label="筛选技能来源" value={filter} onChange={e => setFilter(e.target.value)}>
          {['全部', '项目级', '用户级', '内置', '已禁用', '被覆盖'].map(x => <option key={x} value={x}>{x}</option>)}
        </select>
        <button type="button" className={styles.iconBtn} aria-label="刷新技能列表" title="重新扫描磁盘技能（只读）" onClick={() => void load()}><RefreshCw size={15} /></button>
        <button type="button" className={styles.primary} onClick={() => setImportOpen(true)}><Plus size={14} /> 导入技能</button>
      </div>

      {items.length === 0 && <StateView kind="empty" title="未发现技能" description="可将本地包含 SKILL.md 的技能文件夹、单个 SKILL.md 或 ZIP 导入到当前项目。" actionLabel="导入技能" onAction={() => setImportOpen(true)} />}
      {items.length > 0 && filtered.length === 0 && <StateView kind="no-match" title="没有匹配的技能" actionLabel="清除筛选" onAction={() => { setQuery(''); setFilter('全部') }} />}

      {groups.map(g => {
        const list = filtered.filter(g.match)
        if (!list.length) return null
        return (
          <Group key={g.key} title={g.title} muted count={list.length}>
            {list.map(item => {
              const { Icon, tint } = skillVisual(item.name)
              const stateLabel = !item.enabled ? (item.disable_scope === 'user' ? '用户级禁用' : '项目级禁用') : item.shadowed_by ? `已被${sourceLabel(item.shadowed_by)}覆盖` : '已启用'
              const tone = !item.enabled || item.shadowed_by ? undefined : 'ok' as const
              return (
                <Row
                  key={item.id}
                  dim={!item.enabled || !!item.shadowed_by}
                  icon={<Icon size={16} />}
                  tint={tint}
                  title={<>{item.name}<span className={styles.tag}>{item.is_directory ? '目录' : '单文件'}</span></>}
                  desc={item.description || item.relative_path}
                  status={<span className={styles.status} data-tone={tone}>{stateLabel}</span>}
                  controls={<>
                    <Toggle checked={item.enabled} disabled={toggling === item.id || !!item.shadowed_by} onChange={next => void toggleSkill(item, next)} label={`启用 ${item.name}`} />
                    <GearButton onClick={() => setDetailId(item.id)} label={`管理 ${item.name}`} />
                  </>}
                  onOpen={() => setDetailId(item.id)}
                />
              )
            })}
          </Group>
        )
      })}

      <Group title="命令" muted>
        <Row title="/plan" desc="进入或退出计划模式（由服务端直接处理，需用户确认发送）" controls={<button type="button" className={styles.outline} onClick={() => ui.onUseCommand('/plan ')}>填入对话</button>} />
        <Row title="/exit-plan" desc="退出当前计划模式（由服务端直接处理，需用户确认发送）" controls={<button type="button" className={styles.outline} onClick={() => ui.onUseCommand('/exit-plan ')}>填入对话</button>} />
      </Group>
      <p className={styles.hint}>
        点击「填入对话」只会把命令放入输入框并保留你已有的草稿，不会自动发送。扫描到目录内容不等于运行时已加载；启停写入独立状态文件（不改源文件），当前执行中的任务保留原快照，重载或下一轮目录刷新后生效。同名高优先级技能被禁用时不会静默回退到同名低优先级技能。
      </p>
      {diagnostics.length > 0 && (
        <details className={styles.hint}>
          <summary style={{ cursor: 'pointer' }}>扫描诊断（{diagnostics.length}）</summary>
          {diagnostics.map((d, i) => <div key={i}>• {d}</div>)}
        </details>
      )}

      {detailId && (
        <SkillDetailModal
          id={detailId}
          onClose={() => setDetailId(null)}
          onToggled={async (next, local) => {
            const found = items.find(i => i.id === detailId)
            if (found) await toggleSkill(found, next, local)
          }}
        />
      )}
      {importOpen && (
        <ImportModal
          onClose={() => setImportOpen(false)}
          onImported={async (name) => {
            setImportOpen(false)
            await load()
            void refreshAttachMatch()
            setQuery(name)
            setFilter('全部')
            ui.notify(`技能 ${name} 已导入（默认禁用），已为你定位到该条目。请确认来源可信后手动启用。`)
            const r = await api.skillsManage(ui.workspace)
            const target = r.items.find(i => i.name === name && i.source === 'project') || r.items.find(i => i.name === name)
            if (target) setDetailId(target.id)
          }}
        />
      )}
    </>
  )
}

function SkillDetailModal({ id, onClose, onToggled }: { id: string; onClose: () => void; onToggled: (next: boolean, local?: boolean) => Promise<void> }) {
  const ui = useSettingsUi()
  const [detail, setDetail] = useState<SkillDetailInfo | null>(null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState(0)
  const [preview, setPreview] = useState<{ path: string; kind: string; content: string; size: number; truncated: boolean } | null>(null)
  const [previewErr, setPreviewErr] = useState('')
  const [busy, setBusy] = useState(false)

  const loadDetail = useCallback(async (signal?: AbortSignal) => {
    try {
      const d = await api.skillDetail(ui.workspace, id, signal)
      if (!signal?.aborted) setDetail(d)
    } catch (e) {
      if (!signal?.aborted) setError(e instanceof Error ? e.message : String(e))
    }
  }, [id, ui.workspace])

  useEffect(() => {
    const c = new AbortController()
    void loadDetail(c.signal)
    return () => c.abort()
  }, [loadDetail])

  if (!detail && !error) return <Modal title="技能详情" onClose={onClose}><StateView kind="loading" title="正在读取技能详情…" /></Modal>
  if (error && !detail) {
    return <Modal title="技能详情" onClose={onClose} actions={<button type="button" className={styles.primary} onClick={onClose}>关闭</button>}>
      <StateView kind="error" title="无法读取该技能（标识失效或已移动）" description={error} />
    </Modal>
  }
  const d = detail!
  const { Icon, tint } = skillVisual(d.name)
  const openFile = async (rel: string) => {
    setPreview(null)
    setPreviewErr('')
    try {
      const r = await api.skillPreview(ui.workspace, id, rel)
      setPreview(r)
    } catch (e) {
      setPreviewErr(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <Modal
      title={d.name}
      subtitle={`${sourceLabel(d.source)} · ${d.is_directory ? '目录型技能' : '单文件技能'} · ${d.enabled ? '已启用' : '已禁用'}${d.shadowed_by ? ` · 被${sourceLabel(d.shadowed_by)}覆盖` : ''}`}
      icon={<Icon size={17} />} tint={tint} wide onClose={onClose}
      actions={
        <>
          {d.source === 'user' && d.enabled && !d.shadowed_by && (
            <button type="button" className={styles.outline} disabled={busy} onClick={async () => {
              setBusy(true)
              await onToggled(false, true)
              setBusy(false)
              await loadDetail()
            }}>仅在当前项目禁用</button>
          )}
          {d.shadowed_by ? <span>同名技能已覆盖此项</span> : d.enabled ? (
            <button type="button" className={styles.primary} onClick={() => { onClose(); ui.onUseCommand(`/${d.name} `) }}>使用此技能（填入对话）</button>
          ) : (
            <button type="button" className={styles.primary} disabled={busy} onClick={async () => {
              setBusy(true)
              await onToggled(true)
              setBusy(false)
              await loadDetail()
            }}>启用技能</button>
          )}
        </>
      }
    >
      <p className={styles.inset}>{d.description}</p>
      <div className={styles.tabs} role="tablist">
        {['使用说明', '文件结构', '关联格式', '运行环境', '依赖与权限'].map((t, i) => (
          <button key={t} type="button" role="tab" aria-selected={tab === i} onClick={() => setTab(i)}>{t}</button>
        ))}
      </div>

      {tab === 0 && (
        <>
          <div className={styles.detailGrid}>
            <span className={styles.detailLabel}>相对位置</span><span className={styles.detailValue}><code className={styles.mono}>{d.relative_path}</code></span>
            <span className={styles.detailLabel}>运行模式</span><span className={styles.detailValue}>{d.mode}{d.mode === 'fork' ? `（上下文 ${d.context}）` : '（注入当前对话）'}</span>
            <span className={styles.detailLabel}>启停状态</span><span className={styles.detailValue}>{d.enabled ? '已启用（重载后对所有会话快照生效）' : '已禁用（源文件未修改，可重新启用）'}</span>
          </div>
          <h3>指令正文</h3>
          <pre className={styles.codeBlock}>{d.body || '（正文为空）'}</pre>
          <h3>调用方式</h3>
          <p>在输入框输入 <code className={styles.mono}>/{d.name} 你的具体要求</code>，模型通过 LoadSkill 工具激活（禁止自动发送）。</p>
        </>
      )}

      {tab === 1 && (
        <>
          <p className={styles.hint}>仅展示受限文件清单（最多 {200} 个文件、5 层深度）。文本预览上限 256 KiB；二进制与超限文件仅展示信息；符号链接与目录外路径拒绝预览。</p>
          <div className={styles.inset}>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>{d.is_directory ? `${d.name}/` : d.relative_path}</div>
            {d.files.map(f => (
              <div key={f.path} className={styles.treeLine} style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className={styles.linkBtn} style={{ fontFamily: 'var(--ac-font-code)', textAlign: 'left' }} onClick={() => void openFile(f.path)}>
                  ├─ {f.path}
                </button>
                <span style={{ fontSize: 11, color: 'var(--ac-label-caption)' }}>({Math.ceil(f.size / 1024)} KB{f.kind === 'binary' ? ' · 二进制' : ''}{f.size > 256 * 1024 ? ' · 超限' : ''})</span>
              </div>
            ))}
            {d.truncated_files && <div className={styles.hint}>其余 {d.file_count - d.files.length} 个文件未列出。</div>}
          </div>
          {previewErr && <div className={styles.errorText} role="alert">预览被拒绝：{previewErr}</div>}
          {preview && (
            <div style={{ marginTop: 10 }}>
              <h3>预览 · {preview.path}</h3>
              {preview.kind === 'text' && <pre className={styles.codeBlock} data-testid="skill-preview-content">{preview.content}</pre>}
              {preview.kind === 'binary' && <p className={styles.inset} data-testid="skill-preview-content">二进制文件（{preview.size} 字节），仅展示信息，不显示内容。</p>}
              {preview.kind === 'too_large' && <p className={styles.inset} data-testid="skill-preview-content">文件过大（{preview.size} 字节，超过 256 KiB 预览上限），仅展示信息。</p>}
            </div>
          )}
        </>
      )}

      {tab === 2 && <BindingPanel skill={d} />}
      {tab === 3 && <RuntimeEnvPanel skill={d} />}
      {tab === 4 && (
        <>
          <h3>工具声明（allowedTools）</h3>
          {d.allowed_tools.length ? (
            <div className={styles.inset}>{d.allowed_tools_state.map(t => <div key={t.name}><code>{t.name}</code> — {t.available === true ? '已知可用' : '未在当前会话运行时核验（状态未知）'}</div>)}</div>
          ) : <p>未声明 allowedTools 收窄（按会话权限规则使用工具）。</p>}

          <h3>tool.json 专属工具</h3>
          {d.tool_names.length ? (
            <div className={styles.inset}>{d.tool_names.map(n => <div key={n}><code>{n}</code></div>)}<p style={{ marginTop: 6 }}>声明存在不等于脚本已执行或依赖已就绪；激活与执行需通过权限审批。</p></div>
          ) : <p>未声明 tool.json 专属工具。</p>}

          <h3>Python 依赖（仅检查 frontmatter 显式 requires 声明）</h3>
          {d.requires_state.length ? (
            <div className={styles.inset}>{d.requires_state.map(r => <div key={r.name}>{r.name} — {r.available == null ? '未核实' : r.available ? <span style={{ color: 'var(--ac-state-success)' }}>当前环境可找到</span> : <span style={{ color: 'var(--ac-state-error)' }}>缺少</span>}</div>)}</div>
          ) : <p>未声明 Python 依赖；不根据名称猜测依赖，未检测的第三方包状态为「未知」。</p>}
          {d.file_types.length > 0 && <p>显式关联的附件扩展名：{d.file_types.map(x => `.${x}`).join('、')}</p>}

          <h3>权限与执行边界</h3>
          <p>技能只能引导模型使用当前会话已授权的工具与文件；运行脚本须通过现有权限审批与 Hook gate。预览、模拟与导入过程均不会执行脚本、安装依赖或加载远程图片。</p>
        </>
      )}
    </Modal>
  )
}

function ImportModal({ onClose, onImported }: { onClose: () => void; onImported: (name: string) => Promise<void> }) {
  const ui = useSettingsUi()
  const [type, setType] = useState(0) // 0 文件夹 | 1 SKILL.md | 2 ZIP
  const [scope, setScope] = useState<'project' | 'user'>('project')
  const [files, setFiles] = useState<File[]>([])
  const [paths, setPaths] = useState<string[]>([])
  const [preview, setPreview] = useState<SkillImportPreview | null>(null)
  const [overwrite, setOverwrite] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const folderRef = useRef<HTMLInputElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const zipRef = useRef<HTMLInputElement>(null)
  const liveToken = useRef<string | null>(null)
  const confirmed = useRef(false)

  // 未确认的临时区在关闭时清理（取消无副作用）
  useEffect(() => () => {
    if (!confirmed.current && liveToken.current) {
      void api.skillImportCancel(ui.workspace, liveToken.current).catch(() => {})
    }
  }, [ui.workspace])

  const runPreview = async (pickedFiles: File[], pickedPaths: string[], nextScope = scope) => {
    setError('')
    setPreview(null)
    if (liveToken.current) {
      void api.skillImportCancel(ui.workspace, liveToken.current).catch(() => {})
      liveToken.current = null
    }
    if (!pickedFiles.length) return
    setBusy(true)
    try {
      const r = await api.skillImportPreview(ui.workspace, pickedFiles, pickedPaths, nextScope)
      liveToken.current = r.token
      setPreview(r)
      setOverwrite(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const pickFiles = (list: FileList | null) => {
    if (!list || !list.length) return // 取消文件选择无副作用
    const arr = Array.from(list)
    if (type === 1 && !arr.some(f => f.name.toLowerCase() === 'skill.md')) {
      setError('请选择名为 SKILL.md 的文件（未写入任何目录）')
      return
    }
    if (type === 2 && arr.length !== 1) {
      setError('一次请选择一个 ZIP 文件')
      return
    }
    setFiles(arr)
    const p = arr.map(f => (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name)
    setPaths(p)
    void runPreview(arr, p)
  }

  const conflict = preview?.conflicts.find(c => c.scope === scope)

  return (
    <Modal
      title="导入本地技能"
      subtitle="先在临时区校验，确认前不写入正式目录，不执行脚本、不安装依赖"
      icon={<PackagePlus size={17} />}
      wide
      onClose={() => { if (!busy) onClose() }}
      actions={
        <>
          <button type="button" className={styles.cancelBtn} disabled={busy} onClick={onClose}>取消</button>
          {preview && (
            <button type="button" className={styles.primary} disabled={busy || (!!conflict?.exists && !overwrite)}
              title={!!conflict?.exists && !overwrite ? '请先勾选显式替换，或选择取消' : undefined}
              onClick={async () => {
                setBusy(true)
                setError('')
                try {
                  confirmed.current = true
                  await api.skillImportConfirm(ui.workspace, { token: preview.token, scope, overwrite })
                  await onImported(preview.name)
                } catch (e) {
                  confirmed.current = false
                  setError(e instanceof Error ? e.message : String(e))
                  if (e instanceof ApiError && e.status === 409) liveToken.current = null
                } finally {
                  setBusy(false)
                }
              }}>{busy ? '处理中…' : '确认导入'}</button>
          )}
        </>
      }
    >
      {!preview ? (
        <>
          <div className={styles.tabs} role="tablist">
            {['技能文件夹', 'SKILL.md', 'ZIP 压缩包'].map((t, i) => (
              <button key={t} type="button" role="tab" aria-selected={type === i} onClick={() => { setType(i); setError(''); setFiles([]); setPreview(null) }}>{t}</button>
            ))}
          </div>
          <label className={styles.fieldLabel}>目标作用域</label>
          <select className={styles.input} value={scope} onChange={e => {
            const next = e.target.value as 'project' | 'user'
            setScope(next)
            if (files.length) void runPreview(files, paths, next)
          }}>
            <option value="project">项目级（仅当前项目 .archcode/skills）</option>
            <option value="user">用户级（所有项目共享 skills 目录）</option>
          </select>

          <div className={styles.inset} style={{ marginTop: 14, textAlign: 'center', padding: '24px 12px' }}>
            <FolderUp size={28} style={{ color: 'var(--ac-brand-ink)', marginBottom: 6 }} />
            <div style={{ fontWeight: 600, fontSize: 14, marginBottom: 6 }}>
              {type === 0 ? '选择包含 SKILL.md 的文件夹' : type === 1 ? '选择单个 SKILL.md 文件' : '选择本地 ZIP 压缩包'}
            </div>
            <button type="button" className={styles.outline} disabled={busy} onClick={() => {
              if (type === 0) folderRef.current?.click()
              else if (type === 1) fileRef.current?.click()
              else zipRef.current?.click()
            }}><Upload size={14} /> {busy ? '校验中…' : '选择本地文件'}</button>
            <p style={{ marginTop: 8, fontSize: 12 }}>也可直接把文件拖到此区域</p>
          </div>
          <div
            onDragOver={e => e.preventDefault()}
            onDrop={e => { e.preventDefault(); pickFiles(e.dataTransfer.files) }}
            style={{ minHeight: 8 }}
          />
          {/* 隐藏输入用于保留相对路径 */}
          <input ref={folderRef} type="file" multiple style={{ display: 'none' }} aria-hidden
            {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} onChange={e => pickFiles(e.target.files)} />
          <input ref={fileRef} type="file" accept=".md" style={{ display: 'none' }} aria-hidden onChange={e => pickFiles(e.target.files)} />
          <input ref={zipRef} type="file" accept=".zip,application/zip" style={{ display: 'none' }} aria-hidden onChange={e => pickFiles(e.target.files)} />
          <p className={styles.hint}>限制：每包最多 500 个文件、解压后合计 32 MiB、单文件 10 MiB。拒绝绝对路径、路径越界、符号链接、大小写重名、缺少 SKILL.md 或多入口歧义。</p>
          {error && <div className={styles.errorText} role="alert">{error}</div>}
        </>
      ) : (
        <>
          <h3>{preview.name}</h3>
          <p>{preview.description}</p>
          <p className={styles.hint}>文件数 {preview.files.length} · 总大小 {(preview.total_bytes / 1024).toFixed(1)} KB</p>
          <pre className={styles.codeBlock}>{preview.files.map(f => `${f.path}  (${f.size} B)`).join('\n')}</pre>
          {preview.file_types.length > 0 && <p>显式声明关联格式：{preview.file_types.map(x => `.${x}`).join('、')}</p>}
          {preview.requires.length > 0 && <p>声明的 Python 依赖（导入不安装）：{preview.requires.join('、')}</p>}
          {preview.has_scripts && (
            <p className={styles.inset} style={{ color: 'var(--ac-state-warn)' }} role="status">
              包含可执行脚本文件：{preview.script_files.join('、')}。导入过程不会执行这些脚本；导入后默认为禁用状态，启用与调用仍需权限审批。
            </p>
          )}
          {conflict?.exists ? (
            <div className={styles.banner} data-tone="warn">
              <div>目标作用域已存在同名技能 {preview.name}（预览时已记录版本指纹）。若确认时外部文件已变更，服务端会拒绝替换以保护数据。</div>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap', fontSize: 13 }}>
                <input type="checkbox" checked={overwrite} onChange={e => setOverwrite(e.target.checked)} /> 显式替换已有同名技能
              </label>
            </div>
          ) : <p className={styles.hint}>目标位置无同名冲突。导入完成后默认禁用，由你决定何时启用。</p>}
          <div style={{ marginTop: 8 }}>
            <button type="button" className={styles.linkBtn} onClick={() => { if (liveToken.current) void api.skillImportCancel(ui.workspace, liveToken.current); liveToken.current = null; setPreview(null); setFiles([]); setPaths([]) }}>‹ 返回重新选择</button>
          </div>
          {error && <div className={styles.errorText} role="alert">{error}</div>}
        </>
      )}
    </Modal>
  )
}
