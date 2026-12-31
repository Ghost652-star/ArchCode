import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ArrowLeft, Ban, Bot, CheckCircle2, ChevronRight, Circle, CircleAlert, Clock3, Compass,
  FileDiff, FileText, Files as FilesIcon, GitBranch, Layers, ListChecks, ListTree, LoaderCircle, Pin, PinOff, RefreshCw, X } from 'lucide-react'
import { jsonFetch } from '../api'
import { fmtInt, fmtPercent, fmtTokens } from '../format'
import { gitStatus, type GitStatus } from '../gitApi'
import type { useActivity } from '../hooks/useActivity'
import type { ContextInfo, Item, TodoItem, UsageTotal } from '../types'
import { CopyButton } from './CodeBlock'
import { extractDiff } from './DiffBlock'
import { fileGroups, isActive, planPreview, taskGroups, usageColor, type Task, type Compression, type FileAccess } from './overviewData'
import s from './SessionOverview.module.css'

import Reports from './Reports'
import Studio from './Studio'
interface Props {
  onBranch:(id:string,text:string)=>void
  parentSession?:string
  onParent?:()=>void
  activity: ReturnType<typeof useActivity>
  sessionId: string
  workspace: string
  items: Item[]
  todos: TodoItem[]
  context: ContextInfo | null
  usage: UsageTotal | null
  initialPage: string
  pinned: boolean
  canPin: boolean
  onPin: () => void
  onClose: () => void
  onBrowseFiles: () => void
  onFile: (path: string) => void
  onGit: () => void
  onChanges: () => void
  refreshVersion?: number
}

const titles: Record<string, string> = {
  summary: '会话概览', agents: '子智能体', context: '上下文', plan: '任务计划',
  files: '引用与文件', compressions: '压缩记录', detail: '任务详情',
}
const labels: Record<string, string> = {
  compressing: '正在压缩上下文', generating: '正在生成', waiting_model: '等待模型名额', tool_running: '正在执行工具',
  cancelling: '正在取消', finalizing: '正在收尾',
  running: '运行中', completed: '已完成', failed: '失败', interrupted: '已中断',
  waiting: '等待确认', pending: '待处理', queued: '排队中', rate_limited:'限流等待', retrying:'等待重试', cancelled: '已取消',
}
const fileLabels = { reference: '用户引用', read: '已读取', write: '已修改' }
const nameOf = (path: string) => path.replaceAll('\\', '/').split('/').pop() || path
const elapsed = (t?: number) => t == null ? '' : t < 60 ? t.toFixed(t < 10 ? 1 : 0) + 's' : Math.floor(t / 60) + 'm ' + Math.floor(t % 60) + 's'

function Status({ value }: { value: string }) {
  const Icon = value === 'running' ? LoaderCircle : value === 'completed' ? CheckCircle2 :
    value === 'failed' || value === 'interrupted' ? CircleAlert : value === 'cancelled' ? Ban :
    value === 'waiting' ? Clock3 : Circle
  return <Icon size={15} aria-label={labels[value] ?? value} className={s.status} data-status={value} />
}

function Avatar({ task }: { task: Task }) {
  const key = task.role || task.name || task.id
  const hue = Array.from(key + task.id).reduce((h,c) => (h * 31 + c.charCodeAt(0)) % 360, 210)
  const Icon = /explore/i.test(key) ? Compass : /plan/i.test(key) ? ListChecks : Bot
  return <span title={task.name} className={s.avatar} style={{ background: 'hsl(' + hue + ' 42% 45% / 20%)' }}>
    <Icon size={16} /><Status value={task.status} />
  </span>
}

function Heading({ children, hint, action }: { children: ReactNode; hint?: ReactNode; action?: () => void }) {
  const body = <><strong>{children}</strong><span>{hint}</span>{action && <ChevronRight size={14}/>}</>
  return action ? <button className={s.heading} onClick={action}>{body}</button> : <div className={s.heading}>{body}</div>
}

function changedPaths(items: Item[]) {
  const changes = new Set<string>()
  for (const item of items) {
    if (item.kind === 'tool' && !item.running && !item.isError &&
        ['WriteFile', 'EditFile'].includes(item.toolName) && extractDiff(item.output).diff)
      changes.add(String(item.args.file_path ?? item.args.path ?? item.toolId))
  }
  return changes
}

