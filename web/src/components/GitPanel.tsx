import { useEffect, useState } from 'react'
import { ChevronRight, FolderGit2, GitBranch, ArrowUpRight } from 'lucide-react'
import { gitDiff, gitStatus, type GitFile, type GitStatus, type Group, type Patch } from '../gitApi'
import DiffBlock from './DiffBlock'
import styles from './GitPanel.module.css'

const groups: Record<Group, string> = { unstaged: '未暂存', staged: '已暂存', untracked: '未跟踪' }
const codes: Record<string, string> = {
  D: '删除', R: '重命名', M: '修改', A: '新增', U: '冲突', T: '类型变更', '?': '未跟踪',
}

interface Props {
  workspace: string
  version: number
  onOpen: (path: string) => void
}

function key(file: GitFile) {
  return file.group + ':' + file.path
}

export default function GitPanel({ workspace, version, onOpen }: Props) {
  const [status, setStatus] = useState<GitStatus>()
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    const timer = setTimeout(async () => {
      setLoading(true)
      setError('')
      try {
        const data = await gitStatus(workspace, signal)
        if (!signal.aborted) {
          setStatus(data)
          setSelected(prev => data.files.some(item => key(item) === prev) ? prev : '')
        }
      } catch (e) {
        if (!signal.aborted) {
          setStatus(undefined)
          setError(String(e))
        }
      } finally {
        if (!signal.aborted) setLoading(false)
      }
    }, 180)
    return () => { clearTimeout(timer); controller.abort() }
  }, [workspace, version])

  if (error) return <div className={styles.message} role="alert">{error}</div>
  if (!status) return <div className={styles.message} role="status">正在读取 Git 状态…</div>
  if (!status.repository) return <div className={styles.message}>
    <FolderGit2 size={28} />当前工作区没有可用的 Git 仓库
  </div>

  return <section className={styles.panel} aria-busy={loading} aria-label="Git 只读审查">
    <div className={styles.branch}>
      <GitBranch size={15} />
      <strong title={status.branch}>{status.branch}</strong>
      <span>{loading ? '正在刷新…' : '只读'}</span>
    </div>
    {!status.files.length && <div className={styles.message}>工作区没有变更</div>}
    {status.truncated && <div className={styles.message}>仅显示前 {status.files.length} 项变更</div>}
    {(Object.keys(groups) as Group[]).map(group => {
      const rows = status.files.filter(file => file.group === group)
      if (!rows.length) return null
      return <section key={group} aria-label={groups[group]}>
        <h3>{groups[group]} <span>{rows.length}</span></h3>
        {rows.map(file => {
          const id = key(file)
          const open = id === selected
          const name = file.oldPath ? file.oldPath + ' → ' + file.path : file.path
          return <div key={id} className={styles.entry}>
            <div className={styles.line}>
              <button className={styles.row} aria-expanded={open} title={name}
                onClick={() => setSelected(open ? '' : id)}>
                <ChevronRight size={14} />
                <span data-status={file.status} aria-label={codes[file.status]} title={codes[file.status]}>
                  {file.status}
                </span>
                <span className={styles.name}>{name}</span>
                {file.added !== undefined && <>
                  <span className={styles.plus}>+{file.added}</span>
                  <span className={styles.minus}>−{file.removed}</span>
                </>}
              </button>
              {file.status !== 'D' && <button className={styles.open} title="打开文件"
                aria-label={'打开文件 ' + file.path} onClick={() => onOpen(file.path)}>
                <ArrowUpRight size={15} />
              </button>}
            </div>
            {open && <Detail workspace={workspace} file={file} />}
          </div>
        })}
      </section>
    })}
  </section>
}

function Detail({ workspace, file }: { workspace: string; file: GitFile }) {
  const [patch, setPatch] = useState<Patch>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setPatch(undefined)
    setError('')
    gitDiff(workspace, file, signal).then(data => {
      if (!signal.aborted) setPatch(data)
    }).catch(e => {
      if (!signal.aborted) setError(String(e))
    })
    return () => controller.abort()
  }, [workspace, file])
  if (error) return <div className={styles.message} role="alert">{error}</div>
  if (!patch) return <div className={styles.message}>正在读取差异…</div>
  if (patch.binary) return <div className={styles.message}>二进制文件，无法显示文本差异</div>
  if (!patch.diff) return <div className={styles.message}>没有文本差异</div>
  return <div className={styles.detail}>
    {file.status === 'U' && <div>合并冲突 · 与当前分支版本比较</div>}
    <DiffBlock review={file.group} path={file.path} diff={patch.diff} truncated={patch.truncated} />
  </div>
}
