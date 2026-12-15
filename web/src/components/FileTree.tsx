import { ChevronRight, File, Folder, FolderOpen } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { FileEntry } from '../types'
import styles from './FileTree.module.css'

interface Props {
  /** 服务端绑定工作区(树根,完整路径展示用)。 */
  workDir: string
  /** 非服务端工作区激活时的提示(树仍浏览服务端目录)。 */
  showBrowsingHint: boolean
  onOpenFile: (path: string) => void
  /** 外部刷新信号(面板刷新钮):每次值变化重列根 + 已展开层。 */
  refreshSignal: number
}

type LevelState =
  | { status: 'loading' }
  | { status: 'ready'; entries: FileEntry[]; truncated: boolean }
  | { status: 'failed'; message: string }

/** 工作区文件树:每层首次展开才列(惰性),已列内容折叠缓存(设计 §12.2/§12.4)。 */
export default function FileTree({ workDir, showBrowsingHint, onOpenFile, refreshSignal }: Props) {
  const [levels, setLevels] = useState<Record<string, LevelState>>({})
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const expandedRef = useRef(expanded)
  const requests = useRef(new Map<string, AbortController>())

  const fetchLevel = useCallback(async (rel: string, keep: boolean) => {
    requests.current.get(rel)?.abort()
    const controller = new AbortController()
    requests.current.set(rel, controller)
    setLevels((prev) => ({
      ...prev,
      [rel]: keep && prev[rel]?.status === 'ready' ? prev[rel] : { status: 'loading' },
    }))
    try {
      const listing = await api.listFiles(workDir, rel, controller.signal)
      if (controller.signal.aborted) return
      setLevels((prev) => ({
        ...prev,
        [rel]: { status: 'ready', entries: listing.entries, truncated: listing.truncated },
      }))
    } catch (e) {
      if (controller.signal.aborted) return
      setLevels((prev) => ({
        ...prev,
        [rel]: { status: 'failed', message: e instanceof Error ? e.message : String(e) },
      }))
    } finally {
      if (requests.current.get(rel) === controller) requests.current.delete(rel)
    }
  }, [workDir])

  useEffect(() => {
    const pending = requests.current
    return () => pending.forEach((request) => request.abort())
  }, [workDir])

  // 挂载列根;refreshSignal 变化 → 重列根 + 所有已展开层(读取期间保留旧条目)
  useEffect(() => {
    fetchLevel('', true)
    for (const rel of expandedRef.current) fetchLevel(rel, true)
  }, [fetchLevel, refreshSignal])

  const toggleDir = useCallback(
    (rel: string) => {
      const next = new Set(expandedRef.current)
      if (next.has(rel)) {
        next.delete(rel)
      } else {
        next.add(rel)
        if (!levels[rel]) fetchLevel(rel, false)
      }
      expandedRef.current = next
      setExpanded(next)
    },
    [levels, fetchLevel],
  )

  const renderLevel = (rel: string, depth: number) => {
    const level = levels[rel]
    if (!level || level.status === 'loading') {
      return <div className={styles.hint} style={{ paddingLeft: 10 + depth * 18 }}>加载中…</div>
    }
    if (level.status === 'failed') {
      return <div className={`${styles.hint} ${styles.hintError}`} style={{ paddingLeft: 10 + depth * 18 }}>{level.message}</div>
    }
    if (level.entries.length === 0) {
      return <div className={styles.hint} style={{ paddingLeft: 10 + depth * 18 }}>空目录</div>
    }
    return (
      <>
        {level.entries.map((e) => {
          const childRel = rel ? `${rel}/${e.name}` : e.name
          if (e.type === 'directory') {
            const isOpen = expanded.has(childRel)
            return (
              <div key={childRel}>
                <button
                  className={styles.row}
                  style={{ paddingLeft: 10 + depth * 18 }}
                  aria-expanded={isOpen}
                  onClick={() => toggleDir(childRel)}
                  title={childRel}
                >
                  <ChevronRight size={12} className={styles.chevron} />
                  {isOpen ? <FolderOpen size={15} className={styles.icon} /> : <Folder size={15} className={styles.icon} />}
                  <span className={styles.name}>{e.name}</span>
                </button>
                {isOpen && renderLevel(childRel, depth + 1)}
              </div>
            )
          }
          const dimmed = e.type === 'other'
          return (
            <button
              key={childRel}
              className={`${styles.row} ${dimmed ? styles.rowDimmed : ''}`}
              style={{ paddingLeft: 10 + depth * 18 }}
              disabled={dimmed}
              onClick={() => onOpenFile(childRel)}
              title={childRel}
            >
              <span className={styles.chevronSpacer} />
              <File size={15} className={styles.icon} />
              <span className={styles.name}>{e.name}</span>
              {typeof e.size === 'number' && e.size >= 1024 && (
                <span className={styles.size}>{Math.round(e.size / 1024)}K</span>
              )}
            </button>
          )
        })}
        {level.truncated && (
          <div className={styles.hint} style={{ paddingLeft: 10 + depth * 18 }}>
            目录过大,仅显示前 {level.entries.length} 项
          </div>
        )}
      </>
    )
  }

  return (
    <div className={styles.root}>
      {showBrowsingHint && (
        <div className={styles.browsingHint}>当前浏览:服务端工作区(切换工作区不改变树根)</div>
      )}
      <div className={styles.rootPath} title={workDir}>{workDir}</div>
      <div className={styles.tree}>{renderLevel('', 0)}</div>
    </div>
  )
}