function Changes({ git, props }: { git: GitStatus | null; props: Props }) {
  const changes = useMemo(() => changedPaths(props.items), [props.items, props.items.length, props.refreshVersion])
  const files = git?.files ?? []
  if (!changes.size && !files.length) return null
  const count = new Set(files.map(f => f.path)).size
  const sum = (key: 'added' | 'removed') => files.reduce((acc, f) => acc + (f[key] ?? 0), 0)
  return <section>
    <Heading>更改</Heading>
    {count > 0 && <button className={s.line} onClick={props.onGit}>
      <GitBranch size={15}/>
      <span className={s.grow}><span className={s.cut}>{nameOf(props.workspace)} · {git.branch}</span>
        <small>Git · {count} 个文件{git.truncated && ' · 部分'}</small></span>
      {files.some(f => f.added != null) && <span title="已跟踪文件的分组增删合计" className={s.delta}>
        <span>+{sum('added')}</span> −{sum('removed')}</span>}
      <ChevronRight size={14}/>
    </button>}
    {changes.size > 0 && <button className={s.line} onClick={props.onChanges}>
      <FileDiff size={15}/><span className={s.grow}>本次会话</span><small>{changes.size} 个文件</small><ChevronRight size={14}/>
    </button>}
  </section>
}

function Plan({ todos, more }: { todos: TodoItem[]; more?: () => void }) {
  const done = todos.filter(i => i.status === 'completed').length
  return <section>
    <Heading hint={done + ' / ' + todos.length} action={more}>计划</Heading>
    <div className={s.progress}><i style={{ width: fmtPercent(done / todos.length) }}/></div>
    {(more ? planPreview(todos) : todos).map((todo,i) =>
      <div className={s.todo} key={i} data-state={todo.status}>
        <Status value={todo.status === 'in_progress' ? 'running' : todo.status}/>
        <span className={more ? s.cut : undefined}>{todo.content}</span>
      </div>)}
  </section>
}

function TaskList({ tasks, select }: { tasks: Task[]; select: (task: Task) => void }) {
  if (!tasks.length) return <p>本次会话暂无子智能体任务。</p>
  return <>{taskGroups(tasks).map(({ title, rows }) =>
    <section key={title}>
      <Heading hint={rows.length}>{title}</Heading>
      {rows.map(({ task, depth }) => {
        const parent = task.parent_id && !depth && tasks.find(t => t.id === task.parent_id)
        return <button className={s.line} key={task.id} onClick={() => select(task)}
          style={{paddingLeft: 7 + Math.min(depth, 3) * 14}}>
          <Avatar task={task}/>
          <span className={s.grow}>
            <b className={s.cut}>{task.name}</b>
            {parent && <small className={s.cut}>来自 {parent.name}</small>}
            <span className={s.clamp}>{isActive(task) && task.activity || task.task || task.role}</span>
            <small>{[task.model, labels[task.phase ?? ''] ?? labels[task.status], elapsed(task.elapsed), task.tool_calls != null && task.tool_calls + ' 次调用'].filter(Boolean).join(' · ')}</small>
          </span>
          <ChevronRight size={14}/>
        </button>
      })}
    </section>)}</>
}

