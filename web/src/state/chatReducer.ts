import type { Item, WireEvent } from '../types'

/** /api/history → 渲染条目(打开会话/完成刷新共用):工具行按 tool_use_id 配对回填。 */
export function historyToItems(history: Array<Record<string, unknown>>): Item[] {
  const restored: Item[] = []
  for (const m of history) {
    const role = m['role']
    const content = String(m['content'] ?? '')
    const ts = Number(m['created_at'] ?? 0) || undefined
    const uses = Array.isArray(m['tool_uses']) ? m['tool_uses'] : []
    for (const u of uses) {
      restored.push({
        kind: 'tool',
        toolId: String(u['tool_use_id'] ?? ''),
        toolName: String(u['tool_name'] ?? ''),
        args: (u['arguments'] as Record<string, unknown>) ?? {},
        output: '',
        isError: false,
        running: false,
      })
    }
    const results = Array.isArray(m['tool_results']) ? m['tool_results'] : []
    for (const r of results) {
      const tool = [...restored]
        .reverse()
        .find((i) => i.kind === 'tool' && i.toolId === String(r['tool_use_id'] ?? ''))
      if (tool && tool.kind === 'tool') {
        tool.output = String(r['content'] ?? '')
        tool.isError = Boolean(r['is_error'])
      }
    }
    if (role === 'user' && content.startsWith('<model-switch>')) {
      // 模型切换通知:持久化在会话里,恢复时渲染成分隔条而非用户气泡
      restored.push({
        kind: 'modelSwitch',
        text: content.replace(/<\/?model-switch>/g, '').trim(),
      })
      continue
    }
    if (role === 'notice' && content) restored.push({ kind: 'notice', text: content })
    if (role === 'user' && (content||Array.isArray(m.attachments))) restored.push({ kind: 'user', attachments:m.attachments as import('../components/Attachments').Attachment[],vision_summary:String(m.vision_summary??''), text: content, ts })
    if (role === 'assistant' && content) {
      const previous = restored[restored.length - 1]
      if (previous?.kind === 'assistant' && !uses.length) {
        previous.text += content
        previous.running = Boolean(m.running)
      } else {
        restored.push({ kind: 'assistant', text: content, running: Boolean(m.running) })
      }
    }
  }
  return restored
}

/** 流结束后把仍在转动的条目落定(仅这三类携带 running 标志);思考行补时长。 */
export function settleRunning(items: Item[]): void {
  const now = Date.now()
  for (const item of items) {
    if (item.kind === 'reasoning') {
      if (item.running) {
        item.running = false
        if (item.startTs && !item.elapsed) item.elapsed = now - item.startTs
      }
    } else if (item.kind === 'tool' || item.kind === 'assistant') {
      item.running = false
    }
  }
}

/** 思考行落定:下一条过程项(工具/文本)出现即思考结束,补时长。 */
function settleReasoning(list: Item[]): void {
  const last = list[list.length - 1]
  if (last && last.kind === 'reasoning' && last.running) {
    last.running = false
    if (last.startTs && !last.elapsed) last.elapsed = Date.now() - last.startTs
  }
}

// 每个会话独占一个列表，增量更新后由调用方按动画帧发布渲染。
export function appendEvent(list: Item[], event: WireEvent, runStart: number) {
  const last = list[list.length - 1]
  switch (event.type) {
    case 'vision_started': case 'vision_completed': case 'vision_cache_hit':
      list.push({kind:'notice',text:event.type==='vision_started'?'正在识别图片…':event.type==='vision_completed'?'图片识别完成':'复用本地识别结果'})
      break
    case 'user_message':
      list.push({ kind: 'user', attachments:event.attachments as import('../components/Attachments').Attachment[],vision_summary:String(event.vision_summary??''), text: String(event.text ?? ''), ts: Number(event.ts) || Date.now() })
      break
    case 'turn_usage':
      if (last?.kind === 'turnEnd') last.tokens = Number(event.total)
      break
    case 'thinking': {
      const text = String(event['text'] ?? '')
      if (last && last.kind === 'reasoning' && last.running) {
        last.text += text
      } else {
        settleReasoning(list)
        list.push({ kind: 'reasoning', text, running: true, startTs: Date.now() })
      }
      break
    }
    case 'text': {
      const text = String(event['text'] ?? '')
      if (last && last.kind === 'assistant' && last.running) {
        last.text += text
      } else {
        settleReasoning(list)
        list.push({
          kind: 'assistant',
          text,
          running: true,
          ts: Number(event['ts'] ?? 0) || undefined,
        })
      }
      break
    }
    case 'tool_use': {
      settleReasoning(list)
      list.push({
        kind: 'tool',
        toolId: String(event['tool_id']),
        toolName: String(event['tool_name']),
        args: (event['arguments'] as Record<string, unknown>) ?? {},
        output: '',
        isError: false,
        running: true,
      })
      break
    }
    case 'tool_result': {
      const toolId = String(event['tool_id'])
      const tool = [...list].reverse().find((i) => i.kind === 'tool' && i.toolId === toolId)
      if (tool && tool.kind === 'tool') {
        tool.output = String(event['output'] ?? '')
        tool.isError = Boolean(event['is_error'])
        tool.running = false
        tool.elapsed = Number(event['elapsed'] ?? 0)
      }
      break
    }
    case 'error': {
      list.push({ kind: 'error', message: String(event['message'] ?? '') })
      break
    }
    case 'compact_started': {
      list.push({
        kind: 'compact',
        state: 'running',
        mode: String(event['mode'] ?? ''),
        totalChars: 0,
      })
      break
    }
    case 'compact_progress': {
      for (let i = list.length - 1; i >= 0; i--) {
        const it = list[i]
        if (it.kind === 'compact' && it.state === 'running') {
          it.totalChars = Number(event['total_chars'] ?? 0)
          break
        }
      }
      break
    }
    case 'compact_finished': {
      for (let i = list.length - 1; i >= 0; i--) {
        const it = list[i]
        if (it.kind === 'compact' && it.state === 'running') {
          const success = Boolean(event['success'])
          it.state = success ? 'done' : 'failed'
          it.dropped = Number(event['dropped'] ?? 0)
          it.summaryPreview = String(event['summary_preview'] ?? '')
          it.error = String(event['error'] ?? '')
          break
        }
      }
      break
    }
    case 'queued': {
      // 运行中入队的服务端回执(TUI 同款提示语义)
      const pos = Number(event['position'] ?? 0)
      const t = String(event['text'] ?? '')
      list.push({
        kind: 'notice',
        text: `已加入队列（第 ${pos} 位），当前任务完成后执行：${t}`,
      })
      break
    }
    case 'model_switched': {
      // 服务端换脑通知:渲染成分隔条(持久化消息恢复时同样渲染)
      list.push({
        kind: 'modelSwitch',
        text: `模型已切换：${String(event['from'] ?? '')} → ${String(event['to'] ?? '')}`,
      })
      break
    }
    case 'notice': {
      list.push({ kind: 'notice', text: String(event['text'] ?? '') })
      break
    }
    case 'retry': {
      if (event.reason === 'max_tokens continuation') break
      const wait = Number(event['wait'] ?? 0)
      list.push({
        kind: 'notice',
        text: String(event['reason'] ?? '') + (wait > 0 ? ' · 等待 ' + wait + ' 秒' : ''),
      })
      break
    }
    case 'loop_complete': {
      settleRunning(list)
      list.push({
        kind: 'turnEnd',
        steps: Number(event['total_turns'] ?? 0),
        elapsed: runStart ? Date.now() - runStart : 0,
      })
      break
    }
    default:
      break
  }
}
