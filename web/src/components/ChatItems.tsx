import { Cards } from './Attachments'
import {toolIcon, toolSummary as summarizeTool, toolTitle, isMcpTool, TOOL_VERBS} from './toolPresentation'
import { Activity, Check, ChevronDown, Plug } from 'lucide-react'
import { createContext, memo, useContext, useLayoutEffect, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Item } from '../types'
import { fmtTokens } from '../format'
import CodeBlock, { CopyButton } from './CodeBlock'
import DiffBlock, { extractDiff } from './DiffBlock'
import { groupTurns, sameBlock, sameItem, timelineRows, type Block } from './timeline'
import styles from './ChatItems.module.css'

/** 最近一个已完成段落的首行(流式摘要:答案未完成时取最后一段开头做预览)。 */
function latestCompletedParagraphFirstLine(text: string): string {
  let summary = ''
  let paragraphStart = 0
  const separator = /\r?\n(?:[\t ]*\r?\n)+/g
  for (;;) {
    const nextParagraph = separator.exec(text)
    const paragraphEnd =
      nextParagraph === null ? text.length : nextParagraph.index + nextParagraph[0].indexOf('\n')
    const newline = text.indexOf('\n', paragraphStart)
    if (newline !== -1 && newline <= paragraphEnd) {
      const candidate = text.slice(paragraphStart, newline).trim()
      if (candidate !== '') summary = candidate
    }
    if (nextParagraph === null) return summary
    paragraphStart = nextParagraph.index + nextParagraph[0].length
  }
}

function firstLine(text: string): string {
  const newline = text.indexOf('\n')
  return newline === -1 ? text : text.slice(0, newline)
}

/** epoch ms → HH:MM(用户气泡时间,§13-A1)。 */
function fmtTime(ts?: number): string {
  if (!ts) return ''
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
}

/** 轮次用时:秒 / 分秒(§13-A2)。 */
function fmtElapsed(ms: number): string {
  if (ms < 1000) return '<1s'
  const s = Math.round(ms / 1000)
  if (s < 60) return `${s}s`
  return `${Math.floor(s / 60)}分${s % 60}秒`
}

interface FileActions {
  workspace: string
  onOpenFile: (path: string, line?: number, end?: number) => void
  sessionId?: string
  onOpenSession?: (id: string) => void
}

const FileContext = createContext<FileActions | null>(null)

function relativeFilePath(raw: string, workspace: string): string | null {
  if (!workspace) return null
  const root = workspace.replaceAll('\\', '/').replace(/\/+$/, '') + '/'
  const path = raw.replaceAll('\\', '/')
  const windows = /^[a-z]:\//i.test(root) || root.startsWith('//')
  const underRoot = windows ? path.toLowerCase().startsWith(root.toLowerCase()) : path.startsWith(root)
  const relative = underRoot ? path.slice(root.length) : path
  if (relative.startsWith('/') || relative.includes(':') || relative.split('/').includes('..')) return null
  return relative.split('/').filter((part) => part && part !== '.').join('/') || null
}

export function ChatItems({ items, runStart, running = false, workspace, onOpenFile, sessionId, onOpenSession }:
  FileActions & { items: Item[]; runStart?: number; running?: boolean }) {
  const opener = useRef(onOpenFile)
  useLayoutEffect(() => { opener.current = onOpenFile }, [onOpenFile])
  const sessionOpener = useRef(onOpenSession)
  useLayoutEffect(() => { sessionOpener.current = onOpenSession }, [onOpenSession])
  const files = useMemo(() => ({
    workspace,
    sessionId,
    onOpenFile: (path: string, line?: number, end?: number) => opener.current(path, line, end),
    onOpenSession: (id: string) => sessionOpener.current?.(id),
  }), [workspace, sessionId])
  const blocks = groupTurns(items, running)
  const previous = useRef({ items, length: blocks.length })
  useEffect(() => { previous.current = { items, length: blocks.length } })
  return (
    <FileContext.Provider value={files}>
      {blocks.map((block, index) => (
        <BlockView key={index} block={block}
          entering={running && previous.current.items === items && index >= previous.current.length}
          runStart={block.kind === 'turn' && block.running ? runStart : undefined} />
      ))}
    </FileContext.Provider>
  )
}

