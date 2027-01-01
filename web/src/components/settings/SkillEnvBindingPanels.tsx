import { useCallback, useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import {
  api, ApiError,
  type SkillBindingsState, type SkillDetailInfo, type SkillEnvStatus,
  type SkillCleanupResult, type SkillInstallJob, type SkillInstallPreview,
} from '../../api'
import styles from '../SettingsPanel.module.css'
import { useSettingsUi } from './common'

export function BindingPanel({ skill }: { skill: SkillDetailInfo }) {
  const ui = useSettingsUi()
  const [data, setData] = useState<SkillBindingsState | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    if (!ui.workspace) return
    try {
      setData(await api.skillBindings(ui.workspace))
      setError('')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [ui.workspace])

  useEffect(() => { void load() }, [load])

  const act = async (fn: () => Promise<unknown>, okMsg: string) => {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await fn()
      await load()
      setNotice(okMsg)
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setError(e.message + '（已重新加载最新绑定，请确认后重试）')
        await load()
      } else {
        setError(e instanceof Error ? e.message : String(e))
      }
    } finally {
      setBusy(false)
    }
  }

  const formats = (skill.candidate_formats ?? []).filter(f => f.ext === 'pdf' || f.ext === 'docx')
  const explicitFmts = (skill.file_types ?? [])

  return (
    <div>
      <p className={styles.inset}>
        首版持久绑定仅对当前项目生效，记录来源、相对条目标识与文件 SHA256 版本指纹（不保存临时预览标识）。
        技能被外部修改或禁用后绑定会提示失效，绝不自动切换到其他同名版本。
      </p>
      <h3>识别到的格式线索</h3>
      {explicitFmts.length === 0 && !formats.some(f => f.kind === 'weak') && (
        <p>无显式或保守弱匹配线索（未按正文或脚本推断）。</p>
      )}
      {explicitFmts.map(x => <p key={`ex-${x}`}>• <code>{x}</code>：显式 <code>file_types</code> 声明</p>)}
      {formats.filter(f => f.kind === 'weak').map(f => <p key={`wk-${f.ext}`}>• 候选 .{f.ext}：{f.reason}</p>)}

      <h3>当前项目的持久绑定</h3>
      {error && <div className={styles.errorText} role="alert">{error}</div>}
      {notice && <div className={styles.banner} data-tone="ok" role="status">{notice}</div>}
      {(!ui.workspace) && <p className={styles.hint}>请先打开项目工作区后进行项目级绑定。</p>}
      {ui.workspace && (['pdf', 'docx'] as const).map(ext => {
        const b = data?.bindings?.[ext]
        const isThis = b?.skill_id === skill.id
        return (
          <div key={ext} className={styles.inset} style={{ marginBottom: 8 }} data-testid={`binding-row-${ext}`}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <strong style={{ flex: 1 }}>.{ext} {ext === 'pdf' ? 'PDF 文档' : 'Word 文档'}</strong>
              {b ? (
                <span className={styles.status} data-tone={b.valid ? 'ok' : 'warn'}>
                  {b.valid ? `已绑定：${b.name}` : `失效：${b.reason_text}`}
                </span>
              ) : <span className={styles.status}>未绑定</span>}
            </div>
            <div style={{ marginTop: 6, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {b && isThis ? (
                <>
                  {!b.valid && (
                    <button type="button" className={styles.outline} disabled={busy} onClick={() => void act(
                      () => api.skillBindSave(ui.workspace, { ext, skill_id: skill.id, revision: data!.revision, confirm_changed: true }),
                      `已重新确认 ${skill.name} 的当前文件版本`,
                    )}>确认重新绑定当前版本</button>
                  )}
                  <button type="button" className={styles.outline} disabled={busy} onClick={() => void act(
                    () => api.skillUnbind(ui.workspace, ext, data!.revision), `已解除当前项目的 .${ext} 绑定`,
                  )}>解除绑定</button>
                </>
              ) : (
                <button type="button" className={styles.outline} disabled={busy || !skill.enabled} onClick={() => void act(
                  () => api.skillBindSave(ui.workspace, { ext, skill_id: skill.id, revision: data?.revision ?? 0 }),
                  `已绑定为当前项目 .${ext} 首选技能（仅表示偏好，运行能力以检测和执行结果为准）`,
                )}>{b ? `改为此技能（更换 .${ext} 绑定）` : `绑定为当前项目 .${ext} 首选技能`}</button>
              )}
            </div>
            {!skill.enabled && !b && <p style={{ marginBottom: 0, fontSize: 12 }}>技能当前已禁用，可先启用再绑定。</p>}
          </div>
        )
      })}
    </div>
  )
}

export function RuntimeEnvPanel({ skill }: { skill: SkillDetailInfo }) {
  const ui = useSettingsUi()
  const [status, setStatus] = useState<SkillEnvStatus | null>(null)
  const [interpreters, setInterpreters] = useState<Array<{ path: string; version: string; label: string }>>([])
  const [recipes, setRecipes] = useState<Array<{ id: string; title: string; installable: boolean; scope: string }>>([])
  const [selectedInterp, setSelectedInterp] = useState('')
  const [customInterp, setCustomInterp] = useState('')
  const [confirmCreate, setConfirmCreate] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [selectedRecipes, setSelectedRecipes] = useState<string[]>([])
  const [depsResult, setDepsResult] = useState<AttachmentSkillMatch['env'] | null>(null)
  const [installPreview, setInstallPreview] = useState<SkillInstallPreview | null>(null)
  const [job, setJob] = useState<SkillInstallJob | null>(null)
  const [cleanupPreview, setCleanupPreview] = useState<SkillCleanupResult | null>(null)
  const [cleanupSelected, setCleanupSelected] = useState<string[]>([])
  const [cleanupBusy, setCleanupBusy] = useState(false)

  type AttachmentSkillMatch = import('../../api').AttachmentSkillMatch

  const refreshAll = useCallback(async () => {
    if (!ui.workspace) return
    try {
      const [st, rec] = await Promise.all([api.skillEnvStatus(ui.workspace), api.skillEnvRecipes()])
      setStatus(st)
      setRecipes(rec.recipes)
      setSelectedRecipes(prev => prev.length ? prev : rec.recipes.filter(r => r.installable && r.formats.some(f => (skill.file_types || []).includes(f) || (skill.candidate_formats || []).some(c => c.ext === f))).map(r => r.id))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [ui.workspace, skill.file_types, skill.candidate_formats])

  useEffect(() => {
    void refreshAll()
    api.skillEnvInterpreters().then(r => {
      setInterpreters(r.interpreters.filter(i => !i.label.includes('ArchCode 当前运行环境')))
    }).catch(() => {})
  }, [refreshAll])

  // 刷新/重新进入面板后从服务端恢复最近一次安装终态（保持终态一致）
  useEffect(() => {
    if (!ui.workspace) return
    let alive = true
    api.skillInstallStatus(ui.workspace).then(r => {
      if (alive && r.job) setJob(r.job)
    }).catch(() => {})
    return () => { alive = false }
  }, [ui.workspace])

  // 轮询安装任务状态
  useEffect(() => {
    if (!job || job.state !== 'running' || !ui.workspace) return
    const t = window.setInterval(async () => {
      try {
        const r = await api.skillInstallStatus(ui.workspace)
        if (r.job) {
          setJob(r.job)
          if (r.job.state !== 'running') {
            setInstallPreview(null)
            void refreshAll()
            if (r.job.state === 'done') void runDepsCheck()
          }
        }
      } catch { /* 轮询失败忽略 */ }
    }, 1000)
    return () => window.clearInterval(t)
  }, [job, ui.workspace, refreshAll])

  const runDepsCheck = async () => {
    setBusy(true)
    setError('')
    try {
      const r = await api.skillDepsCheck(ui.workspace, skill.id, selectedRecipes)
      setDepsResult(r.env)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const doPrepare = async () => {
    const interp = customInterp.trim() || selectedInterp
    setBusy(true)
    setError('')
    try {
      await api.skillEnvPrepare(ui.workspace, status?.state === 'needs_rebuild' ? { rebuild: true } : { interpreter: interp })
      setConfirmCreate(false)
      await refreshAll()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const toggleRecipe = (id: string) => {
    setSelectedRecipes(prev => prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id])
  }

  return (
    <div>
      <h3>项目隔离运行环境</h3>
      <div className={styles.inset} data-testid="skill-env-status-box">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <strong style={{ flex: 1 }}>环境状态：
            {status?.state === 'ready' ? '已就绪' : status?.state === 'needs_rebuild' ? '迁移后需重建' : status?.state === 'broken' ? '环境异常' : status?.state === 'invalid_config' ? '配置损坏' : '未配置'}
          </strong>
          <button type="button" className={styles.iconBtn} aria-label="刷新环境状态" onClick={() => void refreshAll()}><RefreshCw size={14} /></button>
        </div>
        {status?.state === 'ready' && (
          <>
            <p>解释器：<code style={{ wordBreak: 'break-all' }}>{status.python}</code>（{status.python_version}）</p>
            <p>已装包：{status.packages && Object.keys(status.packages).length ? Object.entries(status.packages).map(([k, v]) => `${k}==${v}`).join('、') : '暂无配方包'}</p>
          </>
        )}
        {status && status.state !== 'ready' && (
          <p>{status.state_reason || (status.state === 'not_configured' ? `Bash 默认解析的解释器：${status.default_python || '未找到'}（非受控技能环境）` : '')}</p>
        )}
        <p style={{ marginBottom: 0, fontSize: 12 }}>环境目录位置：<code>{status?.envs_root}</code>（位于项目数据目录，随项目数据目录迁移；绝不写入系统 Python 或项目开发 .venv）</p>
      </div>

      {status?.state !== 'ready' || confirmCreate ? (
        <div className={styles.formCard} style={{ marginTop: 8 }}>
          <strong style={{ fontSize: 13 }}>选择已安装的 Python 解释器（3.9–3.13）</strong>
          <select className={styles.input} aria-label="选择基础解释器" value={selectedInterp} onChange={e => setSelectedInterp(e.target.value)}>
            <option value="">— 选择检测到的解释器 —</option>
            {interpreters.map(i => <option key={i.path} value={i.path}>{i.label} · {i.path}</option>)}
          </select>
          <label className={styles.fieldLabel}>或手动输入解释器完整路径（如 D:\Python\python.exe）</label>
          <input className={styles.input} aria-label="自定义解释器路径" value={customInterp} placeholder="python.exe 完整路径" onChange={e => setCustomInterp(e.target.value)} />
          {confirmCreate ? (
            <div className={styles.banner} data-tone="warn" role="status">
              <div>确认使用解释器 <code>{customInterp.trim() || selectedInterp}</code> 创建新的项目隔离虚拟环境？该操作仅创建环境目录，不安装第三方包、不改系统 PATH。</div>
              <div style={{ display: 'flex', gap: 6 }}>
                <button type="button" className={styles.cancelBtn} onClick={() => setConfirmCreate(false)}>取消</button>
                <button type="button" className={styles.primary} disabled={busy} onClick={() => void doPrepare()}>{busy ? '创建中…' : '确认创建'}</button>
              </div>
            </div>
          ) : (
            <div style={{ marginTop: 8 }}>
              <button type="button" className={styles.primary} disabled={busy || !(customInterp.trim() || selectedInterp)} onClick={() => setConfirmCreate(true)}>准备创建隔离环境…</button>
            </div>
          )}
        </div>
      ) : (
        <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
          <button type="button" className={styles.outline} onClick={() => setConfirmCreate(true)}>更换解释器重建环境</button>
          <button type="button" className={styles.outline} disabled={busy || cleanupBusy} onClick={async () => {
            setCleanupBusy(true)
            setError('')
            try {
              const r = await api.skillEnvCleanup(ui.workspace, { confirm: false })
              setCleanupPreview(r)
              setCleanupSelected((r.removable ?? []).map(x => x.id))
            } catch (e) {
              setError(e instanceof Error ? e.message : String(e))
            } finally {
              setCleanupBusy(false)
            }
          }}>预览清理非活动环境</button>
        </div>
      )}

      {status?.state === 'needs_rebuild' && (
        <div className={styles.banner} data-tone="warn">
          <div>检测到项目数据目录迁移，虚拟环境路径不可直接搬运。已保留基础解释器与锁定配方。</div>
          <button type="button" className={styles.primary} disabled={busy} onClick={() => void doPrepare()}>{busy ? '重建中…' : '按配方重建隔离环境'}</button>
        </div>
      )}

      {cleanupPreview && (
        <div className={styles.inset} style={{ marginTop: 8 }} data-testid="cleanup-preview">
          {cleanupPreview.reason && <div className={styles.errorText} role="alert">{cleanupPreview.reason}</div>}
          <p>已确认归属且可清理的环境 {cleanupPreview.removable?.length ?? 0} 个；受保护（活动/使用中/构建中）{cleanupPreview.protected?.length ?? 0} 个；未确认归属已跳过 {cleanupPreview.skipped?.length ?? 0} 个。</p>
          {(cleanupPreview.removable ?? []).length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, margin: '6px 0' }}>
              {(cleanupPreview.removable ?? []).map(item => (
                <label key={item.id} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
                  <input type="checkbox" checked={cleanupSelected.includes(item.id)}
                    onChange={e => setCleanupSelected(prev => e.target.checked ? [...prev, item.id] : prev.filter(x => x !== item.id))} />
                  <code>{item.id}</code>
                  <span className={styles.status}>{item.kind === 'retired' ? '已移出待物理清理' : item.lifecycle === 'pending_cleanup' ? '上次提交残留待处理' : '旧环境'}</span>
                  {item.note && <span style={{ color: 'var(--ac-label-tertiary)' }}>{item.note}</span>}
                </label>
              ))}
            </div>
          )}
          {(cleanupPreview.skipped ?? []).length > 0 && (
            <div style={{ fontSize: 12, color: 'var(--ac-label-tertiary)' }}>
              {(cleanupPreview.skipped ?? []).map(x => <div key={x.id}>• <code>{x.id}</code>：{x.reason}</div>)}
            </div>
          )}
          {(cleanupPreview.deleted || cleanupPreview.retired || cleanupPreview.failed) && (cleanupPreview.deleted?.length || cleanupPreview.retired?.length || cleanupPreview.failed?.length) ? (
            <div style={{ fontSize: 12, marginTop: 6 }} data-testid="cleanup-result">
              <div>已删除：{cleanupPreview.deleted?.length ?? 0}；已移出待清理：{cleanupPreview.retired?.length ?? 0}；跳过：{cleanupPreview.skipped?.length ?? 0}；失败：{cleanupPreview.failed?.length ?? 0}</div>
              {(cleanupPreview.retired ?? []).map(x => <div key={`r-${x.id}`}>• 移出待清理：<code>{x.id}</code> {x.reason}</div>)}
              {(cleanupPreview.failed ?? []).map(x => <div key={`f-${x.id}`}>• 失败：<code>{x.id}</code> {x.reason}</div>)}
            </div>
          ) : null}
          <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
            <button type="button" className={styles.outline} onClick={() => { setCleanupPreview(null); setCleanupSelected([]) }}>关闭</button>
            {cleanupPreview.token && (
              <button type="button" className={styles.primary} disabled={cleanupBusy || !cleanupSelected.length} onClick={async () => {
                setCleanupBusy(true)
                setError('')
                try {
                  const r = await api.skillEnvCleanup(ui.workspace, { confirm: true, token: cleanupPreview.token, ids: cleanupSelected })
                  setCleanupPreview({ ...cleanupPreview, ...r, removable: [], token: undefined })
                  setCleanupSelected([])
                  await refreshAll()
                } catch (e) {
                  setError(e instanceof Error ? e.message : String(e))
                } finally {
                  setCleanupBusy(false)
                }
              }}>{cleanupBusy ? '清理中…' : `确认清理选中的 ${cleanupSelected.length} 个环境`}</button>
            )}
          </div>
        </div>
      )}

      <h3>依赖检查（只读元数据，不导入第三方包）</h3>
      <p className={styles.hint}>检查当前环境解释器下的发行包元数据与顶层模块文件；显式 <code>requires</code> 与勾选的配方一并核对。区分「缺少」与「未核实」。</p>
      {recipes.filter(r => r.installable).map(r => (
        <label key={r.id} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, padding: '3px 0' }}>
          <input type="checkbox" checked={selectedRecipes.includes(r.id)} onChange={() => toggleRecipe(r.id)} />
          {r.title}
        </label>
      ))}
      <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
        <button type="button" className={styles.outline} disabled={busy || !ui.workspace} onClick={() => void runDepsCheck()}>{busy ? '检查中…' : '检查环境'}</button>
        {recipes.filter(r => r.installable).map(r => (
          <button key={r.id} type="button" className={styles.outline} disabled={job?.state === 'running'} onClick={async () => {
            setError('')
            try {
              const pv = await api.skillInstallPreview(ui.workspace, r.id)
              setInstallPreview(pv)
            } catch (e) {
              setError(e instanceof Error ? e.message : String(e))
            }
          }}>查看安装内容 · {r.id === 'pdf-text-pypdf' ? 'PDF' : 'Word'}</button>
        ))}
      </div>

      {depsResult && (
        <div className={styles.inset} style={{ marginTop: 8 }} data-testid="deps-check-results">
          <p>目标解释器：<code>{depsResult.interpreter}</code>（{depsResult.target === 'project_skill_env' ? '项目隔离环境' : 'PATH 默认解释器'}）</p>
          {!depsResult.results?.length && <p>未声明 Python 依赖且未勾选安装配方。</p>}
          {depsResult.results?.map(r => (
            <div key={r.key} style={{ display: 'flex', gap: 8, alignItems: 'center', marginTop: 4, flexWrap: 'wrap' }}>
              <code>{r.key}</code>
              <span className={styles.status} data-tone={r.status === 'installed' ? 'ok' : r.status === 'missing' ? 'error' : 'warn'}>
                {r.status === 'installed' ? `已安装 ${r.version || ''}` : r.status === 'missing' ? '明确缺少' : '未核实'}
              </span>
              <span style={{ fontSize: 12, color: 'var(--ac-label-tertiary)' }}>{r.detail}</span>
            </div>
          ))}
        </div>
      )}

      {installPreview && (
        <div className={styles.formCard} data-testid="install-preview-box" style={{ marginTop: 10, borderColor: 'var(--ac-brand-soft-border)' }}>
          <strong>确认安装预览 · {installPreview.recipe?.title}</strong>
          <p style={{ fontSize: 12, color: 'var(--ac-label-secondary)' }}>{installPreview.recipe?.scope || installPreview.message}</p>
          <p style={{ fontSize: 12 }}>目标环境解释器：<code>{String(installPreview.env?.python || '')}</code></p>
          <p style={{ fontSize: 12 }}>包来源：{installPreview.source?.label}</p>
          {installPreview.packages?.map(p => (
            <div key={p.dist} style={{ fontFamily: 'var(--ac-font-code)', fontSize: 12 }}>• {p.dist}=={p.version} {p.currently_installed ? '（当前已有同版本，新环境仍完整保留）' : ''}</div>
          ))}
          <p style={{ fontSize: 12 }}>联网影响：{installPreview.impacts?.network ? '需要访问包源下载 wheel（会校验官方 SHA256）' : '离线本地包源'}；磁盘剩余约 {Math.round(Number(installPreview.impacts?.disk_free_bytes || 0) / 1048576)} MiB。不改系统 Python 与主项目 .venv。</p>
          {installPreview.version_conflicts?.length ? <div className={styles.errorText}>版本冲突：{installPreview.version_conflicts.join('；')}</div> : null}
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 8 }}>
            <button type="button" className={styles.cancelBtn} onClick={() => setInstallPreview(null)}>取消</button>
            <button type="button" className={styles.primary} disabled={!installPreview.ok || job?.state === 'running'} onClick={async () => {
              setBusy(true)
              try {
                await api.skillInstallStart(ui.workspace, installPreview.token!)
                const st = await api.skillInstallStatus(ui.workspace)
                setJob(st.job)
              } catch (e) {
                setError(e instanceof Error ? e.message : String(e))
              } finally {
                setBusy(false)
              }
            }}>确认安装</button>
          </div>
        </div>
      )}

      {job && (
        <div className={styles.inset} data-testid="install-job-status" style={{ marginTop: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <strong style={{ flex: 1 }}>安装任务：{job.state === 'running' ? (job.committing ? '正在提交切换…' : '进行中') : job.state === 'done' ? '成功' : job.state === 'cancelled' ? '已取消' : '失败'}</strong>
            {job.state === 'running' && (
              <button type="button" className={styles.outline} disabled={!!job.committing} onClick={async () => {
                try {
                  const r = await api.skillInstallCancel(ui.workspace, job.job_id)
                  if (!r.cancel_requested) setError(r.message)
                  else setNotice(r.message)
                } catch (e) {
                  setError(e instanceof Error ? e.message : String(e))
                }
              }}>{job.committing ? '已进入提交阶段' : '取消安装'}</button>
            )}
          </div>
          <p>{job.step}{job.stage && job.state !== 'done' ? `（阶段：${job.stage}${job.reason_code ? ` / ${job.reason_code}` : ''}）` : ''}</p>
          {job.error && <div className={styles.errorText} role="alert">{job.error}</div>}
          {job.state !== 'running' && job.old_env_usable != null && (
            <p style={{ fontSize: 12 }}>原环境状态：{job.old_env_usable ? '已检测到原环境解释器' : '未能确认原环境可用，请检查环境配置'}</p>
          )}
          {job.state === 'done' && job.result?.env_id && (
            <p style={{ fontSize: 12 }}>新环境：<code>{job.result.env_id}</code>（已切换，旧环境保留可回退）</p>
          )}
          {(job.log || []).length > 0 && <pre className={styles.codeBlock} style={{ maxHeight: 120 }}>{(job.log || []).slice(-8).join('\n')}</pre>}
        </div>
      )}

      <h3>手动准备的能力</h3>
      {recipes.filter(r => !r.installable).map(r => (
        <p key={r.id} className={styles.hint}>• <strong>{r.title}</strong>：{r.scope}（不提供自动安装按钮）</p>
      ))}

      {notice && <div className={styles.banner} data-tone="ok" role="status">{notice}</div>}
      {error && <div className={styles.errorText} role="alert">{error}</div>}
    </div>
  )
}
