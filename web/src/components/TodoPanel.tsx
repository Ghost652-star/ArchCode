import { ChevronRight, ListChecks } from 'lucide-react'
import type { TodoItem } from '../types'
import styles from './TodoPanel.module.css'

export default function TodoPanel({ todos, onPlan }: { todos: TodoItem[]; onPlan?: () => void }) {
  if (todos.length === 0) return null
  const done = todos.filter(t => t.status === 'completed').length
  const current = todos.find(t => t.status === 'in_progress')
  return (
    <button type="button" className={styles.head} onClick={onPlan} title="查看完整计划">
      <ListChecks size={16} aria-hidden />
      <span className={styles.title}>计划 {done}/{todos.length}</span>
      <span className={styles.summary}>{current?.content ?? (done === todos.length ? '已完成' : '查看计划')}</span>
      <progress className={styles.progress} max={todos.length} value={done} aria-label="任务完成进度" />
      <ChevronRight size={15} aria-hidden />
    </button>
  )
}