/** 轮次内的文件变更统计(编辑/写入类工具,从 output 的 diff 统计增删行)。 */
function turnFileStats(body: Item[]): { files: number; added: number; removed: number } {
  let added = 0
  let removed = 0
  const files = new Set<string>()
  for (const item of body) {
    if (item.kind !== 'tool' || item.isError || item.running) continue
    if (item.toolName !== 'EditFile' && item.toolName !== 'WriteFile') continue
    const path = typeof item.args['file_path'] === 'string' ? item.args['file_path'] : ''
    if (path) files.add(path)
    const stat = toolDiffStat(item)
    if (stat) {
      added += stat.added
      removed += stat.removed
    }
  }
  return { files: files.size, added, removed }
}

const BlockView = memo(function BlockView({ block, runStart, entering }: {
  block: Block; runStart?: number; entering: boolean
}) {
  const animate = useRef(entering)
  return (
    <div className={animate.current ? styles.enter : undefined}>
      {block.kind === 'single' ? <>
        {block.item.kind === 'assistant' && <AssistantLabel />}
        <ItemView item={block.item} />
      </> : <TurnBlock group={block} runStart={runStart} />}
    </div>
  )
}, (a, b) => a.runStart === b.runStart && sameBlock(a.block, b.block))

function AssistantLabel() {
  return <div className={styles.assistantLabel}><img src="/archcode.png" width="20" height="20" alt="" />ArchCode</div>
}

function LiveDuration({ start }: { start: number }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])
  return <span className={styles.duration}>{fmtElapsed(now - start)}</span>
}

// 折叠动画结束后卸载详情，避免历史会话预渲染全部代码与 Diff。
function Fold({ open, children }: { open: boolean; children: React.ReactNode }) {
  const [retained, setRetained] = useState(false)
  const mounted = useRef(false)
  useEffect(() => { mounted.current = true }, [])
  const shell = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => { if (shell.current) shell.current.inert = !open }, [open])
  useEffect(() => {
    if (open) {
      setRetained(true)
      return
    }
    if (!retained) return
    const timer = setTimeout(() => setRetained(false), 210)
    return () => clearTimeout(timer)
  }, [open, retained])
  if (!open && !retained) return null
  return <div ref={shell} className={styles.fold} data-animate={mounted.current || undefined} data-open={open || undefined} aria-hidden={!open}>
    <div>{children}</div>
  </div>
}

const StepRow = memo(function StepRow({ row, pin }: { row: Item[]; pin: (toolId: string, open: boolean) => void }) {
  const [open, setOpen] = useState(false)
  const first = row[0]
  if (first.kind !== 'tool') return <ItemView item={first} />
  if (row.length < 2) return <ToolCallRow item={first} pin={pin} />
  const label = first.toolName === 'ReadFile' ? '读取' : '搜索'
  return (
    <div>
      <button className={styles.toolRow} onClick={() => setOpen(!open)} aria-expanded={open}>
        {toolIcon(first.toolName)}
        <span className={styles.toolName}>已{label} {row.length} 次</span>
        <span className={styles.toolArgs}>{row.map(item =>
          item.kind === 'tool' && (item.toolName === 'ReadFile'
            ? filePathParts(String(item.args.file_path ?? '')).base : item.args.pattern)
        ).filter(Boolean).join('、')}</span>
        <span className={styles.toolStatus} data-state="completed"><Check size={13} aria-hidden />完成</span>
        <ChevronDown size={12} className={styles.toolChevron} data-open={open || undefined} />
      </button>
      {open && <div className={styles.batch}>
        {row.map((item, i) => <ItemView key={i} item={item} />)}
      </div>}
    </div>
  )
}, (a, b) => a.row.length === b.row.length && a.row.every((item, i) => sameItem(item, b.row[i])))

