import { useEffect, useState, useRef } from 'react'
import DiffBlock from './DiffBlock'
import type {Patch} from '../gitApi'
import { jsonFetch } from '../api'

/** M7 AC-39/42: Worktree 工作成果审查（只读 + 受保护保留/清理）。 */

type Result = {
  name: string
  path: string
  branch: string
  base_commit: string
  created_by: string
  created_at_ms: number
  retained: boolean
  exists: boolean
  verification?: { state: string; verified?: number; stale?: number; failed?: number }
}

type Detail = Result & {
  missing?: boolean
  reliable_baseline?: boolean
  reason?: string
  commits?: string[]
  files?: Array<{ path: string; old_path?: string; status: string; binary: boolean; added: number | null; removed: number | null }>
  untracked?: string[]
  net_added?: number
  net_removed?: number
}

const VER_TEXT: Record<string, string> = {
  verified: '✓ 验证有效', stale: '◐ 验证可能过期', failed: '✗ 验证失败', unverified: '— 未验证',
}

export default function WorktreeResults({ workspace }: { workspace: string }) {
  const sequence=useRef(0)
  const [file,setFile]=useState('')
  const [patch,setPatch]=useState<Patch>()
  const [rows, setRows] = useState<Result[]>([])
  const [selected, setSelected] = useState<string>('')
  const [detail, setDetail] = useState<Detail | null>(null)
  const [message, setMessage] = useState('')
  const [loading, setLoading] = useState(false)

  const refresh = () => {
    if (!workspace) return
    setLoading(true)
    void jsonFetch<{ results: Result[] }>('/api/worktree-results?workspace=' + encodeURIComponent(workspace))
      .then(r => setRows(r.results ?? []))
      .catch(e => setMessage(String(e)))
      .finally(() => setLoading(false))
  }

  useEffect(() => { refresh() }, [workspace])

  useEffect(()=>{
    setPatch(undefined)
    if(!file || !selected)return
    const controller=new AbortController()
    const url='/api/worktree-results/'+encodeURIComponent(selected)+'/diff?'+new URLSearchParams({workspace,path:file})
    void jsonFetch<Patch>(url,{signal:controller.signal}).then(p=>{
      if(!controller.signal.aborted)setPatch(p)
    }).catch(e=>{if(!controller.signal.aborted)setMessage(String(e))})
    return ()=>controller.abort()
  },[workspace,selected,file])
  const open = (name: string) => {
    const token=++sequence.current
    setDetail(null);setFile("");setSelected(name)
    setMessage('')
    void jsonFetch<Detail>(`/api/worktree-results/${encodeURIComponent(name)}?workspace=` + encodeURIComponent(workspace))
      .then(d=>{if(token===sequence.current)setDetail(d)})
      .catch(e => { if(token!==sequence.current)return;setDetail(null); setMessage(String(e)) })
  }

  async function act(kind: 'retain' | 'cleanup-preview' | 'cleanup') {
    if (!selected) return
    try {
      if (kind === 'cleanup-preview') {
        const preview = await jsonFetch<{ allowed: boolean; reasons: string[] }>(
          `/api/worktree-results/${encodeURIComponent(selected)}/cleanup-preview?workspace=` + encodeURIComponent(workspace),
          { method: 'POST' })
        if (!preview.allowed) {
          setMessage('暂不能清理：' + preview.reasons.join('；'))
          return
        }
        if (!window.confirm(`确认清理工作树「${selected}」？目录与分支将删除（保留合并进主分支的代码与历史）。`)) return
      }
      const res = await jsonFetch<{ ok: boolean; note?: string }>(
        `/api/worktree-results/${encodeURIComponent(selected)}/${kind}?workspace=` + encodeURIComponent(workspace),
        { method: 'POST' })
      setMessage(res.note || (kind === 'retain' ? '已标记保留' : '已清理'))
      if(kind==="retain")open(selected)
      else {setDetail(null);setFile("");setSelected("")}
      refresh()
    } catch (e) {
      setMessage(e instanceof Error ? e.message : String(e))
    }
  }

  if (!workspace) return <p className="opHint">先打开一个工作区。</p>

  return (
    <div className="wtResults">
      <div className="studioToolbar">
        <small>隔离子 Agent 的实际修改；只读审查，不自动合并或提交。</small>
        <button onClick={refresh}>{loading ? '刷新中…' : '刷新'}</button>
      </div>
      {rows.length === 0 && !loading && <p className="opHint">当前项目暂无登记的工作成果。</p>}
      {rows.length > 0 && (
        <div className="wtList" role="listbox" aria-label="工作成果列表">
          {rows.map(r => (
            <button key={r.name} role="option" aria-selected={selected === r.name}
              data-selected={selected === r.name || undefined}
              onClick={() => open(r.name)} disabled={!r.exists}>
              <span>{r.name}{r.retained ? ' · 已保留' : ''}</span>
              <small>{r.exists ? `${r.branch || ''} · 基线 ${r.base_commit.slice(0, 7) || '?'}` : '目录缺失'}</small>
            </button>
          ))}
        </div>
      )}
      {detail && detail.name===selected && (
        <div className="wtDetail" aria-label="工作成果详情">
          {detail.missing && <p className="opHint">{detail.reason}</p>}
          {!detail.missing && !detail.reliable_baseline && <p className="opHint">{detail.reason}</p>}
          {detail.reliable_baseline && (
            <>
              <div className="wtMeta">
                <small>分支 {detail.branch} · 基线 {detail.base_commit.slice(0, 7)} ·
                  修改 {detail.files?.length ?? 0} 个文件 ·
                  <span data-net>+{detail.net_added} -{detail.net_removed}</span> ·
                  未跟踪 {(detail.untracked?.length ?? 0)} 个 ·
                  提交 {detail.commits?.length ?? 0} 个
                  {detail.verification && <span> · {VER_TEXT[detail.verification.state] ?? detail.verification.state}</span>}
                </small>
              </div>
              <div className="opFiles" aria-label="修改文件">
                {(detail.files ?? []).map(f => (
                  <button type="button" key={f.path} onClick={()=>{setPatch(undefined);setFile(file===f.path?"":f.path)}}>
                    <span>{f.status} {f.path}{f.old_path ? ` (自 ${f.old_path})` : ''}</span>
                    <span>{f.binary ? '二进制' : `+${f.added ?? 0} -${f.removed ?? 0}`}</span>
                  </button>
                ))}
                {(detail.untracked ?? []).map(p => <button type="button" key={p} onClick={()=>{setPatch(undefined);setFile(file===p?"":p)}}>? {p} · 未跟踪</button>)}
              </div>
              {file && patch && (patch.binary ? <p>二进制文件，无法显示文本差异</p> :
                <DiffBlock review={'wt:'+selected} path={file} diff={patch.diff} truncated={patch.truncated}/>)}
              {(detail.commits ?? []).length > 0 && (
                <p className="opHint">基线后提交：{detail.commits!.slice(0, 6).join('；')}</p>
              )}
              <div className="studioToolbar">
                <button onClick={() => void act('retain')}>保留</button>
                <button onClick={() => void act('cleanup-preview')}>清理…</button>
              </div>
            </>
          )}
        </div>
      )}
      {message && <p role="status" className="opHint">{message}</p>}
    </div>
  )
}
