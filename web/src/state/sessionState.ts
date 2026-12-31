import type { ContextInfo, Item, PermissionState, TodoItem, UsageTotal, WireEvent } from '../types'

interface FileSpan {
  start: number
  path: string
}

export interface Clip {
  source:string; path:string; startLine:number; endLine:number; side:string; content:string
}

export interface PendingMessage {
  clips?: Clip[]
  references: string[]
  spans: FileSpan[]
  text: string
  clientId: string
}

export class SessionState {
  // 草稿落盘时仅替换 id，保留对象、组件 key 和全部异步回调的归属。
  readonly key = crypto.randomUUID()
  parentSession = ''
  clips: Clip[] = []
  items: Item[] = []
  runId: string | null = null
  lastSeq = -1
  runStart = 0
  close?: () => void
  reconnecting = false
  unread = false
  failed = false
  queued = 0
  sending = false
  retry?: PendingMessage
  private draftText = ''
  private spans: FileSpan[] = []

  get draft() { return this.draftText }
  set draft(value: string) { this.setDraft(value) }

  // Only the file picker creates a reference. Text edits retain spans in the
  // unchanged prefix and suffix, shifting the latter by the change in length.
  setDraft(value: string, pickedPath?: string) {
    const prev = this.draftText
    if (this.spans.length) {
      let start = 0
      let end = prev.length
      const delta = value.length - prev.length
      while (start < prev.length && prev[start] === value[start]) start++
      while (end > start && end + delta > start && prev[end - 1] === value[end + delta - 1]) end--
      this.spans = this.spans.flatMap(span => {
        if (span.start + span.path.length <= start) return [span]
        if (span.start >= end) return [{ ...span, start: span.start + delta }]
        return []
      })
    }
    if (pickedPath && value.endsWith(pickedPath + ' ')) {
      this.spans.push({ path: pickedPath, start: value.length - pickedPath.length - 1 })
    }
    this.draftText = value
  }

  pending(text = this.draft): PendingMessage {
    const spans = text === this.draft ? this.spans.filter(({ start, path }) => {
      const end = start + path.length
      return text.slice(start, end) === path &&
        (!start || /\s/.test(text[start - 1])) &&
        (end === text.length || /[\s，。！？、；：]/.test(text[end]))
    }) : []
    return { text, clips:this.clips, clientId: crypto.randomUUID(), spans, references: [...new Set(spans.map(span => span.path))] }
  }

  editRetry() {
    if (!this.retry) return
    this.clips = this.retry.clips ?? []
    const prefix = this.retry.text + (this.draft ? '\n' : '')
    this.spans = [...this.retry.spans, ...this.spans.map(span => ({ ...span, start: span.start + prefix.length }))]
    this.draftText = prefix + this.draft
    this.retry = undefined
  }

  scrollTop: number | null = null
  permissions = new Map<string, PermissionState>()
  submitting = false
  context: ContextInfo | null = null
  usage: UsageTotal | null = null
  todos: TodoItem[] = []
  perm = { mode: 'default', planMode: false }
  model: { provider: string; model: string; override: boolean } | null = null
  version = 0
  metaVersion = 0
  activityVersion = 0
  refreshTimer?: number
  loading = false

  constructor(public id: string, public workspace: string) {}

  rememberPermission(event: WireEvent) {
    const requestId = String(event.request_id)
    this.permissions.set(requestId, {
      requestId,
      category: typeof event.category === 'string' ? event.category : undefined,
      target: typeof event.target === 'string' ? event.target : undefined,
      command: typeof event.command === 'string' ? event.command : undefined,
      toolName: String(event.tool_name ?? ''),
      reason: String(event.reason ?? ''),
      question: (event.question as string) ?? null,
      options: (event.options as PermissionState['options']) ?? null,
      multiSelect: Boolean(event.multi_select),
    })
  }

  stopListening() {
    this.version++
    this.metaVersion++
    clearTimeout(this.refreshTimer)
    this.close?.()
    this.close = undefined
    this.runId = null
    this.reconnecting = false
    this.permissions.clear()
    this.queued = 0
    this.loading = false
  }
}