/** 轮次容器(参考形态:头部"已工作 Xs"可折叠,过程项挂在左缘竖线上,正文在外)。 */
function TurnBlock({
  group,
  runStart,
}: {
  group: Extract<Block, { kind: 'turn' }>
  runStart?: number
}) {
  const [expanded, setExpanded] = useState<boolean>()
  // 用户展开的单条工具在后续事件到来时仍保留独立展示。
  const [pinned, setPinned] = useState(() => new Set<string>())
  const pin = (id: string, open: boolean) => setPinned(prev => {
    const next = new Set(prev)
    if (open) next.add(id)
    else next.delete(id)
    return next
  })
  const failed = group.body.some((item) =>
    (item.kind === 'tool' && item.isError) || (item.kind === 'compact' && item.state === 'failed')
  )
  const showBody = expanded ?? (group.running || failed)
  const stats = turnFileStats(group.body)
  const partial = group.body.some((item) =>
    item.kind === 'tool' && (item.toolName === 'EditFile' || item.toolName === 'WriteFile') &&
    item.output.includes('... (diff truncated,')
  )
  const headParts: string[] = []
  if (group.running) {
    const current = group.body.find(item => item.kind === 'tool' && item.running)
    headParts.push(current?.kind === 'tool' ? '正在执行 ' + (TOOL_VERBS[current.toolName] ?? current.toolName)
      : group.final?.running ? '正在回复' : '执行中')
  } else if (group.elapsed) {
    headParts.push(`已工作 ${fmtElapsed(group.elapsed)}`)
  } else {
    headParts.push('已完成')
  }
  const toolCount = group.body.filter((i) => i.kind === 'tool').length
  if (failed) headParts.push('有失败记录')
  if (toolCount > 0) headParts.push(`${toolCount} 次工具调用`)
  return (
    <div className={styles.turnRoot} data-running={group.running || undefined}>
      <AssistantLabel />
      {group.body.length > 0 && (
        <button
          type="button"
          className={styles.turnHead}
          aria-expanded={showBody}
          onClick={() => setExpanded(!showBody)}
        >
          {group.running ? <span className={styles.toolSpinner} /> : <Activity size={15} aria-hidden />}
          <span className={styles.turnHeadText}>{headParts.join(' · ')}</span>
          {group.running && !!runStart && <LiveDuration start={runStart} />}
          {stats.files > 0 && (
            <span className={styles.turnHeadStats}>
              {stats.files} 个文件{partial && ' · 部分'}
              <span className={styles.statAdd}> +{stats.added}</span>
              <span className={styles.statDel}> -{stats.removed}</span>
            </span>
          )}
          <svg
            className={styles.toolChevron}
            width={11}
            height={11}
            viewBox="0 0 16 16"
            fill="none"
            aria-hidden
            data-open={showBody || undefined}
          >
            <path d="M3 6l5 5 5-5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
          </svg>
        </button>
      )}
      {showBody && group.body.length > 0 && group.tokens != null && group.tokens > 0 && (
        <div className={styles.metrics}>{group.steps ? `${group.steps} 步 · ` : ''}{fmtTokens(group.tokens)} tokens</div>
      )}
      <Fold open={showBody && group.body.length > 0}>
        <div className={styles.turnBody}>
          {timelineRows(group.body, pinned).map((row, i) => (
            <StepRow key={row[0].kind === 'tool' ? row[0].toolId || i : i} row={row} pin={pin} />
          ))}
        </div>
      </Fold>
      {group.final && (
        <div className={styles.turnFinal}>
          <ItemView item={group.final} />
        </div>
      )}
    </div>
  )
}

