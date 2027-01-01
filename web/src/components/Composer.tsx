import { useUploads } from './Attachments'
import { Plus, ShieldCheck, ChevronDown, ArrowUp, ListPlus, ChartNoAxesColumn } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { TurnControls } from './TurnControls'
import type { Clip, HistoryRef } from '../state/sessionState'
import { api, type AttachmentSkillMatch } from '../api'
import { fmtInt, fmtPercent, fmtTokens } from '../format'
import type { ContextInfo, UsageTotal } from '../types'
import ContextMeter from './ContextMeter'
import styles from './Composer.module.css'

interface Props {
  running: boolean
  disabled: boolean
  workspace: string
  usage: UsageTotal | null
  context: ContextInfo | null
  permissionMode: string
  planMode: boolean
  modelName: string
  providers: Array<{ name: string; model: string; protocol: string }>
  mediaSession?:import('../state/sessionState').SessionState
  mediaUpdate:()=>void
  clips: Clip[]
  changeClips: (clips:Clip[])=>void
  historyRefs: HistoryRef[]
  changeHistoryRefs: (refs:HistoryRef[])=>void
  sessionId: string
  /** 当前会话生效模型(服务端口径:override 或全局默认)。 */
  sessionModel: { provider: string; model: string; override: boolean } | null
  /** 切换成功后同步 App 侧状态(重置项的渲染条件依赖它)。 */
  onSessionModelChange: (m: { provider: string; model: string; override: boolean }) => void
  onSend: (text: string) => boolean
  draft: string
  onDraftChange: (text: string, pickedPath?: string) => void
  onContext?: () => void
  onError: (message: string) => void
  reloadVersion?: number
  onAbort: () => void
  onNewSession: () => void
  onModeChange: (mode: string) => void
  onExitPlan?: () => void
  onOpenSettings: () => void
  onManageSkillForAttachment?: (ctx: { attachmentId: string; name: string; ext: string }) => void
}

interface MenuEntry {
  name: string
  desc: string
  kind: 'command' | 'skill'
}

const labels: Record<string, string> = { default: '默认确认', accept: '自动接受编辑', bypass: '跳过确认' }
const MODES = ['default', 'accept', 'bypass'] as const

