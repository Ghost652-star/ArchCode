import type { Item } from '../types'

/** ── 轮次分组(§过程流容器):user/notice/modelSwitch/error 独立成块,
 *  其余(思考/工具/assistant/压缩)归入轮次组,turnEnd 闭合并供出用时。 ── */
export type Block =
  | { kind: 'single'; item: Item }
  | {
      kind: 'turn'
      running: boolean
      closed: boolean
      elapsed?: number
      steps?: number
      tokens?: number
      body: Item[]
      final?: Extract<Item, { kind: 'assistant' }>
    }

export function groupTurns(items: Item[], running: boolean): Block[] {
  const blocks: Block[] = []
  let cur: Extract<Block, { kind: 'turn' }> | null = null
  const flush = () => {
    if (cur && cur.body.length + (cur.final ? 1 : 0) > 0) blocks.push(cur)
    cur = null
  }
  for (const source of items) {
    // 流式 reducer 原地更新未落定条目。快照这些条目以便比较两帧。
    const item = ('running' in source && source.running) ||
      (source.kind === 'compact' && source.state === 'running') ? { ...source } : source
    if (
      item.kind === 'user' ||
      item.kind === 'notice' ||
      item.kind === 'modelSwitch' ||
      item.kind === 'error'
    ) {
      flush()
      blocks.push({ kind: 'single', item })
      continue
    }
    if (item.kind === 'turnEnd') {
      if (cur) {
        cur.closed = true
        cur.running = false
        cur.elapsed = item.elapsed
        cur.steps = item.steps
        cur.tokens = item.tokens
      }
      flush()
      continue
    }
    if (cur === null) {
      cur = { kind: 'turn', running: false, closed: false, body: [] }
    }
    // 工具前的说明按发生顺序留在时间线，只有末尾回答独立显示。
    if (cur.final && item.kind !== 'compact') {
      cur.body.push(cur.final)
      cur.final = undefined
    }
    if (item.kind === 'assistant') cur.final = item
    else cur.body.push(item)
  }
  flush()
  // running 判定:组内任何条目仍在流式 → 整组实时展开
  for (const b of blocks) {
    if (b.kind !== 'turn') continue
    b.running = !b.closed && (b.body.some((item) =>
      item.kind === 'compact' ? item.state === 'running' : 'running' in item && item.running
    ) || !!b.final?.running)
  }
  const tail = blocks.at(-1)
  if (tail?.kind === 'turn' && !tail.closed && running) tail.running = true
  return blocks
}


export function sameItem(a?: Item, b?: Item): boolean {
  if (a === b) return true
  if (!a || !b || a.kind !== b.kind) return false
  const keys = Object.keys(a) as (keyof Item)[]
  return keys.length === Object.keys(b).length && keys.every(k => a[k] === b[k])
}

export function sameBlock(a: Block, b: Block): boolean {
  if (a.kind === 'single') return b.kind === 'single' && sameItem(a.item, b.item)
  if (b.kind === 'single') return false
  return a.running === b.running && a.elapsed === b.elapsed && a.steps === b.steps &&
    a.tokens === b.tokens && sameItem(a.final, b.final) && a.body.length === b.body.length &&
    a.body.every((item, i) => sameItem(item, b.body[i]))
}

function batchType(item: Item) {
  if (item.kind !== 'tool' || item.running || item.isError || (!item.output && item.elapsed == null)) return null
  switch (item.toolName) {
    case 'ReadFile': return 'read'
    case 'Grep':
    case 'Glob': return 'search'
    default: return null
  }
}

export function timelineRows(items: Item[], expanded?: ReadonlySet<string>): Item[][] {
  const rows: Item[][] = []
  for (const item of items) {
    const type = item.kind === 'tool' && expanded?.has(item.toolId) ? null : batchType(item)
    const last = rows.at(-1)
    const first = last?.[0]
    if (type && first?.kind === 'tool' && !expanded?.has(first.toolId) && batchType(first) === type) last.push(item)
    else rows.push([item])
  }
  return rows
}