function ItemView({ item }: { item: Item }) {
  const files = useContext(FileContext)
  switch (item.kind) {
    case 'user':
      return (
        <div className={styles.userRow}>
          <div className={styles.userLine}>
            <CopyButton text={item.text} className={styles.userCopy} />
            <div className={styles.bubble}><Cards rows={item.attachments??[]}/>{item.vision_summary&&<details><summary>图片识别结果</summary>{item.vision_summary}</details>}{renderUserText(item.text, files)}</div>
          </div>
          {item.ts ? <div className={styles.userTime}>{fmtTime(item.ts)}</div> : null}
        </div>
      )
    case 'turnEnd':
      // 已并入轮次容器头部(groupTurns 消费),防御性兜底
      return null
    case 'modelSwitch':
      return (
        <div className={styles.turnDivider}>
          <span className={styles.turnLine} />
          <span className={styles.turnText}>⇄ {item.text}</span>
          <span className={styles.turnLine} />
        </div>
      )
    case 'notice':
      return <NoticeRow text={item.text} />
    case 'compact':
      return <CompactCard item={item} />
    case 'reasoning':
      return <ReasoningRow text={item.text} running={item.running} elapsed={item.elapsed} />
    case 'tool':
      return <ToolCallRow item={item} />
    case 'assistant':
      return (
        <div className={styles.assistant}>
          <Markdown text={item.text} />
          <CopyButton text={item.text} className={styles.assistantCopy} />
        </div>
      )
    case 'error':
      return (
        <div className={styles.errorRow}>
          <span className={styles.errorDot} />
          <span className={styles.errorText}>{item.message}</span>
        </div>
      )
    default:
      return null
  }
}

/** 思考行:折叠 24px 摘要 + 流式扫描线 + 展开完整 Markdown(§5 规格)。 */
function ReasoningRow({
  text,
  running,
  elapsed,
}: {
  text: string
  running: boolean
  elapsed?: number
}) {
  const [expanded, setExpanded] = useState(false)
  const summaryText = running ? latestCompletedParagraphFirstLine(text) : firstLine(text)
  const summary = summaryText.replaceAll('**', '')
  const showSummary = summary !== '' && (running || expanded === false)
  const elapsedText = !running && elapsed && elapsed > 0 ? fmtElapsed(elapsed) : ''
  return (
    <div
      className={styles.reasoningRoot}
      data-state={running ? 'running' : 'ok'}
      data-expanded={expanded || undefined}
    >
      {running && <span className={styles.visuallyHidden}>思考中</span>}
      <button
        type="button"
        className={styles.reasoningRow}
        aria-expanded={expanded}
        data-state={running ? 'running' : 'ok'}
        onClick={() => setExpanded((v) => !v)}
      >
        <svg
          className={styles.reasoningIcon}
          width={14}
          height={14}
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden
        >
          <path
            d="M8 1.5c3.6 0 6.5 2.6 6.5 5.8 0 2.2-1.3 4.1-3.2 5.1v1.8a.8.8 0 0 1-.8.8H5.5a.8.8 0 0 1-.8-.8v-1.8C2.8 11.4 1.5 9.5 1.5 7.3 1.5 4.1 4.4 1.5 8 1.5z"
            stroke="currentColor"
            strokeWidth="1.2"
          />
        </svg>
        <span className={styles.reasoningTitle}>
          思考{!running && elapsedText ? ` · ${elapsedText}` : ''}
        </span>
        {showSummary && (
          <>
            <span className={styles.separator} aria-hidden />
            <span className={styles.reasoningSummary} data-streaming={running || undefined}>
              <span className={styles.reasoningSummaryText}>{summary}</span>
            </span>
          </>
        )}
        <svg
          className={styles.reasoningChevron}
          width={12}
          height={12}
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden
          data-open={expanded || undefined}
        >
          <path d="M3 6l5 5 5-5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      </button>
      {expanded && (
        <div className={styles.reasoningBody}>
          <Markdown text={text} />
        </div>
      )}
    </div>
  )
}