function TaskDetail({ sessionId, task, refresh, revision }: { sessionId: string; task: Task; refresh: () => void; revision: number }) {
  const [detail, setDetail] = useState<Task>()
  const [error, setError] = useState('')
  const [loadFailed, setLoadFailed] = useState(false)
  const [pending, setPending] = useState(false)
  const url = '/api/tasks/' + encodeURIComponent(task.id)
  const query = '?' + new URLSearchParams({ session_id: sessionId })
  const active = isActive(task)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    jsonFetch<Task>(url + query, { signal }).then(row => {
      if (!signal.aborted) { setDetail(row); setLoadFailed(false) }
    }).catch(() => { if (!signal.aborted) setLoadFailed(true) })
    return () => controller.abort()
  }, [url, query, revision, task.status, task.tool_calls, task.activity, active ? Math.floor(task.elapsed / 2) : null])

  async function cancel() {
    if (!window.confirm('确定停止任务「' + task.name + '」吗？')) return
    setPending(true)
    setError('')
    try {
      await jsonFetch(url + '/cancel' + query, { method: 'POST' })
    } catch (e) { setError(String(e)) }
    finally { setPending(false); refresh() }
  }
  const context = task.context ?? detail?.context
  const ratio = context && context.window > 0 ? context.tokens / context.window : 0
  const preview = detail?.status === task.status ? detail.result_preview : task.result_preview
  const tokens = (task.input_tokens ?? 0) + (task.output_tokens ?? 0)
  return <>
    <section>
      <div className={s.line}>
        <Avatar task={task}/>
        <div className={s.grow}><b>{task.name}</b>
          <small>{[task.role, task.model, labels[task.phase ?? ''] ?? labels[task.status], elapsed(task.elapsed)].filter(Boolean).join(' · ')}</small>
        </div>
      </div>
      <p>{detail?.task || task.task}</p>
      <small>{[task.tool_calls != null && task.tool_calls + ' 次调用', tokens > 0 && fmtTokens(tokens) + ' tokens'].filter(Boolean).join(' · ')}</small>
      {active && task.activity && <small>{task.activity}</small>}
      {!active && <small>{[
        tokens === 0 && '用量未知',
        !!task.retries && ('重试 ' + task.retries + ' 次'),
        !!task.waited && ('等待 ' + elapsed(task.waited)),
        !!task.cache_read && ('缓存读取 ' + fmtTokens(task.cache_read)),
        !!task.cache_creation && ('缓存写入 ' + fmtTokens(task.cache_creation)),
      ].filter(Boolean).join(' · ')}</small>}
      {task.worktree && <p>{task.worktree}</p>}
      {loadFailed && <p role="alert">任务详情暂不可用，请刷新重试。</p>}
      {error && <p role="alert">{error}</p>}
      {active && task.cancellable && <button disabled={pending} className={s.stop} onClick={cancel}>
        {pending ? '正在请求停止…' : '停止任务'}
      </button>}
    </section>
    <section>
      <Heading hint={context?.running && (context.running.mode === 'force' ? '正在强制压缩' : '正在自动压缩')}>上下文</Heading>
      {context ? <>
        <div className={s.line}>
          <span className={s.grow}>约 {fmtTokens(context.tokens)} / {fmtTokens(context.window)} tokens</span>
          <small>{fmtPercent(ratio, 0)}</small>
        </div>
        <div className={s.progress}><i style={{ width: fmtPercent(Math.min(1, ratio)) }}/></div>
        <small>输出上限 {context.output_limit.toLocaleString('zh-CN')} · 自动压缩 {context.auto_count} 次 · 强制压缩 {context.force_count} 次</small>
        {context.history.map((entry, i) => <div className={s.step} key={i}>
          <Status value={entry.success ? 'completed' : 'failed'}/>
          <span className={s.grow}>{entry.mode === 'force' ? '强制压缩' : '自动压缩'}</span>
          <small>{entry.success ? fmtTokens(entry.before_tokens) + ' → ' + fmtTokens(entry.after_tokens) : '失败'}</small>
        </div>)}
      </> : <small>上下文统计暂不可用</small>}
    </section>
    {!!detail?.steps?.length && <section>
      <Heading hint={detail.truncated || task.tool_calls > detail.steps.length ? '部分记录' : null}>执行记录</Heading>
      {detail.steps.map((step, i) => <div className={s.step} key={i}>
        <Status value={step.status}/><span className={s.grow}>{step.label}</span><small>{elapsed(step.elapsed)}</small>
      </div>)}
    </section>}
    {preview && <section>
      <Heading hint={<CopyButton text={preview} label="复制结果"/>}>{task.status === 'failed' ? '错误摘要' : '结果预览'}</Heading>
      <p>{preview}</p>
    </section>}
  </>
}
function Ring({ ratio, large = false }: { ratio: number; large?: boolean }) {
  const size = large ? 104 : 22
  return <span className={s.ring} style={{color: 'var(--ac-' + usageColor(ratio) + ')'}}>
    <svg width={size} height={size} viewBox="0 0 40 40" fill="none" strokeWidth={large ? 3 : 4} aria-hidden>
      <circle cx="20" cy="20" r="17" stroke="var(--ac-bg-active)"/>
      <circle cx="20" cy="20" r="17" pathLength="100" stroke="currentColor" strokeLinecap="round"
        strokeDasharray="100" strokeDashoffset={100 - Math.min(100, ratio * 100)} transform="rotate(-90 20 20)"/>
    </svg>
    {large && <b>{fmtPercent(ratio, 0)}</b>}
  </span>
}

