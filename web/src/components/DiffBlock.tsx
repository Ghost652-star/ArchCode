import {patchRevision} from '../gitApi'
import { useRef } from 'react'
import { CopyButton } from './CodeBlock'
import styles from './DiffBlock.module.css'

interface DiffLine {
  type: 'meta' | 'hunk' | 'add' | 'del' | 'ctx'
  text: string
  before?: number
  after?: number
}

function parseDiff(text: string): DiffLine[] {
  let before = 0
  let after = 0
  return text.replace(/\n$/, '').split('\n').map((line): DiffLine => {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)/.exec(line)
    if (hunk) {
      before = Number(hunk[1])
      after = Number(hunk[2])
      return { type: 'hunk', text: line }
    }
    if (before || after) {
      if (line.startsWith('+')) return { type: 'add', text: line, after: after++ }
      if (line.startsWith('-')) return { type: 'del', text: line, before: before++ }
      if (line.startsWith(' ')) return { type: 'ctx', text: line, before: before++, after: after++ }
    }
    return { type: 'meta', text: line }
  })
}

/** 从工具 output 里截取 diff 段(第一行是摘要,之后是 \n\n--- before 开头的 diff)。 */
export function extractDiff(output: string): { summary: string; diff: string | null } {
  output = output.replaceAll('\r\n', '\n')
  const newline = output.indexOf('\n')
  const summary = newline === -1 ? output : output.slice(0, newline)
  const marker = '\n--- before\n'
  const idx = output.indexOf(marker)
  if (idx >= 0) return { summary, diff: output.slice(idx + 1) }
  if (output.startsWith('--- before\n')) return { summary: '', diff: output }
  return { summary, diff: null }
}

export default function DiffBlock({ diff, truncated, path, review }: { review?:string; path?: string; diff: string; truncated?: boolean }) {
  const viewport = useRef<HTMLDivElement>(null)
  const lines = parseDiff(diff)
  const hunks = lines.filter(line => line.type === 'hunk')
  return (
    <div className={styles.root}>
      <div className={styles.toolbar}>
        {truncated || diff.includes('... (diff truncated,') ? '部分变更 · 输出已截断' : '文件变更'}
        {hunks.length > 1 && <select aria-label="跳转到变更区块" value="" onChange={e => {
          const el = viewport.current
          const line = el?.querySelectorAll<HTMLElement>('[data-type="hunk"]')[Number(e.target.value)]
          if (el && line) el.scrollTop += line.getBoundingClientRect().top - el.getBoundingClientRect().top
        }}>
          <option value="" disabled>区块 ({hunks.length})</option>
          {hunks.map((line, i) => <option value={i} key={i}>{i + 1} · {line.text}</option>)}
        </select>}
        <CopyButton text={diff} label="复制差异" />
      </div>
      <div ref={viewport} className={styles.viewport} tabIndex={0} role="region" aria-label="文件差异">
        <div data-patch={review?patchRevision(diff):undefined} data-review={review} data-source={path ? "diff" : undefined} data-path={path} className={styles.sheet}>
          {lines.map((line, i) => (
            <div key={i} className={styles.line} data-type={line.type}>
              <span className={styles.sign} aria-hidden>{line.before}</span>
              <span className={styles.sign} aria-hidden>{line.after}</span>
              <span data-row={line.after ?? line.before} data-old={line.before} data-new={line.after} className={styles.text}>{line.text}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