/** 提示行:服务端 notice(斜杠命令反馈/自动重试等),居中 caption 弱化展示。 */
function NoticeRow({ text }: { text: string }) {
  return (
    <div className={styles.noticeRow}>
      <span className={styles.noticeLine} />
      <span className={styles.noticeText}>{text}</span>
      <span className={styles.noticeLine} />
    </div>
  )
}

/** 上下文压缩卡:running 进度 → done(可展开摘要预览)/ failed(错误原因)。 */
function CompactCard({ item }: { item: Extract<Item, { kind: 'compact' }> }) {
  const [expanded, setExpanded] = useState(false)
  const hasDetail =
    item.state === 'done' && Boolean(item.summaryPreview) && item.summaryPreview !== ''
  return (
    <div className={styles.compactRoot} data-state={item.state}>
      <button
        type="button"
        className={styles.compactRow}
        onClick={() => hasDetail && setExpanded((v) => !v)}
        disabled={!hasDetail}
        aria-expanded={hasDetail ? expanded : undefined}
      >
        {item.state === 'running' ? (
          <span className={styles.toolSpinner} />
        ) : (
          <svg width={13} height={13} viewBox="0 0 16 16" fill="none" aria-hidden>
            {item.state === 'done' ? (
              <path
                d="M3 8.5l3.5 3.5L13 5"
                stroke="var(--ac-state-success)"
                strokeWidth="1.6"
                strokeLinecap="round"
              />
            ) : (
              <path
                d="M4 4l8 8M12 4l-8 8"
                stroke="var(--ac-state-error)"
                strokeWidth="1.6"
                strokeLinecap="round"
              />
            )}
          </svg>
        )}
        <span className={styles.compactTitle}>
          {item.state === 'running' && '上下文压缩中…'}
          {item.state === 'done' && `上下文压缩完成 · 释放 ${item.dropped ?? 0} 条消息`}
          {item.state === 'failed' && `压缩失败：${item.error || '未知原因'}`}
        </span>
        {item.state === 'running' && item.totalChars > 0 && (
          <span className={styles.compactMeta}>已生成 {item.totalChars} 字符</span>
        )}
        {hasDetail && (
          <svg
            className={styles.toolChevron}
            width={11}
            height={11}
            viewBox="0 0 16 16"
            fill="none"
            aria-hidden
            data-open={expanded || undefined}
          >
            <path d="M3 6l5 5 5-5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
          </svg>
        )}
      </button>
      {expanded && hasDetail && (
        <div className={styles.compactBody}>
          <Markdown text={item.summaryPreview ?? ''} />
        </div>
      )}
    </div>
  )
}

/** 解析历史引用头 `path:12-20 旧版 · hash`；助手代码块与 diff 旧版不定位到当前文件。 */
function parseClipHead(head: string): { path: string; line: number; end: number } | null {
  const match = /^(.+?):(\d+)-(\d+)(?: (旧版|新版))? +· [0-9a-f]+$/.exec(head)
  if (!match || match[1] === '助手代码' || match[4] === '旧版') return null
  const line = Number(match[2])
  const end = Number(match[3])
  return line >= 1 && end >= line ? { path: match[1], line, end } : null
}

interface HistoryBlock {
  title: string
  role: string
  when: string
  scope: string
  sid: string
  offset: number
  content: string
}