const parts = [
  ['messages', '对话消息', 'var(--ac-brand-ink)'], ['system', '系统提示词', 'var(--ac-violet-400)'],
  ['tools_builtin', '内置工具', 'var(--ac-state-success)'], ['tools_mcp', 'MCP 工具', 'var(--ac-state-warn)'],
  ['skills', 'Skills', 'var(--ac-red-400)'], ['memory', '长期记忆', 'var(--ac-label-caption)'],
] as const

function ContextDetails({ context, usage, compressions, more }: {
  context: ContextInfo | null; usage: UsageTotal | null; compressions: number; more: () => void
}) {
  const entries = parts.filter(([k]) => context?.breakdown?.[k] != null)
  const totals = usage && [
    ['模型请求次数', fmtInt(usage.llm_rounds)], ['输入 Token', fmtInt(usage.input_tokens)],
    ['输出 Token', fmtInt(usage.output_tokens)], ['缓存读取', fmtInt(usage.cache_read)],
    ['缓存写入', fmtInt(usage.cache_creation)], ['缓存命中率', fmtPercent(usage.cache_hit)],
  ]
  return <>
    {context?.window > 0 ? <section>
      <div className={s.center}>
        <Ring ratio={context.percent} large/>
        <b>{fmtInt(context.total_tokens)} / {fmtInt(context.window)}</b>
        <small>当前上下文 · Token 估算</small>
      </div>
      {!!entries.length && <>
        <Heading>上下文组成</Heading>
        <div className={s.progress}>
          {entries.map(([k, , c]) => <i key={k} style={{flexGrow: context.breakdown[k], background: c}}/>)}
        </div>
        {entries.map(([k, label, c]) => <div key={k} className={s.stat}>
          <i style={{background: c}}/>{label}<span>{fmtInt(context.breakdown[k])}</span>
        </div>)}
      </>}
    </section> : <p>暂无上下文统计。</p>}
    {!!totals && <section>
      <Heading>会话累计</Heading>
      {totals.map(([k, v]) => <div key={k} className={s.stat}>{k}<span>{v}</span></div>)}
    </section>}
    {compressions > 0 && <section><Heading action={more} hint={compressions}>压缩记录</Heading></section>}
  </>
}

function CompressionList({ rows }: { rows: Compression[] }) {
  return <section>{[...rows].sort((a,b) => b.time - a.time).map(row => {
    const measured = row.before_tokens > 0 && row.after_tokens != null
    const saved = measured && row.before_tokens > row.after_tokens && row.status === 'completed'
    const name = ({ auto: '自动压缩', force: '强制压缩', manual: '手动压缩', layer1: '工具输出精简', layer2: '上下文摘要压缩' } as Record<string,string>)[row.mode] || row.mode || '压缩'
    return <details key={row.id} className={s.log}>
      <summary>
        <Status value={row.status}/>
        <span className={s.grow}>{name}<small>{[labels[row.status], elapsed(row.elapsed)].filter(Boolean).join(' · ')}</small></span>
        <small>{new Date(row.time).toLocaleString([], {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})}</small>
      </summary>
      {measured && <p>{fmtInt(row.before_tokens)} → {fmtInt(row.after_tokens)} tokens（估算）
        {saved && ' · 节省 ' + fmtPercent(1 - row.after_tokens / row.before_tokens)}</p>}
      {row.total_chars != null && <p>摘要字符数 {fmtInt(row.total_chars)}</p>}
      {row.dropped != null && <p>{row.mode === 'layer1' ? '精简工具结果' : '移除消息'} {fmtInt(row.dropped)} 条</p>}
      {row.retained != null && <p>保留原文 {row.retained} 条 · 任务摘录 {row.requests} 条 · 文件操作 {row.files} 条
        {!!row.failed_tools && <> · 未见同参数成功重试 {row.failed_tools} 项</>}</p>}
      {row.summary_preview && <p>{row.summary_preview}</p>}
      {row.error && <p role="alert">{row.error}</p>}
    </details>
  })}</section>
}

