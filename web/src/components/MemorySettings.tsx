import { useEffect, useState, type MutableRefObject } from 'react'
import { BookOpen, ChevronRight, Plus, RefreshCw, Search } from 'lucide-react'
import { jsonFetch } from '../api'
import s from './MemorySettings.module.css'

type Entry = {
  name: string, description: string, type: string, source: string, updated_at: string,
  created_at: string, id: string, content: string, version: string
}
type Listing = { items: Entry[], total: number, count: number }
type Report = {
  state: string, at?: string, error?: string, created?: number, updated?: number,
  skipped?: number, elapsed_ms?: number, input_tokens?: number, output_tokens?: number
}
type Props = {
  scope: 'project' | 'user', workspace: string, sessionId: string | null,
  dirty: MutableRefObject<boolean>, setSaving: (v: boolean) => void
}
const labels: Record<string, string> = {
  project: '项目知识', reference: '参考资料', user: '个人偏好', feedback: '反馈',
  manual: '手动', auto: '自动', unknown: '来源未知', success: '已完成', idle: '尚未提取',
  conflict: '写入冲突', running: '提取中', failed: '提取失败', cancelled: '已取消',
  no_change: '无变更', storage: '存储异常', model: '模型请求失败',
  sensitive: '检测到敏感内容，已跳过提取', invalid_json: '响应格式错误', invalid_proposal: '无效提案'
}
function age(value: string) {
  const minutes = Math.floor((Date.now() - Date.parse(value)) / 60000)
  if (!Number.isFinite(minutes)) return '时间未知'
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return minutes + ' 分钟前'
  if (minutes < 1440) return Math.floor(minutes / 60) + ' 小时前'
  return Math.floor(minutes / 1440) + ' 天前'
}