/** 输入卡:编辑器(14 行封顶 + / 触发指令列表)+ 控制行(§10.3/§10.7)。 */
export default function Composer({
  running,
  disabled,
  workspace,
  usage,
  context,
  permissionMode,
  planMode,
  modelName,
  providers,
  mediaSession,mediaUpdate,clips, changeClips, historyRefs, changeHistoryRefs, sessionId,
  sessionModel,
  onSessionModelChange,
  onSend,
  draft,
  onDraftChange: setDraft,
  onError,
  reloadVersion,
  onAbort,
  onNewSession,
  onModeChange,
  onExitPlan,
  onOpenSettings,
  onContext,
  onManageSkillForAttachment,
}: Props) {
  const [popup, setPopup] = useState<'menu' | 'at' | 'mode' | 'model' | 'usage' | null>(null)
  const [selected, setSelected] = useState(0)
  const menuOpen = popup === 'menu'
  const atOpen = popup === 'at'
  const modeOpen = popup === 'mode'
  const modelOpen = popup === 'model'
  const usageOpen = popup === 'usage'
  const [menuQuery, setMenuQuery] = useState('') // slash 触发时 = "/" 后的过滤词
  const [atQuery, setAtQuery] = useState('') // @ 后的文件名过滤词
  const [atItems, setAtItems] = useState<string[]>([])
  const media=useUploads(mediaSession,mediaUpdate,onError,JSON.stringify([modelName,sessionModel,reloadVersion]),onOpenSettings)
  const currentModel = sessionModel?.model ?? modelName
  const [switchingModel, setSwitchingModel] = useState(false)
  const [skills, setSkills] = useState<Array<{ name: string; description: string }>>([])
  const editorRef = useRef<HTMLTextAreaElement>(null)
  const rootRef = useRef<HTMLDivElement>(null)
  const [skillHints, setSkillHints] = useState<Record<string, AttachmentSkillMatch>>({})
  const [expandedAtt, setExpandedAtt] = useState<string | null>(null)
  const [lastSkillManage, setLastSkillManage] = useState<{ attachmentId: string; name: string; ext: string } | null>(null)

  const fileAttachments = (mediaSession?.attachments ?? []).filter(a => a.kind !== 'image')
  const attKey = fileAttachments.map(a => a.id + ':' + a.name).join(',')
  useEffect(() => {
    if (!workspace || !attKey) { setSkillHints({}); return }
    const c = new AbortController()
    const targets = (mediaSession?.attachments ?? []).filter(a => a.kind !== 'image')
    Promise.all(targets.map(async a => {
      const ext = a.name.split('.').pop()?.toLowerCase() || ''
      const r = await api.skillAttachmentMatch(workspace, ext, a.id, sessionId, c.signal)
      return [a.id, r] as const
    })).then(entries => {
      if (!c.signal.aborted) setSkillHints(Object.fromEntries(entries))
    }).catch(() => {})
    return () => c.abort()
  }, [workspace, attKey, reloadVersion, sessionId])

  const refreshOneAttachment = async (id: string) => {
    const a = fileAttachments.find(x => x.id === id)
    if (!a || !workspace) return
    const ext = a.name.split('.').pop()?.toLowerCase() || ''
    const r = await api.skillAttachmentMatch(workspace, ext, a.id, sessionId)
    setSkillHints(prev => ({ ...prev, [id]: r }))
  }

  const doSessionChoice = async (id: string, action: 'plain' | 'choose' | 'clear', skillId?: string) => {
    if (!sessionId || sessionId.startsWith('draft-')) {
      onError('发送首条消息后可为当前会话固定本次选择；当前已重新预检')
      return
    }
    try {
      await api.sessionSkillChoice(sessionId, { attachment_id: id, action, ...(skillId ? { skill_id: skillId } : {}) })
      await refreshOneAttachment(id)
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e))
    }
  }

  useEffect(() => {
    setSkills([])
    if (!workspace) return
    let cancelled = false
    api.skills(workspace).then((items) => {
      if (!cancelled) setSkills(items)
    }).catch((e) => {
      if (!cancelled) onError(`加载技能失败：${e.message}`)
    })
    return () => { cancelled = true }
  }, [workspace, reloadVersion, onError])

  useEffect(() => {
    setPopup(null)
  }, [sessionId, workspace])

  const changeModel = async (provider: string, model: string) => {
    if (!sessionId || switchingModel) return
    setSwitchingModel(true)
    try {
      const result = await api.setSessionModel(sessionId, provider, model)
      onSessionModelChange({ provider: result.provider, model: result.model, override: result.override })
      setPopup(null)
    } catch (e) {
      onError(`切换模型失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setSwitchingModel(false)
    }
  }

  useEffect(() => {
    const el = editorRef.current
    if (!el) return
    el.style.height = 'auto'
    // 14 行封顶(14 × 22px),之下自增高
    el.style.height = `${Math.min(el.scrollHeight, 14 * 22)}px`
  }, [draft])

  // 编辑器外点击关闭所有弹出菜单
  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setPopup(null)
      }
    }
    window.addEventListener('pointerdown', onDown)
    return () => window.removeEventListener('pointerdown', onDown)
  }, [])

  const onDraftChange = (value: string) => {
    setDraft(value)
    setSelected(0)
    // "/"(开头)→ 指令列表;"@词"(行内)→ 文件引用菜单(§13-B1);两者互斥
    if (/^\/\S*$/.test(value)) {
      setMenuQuery(value.slice(1))
      setPopup('menu')
      return
    }
    const atMatch = /(^|\s)@([^\s@]*)$/.exec(value)
    if (atMatch) {
      setAtQuery(atMatch[2])
      setPopup('at')
      return
    }
    setPopup(null)
    setMenuQuery('')
  }

  // @ 菜单防抖搜索(§13-B1)
  useEffect(() => {
    setAtItems([])
    if (!atOpen || !workspace) return
    let cancelled = false
    const timer = setTimeout(() => {
      api
        .filesSearch(workspace, atQuery)
        .then((r) => {
          if (!cancelled) setAtItems(r.results)
        })
        .catch((e) => {
          if (!cancelled) onError(`查找文件失败：${e.message}`)
        })
    }, 300)
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [atOpen, atQuery, workspace, onError])

  /** 指令 + 技能的合并清单(slash 模式按 query 过滤)。 */
  const menuItems = useMemo(() => {
    const commands: MenuEntry[] = [
      { name: 'plan', desc: '进入或退出计划模式', kind: 'command' },
      { name: 'new', desc: '新建会话', kind: 'command' },
    ]
    const skillEntries: MenuEntry[] = skills.map((s) => ({
      name: s.name,
      desc: s.description,
      kind: 'skill',
    }))
    const all = [...commands, ...skillEntries]
    const q = menuQuery.toLowerCase()
    return q ? all.filter((m) => m.name.toLowerCase().includes(q)) : all
  }, [menuQuery, skills])

  useEffect(() => {
    rootRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' })
  }, [selected, popup])

  const pickEntry = (entry: MenuEntry) => {
    setPopup(null)
    setMenuQuery('')
    if (entry.kind === 'command' && entry.name === 'new') {
      if (draft.startsWith('/')) setDraft('')
      onNewSession()
      editorRef.current?.focus()
      return
    }
    // /plan 与技能:插入文本,Enter 发送(服务端 /plan 拦截;技能由 LLM 解析)
    const rest = draft.replace(/^\/\S*\s*/, '')
    setDraft('/' + entry.name + ' ' + rest)
    editorRef.current?.focus()
  }

  /** 选中 @ 文件:替换草稿末尾的 @token 为相对路径 + 空格。 */
  const pickFile = (path: string) => {
    setPopup(null)
    setAtQuery('')
    setDraft(draft.slice(0, draft.lastIndexOf('@')) + path + ' ', path)
    editorRef.current?.focus()
  }

  const submit = () => {
    // running 时允许提交=入队(当前任务完成后 FIFO 执行,服务端裁决);
    // 有草稿时可按 Enter 或点击加入队列。
    if (disabled || media.blocked || (!draft.trim()&&!media.has) || !onSend(draft)) return
    setDraft('')
    setPopup(null)
    setMenuQuery('')
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.nativeEvent.isComposing) return
    if (e.key === 'Escape') {
      setPopup(null)
      return
    }
    const count = atOpen ? atItems.length : menuOpen ? menuItems.length : 0
    if (count && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      e.preventDefault()
      setSelected(i => (i + (e.key === 'ArrowDown' ? 1 : -1) + count) % count)
      return
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      if (menuOpen && menuItems.length > 0) {
        pickEntry(menuItems[selected] ?? menuItems[0])
        return
      }
      if (atOpen && atItems.length > 0) {
        pickFile(atItems[selected] ?? atItems[0])
        return
      }
      submit()
    }
  }

  return (
    <div className={styles.root} ref={rootRef} onKeyDown={e => {
      if (e.key === 'Escape' && !e.nativeEvent.isComposing) setPopup(null)
    }}>
      {media.view}
      {fileAttachments.length > 0 && (
        <div className="attachmentSkillHints" style={{ padding: '2px 2px 6px', display: 'flex', flexDirection: 'column', gap: 4 }}>
          {fileAttachments.map(a => {
            const ext = a.name.split('.').pop()?.toLowerCase() || ''
            const hint = skillHints[a.id]
            const isOpen = expandedAtt === a.id
            const kindLabel = (k: string) => k === 'binding' ? '项目绑定' : k === 'explicit' ? '明确声明' : k === 'choice' ? '本次指定' : '描述弱匹配'
            return (
              <div key={a.id} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                <div data-testid={`attachment-skill-row-${a.id}`} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, flexWrap: 'wrap', color: 'var(--ac-label-tertiary)' }}>
                  <span style={{ fontWeight: 500, color: 'var(--ac-label-secondary)', maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{a.name}</span>
                  <span data-testid={`attachment-skill-status-${a.id}`} data-status={hint?.status ?? 'loading'}
                    style={{ color: hint?.status === 'available' ? 'var(--ac-state-success)' : hint?.status === 'unknown' || !hint ? 'var(--ac-label-tertiary)' : 'var(--ac-state-warn)' }}>
                    {hint ? hint.detail : '正在检查技能关联…'}
                  </span>
                  {hint && (
                    <button type="button" data-testid={`attachment-skill-detail-toggle-${a.id}`} aria-expanded={isOpen}
                      style={{ color: 'var(--ac-brand-ink)', background: 'none', border: 0, cursor: 'pointer', fontSize: 12, padding: '1px 4px' }}
                      onClick={() => setExpandedAtt(isOpen ? null : a.id)}>
                      {isOpen ? '收起' : '详情'}
                    </button>
                  )}
                  {onManageSkillForAttachment && (
                    <button type="button" data-testid={`attachment-skill-manage-${a.id}`} style={{ color: 'var(--ac-brand-ink)', background: 'none', border: 0, cursor: 'pointer', fontSize: 12, padding: '1px 4px' }}
                      onClick={() => {
                        const ctx = { attachmentId: a.id, name: a.name, ext }
                        setLastSkillManage(ctx)
                        onManageSkillForAttachment(ctx)
                      }}>
                      {hint?.status === 'available' ? '查看技能' : '管理技能'}
                    </button>
                  )}
                </div>
                {isOpen && hint && (
                  <div data-testid={`attachment-skill-detail-${a.id}`} style={{ marginLeft: 4, padding: '8px 10px', borderRadius: 8, background: 'var(--ac-bg-layer-2)', fontSize: 12, color: 'var(--ac-label-secondary)', display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <div>匹配方式：{hint.match_kind ? kindLabel(hint.match_kind) : '无'} · 仅依据技能声明/元数据关联，不代表文件内容一定可读。</div>
                    {hint.env?.interpreter && <div>核验解释器：<code style={{ fontSize: 11 }}>{hint.env.interpreter}</code>（{hint.env.target === 'project_skill_env' ? '项目隔离环境' : 'PATH 默认解释器'}）</div>}
                    {(hint.candidates || []).slice(0, 6).map(c => (
                      <div key={c.skill_id} style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <strong>{c.name}</strong>
                        <span style={{ fontSize: 11, color: 'var(--ac-label-tertiary)' }}>{sourceShort(c.source)} · {kindLabel(c.match_kind)}{c.enabled ? '' : ' · 已禁用'}</span>
                        <span style={{ fontSize: 11, flex: 1, minWidth: 120, color: 'var(--ac-label-tertiary)' }}>{c.reason_text}</span>
                        {sessionId && !sessionId.startsWith('draft-') && (
                          <button type="button" data-testid={`choose-skill-once-${c.skill_id}`} disabled={!c.enabled} style={{ color: 'var(--ac-brand-ink)', background: 'none', border: 0, cursor: 'pointer', fontSize: 12 }}
                            onClick={() => void doSessionChoice(a.id, 'choose', c.skill_id)}>仅本次选择</button>
                        )}
                      </div>
                    ))}
                    {sessionId && !sessionId.startsWith('draft-') && (
                      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 2 }}>
                        <button type="button" style={{ color: 'var(--ac-brand-ink)', background: 'none', border: 0, cursor: 'pointer', fontSize: 12, padding: 0 }}
                          onClick={() => void doSessionChoice(a.id, 'plain')}>按普通文件发送</button>
                        {hint.session_choice && (
                          <button type="button" style={{ color: 'var(--ac-brand-ink)', background: 'none', border: 0, cursor: 'pointer', fontSize: 12, padding: 0 }}
                            onClick={() => void doSessionChoice(a.id, 'clear')}>清除会话选择</button>
                        )}
                        {onManageSkillForAttachment && (
                          <button type="button" style={{ color: 'var(--ac-brand-ink)', background: 'none', border: 0, cursor: 'pointer', fontSize: 12, padding: 0 }}
                            onClick={() => onManageSkillForAttachment({ attachmentId: a.id, name: a.name, ext })}>关联或更换项目绑定…</button>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
          {lastSkillManage && fileAttachments.some(a => a.id === lastSkillManage.attachmentId) && onManageSkillForAttachment && (
            <div>
              <button type="button" data-testid="return-skill-settings" style={{ color: 'var(--ac-brand-ink)', background: 'none', border: 0, cursor: 'pointer', fontSize: 12, padding: '2px 4px' }}
                onClick={() => onManageSkillForAttachment(lastSkillManage)}>
                ← 返回技能设置
              </button>
            </div>
          )}
        </div>
      )}
      <TurnControls clips={clips} change={changeClips} historyRefs={historyRefs} changeHistoryRefs={changeHistoryRefs} id={sessionId} draft={draft} setDraft={setDraft} running={running&&!media.has} error={onError} />
      <div className={styles.editor}>
        <textarea onPaste={e=>{
          const files=Array.from(e.clipboardData.files)
          if(files.length){if(!e.clipboardData.getData('text/plain'))e.preventDefault();media.add(files)}
        }}
          ref={editorRef}
          rows={1}
          value={draft}
          aria-label="消息"
          placeholder={running ? '继续输入，按 Enter 加入队列…' : '描述你的任务，@ 引用文件，/ 使用指令或技能'}
          onChange={(e) => onDraftChange(e.target.value)}
          onKeyDown={onKeyDown}
          disabled={disabled}
        />
      </div>

      {/* slash / + 触发的指令列表:全宽,贴卡底弹出 */}
      {menuOpen && (
        <div className={styles.menu} role="listbox">
          <button className={styles.modelItem} onClick={()=>{media.choose(false);setPopup(null)}}>{media.menu}</button>
          <button className={styles.modelItem} onClick={()=>{media.choose(true);setPopup(null)}}>{media.image}</button>
          <div className={styles.menuSection}>指令</div>
          {menuItems.filter((m) => m.kind === 'command').map((m) => (
            <button key={m.name} role="option" aria-selected={menuItems[selected] === m} className={styles.menuItem} onClick={() => pickEntry(m)}>
              <span className={styles.menuName}>/{m.name}</span>
              <span className={styles.menuDesc}>{m.desc}</span>
            </button>
          ))}
          {menuItems.filter((m) => m.kind === 'command').length === 0 && (
            <div className={styles.menuEmpty}>无匹配指令</div>
          )}
          <div className={styles.menuSection}>技能</div>
          {menuItems.filter((m) => m.kind === 'skill').map((m) => (
            <button key={m.name} role="option" aria-selected={menuItems[selected] === m} className={styles.menuItem} onClick={() => pickEntry(m)}>
              <span className={styles.menuName}>/{m.name}</span>
              <span className={styles.menuDesc}>{m.desc}</span>
            </button>
          ))}
          {menuItems.filter((m) => m.kind === 'skill').length === 0 && (
            <div className={styles.menuEmpty}>{menuQuery ? '无匹配技能' : '未加载任何技能'}</div>
          )}
        </div>
      )}

      {/* @ 触发的文件引用菜单(§13-B1):全宽贴卡底,与 slash 菜单同骨架 */}
      {atOpen && (
        <div className={styles.menu} role="listbox">
          <div className={styles.menuSection}>文件</div>
          {atItems.map((p) => (
            <button key={p} role="option" aria-selected={atItems[selected] === p} className={styles.menuItem} onClick={() => pickFile(p)} title={p}>
              <span className={styles.menuName}>{p.split('/').pop()}</span>
              <span className={styles.menuDesc}>{p}</span>
            </button>
          ))}
          {atItems.length === 0 && (
            <div className={styles.menuEmpty}>{atQuery ? '无匹配文件' : '输入文件名搜索…'}</div>
          )}
        </div>
      )}

      <div className={styles.row}>
        <div className={styles.tools}>
          <button
            className={styles.toolBtn}
            aria-label="附件、指令与技能"
            aria-expanded={menuOpen}
            onClick={() => {
              setSelected(0)
              editorRef.current?.focus()
              setMenuQuery('')
              setPopup(menuOpen ? null : 'menu')
            }}
            disabled={disabled}
          >
            <Plus size={18} />
          </button>
          {planMode && (
            <button type="button" className={styles.planChip}
              title="Plan 模式开启中：严格只读，计划经批准后才会修改。点击退出（保留计划文件）"
              aria-label="退出计划模式"
              onClick={() => onExitPlan?.()}>
              计划 · 退出
            </button>
          )}
          <div className={styles.menuAnchor}>
            <button
              className={styles.modeChip}
              aria-expanded={modeOpen}
              onClick={() => setPopup(modeOpen ? null : 'mode')}
              disabled={disabled || !sessionId}
              title="权限模式"
              aria-label={`权限模式：${labels[permissionMode] ?? permissionMode}`}
            >
              <ShieldCheck size={15} />
              <span>{labels[permissionMode] ?? permissionMode}</span>
              <ChevronDown size={13} />
            </button>
            {modeOpen && (
              <div className={styles.modeMenu}>
                {MODES.map((m) => (
                  <button
                    key={m}
                    className={styles.modeItem}
                    onClick={() => {
                      onModeChange(m)
                      setPopup(null)
                    }}
                  >
                    <span className={styles.menuName}>{labels[m]}</span>
                    {m === permissionMode && (
                      <svg width={14} height={14} viewBox="0 0 16 16" fill="none" aria-hidden>
                        <path
                          d="M3 8.5l3.5 3.5L13 5"
                          stroke="currentColor"
                          strokeWidth="1.6"
                          strokeLinecap="round"
                        />
                      </svg>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
        <div className={styles.trailing}>
          <ContextMeter context={context} onOpen={() => { setPopup(null); onContext?.() }} />
          <div className={styles.menuAnchor}>
            {usage && usage.total_tokens > 0 && (
              <button
                className={styles.usageChip}
                aria-expanded={usageOpen}
                onClick={() => setPopup(usageOpen ? null : 'usage')}
                title="会话累计用量"
                aria-label={`会话累计用量 ${fmtTokens(usage.total_tokens)} tokens`}
              >
                <ChartNoAxesColumn size={15} aria-hidden />
                <span>{fmtTokens(usage.total_tokens)} tok</span>
              </button>
            )}
            {usageOpen && usage && (
              <div className={styles.usageMenu}>
                <div className={styles.menuSection}>会话累计</div>
                <div className={styles.usageGrid}>
                  <span>输入(未缓存)</span>
                  <span>{fmtInt(usage.input_tokens)}</span>
                  <span>缓存读</span>
                  <span>{fmtInt(usage.cache_read)}</span>
                  <span>缓存写</span>
                  <span>{fmtInt(usage.cache_creation)}</span>
                  <span>输出</span>
                  <span>{fmtInt(usage.output_tokens)}</span>
                </div>
                <div className={styles.usageFoot}>
                  缓存命中 {fmtPercent(usage.cache_hit)} · LLM {usage.llm_rounds} 轮
                </div>
              </div>
            )}
          </div>
          <div className={styles.menuAnchor}>
            <button
              className={styles.modelChip}
              aria-expanded={modelOpen}
              onClick={() => setPopup(modelOpen ? null : 'model')}
              disabled={disabled || !sessionId}
              title="切换模型"
            >
              <span>{currentModel || '模型'}</span>
              <ChevronDown size={13} />
            </button>
            {modelOpen && (
              <div className={styles.modelMenu}>
                {providers.length === 0 && (
                  <div className={styles.menuEmpty}>未配置 provider(设置中添加)</div>
                )}
                {sessionModel?.override && (
                  <button
                    className={styles.modelItem}
                    disabled={switchingModel}
                    onClick={() => changeModel('', '')}
                  >
                    <span className={styles.menuName}>跟随全局默认</span>
                    <span className={styles.menuDesc}>{modelName}</span>
                  </button>
                )}
                {providers.map((p) => (
                  <div key={p.name}>
                    <div className={styles.menuSection}>{p.name}</div>
                    <button
                      className={styles.modelItem}
                      disabled={switchingModel}
                      onClick={() => changeModel(p.name, p.model)}
                    >
                      <span className={styles.menuName}>{p.model}</span>
                      <span className={styles.menuDesc}>{p.protocol}</span>
                      {p.model === currentModel && (
                        <svg width={14} height={14} viewBox="0 0 16 16" fill="none" aria-hidden>
                          <path
                            d="M3 8.5l3.5 3.5L13 5"
                            stroke="currentColor"
                            strokeWidth="1.6"
                            strokeLinecap="round"
                          />
                        </svg>
                      )}
                    </button>
                  </div>
                ))}
                <div className={styles.menuSection} />
                <button className={styles.modelItem} onClick={() => { setPopup(null); onOpenSettings() }}>
                  <span className={styles.menuName}>管理模型…</span>
                </button>
              </div>
            )}
          </div>
          {running && !media.blocked && (draft.trim()||media.has) && <button className={styles.toolBtn}
            aria-label="加入队列" title="加入队列" onClick={submit} disabled={disabled}>
            <ListPlus size={17} />
          </button>}
          {running ? (
            <button
              className={`${styles.primaryBtn} ${styles.stopBtn}`}
              aria-label="停止"
              onClick={onAbort}
            >
              <svg viewBox="0 0 16 16" width={15} height={15} aria-hidden>
                <rect x={3} y={3} width={10} height={10} rx={3} fill="currentColor" />
              </svg>
            </button>
          ) : (
            <button
              className={styles.primaryBtn}
              aria-label="发送"
              disabled={disabled || running || media.blocked || (!draft.trim()&&!media.has)}
              onClick={submit}
            >
              <ArrowUp size={19} />
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

function sourceShort(s: string) { return s === "project" ? "项目级" : s === "user" ? "用户级" : s === "builtin" ? "内置" : s }