function Files({ files, open, full }: { files: FileAccess[]; open: Props['onFile']; full?: boolean }) {
  const row = (f: FileAccess) => <button className={s.line} key={f.kind + f.path} title={f.path} onClick={() => open(f.path)}>
    <FileText size={15}/>
    <span className={s.grow}><span className={s.cut}>{nameOf(f.path)}</span>
      {full && nameOf(f.path) !== f.path && <small className={s.cut}>{f.path}</small>}
    </span>
    <small>{!full && fileLabels[f.kind]}{f.count > 1 && ' ×' + f.count}</small>
  </button>
  if (!full) return <>{files.slice(0, 5).map(row)}</>
  return <>
    <p>以下是会话访问历史，部分内容可能已从当前上下文中移除。</p>
    {Object.entries(fileLabels).map(([key,label]) => {
      const group = files.filter(f => f.kind === key)
      return group.length > 0 && <section key={key}>
        <Heading hint={group.length}>{label}</Heading>{group.map(row)}
      </section>
    })}
  </>
}

export default function SessionOverview(props: Props) {
  const { initialPage, onPin, pinned, canPin, onClose, activity, workspace, sessionId, todos,
    context, usage, onFile, items, refreshVersion } = props
  const [page, setPage] = useState(initialPage || 'summary')
  const [selected, setSelected] = useState('')
  const [clearing, setClearing] = useState(false)
  const [clearError, setClearError] = useState('')
  const [git, setGit] = useState<GitStatus>()
  const [revision, setRevision] = useState(0)
  const [backwards, setBackwards] = useState(false)
  const content = useRef<HTMLDivElement>(null)
  const { tasks, compressions, refresh, error } = activity
  const task = tasks.find(t => t.id === selected)
  const files = useMemo(() => fileGroups(activity.files, items, workspace),
    [activity.files, items, items.length, workspace, refreshVersion])

  useEffect(() => {
    if (!workspace) return
    const controller = new AbortController()
    const { signal } = controller
    const timer = window.setTimeout(() => gitStatus(workspace, signal).then(status => {
      if (!signal.aborted) setGit(status)
    }).catch(() => {
      if (!signal.aborted) setGit(undefined)
    }), 240)
    return () => { clearTimeout(timer); controller.abort() }
  }, [workspace, revision, refreshVersion])

  function navigate(next: string, back = false) {
    setBackwards(back)
    setPage(next)
    requestAnimationFrame(() => content.current?.focus({ preventScroll: true }))
  }
  const back = () => navigate(page === 'detail' ? 'agents' : page === 'compressions' ? 'context' : 'summary', true)
  const history = () => navigate('compressions')
  const finished = compressions.filter(c => c.status === 'completed').length
  const agents = () => navigate('agents')
  const selectTask = (task: Task) => { setSelected(task.id); navigate('detail') }
  const finishedTasks = tasks.filter(t => !isActive(t)).length
  async function clearFinishedTasks() {
    if (!finishedTasks || clearing) return
    if (!window.confirm(`清除 ${finishedTasks} 条已结束的子智能体记录？运行中的任务、其他历史记录和会话消息不受影响。`)) return
    setClearing(true)
    setClearError('')
    try {
      await jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}/tasks`, { method: 'DELETE' })
      setSelected('')
      refresh()
    } catch (e) {
      setClearError(e instanceof Error ? e.message : String(e))
    } finally {
      setClearing(false)
    }
  }

  return <div className={s.root} onKeyDown={e => {
    if (e.key === 'Escape' && page !== 'summary') {
      e.preventDefault()
      e.stopPropagation()
      back()
    }
  }}>
    <header data-overview-header>
      {page !== 'summary' && <button title="返回" aria-label="返回" onClick={back}><ArrowLeft size={16}/></button>}
      <b className={s.cut}>{titles[page] ?? titles.summary}</b>
      <button title="刷新概览" aria-label="刷新概览" onClick={() => { refresh(); setRevision(v => v + 1) }}><RefreshCw size={14}/></button>
      {canPin && <button title={pinned ? '取消固定' : '固定到右侧'} aria-pressed={pinned} onClick={onPin}>
        {pinned ? <PinOff size={15}/> : <Pin size={15}/>}
      </button>}
      <button title="关闭概览" aria-label="关闭概览" onClick={onClose}><X size={16}/></button>
    </header>
    {page === 'summary' && <nav className={s.tabs} aria-label="右侧面板">
      <span aria-current="page"><ListTree size={15}/>概览</span>
      <button onClick={props.onBrowseFiles}><FilesIcon size={15}/>文件</button>
      <button onClick={props.onGit}><GitBranch size={15}/>Git</button>
    </nav>}
    <div ref={content} className={s.content} key={page} tabIndex={-1} data-back={backwards}>
      {error && <p role="alert">活动记录加载失败，请点击刷新。</p>}
      {page === 'summary' && <>
        {props.parentSession && <div className="opHint">此会话从原会话 {props.parentSession.slice(0, 8)} 创建的分支继续，不会自动修改磁盘文件。
          {props.onParent && <button type="button" onClick={props.onParent}>返回原会话</button>}</div>}
        <Reports key={sessionId} id={sessionId} branch={props.onBranch}/>
        {todos.length > 0 && <Plan todos={todos} more={() => navigate('plan')}/>}
        {tasks.length > 0 && <section>
          <Heading hint={tasks.length} action={agents}>子智能体</Heading>
          {[...tasks].sort((a, b) => Number(isActive(b)) - Number(isActive(a))).slice(0, 3).map(task =>
            <button className={s.line} key={task.id} onClick={() => selectTask(task)}>
              <Avatar task={task}/>
              <span className={s.grow}>
                <b className={s.cut}>{task.name}</b>
                <small className={s.cut}>{task.activity || task.task || task.role}</small>
              </span>
              <small className={s.taskState} data-status={task.status}>{labels[task.phase ?? ''] ?? labels[task.status] ?? task.status}</small>
              <ChevronRight size={13}/>
            </button>)}
          {tasks.length > 3 && <button className={s.line} onClick={agents}>查看全部 <ChevronRight size={14}/></button>}
        </section>}
        <Changes git={git} props={props}/>
        <section>
          <Heading action={() => navigate('context')}>上下文</Heading>
          {context?.window > 0 ? <button className={s.line} onClick={() => navigate('context')}>
            <Ring ratio={context.percent}/>
            <span className={s.grow}>{fmtTokens(context.total_tokens)} / {fmtTokens(context.window)} <small style={{display:'inline'}}>估算</small></span>
            <b>{fmtPercent(context.percent)}</b>
          </button> : <p>暂无上下文统计。</p>}
          {compressions.length > 0 && <button className={s.line} onClick={history}>
            <Layers size={15}/><span className={s.grow}>压缩记录</span>
            <small>{finished} 次完成</small><ChevronRight size={14}/>
          </button>}
        </section>
        {files.length > 0 && <section>
          <Heading hint={files.length} action={() => navigate('files')}>引用与文件</Heading>
          <Files files={files} open={onFile}/>
          {files.length > 5 && <button className={s.line} onClick={() => navigate('files')}>查看全部记录 <ChevronRight size={14}/></button>}
        </section>}
      </>}
      {page === 'agents' && <>
        <div className="taskCleanBar">
          <small>已结束的子智能体记录保留 15 天，超时自动清除。</small>
          {finishedTasks > 0 && <button type="button" onClick={clearFinishedTasks} disabled={clearing}>
            {clearing ? '正在清除…' : `清除已结束记录（${finishedTasks}）`}
          </button>}
        </div>
        {clearError && <p role="alert" className="opHint">清除失败：{clearError}</p>}
        <Studio tasks={tasks} select={selectTask}><TaskList tasks={tasks} select={selectTask}/></Studio>
      </>}
      {page === 'detail' && (task
        ? <TaskDetail task={task} sessionId={sessionId} refresh={refresh} revision={revision}/>
        : <p>找不到当前任务记录。</p>)}
      {page === 'context' && <ContextDetails context={context} usage={usage} compressions={compressions.length} more={history}/>}
      {page === 'compressions' && <CompressionList rows={compressions}/>}
      {page === 'plan' && (todos.length ? <Plan todos={todos}/> : <p>暂无任务计划。</p>)}
      {page === 'files' && <Files files={files} open={onFile} full/>}
    </div>
  </div>
}