export default function MemorySettings({scope, workspace, sessionId, dirty, setSaving}: Props) {
  const [list, setList] = useState<Listing>()
  const [entry, setEntry] = useState<Partial<Entry>>()
  const [report, setReport] = useState<Report>()
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, reload] = useState(0)
  const [filters, setFilters] = useState({q:'', kind:'', source:'', order:'desc'})
  const [offset, setOffset] = useState(0)
  const types = scope === 'project' ? ['project','reference'] : ['user','feedback']
  const base = '/api/memory/' + scope
  const query = '?' + new URLSearchParams({workspace})
  const unavailable = !workspace && scope === 'project'
  const refresh = () => { setOffset(0); reload(v => v+1) }
  const filter = (key: string, value: string) => {
    setOffset(0)
    setFilters(prev => ({...prev, [key]:value}))
  }

  useEffect(() => {
    if (unavailable || entry) return
    const controller = new AbortController()
    const params = new URLSearchParams({...filters, workspace, offset:String(offset)})
    setList(undefined)
    setError('')
    const timer = setTimeout(() => {
      jsonFetch<Listing>(base + '?' + params, {signal:controller.signal})
        .then(setList).catch(e => { if (!controller.signal.aborted) setError(e.message) })
    }, filters.q ? 200 : 0)
    return () => { clearTimeout(timer); controller.abort() }
  }, [filters, offset, revision, entry, workspace, base, unavailable])

  useEffect(() => {
    setReport(undefined)
    if (!sessionId || !workspace) return
    const controller = new AbortController()
    const load = () => jsonFetch<Report>('/api/memory-status?' + new URLSearchParams({workspace, session_id:sessionId}),
      {signal:controller.signal}).then(setReport).catch(() => {})
    load()
    const timer = setInterval(load, 5000)
    return () => { clearInterval(timer); controller.abort() }
  }, [sessionId, workspace, revision])

  async function run(fn: () => Promise<void>) {
    setSaving(true)
    setError('')
    setNotice('')
    try { await fn() }
    catch (e) { setError((e as Error).message) }
    finally { setSaving(false) }
  }
  const open = (id: string) => run(async () => {
    const current = await jsonFetch<Entry>(base + '/' + id + query)
    dirty.current = false
    setEntry(current)
  })
  function close() {
    dirty.current = false
    setError('')
    setEntry(undefined)
    refresh()
  }
  const save = () => run(async () => {
    const {id, type, content, version} = entry!
    await jsonFetch(base + (id ? '/' + id : '') + query, {
      method:id ? 'PUT' : 'POST', body:JSON.stringify(id ? {content,version} : {type,content})
    })
    setFilters({q:'', kind:'', source:'', order:'desc'})
    close()
    setNotice('记忆已保存')
  })
  const remove = () => {
    if (!window.confirm('确认删除「' + entry!.name + '」？此操作无法撤销。')) return
    run(async () => {
      await jsonFetch(base + '/' + entry!.id + query + '&version=' + entry!.version, {method:'DELETE'})
      close()
      setNotice('记忆已删除')
    })
  }
  const clear = () => {
    if (!window.confirm('将清空' + (scope === 'user' ? '所有项目共享的用户' : '当前项目的') +
      '全部 ' + list!.count + ' 条记忆，包括筛选外的条目。此操作无法撤销。')) return
    run(async () => {
      const r = await jsonFetch<{removed:number,skipped:number}>(base + '/clear' + query + '&confirm=true', {method:'POST'})
      setNotice('已清除 ' + r.removed + ' 条，跳过 ' + r.skipped + ' 个文件')
      refresh()
    })
  }
  if (unavailable) return <p>请先打开项目，或切换到用户作用域。</p>
  return <div className={s.root}>
    <div className={s.row}>
      <strong>{scope === 'project' ? '当前项目' : '全部项目共享'}</strong>
      <span>{scope === 'project' ? '完成任务后可自动提取' : '仅手动保存，所有项目均可读取'}</span>
      {!entry && <>
        <button aria-label="刷新记忆" onClick={refresh}><RefreshCw size={15}/></button>
        <button className={s.primary} onClick={() => { setNotice(''); setError(''); setEntry({type:types[0],content:''}) }}>
          <Plus size={15}/>新建
        </button>
      </>}
    </div>
    {error && <div role="alert" className={s.danger}>{error}</div>}
    {notice && <div role="status">{notice}</div>}
    {entry ? <div className={s.card}>
      <div className={s.row}>
        <strong>{entry.id ? '编辑记忆' : '新建记忆'}</strong>
        <span>{entry.id && (labels[entry.source!] + ' · ' + age(entry.updated_at!))}</span>
        <select aria-label="记忆类型" disabled={!!entry.id} value={entry.type}
          onChange={e => setEntry({...entry,type:e.target.value})}>
          {types.map(t => <option key={t} value={t}>{labels[t]}</option>)}
        </select>
      </div>
      <textarea aria-label="记忆正文" autoFocus rows={10} value={entry.content} maxLength={8192}
        placeholder="第一行将用作标题。正文支持 Markdown，请勿保存密钥。"
        onChange={e => { dirty.current = true; setEntry({...entry,content:e.target.value}) }}/>
      <div className={s.row}>
        {entry.id && <button className={s.danger} onClick={remove}>删除</button>}
        <span>{entry.content?.length} / 8192 · 保存后由你手动维护</span>
        {error && entry.id && <button onClick={() => {
          if (window.confirm('放弃当前草稿并读取最新内容？')) open(entry.id!)
        }}>重新加载</button>}
        <button onClick={() => { if (!dirty.current || window.confirm('放弃未保存的更改？')) close() }}>取消</button>
        <button className={s.primary} disabled={!entry.content?.trim()} onClick={save}>保存</button>
      </div>
    </div> : <>
      <div className={s.row}>
        <label><Search size={15}/><input aria-label="搜索记忆" placeholder="搜索名称或描述" value={filters.q}
          onChange={e => filter('q',e.target.value)}/></label>
        <select aria-label="筛选类型" value={filters.kind} onChange={e => filter('kind',e.target.value)}>
          <option value="">全部类型</option>{types.map(t => <option key={t} value={t}>{labels[t]}</option>)}
        </select>
        <select aria-label="筛选来源" value={filters.source} onChange={e => filter('source',e.target.value)}>
          <option value="">全部来源</option>{['auto','manual','unknown'].map(t => <option key={t} value={t}>{labels[t]}</option>)}
        </select>
        <select aria-label="排序" value={filters.order} onChange={e => filter('order',e.target.value)}>
          <option value="desc">最近更新</option><option value="asc">最早更新</option>
        </select>
      </div>
      {list && <>
        <div className={s.list}>
          {!list.total && <div className={s.empty}><BookOpen size={24}/>{list.count ? '没有匹配的记忆' : '暂无记忆，点击新建保存第一条知识。'}</div>}
          {list.items.map(item => <button key={item.id} className={s.item} onClick={() => open(item.id)}>
            <span><strong>{item.name}</strong><small>{item.description !== item.name ? item.description : labels[item.type]}</small></span>
            <small>{labels[item.source]} · {age(item.updated_at)}</small><ChevronRight size={15}/>
          </button>)}
        </div>
        <div className={s.row}>
          <span>共 {list.total} 条</span>
          {offset > 0 && <button onClick={() => setOffset(offset-30)}>上一页</button>}
          {offset+30 < list.total && <button onClick={() => setOffset(offset+30)}>下一页</button>}
          {!!list.count && <button className={s.danger} onClick={clear}>清空记忆</button>}
        </div>
      </>}
      {report && <details className={s.card}>
        <summary>当前会话最近提取 · {labels[report.state]} {report.at && age(report.at)}</summary>
        {report.error && <p className={s.danger}>{labels[report.error]}</p>}
        {report.at && <p>新增 {report.created} · 更新 {report.updated} · 跳过 {report.skipped} · {report.elapsed_ms ?? 0} ms
          <br/>输入 {report.input_tokens} / 输出 {report.output_tokens} token</p>}
      </details>}
    </>}
  </div>
}