/** M6 AC-31: sent history reference snapshot + live source status. */
function HistoryRefCard({ block, ctx }: { block: HistoryBlock; ctx: FileActions | null }) {
  const [state, setState] = useState<'loading' | 'ok' | 'gone' | 'unknown'>('loading')
  const sessionId = ctx?.sessionId
  useEffect(() => {
    if (!sessionId) { setState('unknown'); return }
    const controller = new AbortController()
    const params = new URLSearchParams({ session_id: sessionId, source: block.sid, offset: String(block.offset) })
    fetch('/api/history-ref/status?' + params, { signal: controller.signal })
      .then(r => r.ok ? r.json() : Promise.reject(new Error(String(r.status))))
      .then((d: { valid?: boolean }) => setState(d.valid ? 'ok' : 'gone'))
      .catch(() => { if (!controller.signal.aborted) setState('unknown') })
    return () => controller.abort()
  }, [sessionId, block.sid, block.offset])
  return <details className="userClip historyRefCard" data-source-state={state}>
    <summary>历史引用 · {block.title} · {block.role} · {block.when}{block.scope === '选中片段' ? ' · 片段' : ''}</summary>
    <div className="historyRefMeta">
      {state === 'ok' && ctx?.onOpenSession && <button type="button" className="userClipGo" onClick={() => ctx.onOpenSession?.(block.sid)}>打开来源会话</button>}
      {state === 'gone' && <span className="userClipGo">来源会话已失效（保留发送时快照）</span>}
      <span>发送时快照，不随原会话更新 · 会话 {block.sid.slice(0, 8)}#{block.offset}</span>
    </div>
    <pre>{block.content}</pre>
  </details>
}

/** 用户消息里的 @文件引用、代码引用块与历史消息引用渲染成 chip/折叠原文(纯展示,消息内容不变)。 */
function renderUserText(text: string, ctx?: FileActions | null) {
  const onOpenFile = ctx?.onOpenFile
  const refs: HistoryBlock[] = []
  let working = text.replace(/\n\n\[历史消息引用 \d+ · ([^·\n]+?) · (用户消息|助手回复) · ([^·\n]+?) · (整条消息|选中片段) · 会话 ([^#\]\n]+)#(\d+)\]\n([\s\S]*?)\n\[\/历史消息引用 \d+\]/g,
    (_m, title, role, when, scope, sid, offset, content) => {
      refs.push({ title, role, when, scope, sid, offset: Number(offset), content })
      return `\u0001${refs.length - 1}\u0001`
    })
  const blocks: Array<{ head: string; body: string }> = []
  working = working.replace(/\n\n引用 ([^\n]+)\n```\n([\s\S]*?)\n```/g, (_m, head, body) => {
    blocks.push({ head, body })
    return `\u0000${blocks.length - 1}\u0000`
  })
  const renderPlain = (value: string) => value.split(/(@[\w\-./\\]+)/g).map((part, i) =>
    part.startsWith('@') && part.length > 1 ? (
      <span key={i} className={styles.atChip}>{part}</span>
    ) : (
      <span key={i}>{part}</span>
    ),
  )
  if (!blocks.length && !refs.length) return renderPlain(text)
  const pieces = working.split(/(\u0000\d+\u0000|\u0001\d+\u0001)/g)
  return <>{pieces.map((piece, i) => {
    if (!piece) return null
    if (piece.startsWith('\u0001') && piece.endsWith('\u0001')) {
      return <HistoryRefCard key={i} block={refs[Number(piece.slice(1, -1))]} ctx={ctx ?? null} />
    }
    if (piece.startsWith('\u0000') && piece.endsWith('\u0000')) {
      const block = blocks[Number(piece.slice(1, -1))]
      const target = parseClipHead(block.head)
      return <details key={i} className="userClip" open={false}>
        <summary>{block.head}</summary>
        {target && onOpenFile && <button type="button" className="userClipGo"
          onClick={() => onOpenFile(target.path, target.line, target.end)}>定位原文件 {target.path}:{target.line}-{target.end}</button>}
        <pre>{block.body}</pre>
      </details>
    }
    return <span key={i}>{renderPlain(piece)}</span>
  })}</>
}

/** 工具动词映射:过程行用动作词而非英文工具名(观感对齐参考形态)。 */
/** 文件路径双色:文件名亮,目录弱(对齐参考形态)。 */
function filePathParts(raw: string): { dir: string; base: string } {
  const norm = raw.replaceAll('\\', '/')
  const cut = norm.lastIndexOf('/')
  return { dir: cut > 0 ? norm.slice(0, cut) : '', base: norm.slice(cut + 1) || raw }
}

/** 单工具的增删统计(编辑/写入类,从 output 的 diff 统计;无 diff 返回 null)。 */
function toolDiffStat(item: Extract<Item, { kind: 'tool' }>): { added: number; removed: number } | null {
  if (item.toolName !== 'EditFile' && item.toolName !== 'WriteFile') return null
  const { diff } = extractDiff(item.output)
  if (!diff) return null
  let added = 0
  let removed = 0
  for (const line of diff.split('\n').slice(2)) {
    if (line.startsWith('+')) added += 1
    else if (line.startsWith('-')) removed += 1
  }
  return { added, removed }
}

/** 按工具定制的折叠摘要(规则表在 toolPresentation,聊天与其他入口共用)。 */
function toolSummary(item: Extract<Item, { kind: 'tool' }>): string {
  return summarizeTool(item.toolName, item.args, item.output, { isError: item.isError, running: item.running })
}

function readRange(item: Extract<Item, { kind: 'tool' }>) {
  const start = Number(item.args.offset ?? 0) + 1
  if (item.isError || !Number.isFinite(start)) return ''
  if (item.running) return ' · 从第 ' + start + ' 行'
  const page = item.output.split('\n').pop()?.match(/^\[Lines ([\d-]+) of (\d+); full file read: (True|False)\]/)
  if (page) return ' · ' + page[1].replace('-', '–') + ' / ' + page[2] + ' 行' +
    (page[3] === 'False' ? ' · 部分读取' : '')
  const first = /^(\d+)\t/.exec(item.output)
  if (!first) return ''
  const end = item.output.slice(item.output.lastIndexOf('\n') + 1).match(/^(\d+)\t/)
  return ' · L' + first[1] + (end && end[1] !== first[1] ? '–' + end[1] : '')
}

function ToolCallRow({ item, pin }: {
  item: Extract<Item, { kind: 'tool' }>
  pin?: (toolId: string, open: boolean) => void
}) {
  const [choice, setExpanded] = useState<boolean>()
  const expanded = choice ?? item.isError
  const launched = !item.isError && ['Agent', 'LoadSkill'].includes(item.toolName)
    && /Task ID:\s*[a-f0-9]{8}/i.test(item.output ?? '')
  const summary = isMcpTool(item.toolName) ? '' : toolSummary(item)
  // 文件修改类工具:output 自带统一 diff 段,展开时用 DiffBlock 渲染
  const showDiff = item.toolName === 'EditFile' || item.toolName === 'WriteFile'
  const { summary: outputHead, diff } = showDiff
    ? extractDiff(item.output)
    : { summary: item.output, diff: null }
  // 文件类工具:摘要用双色路径(文件名亮/目录弱);动词替代英文工具名
  const pathArg =
    (item.toolName === 'ReadFile' ||
      item.toolName === 'WriteFile' ||
      item.toolName === 'EditFile') &&
    typeof item.args['file_path'] === 'string'
      ? (item.args['file_path'] as string)
      : null
  const stat = toolDiffStat(item)
  const command = item.toolName === 'Bash' && typeof item.args.command === 'string' ? item.args.command : null
  const files = useContext(FileContext)
  const relative = pathArg && files ? relativeFilePath(pathArg, files.workspace) : null
  const mcp = isMcpTool(item.toolName)
  const verb = mcp ? 'MCP' : TOOL_VERBS[item.toolName] ?? item.toolName
  return (
    <div className={styles.toolRoot} data-active={item.running || undefined}>
      <div
        className={styles.toolRow}
        data-error={item.isError || undefined}
        data-open={expanded || undefined}
        data-running={item.running || undefined}
      >
        <button
          className={styles.expandTool}
          aria-label={`${verb}详情`}
          aria-expanded={expanded}
          onClick={() => {
            setExpanded(!expanded)
            pin?.(item.toolId, !expanded)
          }}
        />
        <span className={styles.toolIcon}>{mcp ? <Plug size={15} /> : toolIcon(item.toolName)}</span>
        <span className={styles.toolName} title={item.toolName}>{verb}</span>
        {pathArg !== null ? (
          (() => {
            const { dir, base } = filePathParts(pathArg)
            const label = (
              <>
                <span className={styles.fileBase}>{base}</span>
                {item.toolName === 'ReadFile' && <span className={styles.readRange}>{readRange(item)}</span>}
                {dir && <span className={styles.fileDir}> {dir}</span>}
              </>
            )
            if (!relative || !files) return <span className={styles.toolArgs}>{label}</span>
            return (
              <button className={styles.toolArgs} title={`预览 ${relative}`} onClick={() => files.onOpenFile(relative)}>
                {label}
              </button>
            )
          })()
        ) : (
          <span className={styles.toolArgs} title={mcp ? item.toolName : undefined}>
            {mcp ? item.toolName.slice(4) : summary}
          </span>
        )}
        {diff?.includes('... (diff truncated,') && <span className={styles.toolElapsed}>部分</span>}
        {stat && (stat.added > 0 || stat.removed > 0) && (
          <span className={styles.toolDiffStat}>
            {stat.added > 0 && <span className={styles.statAdd}>+{stat.added}</span>}
            {stat.removed > 0 && <span className={styles.statDel}>-{stat.removed}</span>}
          </span>
        )}
        {item.isError ? <span className={styles.toolErrorDot}>失败</span> :
          item.running ? <span className={styles.toolStatus} data-state="running"><span className={styles.toolSpinner} />运行中</span> :
          launched ? <span className={styles.toolStatus}>已启动</span> :
          (item.elapsed != null || item.output) &&
          <span className={styles.toolStatus} data-state="completed"><Check size={13} aria-hidden />完成</span>}
        {item.elapsed !== undefined && item.elapsed > 0 && (
          <span className={styles.toolElapsed}>{item.elapsed.toFixed(1)}s</span>
        )}
        <svg
          className={styles.toolChevron}
          width={11}
          height={11}
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden
        >
          <path d="M3 6l5 5 5-5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      </div>
      <Fold open={expanded}>
        <div className={styles.toolBody}>
          {mcp && <div className={styles.toolOutputHead}>{item.toolName}</div>}
          {command && <ToolText title="命令" text={command} />}
          {Object.keys(item.args).length > (command ? 1 : 0) && (
            <details className={styles.args}>
              <summary>调用参数</summary>
              <ToolArgs args={item.args} />
            </details>
          )}
          {diff ? (
            <>
              <div className={styles.toolOutputHead}>{outputHead}</div>
              <DiffBlock diff={diff} />
            </>
          ) : (
            item.output ? <ToolText title={item.isError ? '错误' : '输出'} text={item.output} /> :
              <div className={styles.toolOutputHead}>{item.running ? '等待输出…' : '无输出'}</div>
          )}
        </div>
      </Fold>
    </div>
  )
}

function ToolArgs({ args }: { args: Record<string, unknown> }) {
  return <pre className={styles.toolPre}>{JSON.stringify(args, null, 2)}</pre>
}

function ToolText({ title, text }: { title: string; text: string }) {
  return (
    <div className={styles.preview}>
      <div className={styles.previewHead}>
        {title}
        <CopyButton text={text} label={`复制${title}`} />
      </div>
      <pre className={styles.toolPre}>{text}</pre>
    </div>
  )
}

export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className={styles.markdown}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // 块级代码走 Prism 高亮(§10.9-1);pre 解包避免双层容器;行内 code 保持原样
          pre: ({ children }) => <>{children}</>,
          code: (props: { className?: string; children?: React.ReactNode }) => {
            const { className, children } = props
            const match = /language-(\w+)/.exec(className ?? '')
            if (!match && !String(children).endsWith('\n')) return <code className={className}>{children}</code>
            return (
              <CodeBlock code={String(children)} language={match?.[1]} />
            )
          },
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
})
